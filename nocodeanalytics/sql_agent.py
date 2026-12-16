"""SQL specialist: drafts one SQLite SELECT over the approved catalog relations for a named query spec."""
from __future__ import annotations

import re

from . import config, llm, reporting

def _channel_task(channels: list[str], prefix: str = "") -> str:
    cols = reporting.channel_unit_columns(channels)
    return ", ".join(f"{col} = sum of {prefix}OrderQuantity where Channel = '{c}' (else 0)"
                     for c, col in zip(channels, cols))


def query_spec(name: str, channels: list[str], dataset_id: str | None = None) -> dict:
    """The query spec for one report step. `channels` are the dataset's approved channels: one unit column each.
    `dataset_id` supplies catalog parameters a spec needs (the margin's approved currency)."""
    chan_cols = reporting.channel_unit_columns(channels)
    if name == "stock_review":
        return {
            "task": f"First aggregate sales_order_line by ProductKey: {_channel_task(channels)}, units_ordered = "
                    "SUM(OrderQuantity), order_count = COUNT(DISTINCT Channel || ':' || SalesOrderNumber), "
                    "lines_missing_quantity = number of lines whose OrderQuantity IS NULL. Then join those product "
                    "totals to product on ProductKey (inner join) and LEFT JOIN inventory_snapshot on ProductKey to get "
                    "UnitsBalance. One row per ProductKey that has order lines.",
            "columns": ["ProductKey", "ProductAlternateKey", "EnglishProductName", *chan_cols, "units_ordered",
                        "order_count", "lines_missing_quantity", "UnitsBalance"],
            "order": "ProductKey ascending",
            "reference": reporting.ref_stock_review(channels),
        }
    if name == "sales_by_product":
        return {
            "task": f"For each product with order lines, join sales_order_line to product on ProductKey and return "
                    f"{_channel_task(channels)}, units_ordered = SUM(OrderQuantity), order_count = "
                    f"COUNT(DISTINCT Channel || ':' || SalesOrderNumber) and line_count = COUNT(*).",
            "columns": ["ProductKey", "ProductAlternateKey", "EnglishProductName", *chan_cols, "units_ordered",
                        "order_count", "line_count"],
            "order": "ProductKey ascending",
            "reference": reporting.ref_sales_by_product(channels),
        }
    if name == "gross_margin":
        cur = reporting.margin_currency(dataset_id)
        return {
            "task": f"Use only sales_order_line rows with CurrencyKey = {int(cur['value'])} ({cur['currency']}) and "
                    "non-null SalesAmount and TotalProductCost. Join to product on ProductKey and, per product, return "
                    "sales_amount = SUM(SalesAmount), total_product_cost = SUM(TotalProductCost), gross_margin_pct = "
                    "100.0 * (SUM(SalesAmount) - SUM(TotalProductCost)) / SUM(SalesAmount) and line_count = COUNT(*). "
                    "Keep only products with SUM(SalesAmount) > 0.",
            "columns": ["ProductKey", "ProductAlternateKey", "EnglishProductName", "sales_amount",
                        "total_product_cost", "gross_margin_pct", "line_count"],
            "order": "gross_margin_pct descending, then ProductKey ascending",
            "reference": reporting.ref_gross_margin(cur["value"]),
        }
    if name == "stock_movements":
        return {
            "task": "For each product in inventory_movement, join to product on ProductKey and return days_recorded = "
                    "COUNT(*), units_in = SUM(UnitsIn), units_out = SUM(UnitsOut), lowest_balance = MIN(UnitsBalance) "
                    "and highest_balance = MAX(UnitsBalance).",
            "columns": ["ProductKey", "EnglishProductName", "days_recorded", "units_in", "units_out", "lowest_balance",
                        "highest_balance"],
            "order": "ProductKey ascending",
            "reference": reporting.REF_STOCK_MOVEMENTS,
        }
    raise KeyError(name)


SYSTEM = """You write exactly one SQLite SELECT statement and nothing else.
Rules:
- Query only these relations, using only their listed columns (original column names, case as shown):
{relations}
- The relations already contain only the approved period, stock date, channels and products: do not filter dates.
- Join only on the approved keys listed under each relation ({join_keys}). Every other table in the warehouse
  (customers, resellers, territories, currency, promotions and anything not listed) is unavailable.
- Aggregate order lines by product before joining them to stock, so no line is counted twice.
- Do not compute days of cover. Compute a ratio only when the task defines it. Return the requested figures only,
  with exactly the requested aliases.
- Output plain SQL with no explanation and no markdown."""


def _relations_doc(dataset_id: str) -> str:
    out = []
    rels = reporting.effective(dataset_id)["relations"]
    for rel, fields in reporting.field_docs(dataset_id).items():
        out.append(f"  {rel}: {rels[rel]['description']}")
        out += [f"      {c}: {d}" for c, d in fields.items()]
    return "\n".join(out)


def _prompt(spec: dict, feedback: str | None) -> str:
    p = (f"Task: {spec['task']}\nOutput columns, in this order: {', '.join(spec['columns'])}.\n"
         f"Order by {spec['order']}.")
    if feedback:
        p += f"\n\nYour previous query failed: {feedback}\nWrite a corrected query."
    return p


def extract_sql(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    m = re.search(r"```(?:sql)?\s*(.*?)```", text, re.S | re.I)
    if m:
        text = m.group(1)
    m = re.search(r"\b(with|select)\b.*", text, re.S | re.I)
    sql = (m.group(0) if m else text).strip()
    return sql.split(";")[0].strip()


def draft_sql(dataset_id: str, spec: dict, feedback: str | None = None, model: str | None = None) -> str:
    model = model or config.SQL_MODEL
    keys = sorted({" = ".join(sorted(g)) if len(g) > 1 else next(iter(g))
                   for g in reporting.effective(dataset_id)["key_groups"].values()})
    system = SYSTEM.format(relations=_relations_doc(dataset_id), join_keys="; ".join(keys))
    if model.startswith("sqlcoder"):
        text = llm.chat(model, "", f"### Instructions:\n{system}\n\n### Input:\n{_prompt(spec, feedback)}\n\n"
                                   f"### Response:\n```sql\n", num_predict=500, role="sql agent")
    else:
        text = llm.chat(model, system, _prompt(spec, feedback), num_predict=500, role="sql agent")
    return extract_sql(text)


def _norm(row) -> tuple:
    return tuple(round(v, 6) if isinstance(v, float) else v for v in row)


def check_result(spec: dict, result: dict, reference: dict) -> str | None:
    """Return None if the agent result matches the spec and the trusted reference, else a reason."""
    if not result.get("ok"):
        return result.get("error", "query failed")
    if [c.lower() for c in result["columns"]] != [c.lower() for c in spec["columns"]]:
        return f"output columns were {result['columns']}, expected exactly {spec['columns']}"
    if result.get("truncated"):
        return "result was truncated; aggregate to one row per product"
    if reference.get("ok"):
        got = sorted((_norm(r) for r in result["rows"]), key=repr)
        exp = sorted((_norm(r) for r in reference["rows"]), key=repr)
        if got != exp:
            return (f"returned {len(result['rows'])} rows that do not reconcile with the catalog definitions "
                    f"(expected {len(reference['rows'])} rows; aggregate order lines by ProductKey first, then join "
                    f"product and LEFT JOIN the stock snapshot)")
    return None
