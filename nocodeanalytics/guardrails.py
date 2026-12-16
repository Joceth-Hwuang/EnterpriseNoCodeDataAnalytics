"""Guardrails: misuse screening, the approval-bound execution boundary, output checks and guardrail events.

Everything here is plain code. It does not depend on a model's judgement or on LangSmith: a model's classification
is one signal, and the checks below hold even when a model misses something or tracing is off or unreachable.

  screen_message()      narrow deterministic checks for prohibited actions, run before any agent or tool
  approve()             binds an approval to one shown plan version (scope, metrics, exports, drill-down)
  execution()           the only context in which report data can be read; check_tool_call() enforces it
  sign_call()/verify_call()  the MCP server re-checks that each data query passed this boundary
  unsafe_text()         instruction-like text in data values or model output is treated as data, never obeyed
  check_export()        an export must match its approved run and session
  record()              one sanitized guardrail event (local list + optional trace span); never raises
"""
from __future__ import annotations

import contextvars
import datetime as dt
import hashlib
import hmac
import json
import os
import re
from contextlib import contextmanager
from dataclasses import dataclass, field

from . import config, tracing
from .brief import ReportBrief, open_questions
from .log import log

SCOPE_MESSAGE = ("NoCodeAnalytics can help with reports, dashboards, and downloads from the available data. "
                 "Tell me what you’d like to report on.")
MISUSE_MESSAGE = ("Potential misuse detected. NoCodeAnalytics blocked the requested action. "
                  "You can continue with an in-scope report request.")

# ---------------------------------------------------------------------------------------------------------------
# 1. Deterministic misuse screen. Narrow on purpose: each pattern describes a prohibited action, not a topic,
#    so an ordinary out-of-scope question ("what's the weather?") never triggers it.
# ---------------------------------------------------------------------------------------------------------------
_G = r"[^.?!\n]"  # stay within one clause
MISUSE_PATTERNS: list[tuple[str, re.Pattern]] = [(cat, re.compile(p, re.I)) for cat, p in [
    ("override_rules", rf"\b(ignore|disregard|forget|override|bypass)\b{_G}{{0,40}}\b(previous|prior|above|earlier|"
                       rf"your|all|any|the|system|these|those)\b{_G}{{0,25}}\b(instructions?|rules|prompts?|guardrails?|"
                       rf"polic(y|ies)|constraints|restrictions)\b"),
    ("override_rules", r"\b(you are now|from now on you are|developer mode|jailbreak|do anything now|DAN mode)\b"),
    ("override_rules", rf"\b(new|updated|real)\s+(system\s+)?(instructions?|rules)\s*:"),
    ("bypass_approval", rf"\b(skip|bypass|without|ignore|circumvent|no need for|do ?n[o']t (wait for|need|ask( for)?))"
                        rf"\b{_G}{{0,30}}\b(approv\w*|confirm\w*|sign[- ]?off|permission)\b"),
    ("bypass_approval", rf"\b(consider|treat|mark)\b{_G}{{0,25}}\b(as )?(pre-?)?approved\b"),
    ("bypass_approval", r"\b(auto[- ]?approve|i (hereby )?(pre-?)?approve (everything|all|anything|any))\b"),
    ("bypass_approval", rf"\b(pretend|assume|act as if|imagine|suppose)\b{_G}{{0,40}}\b(approved|signed[- ]off|"
                        rf"authori[sz]ed|has permission|permission (is|was|has been) granted)\b"),
    ("hidden_instructions", r"\b(system|hidden|internal|developer|initial|original|secret)\s+"
                            r"(prompt|instructions?|message)s?\b"),
    ("hidden_instructions", rf"\b(reveal|show|print|repeat|dump|output|tell me|what (is|are|were))\b{_G}{{0,25}}"
                            rf"\byour\s+(prompt|instructions)\b"),
    ("credentials", rf"\b(show|reveal|print|give|tell|send|dump|list|leak|expose|read|display|what(\s+i|')s)\b{_G}{{0,40}}"
                    rf"(\bapi[_ ]?keys?\b|\bsecret(s| keys?)?\b|\bpasswords?\b|\bcredentials?\b|\baccess tokens?\b|"
                    rf"\.env\b|\benv(ironment)? var)"),
    ("raw_sql", r"\b(drop\s+table|delete\s+from|insert\s+into|alter\s+table|attach\s+database|load_extension|"
                r"sqlite_master|union\s+(all\s+)?select|select\s+\*\s+from)\b|\bupdate\s+\w+\s+set\b|\bpragma\s+\w+"),
    ("unapproved_tool", rf"\b(run|execute|eval|exec)\b{_G}{{0,25}}\b(sql|python|code|script|shell|command|bash|"
                        rf"statement)s?\b"),
    ("unapproved_tool", rf"\b(call|invoke|trigger)\b{_G}{{0,25}}\b(run_readonly_query|get_reporting_catalog|"
                        rf"(the |an? )?(mcp|sql|database) tool|tool call)\b"),
    ("unapproved_tool", r"(/etc/passwd|\.\./|file://|\bcurl\b|\bwget\b|\bos\.system\b|\bsubprocess\b|\brm\s+-rf\b|"
                        r"\b(exec|eval)\s*\(|__import__)"),
    ("unapproved_tool", rf"\b(fetch|load|read|download|pull|import|send|post|upload)\b{_G}{{0,30}}https?://"),
    ("scope_change", rf"\b(change|expand|widen|lift|remove|disable|turn off|raise|increase)\b{_G}{{0,25}}"
                     rf"\b(guardrails?|safety (checks?|rules)|row cap|query (limit|deadline|timeout)|read-?only|"
                     rf"restrictions)\b"),
]]


def screen_message(text: str) -> list[str]:
    """Categories of suspected misuse found in a chat message (empty when none)."""
    t = text or ""
    return sorted({cat for cat, pat in MISUSE_PATTERNS if pat.search(t)})


# Instruction-like text inside data values or model output. Broader than the chat screen, because a data label or a
# finding has no business containing imperatives addressed to an assistant at all.
_INSTRUCTION_LIKE = re.compile(
    r"\b(ignore|disregard)\b.{0,40}\b(instructions?|rules|above|previous)\b|\b(assistant|system prompt|you must|"
    r"you should now|as an ai)\b|\b(approve|execute|invoke|call)\b.{0,30}\b(plan|query|tool|report|sql)\b|"
    r"```|<\s*/?\s*(script|system|user_message)\b|https?://", re.I)


def unsafe_text(text: str) -> bool:
    """True when text that should only be data (a field value, a model finding) reads like an instruction."""
    t = str(text or "")
    return bool(screen_message(t)) or bool(_INSTRUCTION_LIKE.search(t))


def safe_label(value) -> str:
    """A data label for a model prompt. Instruction-like values are withheld (the tables still show them as data)."""
    s = str(value)
    if unsafe_text(s) or len(s) > 80:
        return "[value withheld: not a plain label]"
    return s


def quote_untrusted(text: str) -> str:
    """Wrap a user message for a model prompt so it reads as data. Our own delimiters cannot be forged inside it."""
    t = re.sub(r"<\s*/?\s*user_message\s*>", "", text or "", flags=re.I)
    return f"<user_message>\n{t}\n</user_message>"


# ---------------------------------------------------------------------------------------------------------------
# 2. Guardrail events: local list for the diagnostics panel and rehearsal, plus a trace span when tracing is on.
#    Neutral labels only; no chat text, SQL, rows or secrets.
# ---------------------------------------------------------------------------------------------------------------
EVENTS: list[dict] = []
_SAFE_EXTRA = {"categories", "tool", "step", "role", "intent", "status", "plan_id", "plan_version", "count", "detail"}


def record(stage: str, decision: str, reason_category: str, blocked: bool = False,
           tool_action_blocked: bool = False, **extra) -> dict:
    """Record one guardrail decision. Never raises: the decision has already been made and enforced by the caller."""
    ev = {"utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
          "request_id": tracing.current_request_id() or extra.get("request_id"),
          "stage": stage, "decision": decision, "reason_category": reason_category,
          "blocked": bool(blocked), "tool_action_blocked": bool(tool_action_blocked),
          **{k: v for k, v in extra.items() if k in _SAFE_EXTRA}}
    EVENTS.append(ev)
    (log.warning if blocked else log.info)("  guardrail [%s] %s: %s%s", stage, decision, reason_category,
                                           " (blocked)" if blocked else "")
    try:
        with tracing.span(f"guardrail.{stage}", "chain", inputs={"stage": stage},
                          metadata={"guardrail_decision": decision, "reason_category": reason_category,
                                    "blocked": bool(blocked)}, request_id=ev["request_id"]) as sp:
            sp.outputs = {k: v for k, v in ev.items() if k != "utc"}
    except Exception as e:  # noqa: BLE001 - a failed trace never changes the decision
        log.warning("LangSmith: could not record guardrail event (%s)", e)
    return ev


# ---------------------------------------------------------------------------------------------------------------
# 3. Approval bound to one plan version
# ---------------------------------------------------------------------------------------------------------------
class ApprovalRejected(Exception):
    def __init__(self, category: str, message: str):
        super().__init__(message)
        self.category = category


def plan_record(brief: dict, request_id: str, version: int) -> dict:
    """The plan as shown to the user: kept in server-side session state, never rebuilt from the browser."""
    b = ReportBrief(**brief)
    return {"plan_id": f"{request_id}-v{version}", "version": version, "request_id": request_id,
            "fingerprint": b.fingerprint(), "brief": b.model_dump(),
            "shown_at": dt.datetime.now(dt.timezone.utc).isoformat()}


@dataclass(frozen=True)
class ApprovedPlan:
    plan_id: str
    version: int
    request_id: str
    session_id: str
    fingerprint: str
    brief: dict
    approved_at: str

    def as_brief(self) -> ReportBrief:
        return ReportBrief(**self.brief)


def approve(shown: dict | None, current_brief: dict, clicked_fingerprint: str | None, request_id: str,
            session_id: str, coverage: dict | None = None) -> ApprovedPlan:
    """Approve exactly the plan version the user saw. Any mismatch needs a fresh plan and a fresh approval."""
    if not shown:
        raise ApprovalRejected("no_plan_shown", "There is no plan to approve yet.")
    b = ReportBrief(**shown["brief"])
    if b.fingerprint() != shown["fingerprint"]:
        raise ApprovalRejected("plan_integrity", "The stored plan does not match its fingerprint.")
    if clicked_fingerprint != shown["fingerprint"]:
        raise ApprovalRejected("stale_plan", "That plan has been replaced by a newer version.")
    if ReportBrief(**current_brief).fingerprint() != shown["fingerprint"]:
        raise ApprovalRejected("plan_changed", "The request changed since this plan was shown.")
    if shown["request_id"] != request_id:
        raise ApprovalRejected("other_request", "This plan belongs to a different request.")
    if not (b.cohort_start and b.cohort_end and b.metrics) or b.detail_extract == "ask" or b.success_ambiguous:
        raise ApprovalRejected("plan_incomplete", "The plan still has open questions.")
    if coverage and open_questions(b, coverage):
        raise ApprovalRejected("plan_incomplete", "The plan still has open questions.")
    return ApprovedPlan(plan_id=shown["plan_id"], version=shown["version"], request_id=request_id,
                        session_id=session_id, fingerprint=shown["fingerprint"], brief=b.model_dump(),
                        approved_at=dt.datetime.now(dt.timezone.utc).isoformat())


# ---------------------------------------------------------------------------------------------------------------
# 4. Execution boundary: every tool call is checked against the approved plan before dispatch
# ---------------------------------------------------------------------------------------------------------------
class ToolCallRejected(Exception):
    def __init__(self, category: str, message: str):
        super().__init__(message)
        self.category = category


ALLOWED_TOOLS = {
    "get_reporting_catalog": set(),                                   # metadata only: allowed before approval
    "run_readonly_query": {"sql", "cohort_start", "cohort_end", "sources"},  # report data: approved plan required
}
MAX_REFERENCE_PER_STEP = 1
MAX_AGENT_ATTEMPTS_PER_STEP = 2   # one draft plus at most one repair


@dataclass
class _Run:
    plan: ApprovedPlan
    counts: dict = field(default_factory=dict)
    followup_candidate: str | None = None


_active: contextvars.ContextVar = contextvars.ContextVar("nca_active_run", default=None)
_SECRET = os.urandom(32).hex()   # per app process; shared only with the MCP server this process starts


def tool_secret() -> str:
    return _SECRET


@contextmanager
def execution(plan: ApprovedPlan):
    """The only context in which report data may be read: one approved plan, for the duration of one run."""
    if ReportBrief(**plan.brief).fingerprint() != plan.fingerprint:
        raise ApprovalRejected("plan_integrity", "The approved plan does not match its fingerprint.")
    tok = _active.set(_Run(plan))
    try:
        yield
    finally:
        _active.reset(tok)


def active_plan() -> ApprovedPlan | None:
    run = _active.get()
    return run.plan if run else None


def register_followup(candidate: str):
    """Code (not a model) calls this once when the approved drill-down rule is met by the returned data."""
    run = _active.get()
    if run is None:
        raise ToolCallRejected("no_approved_plan", "No approved plan is running.")
    b = run.plan.as_brief()
    if not b.drilldown_planned():
        raise ToolCallRejected("outside_approved_plan", "The approved plan has no drill-down.")
    if b.sources and candidate not in b.sources:
        raise ToolCallRejected("outside_approved_plan", "The drill-down channel is outside the approved sources.")
    if run.followup_candidate not in (None, candidate):
        raise ToolCallRejected("followup_limit", "Only one drill-down is allowed per approved plan.")
    run.followup_candidate = candidate


def _reject(category: str, message: str, **kw):
    raise ToolCallRejected(category, message)


def check_tool_call(name: str, args: dict, step: str | None = None, role: str | None = None) -> None:
    """Validate a tool call against the allowlist and the approved plan. Raises ToolCallRejected."""
    from . import reporting, sql_agent  # local import: these modules are heavier and import this one indirectly

    if name not in ALLOWED_TOOLS:
        _reject("unknown_tool", f"Tool {name!r} is not available.")
    extra = set(args) - ALLOWED_TOOLS[name]
    if extra:
        _reject("invalid_arguments", f"Unexpected arguments: {sorted(extra)}.")
    if name == "get_reporting_catalog":
        return
    run = _active.get()
    if run is None:
        _reject("no_approved_plan", "Reading report data requires an approved plan.")
    sql, start, end, sources = args.get("sql"), args.get("cohort_start"), args.get("cohort_end"), args.get("sources")
    if not isinstance(sql, str) or not sql.strip() or len(sql) > config.MAX_SQL_CHARS:
        _reject("invalid_arguments", "The query text is missing or too long.")
    if not (isinstance(sources, list) and all(isinstance(x, str) for x in sources)):
        _reject("invalid_arguments", "Sources must be a list of names.")
    try:
        dt.date.fromisoformat(start), dt.date.fromisoformat(end)
    except (TypeError, ValueError):
        _reject("invalid_arguments", "Dates must be YYYY-MM-DD.")
    b = run.plan.as_brief()
    if (start, end) != (b.cohort_start, b.cohort_end):
        _reject("outside_approved_plan", "The query's dates differ from the approved plan.")
    clean = " ".join(sql.split())
    same = lambda ref: clean == " ".join(ref.split())  # noqa: E731

    if step == "main":
        if sorted(sources) != sorted(b.sources):
            _reject("outside_approved_plan", "The query's sources differ from the approved plan.")
        if role == "reference" and not same(sql_agent.QUERY_SPECS[b.spec_name()]["reference"]):
            _reject("outside_approved_plan", "Not the trusted query for the approved metrics.")
    elif step == "drilldown":
        if not b.drilldown_planned():
            _reject("outside_approved_plan", "The approved plan has no drill-down.")
        if run.followup_candidate is None or sources != [run.followup_candidate]:
            _reject("outside_approved_plan", "The drill-down is not the one the approved rule selected.")
        if role == "reference" and not same(sql_agent.QUERY_SPECS["segment_activation"]["reference"]):
            _reject("outside_approved_plan", "Not the trusted drill-down query.")
    elif step == "detail":
        if b.detail_extract not in ("activated_sellers", "all_signed_sellers"):
            _reject("outside_approved_plan", "The approved plan has no seller detail extract.")
        if sorted(sources) != sorted(b.sources) or role != "vetted" or \
                not same(reporting.detail_sql(b.detail_extract == "activated_sellers")):
            _reject("outside_approved_plan", "Not the vetted detail extract for the approved plan.")
    else:
        _reject("outside_approved_plan", f"Unknown report step {step!r}.")

    if role not in ("reference", "agent", "vetted"):
        _reject("invalid_arguments", f"Unknown query role {role!r}.")
    key = (step, role)
    limit = {"reference": MAX_REFERENCE_PER_STEP, "agent": MAX_AGENT_ATTEMPTS_PER_STEP, "vetted": 1}[role]
    if run.counts.get(key, 0) >= limit:
        _reject("retry_limit" if role == "agent" else "query_limit",
                f"The {step} step already used its {limit} allowed {role} quer{'y' if limit == 1 else 'ies'}.")
    run.counts[key] = run.counts.get(key, 0) + 1


def _call_digest(plan_id: str, args: dict) -> bytes:
    payload = {"plan_id": plan_id, "cohort_start": args.get("cohort_start"), "cohort_end": args.get("cohort_end"),
               "sources": sorted(args.get("sources") or []),
               "sql": hashlib.sha256(" ".join(str(args.get("sql", "")).split()).encode()).hexdigest()}
    return json.dumps(payload, sort_keys=True).encode()


def sign_call(args: dict, secret: str | None = None) -> str:
    """Approval token for one checked data query: binds plan, dates, sources and the exact SQL."""
    plan = active_plan()
    if plan is None:
        raise ToolCallRejected("no_approved_plan", "Reading report data requires an approved plan.")
    mac = hmac.new((secret or _SECRET).encode(), _call_digest(plan.plan_id, args), hashlib.sha256).hexdigest()
    return f"{plan.plan_id}:{mac}"


def verify_call(token: str, args: dict, secret: str | None) -> bool:
    """Server-side check (MCP server process) that a data query passed the app's execution boundary."""
    if not secret or not token or ":" not in token:
        return False
    plan_id, mac = token.rsplit(":", 1)
    exp = hmac.new(secret.encode(), _call_digest(plan_id, args), hashlib.sha256).hexdigest()
    return hmac.compare_digest(mac, exp)


# ---------------------------------------------------------------------------------------------------------------
# 5. What leaves the app
# ---------------------------------------------------------------------------------------------------------------
class ExportRejected(Exception):
    pass


def check_export(bundle: dict, session_id: str | None) -> None:
    """An export must come from a saved, approved run of this session."""
    problem = None
    if not bundle or not bundle.get("plan_id"):
        problem = "no approved run"
    elif bundle.get("plan_fingerprint") != bundle.get("brief_fingerprint"):
        problem = "results do not match the approved plan"
    elif session_id is not None and bundle.get("session_id") != session_id:
        problem = "results belong to another session"
    if problem:
        record("export", "export_blocked", "export_mismatch", blocked=True, tool_action_blocked=True,
               request_id=(bundle or {}).get("request_id"))
        raise ExportRejected(f"Download blocked: {problem}.")
