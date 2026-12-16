"""Typed report brief, deterministic date/source resolution, clarification slots and the plain-English plan."""
from __future__ import annotations

import calendar
import datetime as dt
import hashlib
import json
import re
from typing import Literal

from pydantic import BaseModel, Field

from . import config

Metric = Literal["qualified_leads", "signup_rate", "activation_rate"]
MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}
MONTHS.update({m.lower(): i for i, m in enumerate(calendar.month_abbr) if m})


class ReportBrief(BaseModel):
    dataset: Literal["olist_seller_funnel"] = "olist_seller_funnel"   # the only approved dataset in this demo
    cohort_start: str | None = None          # inclusive, YYYY-MM-DD
    cohort_end: str | None = None            # exclusive, YYYY-MM-DD
    period_label: str | None = None
    pending_quarter: int | None = None       # quarter named without a year
    pending_month: int | None = None         # month named without a year
    relative_period: str | None = None       # e.g. "last quarter", unresolved
    sources: list[str] = Field(default_factory=list)   # empty = all sources
    grouping: Literal["lead_source"] = "lead_source"
    metrics: list[Metric] = Field(default_factory=list)
    success_ambiguous: bool = False          # e.g. "did well" with no definition
    detail_extract: Literal["none", "activated_sellers", "all_signed_sellers", "ask"] = "none"
    analysis_requested: bool = False
    output_intent: Literal["report", "extract"] = "report"

    def fingerprint(self) -> str:
        return hashlib.sha256(json.dumps(self.model_dump(), sort_keys=True).encode()).hexdigest()[:12]

    # ---- derived ----
    def spec_name(self) -> str:
        return "by_source_funnel" if set(self.metrics) & {"signup_rate", "activation_rate"} else "by_source_leads"

    def drilldown_planned(self) -> bool:
        return self.analysis_requested and "activation_rate" in self.metrics


# ---------- deterministic parsing ----------

def _iso(y, m, d) -> str:
    return dt.date(y, m, d).isoformat()


def _month_range(y: int, m: int) -> tuple[str, str, str]:
    end = dt.date(y + (m == 12), m % 12 + 1, 1)
    return _iso(y, m, 1), end.isoformat(), f"{calendar.month_name[m]} {y}"


def _quarter_range(y: int, q: int) -> tuple[str, str, str]:
    s = dt.date(y, 3 * (q - 1) + 1, 1)
    e = dt.date(y + (q == 4), (3 * q) % 12 + 1, 1)
    return s.isoformat(), e.isoformat(), f"Q{q} {y}"


_DAY_MONTH_YEAR = r"(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]+)(?:\s+(\d{4}))?"
_MONTH_DAY_YEAR = r"([A-Za-z]+)\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?"


def parse_period(text: str, brief: ReportBrief) -> dict:
    """Return updates to the brief's period fields from explicit date language. Unknown phrasing returns {}."""
    t = text.lower()
    years = [int(y) for y in re.findall(r"\b(20\d{2})\b", t)]
    year = years[-1] if years else None

    # explicit range: "1 January through 31 March 2018" / "January 1 to March 31, 2018" / ISO dates
    iso = re.findall(r"\b(20\d{2}-\d{2}-\d{2})\b", t)
    if len(iso) >= 2:
        end = dt.date.fromisoformat(iso[1]) + dt.timedelta(days=1)
        return {"cohort_start": iso[0], "cohort_end": end.isoformat(), "period_label": f"{iso[0]} to {iso[1]}",
                "pending_quarter": None, "pending_month": None, "relative_period": None}
    sep = r"\s*(?:-|–|to|through|thru|until|till)\s*"
    for pat, order in ((_DAY_MONTH_YEAR + sep + _DAY_MONTH_YEAR, "dmy"), (_MONTH_DAY_YEAR + sep + _MONTH_DAY_YEAR, "mdy")):
        m = re.search(pat, t)
        if not m:
            continue
        g = m.groups()
        if order == "dmy":
            d1, mo1, y1, d2, mo2, y2 = g
        else:
            mo1, d1, y1, mo2, d2, y2 = g
        if mo1 in MONTHS and mo2 in MONTHS:
            y2 = int(y2 or y1 or year or 0)
            y1 = int(y1 or y2)
            if y1 and y2:
                s = dt.date(y1, MONTHS[mo1], int(d1))
                last = dt.date(y2, MONTHS[mo2], int(d2))
                return {"cohort_start": s.isoformat(), "cohort_end": (last + dt.timedelta(days=1)).isoformat(),
                        "period_label": f"{s:%-d %b %Y} – {last:%-d %b %Y}",
                        "pending_quarter": None, "pending_month": None, "relative_period": None}

    rel = re.search(r"\b(last|this|previous|past|next)\s+(quarter|month|year|week)\b", t)
    q = re.search(r"\b(?:q([1-4])|(first|second|third|fourth)\s+quarter)\b", t)
    qn = None
    if q:
        qn = int(q.group(1)) if q.group(1) else ["first", "second", "third", "fourth"].index(q.group(2)) + 1
    mon = None
    for name, idx in MONTHS.items():
        if name == "may":  # "may" is also a verb: require "May 2018" or "in May"
            hit = re.search(r"\bmay\s+20\d{2}\b|\bin\s+may\b", t)
        else:
            hit = re.search(rf"\b{name}\b", t)
        if hit:
            mon = idx
            break

    if qn:
        if year:
            s, e, label = _quarter_range(year, qn)
            return {"cohort_start": s, "cohort_end": e, "period_label": label,
                    "pending_quarter": None, "pending_month": None, "relative_period": None}
        return {"pending_quarter": qn, "pending_month": None, "cohort_start": None, "cohort_end": None,
                "period_label": None, "relative_period": None}
    if mon:
        if year:
            s, e, label = _month_range(year, mon)
            return {"cohort_start": s, "cohort_end": e, "period_label": label,
                    "pending_quarter": None, "pending_month": None, "relative_period": None}
        return {"pending_month": mon, "pending_quarter": None, "cohort_start": None, "cohort_end": None,
                "period_label": None, "relative_period": None}
    if rel:
        return {"relative_period": rel.group(0), "cohort_start": None, "cohort_end": None, "period_label": None}
    if year and (brief.pending_quarter or brief.pending_month):
        if brief.pending_quarter:
            s, e, label = _quarter_range(year, brief.pending_quarter)
        else:
            s, e, label = _month_range(year, brief.pending_month)
        return {"cohort_start": s, "cohort_end": e, "period_label": label,
                "pending_quarter": None, "pending_month": None, "relative_period": None}
    return {}


SOURCE_ALIASES = {
    "paid_search": ["paid search", "paid_search", "ppc", "sem", "google ads", "adwords"],
    "organic_search": ["organic search", "organic_search", "organic", "seo"],
    "social": ["social", "social media"],
    "direct_traffic": ["direct traffic", "direct_traffic", "direct"],
    "email": ["email", "e-mail"],
    "referral": ["referral", "referrals"],
    "display": ["display"],
    "other_publicities": ["other publicities", "other_publicities", "publicities"],
    "unknown": ["unknown source", "unknown origin"],
}


def parse_sources(text: str, valid: list[str]) -> list[str] | None:
    """Sources named as a filter ('just paid search', 'only social'). None = no source filter mentioned."""
    t = text.lower()
    if re.search(r"\b(all|every|each)\s+(channels?|sources?)\b|\bby (channel|source|lead source)\b", t) and not re.search(
            r"\b(just|only)\b", t):
        found_filter = False
    else:
        found_filter = True
    hits = []
    for src, aliases in SOURCE_ALIASES.items():
        if src in valid and any(re.search(rf"\b{re.escape(a)}\b", t) for a in aliases):
            hits.append(src)
    # Any other source value in the loaded data matches by name ("trade_show" or "trade show").
    for src in valid:
        if src not in hits and src not in SOURCE_ALIASES and any(
                re.search(rf"\b{re.escape(n)}\b", t) for n in {src.lower(), src.lower().replace("_", " ")}):
            hits.append(src)
    if hits and found_filter:
        return hits
    if re.search(r"\b(all|every)\s+(channels?|sources?)\b", t):
        return []
    return None


# ---------- clarification ----------

def complete_quarter_years(q: int, cov: dict) -> list[int]:
    """Years whose whole quarter q lies inside the loaded lead data."""
    lo = dt.date.fromisoformat(cov["lead_first_contact_min"])
    hi = dt.date.fromisoformat(cov["lead_first_contact_max"])
    out = []
    for y in range(lo.year, hi.year + 1):
        s, e, _ = _quarter_range(y, q)
        if dt.date.fromisoformat(s) >= lo and dt.date.fromisoformat(e) - dt.timedelta(days=1) <= hi:
            out.append(y)
    return out


def open_questions(brief: ReportBrief, cov: dict) -> list[str]:
    qs = []
    span = f"{cov['lead_first_contact_min']} to {cov['lead_first_contact_max']}"
    if not brief.cohort_start:
        if brief.pending_quarter:
            q = brief.pending_quarter
            full = complete_quarter_years(q, cov)
            hint = ""
            if len(full) == 1:
                hint = f", so Q{q} {full[0]} is the only complete Q{q}"
            elif full:
                hint = f"; complete Q{q}s: {', '.join(map(str, full))}"
            qs.append(f"Which year do you mean for Q{q}? Lead first contacts in this dataset run from {span}{hint}.")
        elif brief.pending_month:
            qs.append(f"Which year do you mean for {calendar.month_name[brief.pending_month]}? Data cover {span}.")
        elif brief.relative_period:
            qs.append(f"These are historical data (first contacts {span}), so “{brief.relative_period}” can't be "
                      f"resolved from today's date. Which period should the lead cohort cover?")
        else:
            qs.append(f"Which period should the lead cohort cover (by first-contact date)? Data cover {span}.")
    if brief.success_ambiguous or not brief.metrics:
        qs.append("How should I judge which channels did well? Options: **signup rate** (leads that signed within 60 days "
                  "of first contact), **activation rate** (signed sellers whose first delivered order was placed within "
                  "30 days of signing), or **both**.")
    if brief.detail_extract == "ask":
        qs.append("For “leave the duds out” of the download: shall I add a separate seller detail file listing only "
                  "**activated sellers**? The charts and rate tables will still count every lead and signed seller in "
                  "their denominators, and their data files stay unfiltered.")
    return qs


# ---------- plan ----------

def plan_markdown(brief: ReportBrief, cov_warnings: list[str]) -> str:
    end_incl = (dt.date.fromisoformat(brief.cohort_end) - dt.timedelta(days=1)).isoformat()
    src = ", ".join(brief.sources) if brief.sources else "all lead sources (each shown separately, including 'unknown')"
    lines = [
        "**Dataset:** Olist seller funnel (Kaggle marketing-funnel leads and deals, with seller orders).",
        f"**Cohort:** qualified leads first contacted {brief.cohort_start} to {end_incl} ({brief.period_label}).",
        f"**Sources:** {src}. Seller attribution is done across the whole cohort before any source filter.",
        "**Grouping:** by lead source (channel), ranked.",
        "**Metrics:**",
        "- Qualified leads: distinct leads in the cohort.",
    ]
    if "signup_rate" in brief.metrics:
        lines.append("- Signup rate = leads with a recorded win within 0–60 days of first contact ÷ all qualified leads.")
    if "activation_rate" in brief.metrics:
        lines.append("- Activation rate = signed sellers whose first delivered order was placed within 30 days of signing "
                     "÷ all signed sellers (sellers with no observed order stay in the denominator).")
    lines.append("Counts are shown next to every rate.")
    exports = ["the PDF report", "the chart data tables exactly as used (unfiltered)"]
    if brief.detail_extract == "activated_sellers":
        exports.append("a separate, clearly labelled detail file listing **only activated sellers**")
    elif brief.detail_extract == "all_signed_sellers":
        exports.append("a separate seller detail file listing all signed sellers")
    lines.append("**Downloads:** " + "; ".join(exports) + ".")
    if brief.drilldown_planned():
        lines.append(
            f"**Conditional follow-up (at most one):** after the first results, if a channel other than 'unknown' with at "
            f"least {config.DRILL_MIN_SIGNED_SELLERS} signed sellers has an activation rate at least "
            f"{config.DRILL_MIN_GAP_PTS:g} percentage points below the overall rate of the channels in scope, I will break "
            f"the lowest such channel's signed sellers down by business segment. If no channel meets this, I will say so "
            f"and stop.")
    elif brief.analysis_requested:
        lines.append("**Follow-up:** you asked for things to follow up on; I'll flag observations from the results. "
                     "A segment drill-down needs the activation metric, so none is planned.")
    if cov_warnings:
        lines.append("**Data coverage notes:** " + " ".join(cov_warnings))
    lines.append("_Nothing has been queried yet. Click **Run report** to approve, or type a change to revise._")
    return "\n".join(lines)
