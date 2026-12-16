"""Synchronous wrapper around one long-lived FastMCP stdio session.

The session lives on its own event-loop thread so Streamlit reruns can call tools synchronously.
Every call is logged (tool, phase, time) so the UI can show that no data query ran before approval.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import sys
import threading
import time

from fastmcp import Client
from fastmcp.client.transports import StdioTransport

from . import config
from . import tracing
from .log import log

CALL_LOG: list[dict] = []
_lock = threading.Lock()
_loop: asyncio.AbstractEventLoop | None = None
_client: Client | None = None


def _transport() -> StdioTransport:
    env = {**tracing.env_for_child(), "FASTMCP_LOG_LEVEL": "WARNING"}
    return StdioTransport(command=sys.executable, args=["-m", "nocodeanalytics.mcp_server"], cwd=str(config.ROOT), env=env)


def _ensure_session():
    global _loop, _client
    with _lock:
        if _loop is not None:
            return
        loop = asyncio.new_event_loop()
        threading.Thread(target=loop.run_forever, daemon=True, name="mcp-loop").start()
        client = Client(_transport())
        asyncio.run_coroutine_threadsafe(client.__aenter__(), loop).result(timeout=60)
        _loop, _client = loop, client


def _reset():
    global _loop, _client
    with _lock:
        _loop, _client = None, None


async def _call(name: str, args: dict) -> dict:
    res = await _client.call_tool(name, args, raise_on_error=False)
    if res.is_error:
        text = " ".join(getattr(c, "text", "") for c in res.content)
        return {"ok": False, "error": f"tool error: {text}"}
    return res.data if isinstance(res.data, dict) else res.structured_content


def call_tool(name: str, args: dict | None = None, phase: str = "", purpose: str = "") -> dict:
    t0 = time.monotonic()
    args = args or {}
    rid = tracing.current_request_id()
    approved_at = tracing.approval_time(rid)
    started = dt.datetime.now(dt.timezone.utc)
    meta = {"mcp_tool": name, "phase": phase, "purpose": purpose}
    if name == "run_readonly_query":
        meta["after_approval"] = approved_at is not None and started >= approved_at
        if approved_at is not None:
            meta["seconds_after_approval"] = round((started - approved_at).total_seconds(), 2)
    inputs = {"tool": name, "phase": phase, "purpose": purpose,
              **{k: args[k] for k in ("cohort_start", "cohort_end", "sources") if k in args},
              **({"sql_chars": len(args["sql"])} if "sql" in args else {}),
              **(tracing.content(sql=args["sql"]) if "sql" in args else {})}
    out = None
    with tracing.span(f"mcp.{name}", "tool", inputs=inputs, metadata=meta) as sp:
        for attempt in range(2):
            try:
                _ensure_session()
                out = asyncio.run_coroutine_threadsafe(_call(name, args), _loop).result(timeout=120)
                break
            except Exception as e:  # noqa: BLE001 - reconnect once, then surface a controlled error
                _reset()
                out = {"ok": False, "error": f"MCP call failed: {e}"}
        if not isinstance(out, dict):
            out = {"ok": False, "error": "MCP returned no structured result"}
        ms = int((time.monotonic() - t0) * 1000)
        # Counts and status only: result rows never go into a trace.
        sp.outputs = {"ok": out.get("ok", True), "elapsed_ms": ms,
                      **{k: out[k] for k in ("row_count", "truncated", "columns", "warnings") if k in out},
                      **({"error": out["error"]} if out.get("error") else {}),
                      **({"field_count": len(out.get("fields", {}))} if name == "get_reporting_catalog" else {})}
    rows = f", {out.get('row_count')} rows" if "row_count" in out else ""
    err = f" ERROR: {out.get('error')}" if out.get("error") else ""
    log.info("  MCP %s [%s] %d ms%s%s", name, phase or "-", ms, rows, err)
    CALL_LOG.append({"tool": name, "phase": phase, "purpose": purpose, "ms": ms, "at": time.strftime("%H:%M:%S"),
                     "utc": started.isoformat(), "request_id": rid, "ok": out.get("ok", True)})
    return out


def get_reporting_catalog(phase: str = "intake") -> dict:
    return call_tool("get_reporting_catalog", phase=phase, purpose="catalog metadata")


def run_readonly_query(sql: str, cohort_start: str, cohort_end: str, sources: list[str] | None = None,
                       phase: str = "run", purpose: str = "") -> dict:
    return call_tool("run_readonly_query", {"sql": sql, "cohort_start": cohort_start,
                                            "cohort_end": cohort_end, "sources": sources or []},
                     phase=phase, purpose=purpose)
