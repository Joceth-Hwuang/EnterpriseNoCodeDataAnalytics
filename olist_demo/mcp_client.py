"""Synchronous wrapper around one long-lived FastMCP stdio session.

The session lives on its own event-loop thread so Streamlit reruns can call tools synchronously.
Every call is logged (tool, phase, time) so the UI can show that no data query ran before approval.
"""
from __future__ import annotations

import asyncio
import os
import sys
import threading
import time

from fastmcp import Client
from fastmcp.client.transports import StdioTransport

from . import config
from .log import log

CALL_LOG: list[dict] = []
_lock = threading.Lock()
_loop: asyncio.AbstractEventLoop | None = None
_client: Client | None = None


def _transport() -> StdioTransport:
    env = {**os.environ, "FASTMCP_LOG_LEVEL": "WARNING"}
    return StdioTransport(command=sys.executable, args=["-m", "olist_demo.mcp_server"], cwd=str(config.ROOT), env=env)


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


def call_tool(name: str, args: dict | None = None, phase: str = "") -> dict:
    t0 = time.monotonic()
    out = None
    for attempt in range(2):
        try:
            _ensure_session()
            out = asyncio.run_coroutine_threadsafe(_call(name, args or {}), _loop).result(timeout=120)
            break
        except Exception as e:  # noqa: BLE001 - reconnect once, then surface a controlled error
            _reset()
            out = {"ok": False, "error": f"MCP call failed: {e}"}
    rows = f", {out.get('row_count')} rows" if isinstance(out, dict) and "row_count" in out else ""
    err = f" ERROR: {out.get('error')}" if isinstance(out, dict) and out.get("error") else ""
    log.info("  MCP %s [%s] %d ms%s%s", name, phase or "-", int((time.monotonic() - t0) * 1000), rows, err)
    CALL_LOG.append({"tool": name, "phase": phase, "ms": int((time.monotonic() - t0) * 1000),
                     "at": time.strftime("%H:%M:%S"), "ok": out.get("ok", True) if isinstance(out, dict) else False})
    return out


def get_reporting_catalog(phase: str = "intake") -> dict:
    return call_tool("get_reporting_catalog", phase=phase)


def run_readonly_query(sql: str, cohort_start: str, cohort_end: str, sources: list[str] | None = None,
                       phase: str = "run") -> dict:
    return call_tool("run_readonly_query", {"sql": sql, "cohort_start": cohort_start,
                                            "cohort_end": cohort_end, "sources": sources or []}, phase=phase)
