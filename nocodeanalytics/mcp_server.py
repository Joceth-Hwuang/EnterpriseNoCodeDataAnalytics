"""FastMCP server (stdio) exposing the read-only reporting tools. There is no write tool."""
from __future__ import annotations

import os

from fastmcp import FastMCP

from . import guardrails, reporting

# Shared only with the app process that started this server. Without it, no data query is accepted.
_SECRET = os.environ.get("NOCODEANALYTICS_TOOL_SECRET", "")

mcp = FastMCP("nocodeanalytics-reporting",
              instructions="NoCodeAnalytics read-only reporting tools over the Olist seller-funnel data.")


@mcp.tool
def get_reporting_catalog() -> dict:
    """Metric definitions, approved fields of the `funnel` relation, supported filters and date coverage. Metadata only."""
    return reporting.get_reporting_catalog()


@mcp.tool
def run_readonly_query(sql: str, cohort_start: str, cohort_end: str, sources: list[str] | None = None,
                       approval: str = "") -> dict:
    """Run ONE SQLite SELECT over the `funnel` relation for the approved cohort.

    cohort_start is inclusive and cohort_end exclusive (YYYY-MM-DD). `sources` optionally restricts lead_source
    (applied after seller attribution). Results are capped and time-limited; invalid queries return an error.
    `approval` is the app's token for this exact call; calls without a valid token are refused.
    """
    args = {"sql": sql, "cohort_start": cohort_start, "cohort_end": cohort_end, "sources": list(sources or [])}
    if not guardrails.verify_call(approval, args, _SECRET):
        return {"ok": False, "blocked": True, "error": "rejected: no valid approval for this query"}
    return reporting.run_readonly_query(sql, cohort_start, cohort_end, sources)


if __name__ == "__main__":
    mcp.run(show_banner=False)  # stdio
