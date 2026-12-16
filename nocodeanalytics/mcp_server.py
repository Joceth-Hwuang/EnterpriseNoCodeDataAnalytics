"""FastMCP server (stdio) exposing the read-only reporting tools. There is no write tool."""
from __future__ import annotations

import os

from fastmcp import FastMCP

from . import datasets, guardrails, reporting

# Shared only with the app process that started this server. Without it, no data query is accepted.
_SECRET = os.environ.get("NOCODEANALYTICS_TOOL_SECRET", "")

mcp = FastMCP("nocodeanalytics-reporting",
              instructions="NoCodeAnalytics read-only reporting tools over the approved scope of an activated "
                           "dataset configuration.")


@mcp.tool
def get_reporting_catalog(dataset: str) -> dict:
    """The dataset's approved scope: identity and version, approved relations and fields, joins, metric definitions,
    report types, channels and date coverage, plus the names of what stays outside it. Metadata only."""
    try:
        return reporting.get_reporting_catalog(dataset)
    except datasets.DatasetConfigError as e:
        return {"ok": False, "error": f"dataset not available: {e}"}


@mcp.tool
def run_readonly_query(dataset: str, sql: str, period_start: str, period_end: str, as_of_date: str,
                       channels: list[str] | None = None, products: list[int] | None = None,
                       approval: str = "") -> dict:
    """Run ONE SQLite SELECT over the approved relations of an activated dataset (only those its configuration
    enables: product, date_dim, sales_order_line, inventory_snapshot, inventory_movement) for the approved scope.

    period_start is inclusive and period_end exclusive (order dates, YYYY-MM-DD); as_of_date is the stock date.
    `channels` optionally restricts to approved channels; `products` optionally restricts ProductKey (follow-up
    only). Results are capped and time-limited; invalid queries return an error.
    `approval` is the app's token for this exact call; calls without a valid token are refused.
    """
    args = {"dataset": dataset, "sql": sql, "period_start": period_start, "period_end": period_end, "as_of_date": as_of_date,
            "channels": list(channels or []), "products": list(products or [])}
    if not guardrails.verify_call(approval, args, _SECRET):
        return {"ok": False, "blocked": True, "error": "rejected: no valid approval for this query"}
    return reporting.run_readonly_query(dataset, sql, period_start, period_end, as_of_date, channels, products)


if __name__ == "__main__":
    mcp.run(show_banner=False)  # stdio
