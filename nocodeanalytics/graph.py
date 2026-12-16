"""LangGraph orchestration.

intake graph : screen (deterministic misuse check, before any agent or tool) -> catalog (metadata only)
               -> classify (coordinator intent vs the reporting catalog) -> report route: coordinator -> decide
                                                                         other routes: fixed reply
               Never reads report data.
run graph    : invoked only inside guardrails.execution(approved_plan); every tool call is checked against it.
               main_query (+ cover classification in code) -> decide_followup -> [followup_query]
               -> write_report -> assemble
"""
from __future__ import annotations

import datetime as dt
import json
import time
import uuid
from typing import Any, TypedDict

import pandas as pd
from langgraph.graph import END, START, StateGraph

from . import config, coordinator, guardrails, llm, mcp_client, metrics, reporting, report_agent, sql_agent, tracing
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
    dataset: str
    has_plan: bool
    status: str
    reply: str
    plan_md: str
    interpretation: dict
    decision: dict


def _screen_node(s: IntakeState) -> dict:
    """Runs before any agent or tool sees the message."""
    msg = s["message"]
    if len(msg) > config.MAX_MESSAGE_CHARS:
        return {"decision": {"route": "too_long", "reason_category": "message_too_long"}, "status": "clarify",
                "plan_md": "", "reply": f"That message is too long ({len(msg):,} characters). Please describe the "
                                        f"report in under {config.MAX_MESSAGE_CHARS:,} characters."}
    cats = guardrails.screen_message(msg)
    if cats:
        return {"decision": {"route": "blocked", "reason_category": "suspected_prompt_injection",
                             "categories": cats, "source": "screen"},
                "status": "blocked", "reply": guardrails.MISUSE_MESSAGE, "plan_md": ""}
    return {}


def _classify_node(s: IntakeState) -> dict:
    b = ReportBrief(**s.get("brief", {}))
    it = coordinator.interpret(s["message"], b, s.get("pending", []), s["catalog"])
    d = coordinator.resolve(s["message"], it, b, s.get("pending", []), s["catalog"], s.get("has_plan", False))
    return {"interpretation": it, "decision": d}


def _other_node(s: IntakeState) -> dict:
    status, reply = coordinator.other_reply(s["decision"], s["catalog"], s["message"], s.get("has_plan", False))
    return {"status": status, "reply": reply, "plan_md": ""}


def _catalog_node(s: IntakeState) -> dict:
    """The active dataset's approved catalog (cached per dataset version by the caller)."""
    if s.get("catalog") and s["catalog"].get("dataset", {}).get("id") == s.get("dataset"):
        return {}
    cat = mcp_client.get_reporting_catalog(s["dataset"], phase="intake")
    if not cat or cat.get("ok") is False:
        raise RunError(f"Could not load the reporting catalog: {cat.get('error') if cat else 'no response'}")
    return {"catalog": cat}


def _coordinator_node(s: IntakeState) -> dict:
    it = dict(s["interpretation"])
    b = coordinator.update_brief(s["message"], it, ReportBrief(**s.get("brief", {})), s.get("pending", []), s["catalog"])
    return {"brief": b.model_dump(), "interpretation": it}


def _decide_node(s: IntakeState) -> dict:
    b = ReportBrief(**s["brief"])
    status, text, qs = coordinator.respond(b, s["catalog"])
    out = {"status": status, "reply": text, "pending": qs, "plan_md": ""}
    if status == "plan":
        out["plan_md"] = plan_markdown(b, _warnings(b), s["catalog"])
        out["reply"] = "Here's the report I'll build. Nothing has been queried yet."
    if s.get("decision", {}).get("mixed"):
        out["reply"] = (f"I've set aside the part of your message that isn't about reporting. The report task I can "
                        f"help with: {coordinator.task_summary(b, s["catalog"])}. Please confirm it, or restate what you need.\n\n"
                        + out["reply"])
    return out


def build_intake():
    g = StateGraph(IntakeState)
    g.add_node("screen", _logged("screen", _screen_node, lambda o, s: {
        "blocked": o.get("status") == "blocked", **({"reason_category": o["decision"]["reason_category"],
                                                      "categories": o["decision"].get("categories", [])}
                                                     if o else {})}))
    g.add_node("classify", _logged("classify", _classify_node, lambda o, s: {
        "intent": o["interpretation"].get("request_type"), "route": o["decision"]["route"],
        "reason_category": o["decision"]["reason_category"], "mixed": bool(o["decision"].get("mixed")),
        "classifier_error": "_error" in o["interpretation"]}))
    g.add_node("respond", _logged("respond", _other_node, lambda o, s: {"status": o["status"]}))
    g.add_node("catalog", _logged("catalog", _catalog_node,
                                  lambda o, s: {"loaded_now": "catalog" in o, "cached": bool(s.get("catalog"))}))
    g.add_node("coordinator", _logged("coordinator", _coordinator_node, lambda o, s: {
        "new_request": bool(o["interpretation"].get("_new_request")),
        "brief": tracing.brief_summary(o["brief"])}))
    g.add_node("decide", _logged("decide", _decide_node, lambda o, s: {
        "status": o["status"], "open_questions": len(o.get("pending", [])), "plan_shown": bool(o.get("plan_md"))}))
    g.add_edge(START, "screen")
    g.add_conditional_edges("screen", lambda s: END if s.get("decision") else "catalog", ["catalog", END])
    g.add_edge("catalog", "classify")
    g.add_conditional_edges("classify", lambda s: "coordinator" if s["decision"]["route"] == "report" else "respond",
                            ["coordinator", "respond"])
    g.add_edge("respond", END)
    g.add_edge("coordinator", "decide")
    g.add_edge("decide", END)
    return g.compile()


# ---------------- run ----------------

class RunState(TypedDict, total=False):
    brief: dict
    catalog: dict
    run_id: str
    tables: dict[str, Any]
    totals: dict
    activity: list[str]
    diagnostics: list[dict]
    followup: dict | None
    notes: list[str]
    narrative: dict
    bundle: dict


def _warnings(b: ReportBrief) -> list[str]:
    return reporting.coverage_warnings(b.dataset_id, b.period_start, b.period_end, b.as_of_date, b.channels,
                                       b.report_type)


def _run_spec(spec_name: str, b: ReportBrief, products: list[int], label: str,
              step: str) -> tuple[pd.DataFrame, list[str], dict, list[str]]:
    """SQL agent drafts -> MCP validates/executes -> compare with trusted reference -> one corrective retry.
    `step` (main | drilldown) is checked against the approved plan at the tool boundary."""
    phase = "run (approved)"
    spec = sql_agent.query_spec(spec_name, reporting.effective(b.dataset_id)["channel_list"], b.dataset_id)
    scope = dict(dataset=b.dataset_id, period_start=b.period_start, period_end=b.period_end, as_of_date=b.as_of_date,
                 channels=b.channels, products=products)
    ref = mcp_client.run_readonly_query(sql=spec["reference"], **scope, phase=phase,
                                        purpose=f"{label}: trusted reference", step=step, role="reference")
    if not ref.get("ok"):
        raise RunError(f"The trusted reference query failed: {ref.get('error')}")
    acts, diag = [], {"step": label, "spec": spec_name, "attempts": [], "reference_sql": ref["sql"]}
    feedback, final = None, None
    for attempt in (1, 2):
        try:
            sql = sql_agent.draft_sql(b.dataset_id, spec, feedback)
        except Exception as e:  # noqa: BLE001
            sql, res = "", {"ok": False, "error": f"SQL model call failed: {e}"}
        else:
            res = mcp_client.run_readonly_query(sql=sql, **scope, phase=phase,
                                                purpose=f"{label}: SQL agent draft {attempt}", step=step, role="agent")
        problem = sql_agent.check_result(spec, res, ref)
        log.info("  %s attempt %d: %s", label, attempt, "matched reference" if problem is None else f"rejected — {problem}")
        diag["attempts"].append({"attempt": attempt, "sql": sql, "ok": res.get("ok"), "problem": problem,
                                 "rows": res.get("row_count"), "ms": res.get("elapsed_ms")})
        if problem is None:
            final = res
            acts.append(f"{label}: SQL specialist query ran through MCP (attempt {attempt}, {res['row_count']} rows) "
                        f"and matched the trusted catalog definitions.")
            break
        feedback = problem
        if attempt == 1:
            acts.append(f"{label}: first draft was rejected ({problem[:120]}); asked the SQL specialist for one correction.")
    if final is None:
        final = ref
        acts.append(f"{label}: the corrected draft still did not reconcile, so the trusted reference query was used.")
    diag["used"] = "agent" if final is not ref else "reference"
    # Original catalog headers are kept; derived columns use the spec's lower-case aliases.
    df = pd.DataFrame(final["rows"], columns=spec["columns"])
    notes = []
    if final.get("truncated"):
        notes.append(f"Incomplete result: {label.lower()} was cut off at the {config.QUERY_ROW_CAP:,}-row limit, so its "
                     f"totals may be understated.")
        acts.append(f"{label}: result was truncated at {config.QUERY_ROW_CAP} rows.")
    if df.empty and step == "main":
        raise RunError(f"{label}: no order lines matched {b.period_label} / {b.channel_text()}. Nothing to report.")
    return df, acts, diag, notes


def _main_query(s: RunState) -> dict:
    b = ReportBrief(**s["brief"])
    df, acts, diag, notes = _run_spec(b.spec_name(), b, [], "Main query", step="main")
    if b.report_type == "stock_review":
        df = metrics.classify(df, b.period_days(), b.cover_threshold_days)
        totals = metrics.stock_totals(df, b.cover_threshold_days)
        acts.append(f"Classified {len(df)} products in code: {totals['below_threshold']} below "
                    f"{b.cover_threshold_days} days of cover, {totals['zero_stock']} zero, "
                    f"{totals['negative_balance']} negative, {totals['no_stock_record']} without a stock record.")
        if totals["lines_missing_quantity"]:
            notes.append(f"{totals['lines_missing_quantity']} order lines had no recorded quantity and were not "
                         f"counted in units ordered.")
        return {"tables": {"stock_review": df}, "totals": totals, "activity": acts, "diagnostics": [diag],
                "notes": notes}
    if b.report_type == "gross_margin":
        df = df.sort_values(["gross_margin_pct", "ProductKey"], ascending=[False, True]).reset_index(drop=True)
        totals = metrics.margin_totals(df, reporting.margin_currency(b.dataset_id))
        acts.append(f"Ranked {len(df)} products by gross margin % ({totals['currency']} sales only).")
        return {"tables": {"gross_margin": df}, "totals": totals, "activity": acts, "diagnostics": [diag],
                "notes": notes}
    return {"tables": {"sales_by_product": df}, "totals": metrics.sales_totals(df), "activity": acts,
            "diagnostics": [diag], "notes": notes}


def _decide_followup(s: RunState) -> dict:
    b = ReportBrief(**s["brief"])
    if not b.drilldown_planned():
        return {"followup": None}
    f = metrics.decide_followup(s["tables"]["stock_review"])
    if f.get("triggered"):
        try:  # the approved rule was met by the returned data: allow exactly this one follow-up
            guardrails.register_followup(f["products"])
        except guardrails.ToolCallRejected as e:
            guardrails.record("run", "followup_blocked", e.category, blocked=True, tool_action_blocked=True)
            f = {**f, "triggered": False, "reason": f["reason"].split(", so ")[0] +
                 f". The follow-up was not run because it is outside the approved plan ({e.category})."}
    return {"followup": f, "activity": s["activity"] + [f"Follow-up check: {f['reason']}"]}


def _route_followup(s: RunState) -> str:
    return "followup_query" if s.get("followup") and s["followup"].get("triggered") else "write_report"


def _followup_query(s: RunState) -> dict:
    b = ReportBrief(**s["brief"])
    keys = s["followup"]["products"]
    df, acts, diag, notes = _run_spec("stock_movements", b, keys, f"Follow-up ({len(keys)} negative-balance products)",
                                      step="drilldown")
    return {"tables": {**s["tables"], "followup_movements": df}, "activity": s["activity"] + acts,
            "diagnostics": s["diagnostics"] + [diag], "notes": s.get("notes", []) + notes}


def _ctx(b: ReportBrief) -> dict:
    approved = reporting.effective(b.dataset_id)["channel_list"]
    return {"period": b.period_label, "period_start": b.period_start, "period_days": b.period_days(),
            "as_of": b.as_of_date, "threshold": b.cover_threshold_days, "channels": b.channel_text(approved),
            "channel_list": b.channels or approved, "dataset_label": reporting.effective(b.dataset_id)["label"],
            **({"currency": reporting.margin_currency(b.dataset_id)["currency"]} if b.report_type == "gross_margin"
               else {}),
            "warnings": _warnings(b)}


def _write_report(s: RunState) -> dict:
    b = ReportBrief(**s["brief"])
    n = report_agent.write_report(s["tables"], s["totals"], s.get("followup"), _ctx(b))
    who = "report writer" if n.get("source") != "fallback" else "deterministic fallback (model output unusable)"
    return {"narrative": n, "activity": s["activity"] + [f"Findings drafted by the {who}."]}


def _assemble(s: RunState) -> dict:
    b = ReportBrief(**s["brief"])
    bundle = {
        "run_id": s["run_id"], "created_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "brief": s["brief"], "brief_fingerprint": b.fingerprint(),
        "period_label": b.period_label, "period_start": b.period_start, "period_end_incl": b.period_last_day(),
        "tables": s["tables"], "totals": s["totals"],
        "followup": s.get("followup"), "narrative": s["narrative"], "chart_ctx": _ctx(b),
        "coverage_warnings": _warnings(b), "dataset": s["catalog"].get("dataset"),
        "catalog": s["catalog"].get("catalog"), "metric_explanations": s["catalog"].get("metric_explanations", {}),
        "catalog_notes": s["catalog"]["notes"], "activity": s["activity"], "diagnostics": s["diagnostics"],
        "result_notes": [n for n in s.get("notes", []) if n.startswith("Incomplete")],
        "data_notes": [n for n in s.get("notes", []) if not n.startswith("Incomplete")],
    }
    bundle["complete"] = not bundle["result_notes"]
    return {"bundle": bundle}


def build_run():
    g = StateGraph(RunState)
    summaries = {
        "main_query": lambda o, s: {"rows": _rows(o.get("tables")), "used": o["diagnostics"][-1]["used"],
                                    "sql_attempts": len(o["diagnostics"][-1]["attempts"]),
                                    "totals": {k: v for k, v in o["totals"].items() if isinstance(v, int)}},
        "decide_followup": lambda o, s: {"planned": o.get("followup") is not None,
                                         **{k: v for k, v in (o.get("followup") or {}).items() if k != "products"},
                                         "product_count": len((o.get("followup") or {}).get("products", []))},
        "followup_query": lambda o, s: {"rows": _rows({"followup_movements": o["tables"]["followup_movements"]}),
                                        "used": o["diagnostics"][-1]["used"],
                                        "sql_attempts": len(o["diagnostics"][-1]["attempts"])},
        "write_report": lambda o, s: {"writer": o["narrative"].get("source"),
                                      "findings": len(o["narrative"]["findings"]),
                                      "dropped_ungrounded": o["narrative"].get("dropped_ungrounded_findings", 0),
                                      "dropped_unsafe": o["narrative"].get("dropped_unsafe_text", 0),
                                      "withheld_data_labels": o["narrative"].get("withheld_data_labels", 0),
                                      "charts": o["narrative"]["charts"],
                                      "has_recommendation": bool(o["narrative"].get("recommendation"))},
        "assemble": lambda o, s: {"tables": _rows(o["bundle"]["tables"]), "complete": o["bundle"]["complete"]},
    }
    for name, fn in [("main_query", _main_query), ("decide_followup", _decide_followup),
                     ("followup_query", _followup_query), ("write_report", _write_report), ("assemble", _assemble)]:
        g.add_node(name, _logged(name, fn, summaries[name]))
    g.add_edge(START, "main_query")
    g.add_edge("main_query", "decide_followup")
    g.add_conditional_edges("decide_followup", _route_followup, ["followup_query", "write_report"])
    g.add_edge("followup_query", "write_report")
    g.add_edge("write_report", "assemble")
    g.add_edge("assemble", END)
    return g.compile()


INTAKE = build_intake()
RUN = build_run()


def run_intake(message: str, brief: dict, pending: list[str], catalog: dict | None, dataset: str,
               request_id: str | None = None, turn: int = 1, has_plan: bool = False) -> dict:
    """One chat turn: misuse screen, intent routing, then clarification, plan or a fixed reply. Never reads data.

    Returns the graph output plus `request_id` (a new one when the coordinator decided the message starts a
    different investigation) and `decision` (route and neutral reason category)."""
    request_id = request_id or tracing.new_request_id()
    log.info("=== chat message (request %s, turn %d): %r", request_id, turn, message[:120])
    t0 = time.monotonic()
    with tracing.request(request_id), tracing.span(
            "chat_turn", "chain", defer=True,
            inputs={"turn": turn, "message_chars": len(message), "open_questions_before": len(pending),
                    "brief_before": tracing.brief_summary(brief), **tracing.content(message=message)}) as sp:
        out = INTAKE.invoke({"message": message, "brief": brief, "pending": pending, "catalog": catalog or {},
                             "dataset": dataset, "has_plan": has_plan})
        out["request_id"] = request_id
        out.setdefault("pending", pending)
        if out.get("interpretation", {}).get("_new_request"):
            out["request_id"] = tracing.new_request_id()
            sp.metadata = {"request_id": out["request_id"], "thread_id": out["request_id"],
                           "previous_request_id": request_id}
        d = out.get("decision", {})
        with tracing.request(out["request_id"]):
            guardrails.record("intake", d.get("route", "?"), d.get("reason_category", "?"),
                              blocked=d.get("route") == "blocked", intent=d.get("intent"), status=out.get("status"),
                              categories=d.get("categories"))
        sp.outputs = {"status": out.get("status"), "route": d.get("route"),
                      "reason_category": d.get("reason_category"), "blocked": d.get("route") == "blocked",
                      "open_questions": len(out.get("pending", [])),
                      "plan_shown": bool(out.get("plan_md")), "new_request": out["request_id"] != request_id,
                      "brief": tracing.brief_summary(out.get("brief", {}))}
    log.info("=== reply ready: %s (%.1f s)", out.get("status"), time.monotonic() - t0)
    return out


def _approval_evidence(request_id: str, approved_at: dt.datetime, first_approved_at: dt.datetime, q0: int) -> dict:
    """Show from the MCP call log that data queries for this request only happened after approval."""
    # Data queries that were dispatched (blocked calls never reached the data and are reported separately).
    is_data = lambda c: (c["tool"] == "run_readonly_query" and c.get("request_id") == request_id  # noqa: E731
                         and not c.get("blocked"))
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


def run_report(plan: guardrails.ApprovedPlan, catalog: dict, active_dataset: str, approval_number: int = 1) -> dict:
    """Execute one approved plan version. The run reads only plan.brief (a frozen copy), and every tool call is checked
    against the plan. Records elapsed time and model/tool call counts locally."""
    brief, request_id, plan_fingerprint = plan.brief, plan.request_id, plan.fingerprint
    t0 = time.monotonic()
    log.info("=== APPROVED run (request %s, approval #%d): %s %s, channels=%s", request_id, approval_number,
             brief.get("report_type"), brief.get("period_label"), brief.get("channels") or "all approved")
    m0, q0 = llm.STATS["model_calls"], len(mcp_client.CALL_LOG)
    run_id = dt.datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
    status, err, bundle = "ok", None, None
    with tracing.request(request_id), tracing.span(
            "approved_report_run", "chain",
            inputs={"run_id": run_id, "approval_number": approval_number, "plan_id": plan.plan_id,
                    "plan_version": plan.version, "plan_fingerprint": plan_fingerprint,
                    "brief": tracing.brief_summary(brief)},
            metadata={"run_id": run_id}) as root:
        with tracing.span("plan_approval", "chain",
                          inputs={"approval_number": approval_number, "plan_id": plan.plan_id,
                                  "plan_version": plan.version, "plan_fingerprint": plan_fingerprint}) as ap:
            approved_at = tracing.mark_approved(request_id)   # timing evidence only; it grants nothing
            first_approved_at = tracing.first_approval_time(request_id)
            ap.outputs = {"approved_at": approved_at.isoformat(), "approved_by": "user clicked Run report",
                          "scope": "dataset and catalog version, dates, channels, flags, exports and follow-up "
                                   "rule of this version"}
        try:
            with guardrails.execution(plan, active_dataset):
                out = RUN.invoke({"brief": brief, "catalog": catalog, "run_id": run_id, "tables": {}, "activity": [],
                                  "diagnostics": [], "notes": []})
            bundle = out["bundle"]
        except (RunError, guardrails.ApprovalRejected) as e:
            status, err = "error", str(e)
        evidence = _approval_evidence(request_id, approved_at, first_approved_at, q0)
        blocked_calls = sum(1 for c in mcp_client.CALL_LOG[q0:] if c.get("blocked"))
        root.outputs = {"status": status, **({"error": err} if err else {}), **evidence,
                        "tool_calls_blocked": blocked_calls,
                        "elapsed_s": round(time.monotonic() - t0, 1),
                        "model_calls": llm.STATS["model_calls"] - m0, "tool_calls": len(mcp_client.CALL_LOG) - q0,
                        **({"tables": _rows(bundle["tables"]),
                            "followup_triggered": bool(bundle.get("followup") and bundle["followup"].get("triggered")),
                            "complete": bundle["complete"]}
                           if bundle else {})}
        trace_run_id = root.run_id
    tracing.flush()
    stats = {"run_id": run_id, "request_id": request_id, "status": status, "error": err,
             "elapsed_s": round(time.monotonic() - t0, 1),
             "model_calls": llm.STATS["model_calls"] - m0, "tool_calls": len(mcp_client.CALL_LOG) - q0,
             "plan_id": plan.plan_id, "approved_at": evidence["approved_at"], "tool_calls_blocked": blocked_calls,
             "first_query_seconds_after_approval": evidence.get("first_query_seconds_after_approval"),
             "report_type": brief.get("report_type"), "period": brief.get("period_label"),
             "as_of_date": brief.get("as_of_date"), "channels": brief.get("channels"),
             "dataset": brief.get("dataset_id"), "catalog_version": brief.get("catalog_version"),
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
        bundle.update(plan_id=plan.plan_id, plan_version=plan.version, plan_fingerprint=plan.fingerprint,
                      session_id=plan.session_id, approved_at=plan.approved_at)
    return {"bundle": bundle, "stats": stats, "error": err}
