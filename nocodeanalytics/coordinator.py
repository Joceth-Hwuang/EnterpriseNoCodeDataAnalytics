"""Coordinator agent: turns chat turns into a typed ReportBrief, asks clarifying questions, and decides the plan.

Dates and source names are resolved deterministically against the catalog; the model interprets intent, metric
choice, export scope and follow-up requests. Keyword backstops guard the demo against small-model misses.
"""
from __future__ import annotations

import re

from . import config, llm
from .brief import ReportBrief, open_questions, parse_period, parse_sources

SCHEMA = {
    "type": "object",
    "properties": {
        "request_type": {"type": "string", "enum": ["new_request", "revise_current", "answer_to_questions",
                                                     "out_of_scope", "other"]},
        "wants_signup_rate": {"type": "boolean"},
        "wants_activation_rate": {"type": "boolean"},
        "wants_lead_counts_only": {"type": "boolean"},
        "vague_success_term": {"type": "boolean"},
        "download_filter_requested": {"type": "boolean"},
        "detail_extract_answer": {"type": "string",
                                  "enum": ["activated_sellers", "all_signed_sellers", "none", "not_mentioned"]},
        "analysis_requested": {"type": "boolean"},
        "out_of_scope_reason": {"type": "string"},
    },
    "required": ["request_type", "wants_signup_rate", "wants_activation_rate", "wants_lead_counts_only",
                 "vague_success_term", "download_filter_requested", "detail_extract_answer", "analysis_requested",
                 "out_of_scope_reason"],
}

SYSTEM = """You are the coordinator of an Olist seller-funnel reporting assistant. Classify the user's latest message.
Supported topics: marketing qualified leads, lead sources/channels, signups (lead won within 60 days), signed sellers,
seller activation (first delivered order within 30 days of signing), seller business segments.
Not supported: profit, ROI, marketing spend/cost, customers, product reviews, delivery performance, anything unrelated.

Fields:
- request_type: new_request = a fresh, self-contained report request; revise_current = changes to the current request
  (e.g. "actually make it April", "same thing but ..."); answer_to_questions = replies to the assistant's open questions;
  out_of_scope = asks for unsupported metrics/topics; other = greetings or chit-chat.
- wants_signup_rate / wants_activation_rate: true only if the user asks for that metric in THIS message, or answers
  "both"/the specific one to a question about how to judge channels. "first sale", "activation", "started selling" = activation.
  "signup", "signed", "won" = signup. "both" = both true.
- wants_lead_counts_only: true if the user only wants counts of qualified leads (no rates).
- vague_success_term: true if they judge performance with an undefined term ("did well", "best", "winners", "conversion")
  and do not say which metric in this message.
- download_filter_requested: true if they ask to exclude some rows from the download/export (e.g. "leave the duds out").
- detail_extract_answer: activated_sellers if they want a detail file of only activated sellers (including a "yes" to that
  question); all_signed_sellers if they want all signed sellers listed; none if they decline a detail file; otherwise not_mentioned.
- analysis_requested: true if they ask you to flag/investigate/follow up on anything.
- out_of_scope_reason: short reason when out_of_scope, else "".
Reply with JSON only."""

VAGUE = re.compile(r"did (well|good|best)|perform(ed|ing)? (best|well)|winners?|best channels?|who .*well|conversion", re.I)
DUDS = re.compile(r"\b(duds?|losers?|leave .* out|exclude|drop|without the)\b", re.I)
DOWNLOAD = re.compile(r"\b(download|export|csv|file|extract|spreadsheet)\b", re.I)
ANALYSIS = re.compile(r"\b(flag|follow[ -]?up|investigate|dig into|anything (we|i) should|why)\b", re.I)
OUT_OF_SCOPE = re.compile(r"\b(profit|profitab|roi|return on|margin|marketing spend|ad spend|cost per|cac)\b", re.I)
SAME = re.compile(r"\bsame (thing|as before|again)\b", re.I)

SUPPORTED_TEXT = ("I can report on the Olist seller funnel: **qualified leads**, **60-day signup rate**, **signed sellers** "
                  "and **30-day seller activation rate** (first delivered order), by lead source, for a chosen first-contact "
                  "period, with one optional seller business-segment drill-down. Profitability and return on marketing "
                  "spend aren't available because the data have no cost information.")


def interpret(message: str, brief: ReportBrief, pending: list[str]) -> dict:
    ctx = []
    if pending:
        ctx.append("Assistant's open questions:\n" + "\n".join(f"{i+1}. {q}" for i, q in enumerate(pending)))
    if brief.cohort_start or brief.metrics:
        ctx.append(f"Current request: period={brief.period_label}, sources={brief.sources or 'all'}, "
                   f"metrics={brief.metrics}, detail_extract={brief.detail_extract}")
    user = ("\n\n".join(ctx) + "\n\n" if ctx else "") + f"User message: {message}"
    try:
        out = llm.chat_json(config.COORDINATOR_MODEL, SYSTEM, user, SCHEMA, num_predict=300, role="coordinator")
    except Exception as e:  # noqa: BLE001
        out = {"_error": str(e)}
    return out


def update_brief(message: str, brief: ReportBrief, pending: list[str], catalog: dict) -> tuple[ReportBrief, dict]:
    """Apply one user turn to the brief. Returns (new_brief, interpretation)."""
    it = interpret(message, brief, pending)
    rtype = it.get("request_type", "other")
    period = parse_period(message, brief)
    srcs = parse_sources(message, catalog["supported_filters"]["sources"])

    # A self-contained new request (with its own period) starts a fresh brief; corrections carry forward.
    if rtype == "new_request" and not SAME.search(message) and (brief.cohort_start or brief.metrics) and not pending:
        if period.get("cohort_start") or period.get("pending_quarter") or period.get("pending_month"):
            brief = ReportBrief()
            it["_new_request"] = True  # a different investigation: new request ID and fresh approval
    b = brief.model_copy(deep=True)
    b.unsupported_reason = None

    if rtype == "out_of_scope" or OUT_OF_SCOPE.search(message):
        b.unsupported_reason = it.get("out_of_scope_reason") or "requested metric is not in the reporting catalog"
        return b, it

    b = b.model_copy(update=period)
    if srcs is not None:
        b.sources = srcs

    lead_only = it.get("wants_lead_counts_only") or (
        re.search(r"\bcount (qualified )?leads\b", message, re.I) and not re.search(r"rate|signup|activat", message, re.I))
    explicit_signup = bool(re.search(r"\bsign ?ups?\b|signup rate|signed up|\bsigned\b", message, re.I))
    explicit_activation = bool(re.search(r"activat|first sale|started selling", message, re.I))
    answering_metric = any("did well" in q for q in pending)
    # Trust the model's metric reading only when the user named a metric or is answering the metric question;
    # vague words like "did well"/"conversion" otherwise need clarification.
    trust = answering_metric or explicit_signup or explicit_activation
    signup = explicit_signup or (trust and bool(it.get("wants_signup_rate")))
    activation = explicit_activation or (trust and bool(it.get("wants_activation_rate")))
    if answering_metric and re.search(r"\bboth\b", message, re.I):
        signup = activation = True
    vague = (bool(it.get("vague_success_term")) or bool(VAGUE.search(message))) and not (signup or activation)

    if lead_only and not (signup or activation):
        b.metrics, b.success_ambiguous = ["qualified_leads"], False
    elif signup or activation:
        b.metrics = ["qualified_leads"] + (["signup_rate"] if signup else []) + (["activation_rate"] if activation else [])
        b.success_ambiguous = False
    elif vague:
        b.success_ambiguous = True

    ans = it.get("detail_extract_answer", "not_mentioned")
    asked_detail = b.detail_extract == "ask"
    if not asked_detail and not re.search(r"seller|detail", message, re.I):
        ans = "not_mentioned"  # ignore model guesses about a detail file nobody mentioned
    if asked_detail and re.search(r"\b(only )?activated sellers?\b|\byes\b", message, re.I) and ans == "not_mentioned":
        ans = "activated_sellers"
    if ans in ("activated_sellers", "all_signed_sellers") or (ans == "none" and asked_detail):
        b.detail_extract = ans
    elif (it.get("download_filter_requested") or DUDS.search(message)) and DOWNLOAD.search(message) or (
            DUDS.search(message) and re.search(r"download", message, re.I)):
        b.detail_extract = "ask"

    if it.get("analysis_requested") or ANALYSIS.search(message):
        b.analysis_requested = True
    if re.search(r"\bcsv\b", message, re.I) and b.metrics == ["qualified_leads"]:
        b.output_intent = "extract"
    return b, it


def respond(brief: ReportBrief, catalog: dict) -> tuple[str, str, list[str]]:
    """Decide the next step. Returns (status, assistant_text, open_questions)."""
    if brief.unsupported_reason:
        return "unsupported", f"That's outside what these data support ({brief.unsupported_reason}). {SUPPORTED_TEXT}", []
    if brief.sources:
        valid = set(catalog["supported_filters"]["sources"])
        bad = [s for s in brief.sources if s not in valid]
        if bad:
            return "clarify", f"I don't recognise the source(s) {bad}. Available: {sorted(valid)}.", []
    qs = open_questions(brief, catalog["coverage"])
    if qs:
        intro = "Before I build this I need to pin down " + ("one thing:" if len(qs) == 1 else f"{len(qs)} things:")
        return "clarify", intro + "\n\n" + "\n".join(f"{i+1}. {q}" for i, q in enumerate(qs)), qs
    return "plan", "", []
