"""Load the Olist CSVs into a local SQLite reporting database and profile coverage.

Run:  python -m nocodeanalytics.ingest
"""
from __future__ import annotations

import json
import sqlite3
import sys

import pandas as pd

from . import config

DOWNLOAD_HELP = (
    "Download the CSVs from Kaggle and place them in {dir}:\n"
    "  https://www.kaggle.com/datasets/olistbr/marketing-funnel-olist  (leads, closed deals)\n"
    "  https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce      (orders, order items)\n"
    "e.g. kaggle datasets download -d olistbr/marketing-funnel-olist -p data --unzip\n"
    "     kaggle datasets download -d olistbr/brazilian-ecommerce -p data --unzip"
)


def missing_files() -> list[str]:
    return [name for name in config.CSV_FILES.values() if not (config.DATA_DIR / name).exists()]


def build(db_path=None) -> dict:
    db_path = db_path or config.DB_PATH
    missing = missing_files()
    if missing:
        raise FileNotFoundError(
            "Missing CSV files: " + ", ".join(missing) + "\n" + DOWNLOAD_HELP.format(dir=config.DATA_DIR)
        )
    d = config.DATA_DIR
    leads = pd.read_csv(d / config.CSV_FILES["leads"], dtype=str)
    deals = pd.read_csv(d / config.CSV_FILES["deals"], dtype=str)
    items = pd.read_csv(d / config.CSV_FILES["order_items"], dtype=str,
                        usecols=["order_id", "order_item_id", "seller_id"])
    orders = pd.read_csv(d / config.CSV_FILES["orders"], dtype=str,
                         usecols=["order_id", "order_status", "order_purchase_timestamp"])

    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    con = sqlite3.connect(db_path)
    leads.to_sql("raw_leads", con, index=False)
    deals.to_sql("raw_deals", con, index=False)
    items.to_sql("raw_order_items", con, index=False)
    orders.to_sql("raw_orders", con, index=False)

    w = config.SIGNUP_WINDOW_DAYS
    con.executescript(f"""
    CREATE INDEX ix_items_seller ON raw_order_items(seller_id);
    CREATE INDEX ix_orders_id ON raw_orders(order_id);

    -- One row per (seller, order): collapses duplicate items of the same order.
    CREATE TABLE seller_orders AS
    SELECT DISTINCT i.seller_id, i.order_id, o.order_purchase_timestamp AS purchase_ts, o.order_status
    FROM raw_order_items i
    JOIN raw_orders o ON o.order_id = i.order_id
    WHERE i.seller_id IN (SELECT seller_id FROM raw_deals WHERE seller_id IS NOT NULL);
    CREATE INDEX ix_so_seller ON seller_orders(seller_id, purchase_ts);

    -- Lead grain, cohort-independent. Starts from distinct lead IDs; keeps leads without a deal.
    CREATE TABLE lead_base AS
    SELECT l.mql_id,
           date(l.first_contact_date)                       AS first_contact_date,
           COALESCE(NULLIF(TRIM(l.origin), ''), 'unknown')  AS lead_source,
           CASE WHEN l.origin IS NULL OR TRIM(l.origin) = '' THEN 1 ELSE 0 END AS source_was_missing,
           d.seller_id,
           d.won_date,
           COALESCE(NULLIF(TRIM(d.business_segment), ''), 'unknown') AS business_segment_raw,
           CAST(julianday(date(d.won_date)) - julianday(date(l.first_contact_date)) AS INTEGER) AS days_to_signup,
           CASE WHEN d.won_date IS NOT NULL
                 AND julianday(date(d.won_date)) - julianday(date(l.first_contact_date)) BETWEEN 0 AND {w}
                THEN 1 ELSE 0 END AS signed_up_60d
    FROM (SELECT DISTINCT * FROM raw_leads) l
    LEFT JOIN raw_deals d ON d.mql_id = l.mql_id;
    CREATE UNIQUE INDEX ix_lb_mql ON lead_base(mql_id);
    CREATE INDEX ix_lb_date ON lead_base(first_contact_date);
    """)

    meta = profile(con, leads, deals, orders)
    con.execute("CREATE TABLE report_meta (key TEXT PRIMARY KEY, value TEXT)")
    con.executemany("INSERT INTO report_meta VALUES (?, ?)", [(k, json.dumps(v)) for k, v in meta.items()])
    con.commit()
    con.close()
    return meta


def profile(con, leads, deals, orders) -> dict:
    q = lambda sql: con.execute(sql).fetchone()
    lead_min, lead_max = q("SELECT MIN(first_contact_date), MAX(first_contact_date) FROM lead_base")
    won_min, won_max = q("SELECT MIN(won_date), MAX(won_date) FROM raw_deals")
    # Last month with dense order data (>= 1000 orders); later months are a sparse tail.
    months = con.execute(
        "SELECT substr(order_purchase_timestamp,1,7) m, COUNT(*) n FROM raw_orders GROUP BY m ORDER BY m"
    ).fetchall()
    dense = [m for m, n in months if n >= 1000]
    last_dense = dense[-1] if dense else months[-1][0]
    order_cov_end = q(f"SELECT date('{last_dense}-01', '+1 month', '-1 day')")[0]
    deal_sellers = q("SELECT COUNT(DISTINCT seller_id) FROM raw_deals WHERE seller_id IS NOT NULL")[0]
    sellers_with_orders = q("SELECT COUNT(DISTINCT seller_id) FROM seller_orders")[0]
    return {
        "lead_count": int(leads["mql_id"].nunique()),
        "lead_first_contact_min": lead_min,
        "lead_first_contact_max": lead_max,
        "deal_count": int(len(deals)),
        "deals_matched_to_leads": int(deals["mql_id"].isin(leads["mql_id"]).sum()),
        "won_date_min": won_min[:10],
        "won_date_max": won_max[:10],
        "repeated_seller_ids_in_deals": int(deals["seller_id"].dropna().duplicated().sum()),
        "deal_sellers": int(deal_sellers),
        "deal_sellers_with_any_order": int(sellers_with_orders),
        "order_purchase_min": orders["order_purchase_timestamp"].min()[:10],
        "order_purchase_max": orders["order_purchase_timestamp"].max()[:10],
        "order_dense_coverage_end": order_cov_end,
        "leads_missing_source": int(leads["origin"].isna().sum()),
        "deals_won_before_first_contact": q(
            "SELECT COUNT(*) FROM lead_base WHERE days_to_signup < 0")[0],
        "lead_sources": [r[0] for r in con.execute(
            "SELECT lead_source FROM lead_base GROUP BY 1 ORDER BY COUNT(*) DESC")],
        "business_segments": [r[0] for r in con.execute(
            "SELECT business_segment_raw FROM lead_base WHERE seller_id IS NOT NULL GROUP BY 1 ORDER BY COUNT(*) DESC")],
    }


def main():
    missing = missing_files()
    if missing:
        print("Missing CSV files:", ", ".join(missing))
        print(DOWNLOAD_HELP.format(dir=config.DATA_DIR))
        sys.exit(1)
    meta = build()
    print(f"Built {config.DB_PATH}")
    for k, v in meta.items():
        print(f"  {k}: {v if not isinstance(v, list) else ', '.join(map(str, v[:12])) + (' …' if len(v) > 12 else '')}")


if __name__ == "__main__":
    main()
