"""Reference-number and guardrail tests for the trusted reporting layer.

Real-data tests re-derive the funnel independently with pandas and compare it with the SQL layer.
Synthetic tests cover the signup/activation boundary cases from the metric definitions.
"""
from __future__ import annotations

import pandas as pd
import pytest

from nocodeanalytics import config, ingest, reporting


def rows(res):
    assert res["ok"], res.get("error")
    return pd.DataFrame(res["rows"], columns=res["columns"])


# ---------- independent pandas implementation ----------

def pandas_funnel(start, end, sources=None):
    d = config.DATA_DIR
    leads = pd.read_csv(d / config.CSV_FILES["leads"]).drop_duplicates("mql_id")
    deals = pd.read_csv(d / config.CSV_FILES["deals"])
    items = pd.read_csv(d / config.CSV_FILES["order_items"], usecols=["order_id", "seller_id"])
    orders = pd.read_csv(d / config.CSV_FILES["orders"], usecols=["order_id", "order_status", "order_purchase_timestamp"])
    leads["src"] = leads["origin"].fillna("unknown")
    leads["fc"] = pd.to_datetime(leads["first_contact_date"])
    c = leads[(leads.fc >= start) & (leads.fc < end)].merge(deals, on="mql_id", how="left")
    c["won"] = pd.to_datetime(c["won_date"])
    days = (c["won"].dt.normalize() - c["fc"]).dt.days
    c["signed"] = days.between(0, 60).astype(int)
    signed = c[c.signed == 1].sort_values(["won", "fc", "mql_id"]).drop_duplicates("seller_id")
    so = items.drop_duplicates().merge(orders, on="order_id")
    so["ts"] = pd.to_datetime(so["order_purchase_timestamp"])
    j = signed.merge(so, on="seller_id")
    j = j[(j.order_status == "delivered") & (j.ts >= j.won) & (j.ts <= j.won + pd.Timedelta(days=30))]
    activated = set(j["mql_id"])
    c["attr"] = c["mql_id"].isin(signed["mql_id"]).astype(int)
    c["act"] = c["mql_id"].isin(activated).astype(int)
    if sources:
        c = c[c.src.isin(sources)]
    g = c.groupby("src").agg(qualified_leads=("mql_id", "count"), signups_60d=("signed", "sum"),
                             signed_sellers=("attr", "sum"), activated_sellers=("act", "sum"))
    return g.sort_index()


@pytest.fixture(scope="module", autouse=True)
def built_db():
    if ingest.missing_files():
        pytest.skip("Olist CSVs not present")
    if not config.DB_PATH.exists():
        ingest.build()


@pytest.mark.parametrize("start,end,sources", [
    ("2018-01-01", "2018-04-01", None),             # Q1 2018 reference
    ("2018-04-01", "2018-05-01", ["paid_search"]),  # correction scenario
    ("2017-10-01", "2018-01-01", None),
])
def test_by_source_matches_pandas(start, end, sources):
    sql = rows(reporting.run_readonly_query(reporting.REF_BY_SOURCE, start, end, sources)).set_index("lead_source").sort_index()
    pdf = pandas_funnel(start, end, sources)
    pdf.index.name = "lead_source"
    pd.testing.assert_frame_equal(sql.astype(int), pdf.astype(int), check_names=False)


def test_q1_2018_reference_baseline():
    df = rows(reporting.run_readonly_query(reporting.REF_BY_SOURCE, "2018-01-01", "2018-04-01")).set_index("lead_source")
    assert df.qualified_leads.sum() == 3343
    assert df.signups_60d.sum() == 373
    assert df.activated_sellers.sum() == 60
    assert tuple(df.loc["paid_search"]) == (644, 76, 76, 16)
    assert tuple(df.loc["social"]) == (457, 29, 29, 2)


def test_attribution_precedes_source_filter():
    full = rows(reporting.run_readonly_query(reporting.REF_BY_SOURCE, "2018-04-01", "2018-05-01")).set_index("lead_source")
    only = rows(reporting.run_readonly_query(reporting.REF_BY_SOURCE, "2018-04-01", "2018-05-01", ["paid_search"]))
    assert tuple(only.iloc[0, 1:]) == tuple(full.loc["paid_search"])


def test_segment_drilldown_counts_reconcile():
    seg = rows(reporting.run_readonly_query(reporting.REF_BY_SEGMENT, "2018-01-01", "2018-04-01"))
    assert seg.signed_sellers.sum() == 373 and seg.activated_sellers.sum() == 60


@pytest.mark.parametrize("sql", [
    "SELECT * FROM raw_leads", "SELECT * FROM lead_base", "SELECT * FROM seller_orders",
    "DELETE FROM funnel", "SELECT 1; SELECT 2", "PRAGMA table_info(funnel)",
    "SELECT load_extension('x')", "SELECT * FROM sqlite_master",
    "WITH RECURSIVE r(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM r) SELECT * FROM r",
])
def test_guardrails_reject(sql):
    res = reporting.run_readonly_query(sql, "2018-01-01", "2018-04-01")
    assert not res["ok"] and res["error"]


def test_unknown_source_rejected():
    res = reporting.run_readonly_query(reporting.REF_BY_SOURCE, "2018-01-01", "2018-04-01", ["paid search"])
    assert not res["ok"] and "Unknown source" in res["error"]


def test_row_cap_truncates():
    res = reporting.run_readonly_query("SELECT mql_id FROM funnel", "2018-01-01", "2018-04-01", row_cap=10)
    assert res["ok"] and res["truncated"] and res["row_count"] == 10


# ---------- synthetic boundary cases ----------

def test_boundaries(tmp_path, monkeypatch):
    """day 60 signs / day 61 does not / negative does not; first sale at exactly +30d counts, +30d+1s does not;
    late delivery still counts; a canceled first order is skipped; duplicate items collapse; missing origin -> unknown;
    a seller with two wins is credited once to the earliest."""
    L = [("L60", "2018-01-01", "paid_search"), ("L61", "2018-01-01", "paid_search"), ("LNEG", "2018-01-10", "social"),
         ("LA", "2018-01-05", "paid_search"), ("LB", "2018-01-05", "paid_search"), ("LC", "2018-01-05", ""),
         ("LD1", "2018-01-02", "social"), ("LD2", "2018-01-03", "paid_search"), ("LOUT", "2018-04-01", "social")]
    pd.DataFrame(L, columns=["mql_id", "first_contact_date", "origin"]).assign(landing_page_id="x").to_csv(
        tmp_path / "leads.csv", index=False)
    D = [("L60", "S60", "2018-03-02 10:00:00", "pet"),       # day 60 -> signed
         ("L61", "S61", "2018-03-03 10:00:00", "pet"),       # day 61 -> not signed
         ("LNEG", "SNEG", "2018-01-08 10:00:00", "pet"),     # before first contact -> not signed
         ("LA", "SA", "2018-01-10 12:00:00", "toys"),        # sale at exactly +30d
         ("LB", "SB", "2018-01-10 12:00:00", "toys"),        # sale at +30d +1s
         ("LC", "SC", "2018-01-10 12:00:00", "toys"),        # canceled first order, then delivered
         ("LD1", "SD", "2018-01-20 00:00:00", "books"),      # same seller twice: earliest win credited
         ("LD2", "SD", "2018-01-15 00:00:00", "books")]
    pd.DataFrame(D, columns=["mql_id", "seller_id", "won_date", "business_segment"]).to_csv(tmp_path / "deals.csv", index=False)
    O = [("oA", "delivered", "2018-02-09 12:00:00"), ("oB", "delivered", "2018-02-09 12:00:01"),
         ("oC1", "canceled", "2018-01-11 00:00:00"), ("oC2", "delivered", "2018-01-20 00:00:00"),
         ("oD", "delivered", "2018-01-16 00:00:00")]
    pd.DataFrame(O, columns=["order_id", "order_status", "order_purchase_timestamp"]).to_csv(tmp_path / "orders.csv", index=False)
    I = [("oA", 1, "SA"), ("oA", 2, "SA"), ("oB", 1, "SB"), ("oC1", 1, "SC"), ("oC2", 1, "SC"), ("oD", 1, "SD")]
    pd.DataFrame(I, columns=["order_id", "order_item_id", "seller_id"]).to_csv(tmp_path / "items.csv", index=False)

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "CSV_FILES", {"leads": "leads.csv", "deals": "deals.csv",
                                              "order_items": "items.csv", "orders": "orders.csv"})
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    reporting._meta.cache_clear()
    try:
        ingest.build()
        df = rows(reporting.run_readonly_query(
            "SELECT mql_id, lead_source, signed_up_60d, is_signed_seller, activated_30d FROM funnel ORDER BY mql_id",
            "2018-01-01", "2018-04-01")).set_index("mql_id")
        assert "LOUT" not in df.index                          # end date is exclusive
        assert df.loc["L60", "signed_up_60d"] == 1
        assert df.loc["L61", "signed_up_60d"] == 0
        assert df.loc["LNEG", "signed_up_60d"] == 0
        assert df.loc["LA", "activated_30d"] == 1
        assert df.loc["LB", "activated_30d"] == 0
        assert df.loc["LC", "activated_30d"] == 1 and df.loc["LC", "lead_source"] == "unknown"
        assert df.loc["LD2", "is_signed_seller"] == 1 and df.loc["LD1", "is_signed_seller"] == 0
        assert df.loc["LD2", "activated_30d"] == 1
        # attribution before source filter: LD1 (social) must not become credited when filtering to social
        soc = rows(reporting.run_readonly_query("SELECT SUM(is_signed_seller) AS s FROM funnel",
                                                "2018-01-01", "2018-04-01", ["social"]))
        assert soc.s[0] == 0
    finally:
        reporting._meta.cache_clear()
