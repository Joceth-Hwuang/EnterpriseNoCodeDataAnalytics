"""SQL specialist: drafts one SQLite SELECT over the `funnel` relation for a named query spec."""
from __future__ import annotations

import re

from . import config, llm, reporting

QUERY_SPECS = {
    "by_source_funnel": {
        "task": "For each lead_source, return the number of qualified leads, leads signed up within 60 days, "
                "signed sellers, and activated sellers.",
        "columns": ["lead_source", "qualified_leads", "signups_60d", "signed_sellers", "activated_sellers"],
        "reference": reporting.REF_BY_SOURCE,
        "key": "lead_source",
    },
    "by_source_leads": {
        "task": "For each lead_source, return the number of qualified leads.",
        "columns": ["lead_source", "qualified_leads"],
        "reference": "SELECT lead_source, COUNT(*) AS qualified_leads FROM funnel GROUP BY lead_source "
                     "ORDER BY qualified_leads DESC, lead_source",
        "key": "lead_source",
    },
    "segment_activation": {
        "task": "Considering only signed sellers (is_signed_seller = 1), for each business_segment return the number "
                "of signed sellers and activated sellers.",
        "columns": ["business_segment", "signed_sellers", "activated_sellers"],
        "reference": reporting.REF_BY_SEGMENT,
        "key": "business_segment",
    },
}

SYSTEM = """You write exactly one SQLite SELECT statement and nothing else.
Rules:
- Query only the table `funnel`. It already contains only the approved cohort and sources; do not filter dates or sources.
- Use only these columns: {cols}.
- Do not compute rates. Return counts only, using exactly the requested output column aliases.
- Flags are 0/1 integers: count them with SUM(flag). Count leads with COUNT(*).
- Output plain SQL with no explanation and no markdown."""

FIELD_DOC = "\n".join(f"  {k}: {v}" for k, v in reporting.FIELDS.items())


def _prompt(spec_name: str, feedback: str | None) -> str:
    spec = QUERY_SPECS[spec_name]
    p = (f"Table funnel (one row per qualified lead):\n{FIELD_DOC}\n\n"
         f"Task: {spec['task']}\nOutput columns, in this order: {', '.join(spec['columns'])}.\n"
         f"Order by the second column descending.")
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


def draft_sql(spec_name: str, feedback: str | None = None, model: str | None = None) -> str:
    model = model or config.SQL_MODEL
    system = SYSTEM.format(cols=", ".join(reporting.FIELDS))
    if model.startswith("sqlcoder"):
        # SQLCoder expects a single completion-style prompt.
        text = llm.chat(model, "", f"### Instructions:\n{system}\n\n### Input:\n{_prompt(spec_name, feedback)}\n\n"
                                   f"### Response:\n```sql\n", num_predict=400,
                        role="sql agent")
    else:
        text = llm.chat(model, system, _prompt(spec_name, feedback), num_predict=400, role="sql agent")
    return extract_sql(text)


def check_result(spec_name: str, result: dict, reference: dict) -> str | None:
    """Return None if the agent result matches the spec and the trusted reference, else a reason."""
    spec = QUERY_SPECS[spec_name]
    if not result.get("ok"):
        return result.get("error", "query failed")
    if [c.lower() for c in result["columns"]] != spec["columns"]:
        return f"output columns were {result['columns']}, expected exactly {spec['columns']}"
    if result.get("truncated"):
        return "result was truncated; aggregate to one row per group"
    if reference.get("ok"):
        got = sorted(tuple(r) for r in result["rows"])
        exp = sorted(tuple(r) for r in reference["rows"])
        if got != exp:
            return ("returned counts do not reconcile with the metric definitions "
                    "(use COUNT(*) for leads and SUM(<flag>) for signups, signed sellers and activated sellers)")
    return None
