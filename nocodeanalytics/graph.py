"""LangGraph orchestration.

intake graph : catalog (metadata only) -> coordinator -> clarify | plan | unsupported. Never queries data.
run graph    : invoked only after explicit approval of a brief fingerprint.
               main_query -> decide_followup -> [followup_query] -> detail_extract -> write_report -> assemble
"""
from __future__ import annotations

import datetime as dt
import json
import time
import uuid
from typing import Any, TypedDict

import pandas as pd
from langgraph.graph import END, START, StateGraph

from . import config, coordinator, llm, mcp_client, metrics, reporting, report_agent, sql_agent, tracing
from .brief import ReportBrief, plan_markdown
from .log import log


def _logged(name, fn, summarize=None):
    """Terminal progress log + a LangSmith span per graph step (summary only, never tables or prompts)."""
    def wrapper(state):
        t0 = time.monotonic()
        log.info("▶ step %s", name)
        with tracing.span(name, "chain", inputs={"step": name}) as sp:
            out = fn(state)
            if summarize and tracing.enabled():
                try:
                    sp.outputs = summarize(out or {}, state)
                except Exception as e:  # noqa: BLE001 - a summary must never break the run
                    sp.outputs = {"summary_error": str(e)}
        log.info("✓ step %s (%.1f s)", name, time.monotonic() - t0)
        return out
    return wrapper


def _rows(tables: dict) -> dict:
    return {k: int(len(v)) for k, v in (tables or {}).items()}


class RunError(Exception):
    pass


# ---------------- intake ----------------

class IntakeState(TypedDict, total=False):
    message: str
    brief: dict
    pending: list[str]
    catalog: dict
    status: str
    reply: str
    plan_md: str
    interpretation: dict


def _catalog_node(s: IntakeState) -> dict:
    if s.get("catalog"):
        return {}
    cat = mcp_client.get_reporting_catalog(phase="intake")
    if not cat or cat.get("ok") is False:
        raise RunError(f"Could not load the reporting catalog: {cat.get('error') if cat else 'no response'}")
    return {"catalog": cat}


def _coordinator_node(s: IntakeState) -> dict:
    b, it = coordinator.update_brief(s["message"], ReportBrief(**s.get("brief", {})), s.get("pending", []), s["catalog"])
    return {"brief": b.model_dump(), "interpretation": it}


def _decide_node(s: IntakeState) -> dict:
    b = ReportBrief(**s["brief"])
    status, text, qs = coordinator.respond(b, s["catalog"])
    out = {"status": status, "reply": text, "pending": qs, "plan_md": ""}
    if status == "plan":
        out["plan_md"] = plan_markdown(b, reporting.coverage_warnings(b.cohort_start, b.cohort_end))
        out["reply"] = "Here's the report I'll build. Nothing has been queried yet."
    return out


def build_intake():
    g = StateGraph(IntakeState)
    g.add_node("catalog", _logged("catalog", _catalog_node,
                                  lambda o, s: {"loaded_now": "catalog" in o, "cached": bool(s.get("catalog"))}))
    g.add_node("coordinator", _logged("coordinator", _coordinator_node, lambda o, s: {
        "request_type": o["interpretation"].get("request_type"),
        "new_request": bool(o["interpretation"].get("_new_request")),
        "brief": tracing.brief_summary(o["brief"])}))
    g.add_node("decide", _logged("decide", _decide_node, lambda o, s: {
        "status": o["status"], "open_questions": len(o.get("pending", [])), "plan_shown": bool(o.get("plan_md"))}))
    g.add_edge(START, "catalog")
    g.add_edge("catalog", "coordinator")
    g.add_edge("coordinator", "decide")
    g.add_edge("decide", END)
    return g.compile()


# ---------------- run ----------------

class RunState(TypedDict, total=False):
    brief: dict
    catalog: dict
    run_id: str
    tables: dict[str, Any]
    activity: list[str]
    diagnostics: list[dict]
    followup: dict | None
    narrative: dict
    bundle: dict


def _run_spec(spec: str, b: ReportBrief, sources: list[str], label: str) -> tuple[pd.DataFrame, list[str], dict]:
    """SQL agent drafts -> MCP validates/executes -> compare with trusted reference -> one corrective retry."""
    phase = "run (approved)"
    ref = mcp_client.run_readonly_query(sql_agent.QUERY_SPECS[spec]["reference"], b.cohort_start, b.cohort_end,
                                        sources, phase=phase, purpose=f"{label}: trusted reference")
    if not ref.get("ok"):
        raise RunError(f"The trusted reference query failed: {ref.get('error')}")
    acts, diag = [], {"step": label, "spec": spec, "attempts": [], "reference_sql": ref["sql"]}
    feedback, final = None, None
    for attempt in (1, 2):
        try:
            sql = sql_agent.draft_sql(spec, feedback)
        except Exception as e:  # noqa: BLE001
            sql, res = "", {"ok": False, "error": f"SQL model call failed: {e}"}
        else:
            res = mcp_client.run_readonly_query(sql, b.cohort_start, b.cohort_end, sources, phase=phase,
                                                purpose=f"{label}: SQL agent draft {attempt}")
        problem = sql_agent.check_result(spec, res, ref)
        log.info("  %s attempt %d: %s", label, attempt, "matched reference" if problem is None else f"rejected — {problem}")
        diag["attempts"].append({"attempt": attempt, "sql": sql, "ok": res.get("ok"), "problem": problem,
                                 "rows": res.get("row_count"), "ms": res.get("elapsed_ms")})
        if problem is None:
            final = res
            acts.append(f"{label}: SQL specialist query ran through MCP (attempt {attempt}, {res['row_count']} rows) "
                        f"and matched the trusted metric definitions.")
            break
        feedback = problem
        if attempt == 1:
            acts.append(f"{label}: first draft was rejected ({problem[:120]}); asked the SQL specialist for one correction.")
    if final is None:
        final = ref
        acts.append(f"{label}: the corrected draft still did not reconcile, so the trusted reference query was used.")
    diag["used"] = "agent" if final is not ref else "reference"
    df = pd.DataFrame(final["rows"], columns=[c.lower() for c in final["columns"]])
    if final.get("truncated"):
        acts.append(f"{label}: result was truncated at {config.QUERY_ROW_CAP} rows.")
    if df.empty:
        raise RunError(f"{label}: no qualified leads matched {b.period_label} / "
                       f"{', '.join(sources) or 'all sources'}. Nothing to report.")
    return df, acts, diag


def _main_query(s: RunState) -> dict:
    b = ReportBrief(**s["brief"])
    df, acts, diag = _run_spec(b.spec_name(), b, b.sources, "Main query")
    df = metrics.add_rates(df)
    return {"tables": {"by_source": df}, "activity": acts, "diagnostics": [diag]}


def _decide_followup(s: RunState) -> dict:
    b = ReportBrief(**s["brief"])
    if not b.drilldown_planned():
        return {"followup": None}
    f = metrics.decide_followup(s["tables"]["by_source"])
    return {"followup": f, "activity": s["activity"] + [f"Follow-up check: {f['reason']}"]}


def _route_followup(s: RunState) -> str:
    return "followup_query" if s.get("followup") and s["followup"].get("triggered") else "detail_extract"


def _followup_query(s: RunState) -> dict:
    b = ReportBrief(**s["brief"])
    cand = s["followup"]["candidate"]
    df, acts, diag = _run_spec("segment_activation", b, [cand], f"Drill-down ({cand})")
    df = metrics.add_rates(df)
    return {"tables": {**s["tables"], "segment_drilldown": df}, "activity": s["activity"] + acts,
            "diagnostics": s["diagnostics"] + [diag]}


def _detail_extract(s: RunState) -> dict:
    b = ReportBrief(**s["brief"])
    if b.detail_extract not in ("activated_sellers", "all_signed_sellers"):
        return {}
    sql = reporting.detail_sql(b.detail_extract == "activated_sellers")
    res = mcp_client.run_readonly_query(sql, b.cohort_start, b.cohort_end, b.sources, phase="run (approved)",
                                        purpose="vetted seller detail extract")
    if not res.get("ok"):
        raise RunError(f"Seller detail extract failed: {res.get('error')}")
    df = pd.DataFrame(res["rows"], columns=res["columns"])
    what = "activated sellers only" if b.detail_extract == "activated_sellers" else "all signed sellers"
    note = f"Seller detail extract ({what}): {len(df)} rows via a vetted query."
    if res.get("truncated"):
        note += f" Truncated at {config.QUERY_ROW_CAP} rows."
    return {"tables": {**s["tables"], "detail": df}, "activity": s["activity"] + [note],
            "diagnostics": s["diagnostics"] + [{"step": "Detail extract", "reference_sql": res["sql"], "used": "vetted"}]}


def _ctx(b: ReportBrief, followup: dict | None) -> dict:
    return {"period": b.period_label, "sources": ", ".join(b.sources) or "all lead sources",
            "highlight": followup.get("candidate") if followup and followup.get("triggered") else None,
            "warnings": reporting.coverage_warnings(b.cohort_start, b.cohort_end)}


def _write_report(s: RunState) -> dict:
    b = ReportBrief(**s["brief"])
    chart_tables = {k: v for k, v in s["tables"].items() if k != "detail"}
    n = report_agent.write_report(chart_tables, metrics.totals(s["tables"]["by_source"]), s.get("followup"),
                                  _ctx(b, s.get("followup")))
    who = "report writer" if n.get("source") != "fallback" else "deterministic fallback (model output unusable)"
    return {"narrative": n, "activity": s["activity"] + [f"Findings drafted by the {who}."]}


def _assemble(s: RunState) -> dict:
    b = ReportBrief(**s["brief"])
    end_incl = (dt.date.fromisoformat(b.cohort_end) - dt.timedelta(days=1)).isoformat()
    bundle = {
        "run_id": s["run_id"], "created_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "brief": s["brief"], "brief_fingerprint": b.fingerprint(),
        "period_label": b.period_label, "cohort_start": b.cohort_start, "cohort_end_incl": end_incl,
        "tables": s["tables"], "totals": metrics.totals(s["tables"]["by_source"]),
        "followup": s.get("followup"), "narrative": s["narrative"], "chart_ctx": _ctx(b, s.get("followup")),
        "coverage_warnings": reporting.coverage_warnings(b.cohort_start, b.cohort_end),
        "catalog_notes": s["catalog"]["notes"], "activity": s["activity"], "diagnostics": s["diagnostics"],
    }
    return {"bundle": bundle}


def build_run():
    g = StateGraph(RunState)
    summaries = {
        "main_query": lambda o, s: {"rows": _rows(o.get("tables")), "used": o["diagnostics"][-1]["used"],
                                    "sql_attempts": len(o["diagnostics"][-1]["attempts"])},
        "decide_followup": lambda o, s: {"planned": o.get("followup") is not None,
                                         **{k: v for k, v in (o.get("followup") or {}).items()}},
        "followup_query": lambda o, s: {"rows": _rows({"segment_drilldown": o["tables"]["segment_drilldown"]}),
                                        "used": o["diagnostics"][-1]["used"],
                                        "sql_attempts": len(o["diagnostics"][-1]["attempts"])},
        "detail_extract": lambda o, s: {"requested": bool(o), **({"rows": len(o["tables"]["detail"])} if o else {})},
        "write_report": lambda o, s: {"writer": o["narrative"].get("source"),
                                      "findings": len(o["narrative"]["findings"]),
                                      "dropped_ungrounded": o["narrative"].get("dropped_ungrounded_findings", 0),
                                      "charts": o["narrative"]["charts"],
                                      "has_recommendation": bool(o["narrative"].get("recommendation"))},
        "assemble": lambda o, s: {"tables": _rows(o["bundle"]["tables"])},
    }
    for name, fn in [("main_query", _main_query), ("decide_followup", _decide_followup),
                     ("followup_query", _followup_query), ("detail_extract", _detail_extract),
                     ("write_report", _write_report), ("assemble", _assemble)]:
        g.add_node(name, _logged(name, fn, summaries[name]))
    g.add_edge(START, "main_query")
    g.add_edge("main_query", "decide_followup")
    g.add_conditional_edges("decide_followup", _route_followup, ["followup_query", "detail_extract"])
    g.add_edge("followup_query", "detail_extract")
    g.add_edge("detail_extract", "write_report")
    g.add_edge("write_report", "assemble")
    g.add_edge("assemble", END)
    return g.compile()


INTAKE = build_intake()
RUN = build_run()


def run_intake(message: str, brief: dict, pending: list[str], catalog: dict | None,
               request_id: str | None = None, turn: int = 1) -> dict:
    """One chat turn (clarification, plan or out-of-scope reply). Never queries data.

    Returns the graph output plus `request_id`: a new one when the coordinator decided the message starts a
    different investigation."""
    request_id = request_id or tracing.new_request_id()
    log.info("=== chat message (request %s, turn %d): %r", request_id, turn, message[:120])
    t0 = time.monotonic()
    with tracing.request(request_id), tracing.span(
            "chat_turn", "chain", defer=True,
            inputs={"turn": turn, "message_chars": len(message), "open_questions_before": len(pending),
                    "brief_before": tracing.brief_summary(brief), **tracing.content(message=message)}) as sp:
        out = INTAKE.invoke({"message": message, "brief": brief, "pending": pending, "catalog": catalog or {}})
        out["request_id"] = request_id
        if out.get("interpretation", {}).get("_new_request"):
            out["request_id"] = tracing.new_request_id()
            sp.metadata = {"request_id": out["request_id"], "thread_id": out["request_id"],
                           "previous_request_id": request_id}
        sp.outputs = {"status": out.get("status"), "open_questions": len(out.get("pending", [])),
                      "plan_shown": bool(out.get("plan_md")), "new_request": out["request_id"] != request_id,
                      "brief": tracing.brief_summary(out.get("brief", {}))}
    log.info("=== reply ready: %s (%.1f s)", out.get("status"), time.monotonic() - t0)
    return out


def _approval_evidence(request_id: str, approved_at: dt.datetime, first_approved_at: dt.datetime, q0: int) -> dict:
    """Show from the MCP call log that data queries for this request only happened after approval."""
    is_data = lambda c: c["tool"] == "run_readonly_query" and c.get("request_id") == request_id  # noqa: E731
    this_run = [c for c in mcp_client.CALL_LOG[q0:] if is_data(c)]
    before_first = [c for c in mcp_client.CALL_LOG if is_data(c) and c["utc"] < first_approved_at.isoformat()]
    ev = {"approved_at": approved_at.isoformat(), "data_queries": len(this_run),
          "data_queries_before_first_approval": len(before_first),
          "all_queries_after_approval": all(c["utc"] >= approved_at.isoformat() for c in this_run)}
    if this_run:
        first = dt.datetime.fromisoformat(min(c["utc"] for c in this_run))
        ev["first_data_query_at"] = first.isoformat()
        ev["first_query_seconds_after_approval"] = round((first - approved_at).total_seconds(), 2)
    return ev


def run_report(brief: dict, catalog: dict, request_id: str | None = None, approval_number: int = 1,
               plan_fingerprint: str | None = None) -> dict:
    """Execute an approved brief. Records elapsed time and model/tool call counts locally."""
    request_id = request_id or tracing.new_request_id()
    t0 = time.monotonic()
    log.info("=== APPROVED run (request %s, approval #%d): %s, sources=%s", request_id, approval_number,
             brief.get("period_label"), brief.get("sources") or "all")
    m0, q0 = llm.STATS["model_calls"], len(mcp_client.CALL_LOG)
    run_id = dt.datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
    status, err, bundle = "ok", None, None
    with tracing.request(request_id), tracing.span(
            "approved_report_run", "chain",
            inputs={"run_id": run_id, "approval_number": approval_number, "plan_fingerprint": plan_fingerprint,
                    "brief": tracing.brief_summary(brief)},
            metadata={"run_id": run_id}) as root:
        with tracing.span("plan_approval", "chain",
                          inputs={"approval_number": approval_number, "plan_fingerprint": plan_fingerprint}) as ap:
            approved_at = tracing.mark_approved(request_id)
            first_approved_at = tracing.first_approval_time(request_id)
            ap.outputs = {"approved_at": approved_at.isoformat(), "approved_by": "user clicked Run report"}
        try:
            out = RUN.invoke({"brief": brief, "catalog": catalog, "run_id": run_id, "tables": {}, "activity": [],
                              "diagnostics": []})
            bundle = out["bundle"]
        except RunError as e:
            status, err = "error", str(e)
        evidence = _approval_evidence(request_id, approved_at, first_approved_at, q0)
        root.outputs = {"status": status, **({"error": err} if err else {}), **evidence,
                        "elapsed_s": round(time.monotonic() - t0, 1),
                        "model_calls": llm.STATS["model_calls"] - m0, "tool_calls": len(mcp_client.CALL_LOG) - q0,
                        **({"tables": _rows(bundle["tables"]),
                            "followup_triggered": bool(bundle.get("followup") and bundle["followup"].get("triggered"))}
                           if bundle else {})}
        trace_run_id = root.run_id
    tracing.flush()
    stats = {"run_id": run_id, "request_id": request_id, "status": status, "error": err,
             "elapsed_s": round(time.monotonic() - t0, 1),
             "model_calls": llm.STATS["model_calls"] - m0, "tool_calls": len(mcp_client.CALL_LOG) - q0,
             "approved_at": evidence["approved_at"],
             "first_query_seconds_after_approval": evidence.get("first_query_seconds_after_approval"),
             "period": brief.get("period_label"), "sources": brief.get("sources"),
             "models": {"coordinator": config.COORDINATOR_MODEL, "sql": config.SQL_MODEL, "report": config.REPORT_MODEL}}
    config.RUN_LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(config.RUN_LOG, "a") as fh:
        fh.write(json.dumps(stats) + "\n")
    log.info("=== run %s: %s in %.1f s, %d model calls, %d MCP calls%s", run_id, status, stats["elapsed_s"],
             stats["model_calls"], stats["tool_calls"], f" — {err}" if err else "")
    if bundle:
        bundle["stats"] = stats
        bundle["request_id"] = request_id
        bundle["trace_run_id"] = trace_run_id
    return {"bundle": bundle, "stats": stats, "error": err}
