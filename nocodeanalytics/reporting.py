"""Trusted reporting layer: metric definitions, cohort attribution, and the guarded query executor.

The agent never sees raw tables. Each query runs against a TEMP relation `funnel` that this module
builds from vetted SQL with the approved cohort and source filter bound as parameters.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sqlite3
import time
from functools import lru_cache

from . import config

RELATION = "funnel"

FIELDS = {
    "mql_id": "Lead ID (one row per qualified lead).",
    "first_contact_date": "Lead first-contact date, YYYY-MM-DD.",
    "lead_source": "Acquisition source/channel of the lead (e.g. paid_search, organic_search). Missing origins are 'unknown'.",
    "signed_up_60d": "1 if the lead has a recorded win from day 0 through day 60 after first contact, else 0. Lead grain.",
    "days_to_signup": "Days from first contact to win (NULL when no deal).",
    "won_date": "Deal win timestamp (NULL when no deal).",
    "is_signed_seller": "1 if this lead is the credited (attributed) deal for a signed seller in this cohort, else 0. Seller grain: SUM gives signed sellers.",
    "seller_id": "Seller ID for attributed signed sellers, else NULL.",
    "business_segment": "Seller business segment for attributed signed sellers, else NULL (unsigned leads have no reliable segment).",
    "activated_30d": "1 if the attributed seller has a delivered order placed within 30 days after signing, else 0.",
    "first_sale_date": "Purchase timestamp of the first qualifying (delivered) order, else NULL.",
    "days_to_first_sale": "Days from signing to first qualifying order, else NULL.",
}

METRICS = {
    "qualified_leads": "COUNT(*) — distinct qualified leads (mql_id) first contacted in the cohort window [start, end).",
    "signups_60d": "SUM(signed_up_60d) — leads with a recorded win from day 0 through day 60 after first contact.",
    "signup_rate": "signups_60d / qualified_leads (all qualified leads in the cohort/source are the denominator).",
    "signed_sellers": "SUM(is_signed_seller) — distinct sellers credited to their earliest qualifying win in the whole cohort "
                      "(ties: first contact date, then mql_id); source filters apply after attribution.",
    "activated_sellers": "SUM(activated_30d) — signed sellers whose earliest order placed at/after signing and within 30 days "
                         "was ultimately delivered (purchase time defines the window).",
    "activation_rate": "activated_sellers / signed_sellers (signed sellers with no observed order stay in the denominator).",
}

# Plain-English definitions, used to answer "how was this calculated?" without a model or a query.
METRIC_EXPLANATIONS = {
    "qualified_leads": "**Qualified leads** count the distinct marketing-qualified leads whose first contact falls in the "
                       "chosen period.",
    "signup_rate": "**Signup rate** = leads with a recorded deal win within 0–60 days of first contact ÷ all qualified "
                   "leads in the cohort.",
    "signed_sellers": "**Signed sellers** are distinct sellers, each credited to their earliest qualifying win in the "
                      "whole cohort. Source filters apply after this attribution.",
    "activation_rate": "**Activation rate** = signed sellers whose first delivered order was placed within 30 days of "
                       "signing ÷ all signed sellers. Sellers with no observed order stay in the denominator.",
}

# Reporting questions these data cannot answer: what is missing, and the closest supported alternative.
UNSUPPORTED = {
    "cost": {"topic": "profit, margin, return on investment or marketing spend",
             "needs": "cost or spend data",
             "offer": "compare channels by 60-day signup rate or 30-day activation rate"},
    "revenue": {"topic": "revenue or order value",
                "needs": "order values, which are not in the reporting layer",
                "offer": "count activated sellers (a first delivered order within 30 days of signing) by channel"},
    "customer": {"topic": "customers, reviews or delivery performance",
                 "needs": "customer, review and delivery data, which are not in this reporting catalog",
                 "offer": "report the seller funnel (leads, signups and activation) by lead source"},
}

ALLOWED_FUNCTIONS = {
    "count", "sum", "avg", "min", "max", "total", "round", "coalesce", "ifnull", "nullif", "iif",
    "abs", "lower", "upper", "substr", "substring", "length", "trim", "date", "datetime", "strftime",
    "julianday", "printf", "cast", "instr", "replace", "group_concat",
}
FORBIDDEN_TOKENS = re.compile(r"\b(pragma|attach|detach|insert|update|delete|drop|create|alter|replace\s+into|vacuum|reindex)\b", re.I)


# ---------- trusted cohort SQL ----------

def _cohort_sql(n_sources: int) -> str:
    src_filter = ""
    if n_sources:
        src_filter = "WHERE c.lead_source IN (" + ",".join("?" * n_sources) + ")"
    aw = config.ACTIVATION_WINDOW_DAYS
    return f"""
    CREATE TEMP TABLE {RELATION} AS
    WITH cohort AS (
        SELECT * FROM main.lead_base WHERE first_contact_date >= ? AND first_contact_date < ?
    ),
    attr AS (   -- attribution across the WHOLE approved date cohort, before any source filter
        SELECT mql_id, seller_id, won_date,
               ROW_NUMBER() OVER (PARTITION BY seller_id ORDER BY won_date, first_contact_date, mql_id) AS rn
        FROM cohort WHERE signed_up_60d = 1 AND seller_id IS NOT NULL
    ),
    credited AS (SELECT mql_id, seller_id, won_date FROM attr WHERE rn = 1),
    first_sale AS (
        SELECT cr.mql_id, MIN(so.purchase_ts) AS first_sale_ts
        FROM credited cr
        JOIN main.seller_orders so
          ON so.seller_id = cr.seller_id
         AND so.order_status = 'delivered'
         AND so.purchase_ts >= cr.won_date
         AND so.purchase_ts <= datetime(cr.won_date, '+{aw} days')
        GROUP BY cr.mql_id
    )
    SELECT c.mql_id, c.first_contact_date, c.lead_source, c.signed_up_60d, c.days_to_signup, c.won_date,
           CASE WHEN cr.mql_id IS NOT NULL THEN 1 ELSE 0 END AS is_signed_seller,
           cr.seller_id AS seller_id,
           CASE WHEN cr.mql_id IS NOT NULL THEN c.business_segment_raw END AS business_segment,
           CASE WHEN fs.first_sale_ts IS NOT NULL THEN 1 ELSE 0 END AS activated_30d,
           fs.first_sale_ts AS first_sale_date,
           CAST(julianday(fs.first_sale_ts) - julianday(cr.won_date) AS INTEGER) AS days_to_first_sale
    FROM cohort c
    LEFT JOIN credited cr ON cr.mql_id = c.mql_id
    LEFT JOIN first_sale fs ON fs.mql_id = c.mql_id
    {src_filter}
    """


# ---------- metadata ----------

@lru_cache(maxsize=1)
def _meta(db_path: str) -> dict:
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    meta = {k: json.loads(v) for k, v in con.execute("SELECT key, value FROM report_meta")}
    con.close()
    return meta


def meta() -> dict:
    return _meta(str(config.DB_PATH))


def coverage_warnings(start: str, end: str) -> list[str]:
    """Check that the data can support the requested cohort window [start, end)."""
    m = meta()
    s, e = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
    last = e - dt.timedelta(days=1)
    out = []
    lmin, lmax = dt.date.fromisoformat(m["lead_first_contact_min"]), dt.date.fromisoformat(m["lead_first_contact_max"])
    if e <= s:
        out.append("The date range is empty.")
    if s < lmin or last > lmax:
        out.append(f"Lead data only cover first contacts from {lmin} to {lmax}; the requested window is partly outside that.")
    win_end = last + dt.timedelta(days=config.SIGNUP_WINDOW_DAYS)
    if win_end > dt.date.fromisoformat(m["won_date_max"]):
        out.append(f"The 60-day signup window runs to {win_end}, past the last recorded win ({m['won_date_max']}).")
    act_end = win_end + dt.timedelta(days=config.ACTIVATION_WINDOW_DAYS)
    if act_end > dt.date.fromisoformat(m["order_dense_coverage_end"]):
        out.append(f"The 30-day first-sale window can run to {act_end}, past dense order coverage "
                   f"(ends {m['order_dense_coverage_end']}); activation may be understated.")
    return out


def get_reporting_catalog() -> dict:
    m = meta()
    return {
        "relation": RELATION,
        "grain": "one row per qualified lead in the approved cohort (source filter already applied)",
        "fields": FIELDS,
        "metrics": METRICS,
        "supported_filters": {
            "cohort_start": "inclusive first-contact date, YYYY-MM-DD",
            "cohort_end": "exclusive first-contact date, YYYY-MM-DD",
            "sources": m["lead_sources"],
        },
        "supported_groupings": ["lead_source", "business_segment (signed sellers only)", "first_contact month"],
        "business_segments": m["business_segments"],
        "coverage": {k: m[k] for k in (
            "lead_first_contact_min", "lead_first_contact_max", "won_date_min", "won_date_max",
            "order_purchase_min", "order_dense_coverage_end", "deal_count", "deal_sellers",
            "deal_sellers_with_any_order", "leads_missing_source", "repeated_seller_ids_in_deals",
            "deals_won_before_first_contact")},
        # Scope allowlist: the only things NoCodeAnalytics does. The coordinator classifies every turn against it.
        "datasets": [
            {"name": "Olist seller funnel", "source": "Kaggle olistbr/marketing-funnel-olist and "
                                                     "olistbr/brazilian-ecommerce",
             "contents": "qualified marketing leads, closed deals and seller orders"},
        ],
        "dimensions": ["lead source (channel)", "seller business segment (one approved drill-down)",
                       "first-contact period (cohort)"],
        "exports": ["browser dashboard with charts", "PDF report", "CSV of the result tables",
                    "ZIP of result tables with an optional, labelled seller detail extract"],
        "controls": ["answer a clarifying question", "revise the plan", "cancel the plan",
                     "approve the plan with the Run report button", "ask how a report metric was calculated"],
        "metric_explanations": METRIC_EXPLANATIONS,
        "unsupported": UNSUPPORTED,
        "notes": [
            "Data are historical and sampled. A missing qualifying order means no activation observed in these data.",
            f"Only {m['deal_sellers_with_any_order']} of {m['deal_sellers']} signed sellers appear in the order sample at all.",
            f"{m['leads_missing_source']} leads have no recorded origin; they are grouped with the dataset's own 'unknown' origin.",
            "Profitability and return on marketing spend need cost data that is not available.",
        ],
    }


# ---------- guarded execution ----------

class QueryRejected(Exception):
    pass


def _authorizer(action, arg1, arg2, dbname, source):
    if action == sqlite3.SQLITE_SELECT:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ:
        if arg1 == RELATION and (arg2 in FIELDS or arg2 == ""):
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_FUNCTION:
        return sqlite3.SQLITE_OK if (arg2 or "").lower() in ALLOWED_FUNCTIONS else sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_DENY


def validate_sql_text(sql: str) -> str:
    s = (sql or "").strip().rstrip(";").strip()
    s = re.sub(r"^```(?:sql)?|```$", "", s, flags=re.I).strip().rstrip(";").strip()
    if not s:
        raise QueryRejected("Empty query.")
    if ";" in s:
        raise QueryRejected("Only a single statement is allowed.")
    if not re.match(r"^(select|with)\b", s, re.I):
        raise QueryRejected("Only SELECT queries are allowed.")
    if re.search(r"\bwith\s+recursive\b", s, re.I):
        raise QueryRejected("Recursive queries are not allowed.")
    if FORBIDDEN_TOKENS.search(s):
        raise QueryRejected("Query contains a forbidden keyword.")
    return s


def run_readonly_query(sql: str, cohort_start: str, cohort_end: str, sources: list[str] | None = None,
                       row_cap: int | None = None) -> dict:
    """Execute one validated SELECT over the approved cohort relation. Never raises; returns a controlled result."""
    t0 = time.monotonic()
    row_cap = row_cap or config.QUERY_ROW_CAP
    sources = list(sources or [])
    base = {"ok": False, "sql": sql, "scope": {"cohort_start": cohort_start, "cohort_end": cohort_end, "sources": sources}}
    try:
        dt.date.fromisoformat(cohort_start), dt.date.fromisoformat(cohort_end)
        known = set(meta()["lead_sources"])
        bad = [x for x in sources if x not in known]
        if bad:
            raise QueryRejected(f"Unknown source value(s): {bad}. Valid: {sorted(known)}")
        clean = validate_sql_text(sql)
    except (QueryRejected, ValueError) as e:
        return {**base, "error": f"rejected: {e}", "elapsed_ms": int((time.monotonic() - t0) * 1000)}

    con = sqlite3.connect(f"file:{config.DB_PATH}?mode=ro", uri=True, check_same_thread=False)
    try:
        con.execute(_cohort_sql(len(sources)), [cohort_start, cohort_end, *sources])
        con.execute("PRAGMA query_only = ON")
        deadline = time.monotonic() + config.QUERY_DEADLINE_S
        con.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10_000)
        con.set_authorizer(_authorizer)
        cur = con.execute(clean)
        cols = [c[0] for c in cur.description]
        rows = cur.fetchmany(row_cap + 1)
        truncated = len(rows) > row_cap
        rows = rows[:row_cap]
        return {**base, "ok": True, "sql": clean, "columns": cols, "rows": [list(r) for r in rows],
                "row_count": len(rows), "truncated": truncated,
                "warnings": coverage_warnings(cohort_start, cohort_end),
                "elapsed_ms": int((time.monotonic() - t0) * 1000)}
    except sqlite3.DatabaseError as e:
        msg = str(e)
        if "interrupted" in msg:
            msg = f"query exceeded the {config.QUERY_DEADLINE_S:.0f}s deadline"
        elif "not authorized" in msg or "prohibited" in msg:
            msg = (f"not authorized: only the '{RELATION}' relation, its listed columns, and basic SQL functions "
                   f"are available ({msg})")
        return {**base, "error": msg, "elapsed_ms": int((time.monotonic() - t0) * 1000)}
    finally:
        con.close()


# ---------- reference (trusted) queries ----------

REF_BY_SOURCE = """
SELECT lead_source,
       COUNT(*) AS qualified_leads,
       SUM(signed_up_60d) AS signups_60d,
       SUM(is_signed_seller) AS signed_sellers,
       SUM(activated_30d) AS activated_sellers
FROM funnel
GROUP BY lead_source
ORDER BY qualified_leads DESC, lead_source
"""

REF_BY_SEGMENT = """
SELECT business_segment,
       SUM(is_signed_seller) AS signed_sellers,
       SUM(activated_30d) AS activated_sellers
FROM funnel
WHERE is_signed_seller = 1
GROUP BY business_segment
ORDER BY signed_sellers DESC, business_segment
"""

DETAIL_SELLERS = """
SELECT seller_id, mql_id, lead_source, business_segment, first_contact_date, won_date,
       days_to_signup, activated_30d, first_sale_date, days_to_first_sale
FROM funnel
WHERE is_signed_seller = 1 {extra}
ORDER BY lead_source, won_date
"""


def detail_sql(activated_only: bool) -> str:
    return DETAIL_SELLERS.format(extra="AND activated_30d = 1" if activated_only else "")
