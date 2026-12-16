"""Optional LangSmith tracing for NoCodeAnalytics.

Off unless LANGSMITH_TRACING=true and LANGSMITH_API_KEY is set (in the environment or a local .env).
When on, the app sends its own spans to the LangSmith project NoCodeAnalytics:

  chat_turn            one per chat message (clarification / plan / out-of-scope), with the coordinator call
  approved_report_run  plan_approval → SQL agent calls → FastMCP queries → follow_up_decision → report writer
  export_pdf / export_data  basic file metadata when a download is clicked

Every span carries the same request_id (also as thread_id, so LangSmith's Threads view groups a request).

Privacy: spans hold metadata only (models, sizes, counts, timings, statuses, scope). Raw prompts, user messages,
model outputs and SQL are included only when NOCODEANALYTICS_TRACE_CONTENT=true. Result rows and file contents are
never sent. LangChain/LangGraph auto-tracing is switched off so graph state (which holds result tables) never leaves.
Tracing failures are logged to the terminal and never break the app.
"""
from __future__ import annotations

import contextvars
import datetime as dt
import os
import uuid
from contextlib import contextmanager
from typing import Any

from . import config
from .log import log

PROJECT = config.LANGSMITH_PROJECT
_client = None
_warned = False
_current: contextvars.ContextVar = contextvars.ContextVar("nca_span", default=None)
_request: contextvars.ContextVar = contextvars.ContextVar("nca_request", default=None)
_deferred: contextvars.ContextVar = contextvars.ContextVar("nca_deferred", default=False)
_approvals: dict[str, dt.datetime] = {}        # request_id -> latest approval time (UTC)
_first_approvals: dict[str, dt.datetime] = {}  # request_id -> first approval time (UTC)


def enabled() -> bool:
    return config.LANGSMITH_TRACING_REQUESTED and bool(config.LANGSMITH_API_KEY)


def include_content() -> bool:
    return enabled() and config.TRACE_CONTENT


def status() -> str:
    if enabled():
        extra = " (prompts and SQL included)" if config.TRACE_CONTENT else " (metadata only)"
        return f"on → LangSmith project “{PROJECT}”{extra}"
    if config.LANGSMITH_TRACING_REQUESTED:
        return "off: LANGSMITH_TRACING=true but LANGSMITH_API_KEY is empty"
    return "off"


def _get_client():
    global _client, _warned
    if _client is None:
        try:
            from langsmith import Client
            _client = Client(api_key=config.LANGSMITH_API_KEY, api_url=config.LANGSMITH_ENDPOINT or None)
        except Exception as e:  # noqa: BLE001
            if not _warned:
                log.warning("LangSmith tracing disabled: could not create client (%s)", e)
                _warned = True
            return None
    return _client


def new_request_id() -> str:
    return uuid.uuid4().hex[:12]


@contextmanager
def request(request_id: str):
    """Bind a request ID for spans created in this context (and threads copied from it)."""
    tok = _request.set(request_id)
    try:
        yield
    finally:
        _request.reset(tok)


def current_request_id() -> str | None:
    return _request.get()


def mark_approved(request_id: str) -> dt.datetime:
    at = dt.datetime.now(dt.timezone.utc)
    _approvals[request_id] = at
    _first_approvals.setdefault(request_id, at)
    return at


def first_approval_time(request_id: str | None) -> dt.datetime | None:
    return _first_approvals.get(request_id) if request_id else None


def approval_time(request_id: str | None) -> dt.datetime | None:
    return _approvals.get(request_id) if request_id else None


class Span:
    """Handle yielded by span(); set .outputs / .metadata before the block ends."""

    def __init__(self, rt=None):
        self.rt = rt
        self.outputs: dict[str, Any] = {}
        self.metadata: dict[str, Any] = {}

    @property
    def run_id(self) -> str | None:
        return str(self.rt.id) if self.rt is not None else None


@contextmanager
def span(name: str, run_type: str = "chain", inputs: dict | None = None, metadata: dict | None = None,
         tags: list[str] | None = None, request_id: str | None = None, defer: bool = False):
    """Create a LangSmith run (root or child of the current span). No-op when tracing is off.

    defer=True (root spans only): hold the whole tree locally and send it once when the root ends, so the
    root's final metadata (e.g. a new request ID) can be applied to every child span first."""
    if not enabled():
        yield Span()
        return
    rid = request_id or _request.get()
    md = {"request_id": rid, "thread_id": rid, "app": "NoCodeAnalytics", **(metadata or {})}
    parent = _current.get()
    rt = None
    try:
        from langsmith.run_trees import RunTree
        if parent is None:
            client = _get_client()
            if client is not None:
                rt = RunTree(name=name, run_type=run_type, inputs=inputs or {}, session_name=PROJECT,
                             ls_client=client, extra={"metadata": md}, tags=["NoCodeAnalytics", *(tags or [])])
        else:
            rt = parent.create_child(name=name, run_type=run_type, inputs=inputs or {},
                                     extra={"metadata": md}, tags=tags)
        deferring = (defer and parent is None) or (parent is not None and _deferred.get())
        if rt is not None and not deferring:
            rt.post()
    except Exception as e:  # noqa: BLE001
        log.warning("LangSmith: could not start span %s (%s)", name, e)
        rt = None
    handle = Span(rt)
    tok = _current.set(rt) if rt is not None else None
    dtok = _deferred.set(True) if (rt is not None and defer and parent is None) else None
    err = None
    try:
        yield handle
    except Exception as e:
        err = f"{type(e).__name__}: {e}"
        raise
    finally:
        if dtok is not None:
            _deferred.reset(dtok)
        if tok is not None:
            _current.reset(tok)
        if rt is not None:
            try:
                rt.end(outputs=handle.outputs, error=err, metadata=handle.metadata or None)
                if dtok is not None:              # deferred root: apply final metadata to the tree, send once
                    _apply_metadata(rt, handle.metadata)
                    rt.post(exclude_child_runs=False)
                elif not deferring:
                    rt.patch()
            except Exception as e:  # noqa: BLE001
                log.warning("LangSmith: could not finish span %s (%s)", name, e)


def _apply_metadata(rt, metadata: dict):
    """Copy the root's final request metadata onto every span in a deferred tree before it is sent."""
    keys = {k: v for k, v in (metadata or {}).items() if k in ("request_id", "thread_id", "previous_request_id")}
    if not keys:
        return
    stack = list(rt.child_runs or [])
    while stack:
        child = stack.pop()
        stack.extend(child.child_runs or [])
        child.extra = {**(child.extra or {}), "metadata": {**((child.extra or {}).get("metadata") or {}), **keys}}


def flush():
    if _client is not None:
        try:
            _client.flush()
        except Exception as e:  # noqa: BLE001
            log.warning("LangSmith: flush failed (%s)", e)


def brief_summary(brief: dict) -> dict:
    """Scope fields only — no free text from the user."""
    return {k: brief.get(k) for k in ("dataset_id", "catalog_version", "report_type", "period_start", "period_end", "period_label",
                                      "as_of_date", "channels", "cover_threshold_days", "analysis_requested")}


def content(**kw) -> dict:
    """Raw content fields, included only when NOCODEANALYTICS_TRACE_CONTENT=true."""
    return kw if include_content() else {}


def env_for_child() -> dict:
    """Environment for subprocesses (the MCP server): no LangSmith key, tracing off."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LANGSMITH_", "LANGCHAIN_"))}
    env["LANGSMITH_TRACING"] = "false"
    return env
