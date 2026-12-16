"""Trusted reporting layer: approved relations, metric definitions and the guarded query executor, built from the
active dataset's approved scope (see datasets.py), never from the whole catalog.

The agent never sees the warehouse tables. Each query runs against TEMP relations that this module builds from vetted
SQL templates for one approved scope (dataset, order period, stock date, channels and, for the follow-up, a product
list). A relation exists only if the dataset approves its tables and the catalog joins that connect them, and it
carries only the approved columns (original headers):

  product             DimProduct, approved descriptive columns
  date_dim            DimDate, for the approved period
  sales_order_line    each approved sales fact (one per channel), UNION ALL with an explicit Channel label
  inventory_snapshot  FactProductInventory at the approved stock date: exactly one UnitsBalance per product
  inventory_movement  FactProductInventory rows from the period start to the stock date

Joins in an agent's query may only equate columns that an approved catalog join connects (e.g. ProductKey with
ProductKey). External dimensions (customer, reseller, territory, promotion, currency, employee) are never loaded and
their keys are never exposed. Report types are templates that are enabled only when every relation and metric they
need is approved.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sqlite3
import time
from functools import lru_cache

from . import config, datasets
from .datasets import DatasetConfigError

# Relation templates. A relation is enabled only when its tables and joins are approved; its columns are the
# template's columns that the dataset approves (Channel is the label the catalog's cross-fact rule requires).
SALES_CONCEPT = "SalesOrderLine"
RELATION_TEMPLATES = {
    "product": {"concept": "Product", "tables": ["DimProduct"], "joins": [], "keys": ["ProductKey"],
                "columns": ["ProductKey", "ProductAlternateKey", "EnglishProductName", "Color", "ModelName",
                            "ProductLine", "Class", "Style", "Size", "SafetyStockLevel", "ReorderPoint",
                            "FinishedGoodsFlag", "Status", "StartDate", "EndDate"],
                "description": "One row per warehouse product record (ProductKey). A product code can have several "
                               "versioned rows."},
    "date_dim": {"concept": "Date", "tables": ["DimDate"], "joins": [], "keys": ["DateKey"],
                 "columns": ["DateKey", "FullDateAlternateKey", "CalendarYear", "CalendarQuarter", "MonthNumberOfYear",
                             "EnglishMonthName", "DayNumberOfMonth", "FiscalYear", "FiscalQuarter"],
                 "description": "One row per calendar day in the approved period."},
    # tables/joins of the sales relation come from the approved channels (one sales fact each)
    "sales_order_line": {"concept": SALES_CONCEPT, "tables": [], "joins": [], "keys": ["ProductKey", "OrderDateKey"],
                         "columns": ["Channel", "ProductKey", "OrderDateKey", "OrderDate", "SalesOrderNumber",
                                     "SalesOrderLineNumber", "OrderQuantity", "CurrencyKey", "SalesAmount",
                                     "TotalProductCost"],
                         "description": "One row per sales order line in the approved order period for the approved "
                                        "channels ({channels}), combined with UNION ALL and labelled in Channel. "
                                        "Join to product on ProductKey."},
    "inventory_snapshot": {"concept": "InventoryPosition", "tables": ["FactProductInventory"],
                           "joins": ["FK_FactProductInventory_DimProduct", "FK_FactProductInventory_DimDate"],
                           "keys": ["ProductKey", "DateKey"],
                           "columns": ["ProductKey", "DateKey", "MovementDate", "UnitsBalance"],
                           "description": "Exactly one stock record per product on the approved stock date "
                                          "(UnitsBalance can be zero or negative). Products without a record are "
                                          "absent. Join to product on ProductKey."},
    "inventory_movement": {"concept": "InventoryPosition", "tables": ["FactProductInventory"],
                           "joins": ["FK_FactProductInventory_DimProduct", "FK_FactProductInventory_DimDate"],
                           "keys": ["ProductKey", "DateKey"],
                           "columns": ["ProductKey", "DateKey", "MovementDate", "UnitsIn", "UnitsOut", "UnitsBalance"],
                           "description": "Daily stock records per product from the period start to the stock date. "
                                          "Join to product on ProductKey."},
}
SALES_FACT_JOINS = ("FK_{fact}_DimProduct", "FK_{fact}_DimDate")   # product and order-date role for each sales fact

# Report templates: enabled for a dataset only if the dataset lists the type AND approves everything it needs.
REPORT_TEMPLATES = {
    "stock_review": {
        "label": "stock review",
        "description": "Products to review: sales pace in the order period against the stock balance on the stock "
                       "date (days of cover), with zero and negative balances flagged separately.",
        "relations": {"product": ["ProductKey", "ProductAlternateKey", "EnglishProductName"],
                      "sales_order_line": ["Channel", "ProductKey", "SalesOrderNumber", "OrderQuantity"],
                      "inventory_snapshot": ["ProductKey", "UnitsBalance"]},
        "metrics": ["units_ordered", "order_count", "stock_on_hand", "days_of_stock_cover"],
        "followup": {"relations": {"inventory_movement": ["ProductKey", "UnitsIn", "UnitsOut", "UnitsBalance"]},
                     "metrics": ["inventory_units_in", "inventory_units_out"]},
    },
    "gross_margin": {
        "label": "gross margin",
        "description": "Gross margin % by product for sales recorded in USD in the order period, ranked highest first.",
        "relations": {"product": ["ProductKey", "ProductAlternateKey", "EnglishProductName"],
                      "sales_order_line": ["ProductKey", "CurrencyKey", "SalesAmount", "TotalProductCost"]},
        "metrics": ["gross_margin_pct"],
    },
    "sales_by_product": {
        "label": "sales by product",
        "description": "Units ordered, orders and order lines by product and channel for the order period.",
        "relations": {"product": ["ProductKey", "ProductAlternateKey", "EnglishProductName"],
                      "sales_order_line": ["Channel", "ProductKey", "SalesOrderNumber", "OrderQuantity"]},
        "metrics": ["units_ordered", "order_count", "sales_line_count"],
    },
}


def _relations_for(s: dict) -> dict:
    """relation -> {concept, source, columns, description} for the approved scope."""
    approved_joins = {j["id"] for j in s["joins"]}
    out = {}
    for rel, t in RELATION_TEMPLATES.items():
        if rel == "sales_order_line":
            facts = [f for f in s["channels"].values()
                     if all(j.format(fact=f) in approved_joins for j in SALES_FACT_JOINS)]
            if not facts:
                continue
            common = set.intersection(*(set(s["tables"][f]) for f in facts))
            cols = ["Channel"] + [c for c in t["columns"][1:] if c in common]
            src = "+".join(facts)
            desc = t["description"].format(channels=", ".join(ch for ch, f in s["channels"].items() if f in facts))
        else:
            if not all(tb in s["tables"] for tb in t["tables"]) or not all(j in approved_joins for j in t["joins"]):
                continue
            cols = [c for c in t["columns"] if c in s["tables"][t["tables"][0]]]
            src, desc = t["tables"][0], t["description"]
        if all(k in cols for k in t["keys"]):
            out[rel] = {"concept": t["concept"], "source": src, "columns": cols, "description": desc}
    return out


def _template_ok(tpl: dict, rels: dict, metrics: dict) -> list[str]:
    missing = [f"relation {r}" for r, cols in tpl["relations"].items() if r not in rels] + \
              [f"{r}.{c}" for r, cols in tpl["relations"].items() if r in rels for c in cols
               if c not in rels[r]["columns"]] + \
              [f"metric {m}" for m in tpl["metrics"] if m not in metrics]
    return missing


@lru_cache(maxsize=16)
def _effective(dataset_id: str, tag: str) -> dict:
    s = datasets.scope(dataset_id)
    rels = _relations_for(s)
    channels = [ch for ch, f in s["channels"].items() if "sales_order_line" in rels
                and f in rels["sales_order_line"]["source"].split("+")]
    reports, problems = {}, []
    for rt in s["report_types"]:
        tpl = REPORT_TEMPLATES.get(rt)
        if not tpl:
            problems.append(f"report type {rt} is not known to the {s['engine']} engine")
            continue
        missing = _template_ok(tpl, rels, s["metrics"])
        if missing:
            problems.append(f"report type {rt} needs {', '.join(missing)}, which this dataset does not approve")
            continue
        fu = tpl.get("followup")
        reports[rt] = {**tpl, "followup_enabled": bool(fu) and not _template_ok(fu, rels, s["metrics"])}
    if problems:
        raise DatasetConfigError("; ".join(problems))
    allowed = {r: set(v["columns"]) for r, v in rels.items()}
    return {**s, "relations": rels, "report_templates": reports, "channel_list": channels, "allowed": allowed,
            "version_tag": tag}


def effective(dataset_id: str) -> dict:
    """The dataset's approved scope plus the relations and report types it enables. Raises DatasetConfigError."""
    return _effective(dataset_id, datasets.version_tag(dataset_id))


def used_columns(dataset_id: str) -> set[tuple[str, str]]:
    """(source table, source column) pairs the dataset's relations read: shown in the mapping preview."""
    out = set()
    for r in effective(dataset_id)["relations"].values():
        for t in r["source"].split("+"):
            out |= {(t, c) for c in r["columns"] if c != "Channel"}
    return out


def field_docs(dataset_id: str) -> dict:
    """relation -> {column: business meaning}, from the catalog (original headers kept)."""
    from . import catalog
    e = effective(dataset_id)
    docs = {}
    for rel, r in e["relations"].items():
        t = r["source"].split("+")[0]
        docs[rel] = {c: (f"Sales channel label added when combining the sales facts: {' or '.join(e['channel_list'])}."
                         if c == "Channel" else catalog.column(t, c, e["catalog_path"])["label"]) for c in r["columns"]}
    return docs


def channel_unit_columns(channels: list[str]) -> list[str]:
    """Per-channel unit columns of the sales result tables, one per approved channel (e.g. internet_units)."""
    return [f"{c.lower()}_units" for c in channels]


def margin_currency(dataset_id: str) -> dict:
    """The catalog's currency filter for Gross margin % (e.g. CurrencyKey 100 = USD), as approved for the dataset."""
    return effective(dataset_id)["metrics"]["gross_margin_pct"]["currency_filter"]


def cover_definition(channels: list[str]) -> str:
    return ("**Estimated days of stock cover** = positive closing UnitsBalance on the stock date ÷ average daily units "
            f"ordered ({' + '.join(channels)}, every calendar day of the order period counted). Zero balances are "
            "flagged as zero recorded stock, negative balances as stock reconciliation exceptions, and products "
            "without a stock record as unknown inventory; none of these get a cover figure.")


ALLOWED_FUNCTIONS = {
    "count", "sum", "avg", "min", "max", "total", "round", "coalesce", "ifnull", "nullif", "iif",
    "abs", "lower", "upper", "substr", "substring", "length", "trim", "date", "datetime", "strftime",
    "julianday", "printf", "cast", "instr", "replace", "group_concat",
}
FORBIDDEN_TOKENS = re.compile(r"\b(pragma|attach|detach|insert|update|delete|drop|create|alter|replace\s+into|vacuum|"
                              r"reindex)\b", re.I)


def date_key(iso: str) -> int:
    return int(iso.replace("-", ""))


# ---------- trusted relation SQL ----------

def _relation_sql(e: dict, period_start: str, period_end: str, as_of: str, channels: list[str],
                  products: list[int]) -> list[tuple[str, list]]:
    """CREATE TEMP TABLE statements (with bound parameters) for one approved scope: approved relations only."""
    ps, pe, ao = date_key(period_start), date_key(period_end), date_key(as_of)
    pf = (" AND ProductKey IN (" + ",".join("?" * len(products)) + ")") if products else ""
    rels, stmts = e["relations"], []
    if "product" in rels:
        cols = ", ".join(rels["product"]["columns"])
        stmts.append((f"CREATE TEMP TABLE product AS SELECT {cols} FROM main.DimProduct WHERE 1=1{pf}", [*products]))
    if "date_dim" in rels:
        cols = ", ".join(rels["date_dim"]["columns"])
        stmts.append((f"CREATE TEMP TABLE date_dim AS SELECT {cols} FROM main.DimDate "
                      f"WHERE DateKey >= ? AND DateKey <= ?", [ps, max(ao, pe - 1)]))
    if "sales_order_line" in rels:
        cols = ", ".join(rels["sales_order_line"]["columns"][1:])
        parts, params = [], []
        for ch in channels or e["channel_list"]:
            parts.append(f"SELECT '{ch}' AS Channel, {cols} FROM main.{e['channels'][ch]} "
                         f"WHERE OrderDateKey >= ? AND OrderDateKey < ?{pf}")
            params += [ps, pe, *products]
        stmts.append(("CREATE TEMP TABLE sales_order_line AS " + " UNION ALL ".join(parts), params))
    if "inventory_snapshot" in rels:
        cols = ", ".join(rels["inventory_snapshot"]["columns"])
        stmts.append((f"CREATE TEMP TABLE inventory_snapshot AS SELECT {cols} FROM main.FactProductInventory "
                      f"WHERE DateKey = ?{pf}", [ao, *products]))
    if "inventory_movement" in rels:
        cols = ", ".join(rels["inventory_movement"]["columns"])
        stmts.append((f"CREATE TEMP TABLE inventory_movement AS SELECT {cols} FROM main.FactProductInventory "
                      f"WHERE DateKey >= ? AND DateKey <= ?{pf}", [ps, ao, *products]))
    return stmts


# ---------- metadata ----------

@lru_cache(maxsize=1)
def _meta(db_path: str, mtime: float) -> dict:
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    meta = {k: json.loads(v) for k, v in con.execute("SELECT key, value FROM report_meta")}
    con.close()
    return meta


def meta() -> dict:
    return _meta(str(config.DB_PATH), config.DB_PATH.stat().st_mtime)


def coverage(dataset_id: str) -> dict:
    """Date coverage of the approved facts only: order dates per approved channel, stock dates if inventory is in."""
    e, m = effective(dataset_id), meta()
    return {"orders": {ch: {"from": m[f"{ch.lower()}_orders_from"], "to": m[f"{ch.lower()}_orders_to"]}
                       for ch in e["channel_list"]},
            "inventory": ({"from": m["inventory_from"], "to": m["inventory_to"]}
                          if "inventory_snapshot" in e["relations"] else None)}


def uses_inventory(report_type: str | None) -> bool:
    return bool(report_type) and "inventory_snapshot" in REPORT_TEMPLATES.get(report_type, {}).get("relations", {})


def coverage_warnings(dataset_id: str, period_start: str, period_end: str, as_of: str,
                      channels: list[str] | None = None, report_type: str | None = None) -> list[str]:
    """What the approved data can and cannot support for this scope."""
    cov = coverage(dataset_id)
    s, e, a = dt.date.fromisoformat(period_start), dt.date.fromisoformat(period_end), dt.date.fromisoformat(as_of)
    last = e - dt.timedelta(days=1)
    out = []
    if e <= s:
        out.append("The order period is empty.")
    for ch in channels or list(cov["orders"]):
        if ch not in cov["orders"]:
            continue
        lo, hi = (dt.date.fromisoformat(cov["orders"][ch][k]) for k in ("from", "to"))
        if s < lo or last > hi:
            out.append(f"{ch} orders are recorded from {lo} to {hi}; the order period is partly outside that, so "
                       f"its sales pace may be understated.")
    if cov["inventory"] and (report_type is None or uses_inventory(report_type)):
        ilo, ihi = (dt.date.fromisoformat(cov["inventory"][k]) for k in ("from", "to"))
        if not ilo <= a <= ihi:
            out.append(f"Stock records cover {ilo} to {ihi}; there is no stock record on {a}, so every product's "
                       f"inventory is unknown.")
        if a != last:
            out.append(f"The stock date ({a}) is not the last day of the order period ({last}).")
    return out


def _join_text(j: dict) -> str:
    return f"{j['from_table']}.{j['from_column']} → {j['to_table']}.{j['to_column']} ({j['role']}, {j['cardinality']})"


def get_reporting_catalog(dataset_id: str) -> dict:
    """The approved scope as the agents see it: only what the dataset configuration approves, plus the names of what
    stays outside it (so a request for it can be explained, never queried)."""
    e, m = effective(dataset_id), meta()
    cov = coverage(dataset_id)
    chans = e["channel_list"]
    metrics = e["metrics"]
    ext = {}
    for role, x in e["external_dimensions"].items():
        joins = [j for j in e["catalog_joins"] if j["id"] in x["joins"]]
        ext[role] = {"table": x["table"], "terms": e["vocabulary"].get("external_dimensions", {}).get(role, []),
                     "joins": [{"id": j["id"], "from_table": j["from_table"], "availability": j["availability"]}
                               for j in joins]}
    unsupported = {k: {**v, "kind": "topic"} for k, v in e["unsupported_topics"].items()}
    for mid, v in e["unapproved_metrics"].items():
        unsupported[f"metric:{mid}"] = {"kind": "metric", "metric": mid, "topic": v["label"].lower(),
                                        "terms": v.get("terms", []),
                                        "needs": v.get("needs") or "approval of this metric in the dataset configuration",
                                        "offer": v.get("offer", ""), "concepts": v["concepts"]}
    explanations = {k: f"**{v['label']}**: {v['definition']}" for k, v in metrics.items()}
    if "days_of_stock_cover" in explanations:
        explanations["days_of_stock_cover"] = cover_definition(chans)
    notes = [r for r in e["cross_fact_rules"]
             if not (re.search(r"\binventory|\bstock", r, re.I) and "inventory_snapshot" not in e["relations"])]
    if cov["inventory"]:
        notes += ["Inventory UnitsOut is a stock movement, not the same thing as units ordered.",
                  f"{m['negative_stock_rows']:,} daily stock records are negative and {m['zero_stock_rows']:,} are "
                  f"zero; they are flagged, never treated as stock cover."]
    notes.append(f"DimProduct has {m['repeated_product_codes']} product codes with more than one versioned product "
                 f"record.")
    return {
        "catalog": {**datasets.identity(dataset_id), "version_tag": e["version_tag"]},
        "dataset": {"id": dataset_id, "label": e["label"], "description": e["description"], "examples": e["examples"]},
        "concepts": {k: {"label": v["label"], "definition": v["definition"], "grain": v["grain"]}
                     for k, v in e["concepts"].items()},
        "relations": {r: {"concept": v["concept"], "source": v["source"], "description": v["description"],
                          "fields": f} for r, (v, f) in ((r, (e["relations"][r], f))
                                                         for r, f in field_docs(dataset_id).items())},
        "metrics": {k: {"label": v["label"], "definition": v["definition"], "can_group_by": v.get("can_group_by", []),
                        "concepts": v["concepts"],
                        **({"currency_filter": v["currency_filter"]} if v.get("currency_filter") else {})}
                    for k, v in metrics.items()},
        "metric_explanations": explanations,
        "report_types": {k: v["description"] for k, v in e["report_templates"].items()},
        "followup_enabled": {k: v["followup_enabled"] for k, v in e["report_templates"].items()},
        "joins": {"approved": [{"id": j["id"], "meaning": _join_text(j)} for j in e["joins"]],
                  "documented_only": [{"id": j["id"], "meaning": _join_text(j)} for j in e["documented_only_joins"]],
                  "outside_scope": sorted({x["table"] for x in ext.values()})},
        "external_dimensions": ext,
        "channels": chans,
        "supported_filters": {"order_period": "inclusive start, exclusive end, by order date (OrderDateKey)",
                              **({"as_of_date": "stock date (FactProductInventory.DateKey)"} if cov["inventory"] else {}),
                              "channels": chans},
        "coverage": cov,
        "vocabulary": e["vocabulary"],
        "concept_terms": e["concept_terms"],
        "unapproved_concepts": {k: {"label": v["label"], "terms": v["terms"]} for k, v in e["unapproved_concepts"].items()},
        "dimensions": ["product"] + ([f"channel ({' or '.join(chans)})"] if len(chans) > 1 else []) +
                      ["order date"] + (["stock date"] if cov["inventory"] else []),
        "exports": ["browser dashboard with charts", "PDF report", "CSV of the result tables",
                    "ZIP of result tables with a labelled, filtered review list"],
        "controls": ["answer a clarifying question", "revise the plan", "cancel the plan",
                     "approve the plan with the Run report button", "ask how a report metric was calculated"],
        "unsupported": unsupported,
        "notes": notes,
    }


# ---------- guarded execution ----------

class QueryRejected(Exception):
    pass


def _make_authorizer(allowed: dict[str, set[str]]):
    def _authorizer(action, arg1, arg2, dbname, source):
        if action == sqlite3.SQLITE_SELECT:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_READ:
            if arg1 in allowed and (arg2 in allowed[arg1] or arg2 == ""):
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_FUNCTION:
            return sqlite3.SQLITE_OK if (arg2 or "").lower() in ALLOWED_FUNCTIONS else sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_DENY
    return _authorizer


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


_QCOL = r"(?:\w+\.)?\"?(\w+)\"?"


def validate_joins(sql: str, key_groups: dict[str, set[str]]) -> None:
    """Joins may only equate columns that an approved catalog join connects (e.g. ProductKey = ProductKey, or an
    order-date key with a date key). Comma, CROSS and NATURAL joins and joins without a condition are rejected."""
    s = re.sub(r"'[^']*'", "''", sql)    # string literals cannot hide join syntax
    if re.search(r"\b(cross|natural)\s+join\b", s, re.I):
        raise QueryRejected("CROSS and NATURAL joins are not allowed; join on an approved key.")
    if re.search(r"\bfrom\s+[\w\"]+(?:\s+(?:as\s+)?(?!where|join|left|inner|group|order|limit|on|union)\w+)?\s*,", s, re.I):
        raise QueryRejected("Comma joins are not allowed; use JOIN ... ON an approved key.")
    joins = len(re.findall(r"\bjoin\b", s, re.I))
    conds = len(re.findall(r"\b(on|using)\b", s, re.I))
    if conds < joins:
        raise QueryRejected("Every JOIN needs an ON condition on an approved key.")
    groups = list(key_groups.values())
    same = lambda a, b: any(a in g and b in g for g in groups)  # noqa: E731
    for using in re.findall(r"\busing\s*\(([^)]*)\)", s, re.I):
        for c in (x.strip().strip('"') for x in using.split(",")):
            if not same(c, c):
                raise QueryRejected(f"USING ({c}) is not an approved join key.")
    for on in re.findall(r"\bon\b(.*?)(?=\b(?:left|right|inner|outer|full|join|where|group|order|limit|union|having)\b|\)|$)",
                         s, re.I | re.S):
        for a, b in re.findall(rf"{_QCOL}\s*=\s*{_QCOL}", on):
            if not same(a, b):
                raise QueryRejected(f"The join condition {a} = {b} is not an approved catalog join.")


def validate_scope(e: dict, period_start: str, period_end: str, as_of_date: str, channels: list | None,
                   products: list | None) -> tuple[list[str], list[int]]:
    s, en = dt.date.fromisoformat(period_start), dt.date.fromisoformat(period_end)
    dt.date.fromisoformat(as_of_date)
    if en <= s or (en - s).days > 400:
        raise QueryRejected("The order period must be between 1 and 400 days.")
    channels = list(channels or [])
    bad = [c for c in channels if c not in e["channel_list"]]
    if bad:
        raise QueryRejected(f"Channel(s) {bad} are not approved in dataset {e['dataset_id']}. "
                            f"Approved: {e['channel_list']}")
    products = list(products or [])
    if len(products) > 1000 or not all(isinstance(p, int) and not isinstance(p, bool) for p in products):
        raise QueryRejected("Products must be a list of at most 1000 ProductKey integers.")
    return channels, products


def run_readonly_query(dataset_id: str, sql: str, period_start: str, period_end: str, as_of_date: str,
                       channels: list[str] | None = None, products: list[int] | None = None,
                       row_cap: int | None = None) -> dict:
    """Execute one validated SELECT over the dataset's approved relations. Never raises; returns a controlled result."""
    t0 = time.monotonic()
    row_cap = row_cap or config.QUERY_ROW_CAP
    base = {"ok": False, "sql": sql, "scope": {"dataset": dataset_id, "period_start": period_start,
                                               "period_end": period_end, "as_of_date": as_of_date,
                                               "channels": channels or [], "products": products or []}}
    try:
        if not datasets.is_active(dataset_id):
            raise QueryRejected(f"Dataset {dataset_id!r} is not activated (or its configuration or catalog changed "
                                f"since review).")
        e = effective(dataset_id)
        channels, products = validate_scope(e, period_start, period_end, as_of_date, channels, products)
        clean = validate_sql_text(sql)
        validate_joins(clean, e["key_groups"])
    except (QueryRejected, DatasetConfigError, ValueError, TypeError) as ex:
        return {**base, "error": f"rejected: {ex}", "elapsed_ms": int((time.monotonic() - t0) * 1000)}

    con = sqlite3.connect(f"file:{config.DB_PATH}?mode=ro", uri=True, check_same_thread=False)
    try:
        for stmt, params in _relation_sql(e, period_start, period_end, as_of_date, channels, products):
            con.execute(stmt, params)
        con.execute("PRAGMA query_only = ON")
        deadline = time.monotonic() + config.QUERY_DEADLINE_S
        con.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10_000)
        con.set_authorizer(_make_authorizer(e["allowed"]))
        cur = con.execute(clean)
        cols = [c[0] for c in cur.description]
        rows = cur.fetchmany(row_cap + 1)
        truncated = len(rows) > row_cap
        rows = rows[:row_cap]
        return {**base, "ok": True, "sql": clean, "columns": cols, "rows": [list(r) for r in rows],
                "row_count": len(rows), "truncated": truncated,
                "warnings": coverage_warnings(dataset_id, period_start, period_end, as_of_date, channels),
                "elapsed_ms": int((time.monotonic() - t0) * 1000)}
    except sqlite3.DatabaseError as ex:
        msg = str(ex)
        if "interrupted" in msg:
            msg = f"query exceeded the {config.QUERY_DEADLINE_S:.0f}s deadline"
        elif "not authorized" in msg or "prohibited" in msg or "no such table" in msg:
            msg = (f"not authorized: only the relations {sorted(e['relations'])}, their listed columns, and basic SQL "
                   f"functions are available ({msg})")
        return {**base, "error": msg, "elapsed_ms": int((time.monotonic() - t0) * 1000)}
    finally:
        con.close()


# ---------- reference (trusted) queries, one column per approved channel ----------

def _channel_sums(channels: list[str], prefix: str = "") -> str:
    return "".join(f"SUM(CASE WHEN {prefix}Channel = '{c}' THEN {prefix}OrderQuantity ELSE 0 END) AS {col},\n       "
                   for c, col in zip(channels, channel_unit_columns(channels)))


def ref_stock_review(channels: list[str]) -> str:
    return f"""
WITH sales AS (
    SELECT ProductKey,
       {_channel_sums(channels)}SUM(OrderQuantity) AS units_ordered,
           COUNT(DISTINCT Channel || ':' || SalesOrderNumber) AS order_count,
           SUM(CASE WHEN OrderQuantity IS NULL THEN 1 ELSE 0 END) AS lines_missing_quantity
    FROM sales_order_line
    GROUP BY ProductKey
)
SELECT s.ProductKey, p.ProductAlternateKey, p.EnglishProductName,
       {''.join(f's.{c}, ' for c in channel_unit_columns(channels))}s.units_ordered, s.order_count, s.lines_missing_quantity,
       i.UnitsBalance
FROM sales s
JOIN product p ON p.ProductKey = s.ProductKey
LEFT JOIN inventory_snapshot i ON i.ProductKey = s.ProductKey
ORDER BY s.ProductKey
"""


def ref_sales_by_product(channels: list[str]) -> str:
    return f"""
SELECT s.ProductKey, p.ProductAlternateKey, p.EnglishProductName,
       {_channel_sums(channels, 's.')}SUM(s.OrderQuantity) AS units_ordered,
       COUNT(DISTINCT s.Channel || ':' || s.SalesOrderNumber) AS order_count,
       COUNT(*) AS line_count
FROM sales_order_line s
JOIN product p ON p.ProductKey = s.ProductKey
GROUP BY s.ProductKey, p.ProductAlternateKey, p.EnglishProductName
ORDER BY s.ProductKey
"""


def ref_gross_margin(currency_key: int) -> str:
    """Gross margin % per product for one reporting currency; products with a nonpositive sales total excluded."""
    return f"""
SELECT s.ProductKey, p.ProductAlternateKey, p.EnglishProductName,
       SUM(s.SalesAmount) AS sales_amount,
       SUM(s.TotalProductCost) AS total_product_cost,
       100.0 * (SUM(s.SalesAmount) - SUM(s.TotalProductCost)) / SUM(s.SalesAmount) AS gross_margin_pct,
       COUNT(*) AS line_count
FROM sales_order_line s
JOIN product p ON p.ProductKey = s.ProductKey
WHERE s.CurrencyKey = {int(currency_key)} AND s.SalesAmount IS NOT NULL AND s.TotalProductCost IS NOT NULL
GROUP BY s.ProductKey, p.ProductAlternateKey, p.EnglishProductName
HAVING SUM(s.SalesAmount) > 0
ORDER BY gross_margin_pct DESC, s.ProductKey
"""


REF_STOCK_MOVEMENTS = """
SELECT m.ProductKey, p.EnglishProductName,
       COUNT(*) AS days_recorded,
       SUM(m.UnitsIn) AS units_in,
       SUM(m.UnitsOut) AS units_out,
       MIN(m.UnitsBalance) AS lowest_balance,
       MAX(m.UnitsBalance) AS highest_balance
FROM inventory_movement m
JOIN product p ON p.ProductKey = m.ProductKey
GROUP BY m.ProductKey, p.EnglishProductName
ORDER BY m.ProductKey
"""
