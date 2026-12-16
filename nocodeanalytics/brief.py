"""Typed report brief, deterministic date/channel resolution, clarification slots and the plain-English plan.

The brief is the scope a person approves: dataset, dataset-and-catalog version, report type, order period, stock
date, channels and the days-of-cover threshold. Report types, channels, coverage, joins and what stays out of scope
come from the active dataset's approved catalog (the `catalog` dict from get_reporting_catalog)."""
from __future__ import annotations

import calendar
import datetime as dt
import hashlib
import json
import re
from pydantic import BaseModel, Field

from . import config

MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}
MONTHS.update({m.lower(): i for i, m in enumerate(calendar.month_abbr) if m})


class ReportBrief(BaseModel):
    dataset_id: str = ""                     # the dataset configuration the plan was built on
    catalog_version: str = ""                # dataset@version#config-hash|ontology@version#catalog-hash
    report_type: str | None = None           # one of the dataset's enabled report types
    period_start: str | None = None          # order period, inclusive, YYYY-MM-DD
    period_end: str | None = None            # order period, exclusive, YYYY-MM-DD
    period_label: str | None = None
    pending_quarter: int | None = None       # quarter named without a year
    pending_month: int | None = None         # month named without a year
    relative_period: str | None = None       # e.g. "last month", unresolved
    as_of_date: str | None = None            # stock date (FactProductInventory.DateKey); default = last day of period
    channels: list[str] = Field(default_factory=list)   # empty = every approved channel
    cover_threshold_days: int | None = None  # stock_review: flag positive stock below this many days of cover
    analysis_requested: bool = False

    def fingerprint(self) -> str:
        return hashlib.sha256(json.dumps(self.model_dump(), sort_keys=True).encode()).hexdigest()[:12]

    # ---- derived ----
    def spec_name(self) -> str:
        return self.report_type or "stock_review"

    def drilldown_planned(self) -> bool:
        """The stock review plans one conditional follow-up (stock movements for negative-balance products) when the
        dataset approves the movement relation and metrics."""
        from . import reporting
        try:
            return bool(self.report_type and reporting.effective(self.dataset_id)["report_templates"]
                        .get(self.report_type, {}).get("followup_enabled"))
        except Exception:  # noqa: BLE001 - unknown or invalid dataset: no follow-up
            return False

    def needs_stock_date(self) -> bool:
        from . import reporting
        return reporting.uses_inventory(self.report_type)

    def period_days(self) -> int:
        return (dt.date.fromisoformat(self.period_end) - dt.date.fromisoformat(self.period_start)).days

    def period_last_day(self) -> str:
        return (dt.date.fromisoformat(self.period_end) - dt.timedelta(days=1)).isoformat()

    def channel_text(self, approved: list[str] | None = None) -> str:
        if self.channels:
            return " and ".join(self.channels)
        return " and ".join(approved) if approved else "all approved channels"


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
_AS_OF = re.compile(r"\b(?:as of|as at|stock on|snapshot (?:on|at|of)|stock at|balances? (?:on|at))\s+"
                    r"(?:(20\d{2}-\d{2}-\d{2})|" + _DAY_MONTH_YEAR + "|" + _MONTH_DAY_YEAR + ")", re.I)


def _cleared(**kw) -> dict:
    return {"pending_quarter": None, "pending_month": None, "relative_period": None, **kw}


def parse_as_of(text: str) -> str | None:
    """An explicit stock date ("as of 31 October 2013", "stock on 2013-10-31"). None if not given."""
    m = _AS_OF.search(text or "")
    if not m:
        return None
    iso, d1, mo1, y1, mo2, d2, y2 = m.groups()
    try:
        if iso:
            return dt.date.fromisoformat(iso).isoformat()
        if mo1 and mo1.lower() in MONTHS and y1:
            return dt.date(int(y1), MONTHS[mo1.lower()], int(d1)).isoformat()
        if mo2 and mo2.lower() in MONTHS and y2:
            return dt.date(int(y2), MONTHS[mo2.lower()], int(d2)).isoformat()
    except ValueError:
        return None
    return None


def parse_period(text: str, brief: ReportBrief) -> dict:
    """Updates to the brief's order-period fields from explicit date language. Unknown phrasing returns {}."""
    t = _AS_OF.sub(" ", (text or "").lower())   # a stock date is not the order period
    years = [int(y) for y in re.findall(r"\b(20\d{2})\b", t)]
    year = years[-1] if years else None

    iso = re.findall(r"\b(20\d{2}-\d{2}-\d{2})\b", t)
    if len(iso) >= 2:
        end = dt.date.fromisoformat(iso[1]) + dt.timedelta(days=1)
        return _cleared(period_start=iso[0], period_end=end.isoformat(), period_label=f"{iso[0]} to {iso[1]}")
    sep = r"\s*(?:-|–|to|through|thru|until|till)\s*"
    for pat, order in ((_DAY_MONTH_YEAR + sep + _DAY_MONTH_YEAR, "dmy"), (_MONTH_DAY_YEAR + sep + _MONTH_DAY_YEAR, "mdy")):
        m = re.search(pat, t)
        if not m:
            continue
        g = m.groups()
        d1, mo1, y1, d2, mo2, y2 = g if order == "dmy" else (g[1], g[0], g[2], g[4], g[3], g[5])
        if mo1 in MONTHS and mo2 in MONTHS:
            y2 = int(y2 or y1 or year or 0)
            y1 = int(y1 or y2)
            if y1 and y2:
                s = dt.date(y1, MONTHS[mo1], int(d1))
                last = dt.date(y2, MONTHS[mo2], int(d2))
                return _cleared(period_start=s.isoformat(), period_end=(last + dt.timedelta(days=1)).isoformat(),
                                period_label=f"{s:%-d %b %Y} – {last:%-d %b %Y}")

    rel = re.search(r"\b(last|this|previous|past|next)\s+(quarter|month|year|week)\b", t)
    q = re.search(r"\b(?:q([1-4])|(first|second|third|fourth)\s+quarter)\b", t)
    qn = None
    if q:
        qn = int(q.group(1)) if q.group(1) else ["first", "second", "third", "fourth"].index(q.group(2)) + 1
    mon = None
    for name, idx in MONTHS.items():
        if name == "may":  # "may" is also a verb: require "May 2013" or "in May"
            hit = re.search(r"\bmay\s+20\d{2}\b|\bin\s+may\b", t)
        else:
            hit = re.search(rf"\b{name}\b", t)
        if hit:
            mon = idx
            break

    if qn:
        if year:
            s, e, label = _quarter_range(year, qn)
            return _cleared(period_start=s, period_end=e, period_label=label)
        return {"pending_quarter": qn, "pending_month": None, "period_start": None, "period_end": None,
                "period_label": None, "relative_period": None}
    if mon:
        if year:
            s, e, label = _month_range(year, mon)
            return _cleared(period_start=s, period_end=e, period_label=label)
        return {"pending_month": mon, "pending_quarter": None, "period_start": None, "period_end": None,
                "period_label": None, "relative_period": None}
    if rel:
        return {"relative_period": rel.group(0), "period_start": None, "period_end": None, "period_label": None}
    if year and (brief.pending_quarter or brief.pending_month):
        if brief.pending_quarter:
            s, e, label = _quarter_range(year, brief.pending_quarter)
        else:
            s, e, label = _month_range(year, brief.pending_month)
        return _cleared(period_start=s, period_end=e, period_label=label)
    return {}


def mentioned_channels(text: str, aliases: dict[str, list[str]]) -> list[str]:
    t = (text or "").lower()
    return [ch for ch, al in aliases.items() if any(re.search(rf"\b{re.escape(a)}\b", t) for a in [ch.lower(), *al])]


def parse_channels(text: str, aliases: dict[str, list[str]], approved: list[str]) -> list[str] | None:
    """Channels named as a filter ("internet only", "just reseller sales"), from the dataset's channel vocabulary.
    None = no channel filter mentioned. May name a channel the dataset does not approve: the caller rejects it."""
    t = (text or "").lower()
    named = mentioned_channels(t, aliases)
    if re.search(r"\b(both|all) (sales )?channels\b|\bcombine(d)? (both|the two|all)\b", t) or \
            (len(named) > 1 and re.search(r"\b(and|plus|\+)\b", t) and set(named) <= set(approved)
             and not re.search(r"\b(only|just)\b", t)):
        return []
    if not re.search(r"\b(only|just|excluding|exclude|without)\b|\b(channel|sales) only\b", t):
        return None
    if re.search(r"\b(excluding|exclude|without)\b", t) and len(named) == 1:
        return [c for c in approved if c not in named]
    return named or None


THRESHOLD = re.compile(r"\b(\d{1,3})\s*-?\s*(?:days?|d)\b(?:\s*(?:of)?\s*(?:stock\s*)?cover)?", re.I)


def parse_threshold(text: str, answering: bool = False) -> int | None:
    """A days-of-cover threshold ("14 days", "a 14-day threshold"); a bare number only when answering that question."""
    t = text or ""
    m = THRESHOLD.search(t)
    about_cover = answering or re.search(r"\b(cover|threshold|flag\w*|below|under|less than|fewer than)\b", t, re.I)
    if m and about_cover and 1 <= int(m.group(1)) <= 365:
        return int(m.group(1))
    if answering:
        m = re.fullmatch(r"\s*(?:use\s+|make it\s+)?(\d{1,3})\s*[.!]?\s*", t, re.I)
        if m and 1 <= int(m.group(1)) <= 365:
            return int(m.group(1))
    return None


# ---------- clarification ----------

THRESHOLD_QUESTION_KEY = "days of stock cover"
REPORT_TYPE_QUESTION_KEY = "Which report"


def sales_span(cov: dict, channels: list[str] | None = None) -> tuple[str, str]:
    """The order dates recorded in every selected (approved) channel."""
    orders = cov["orders"]
    chs = [c for c in (channels or list(orders)) if c in orders] or list(orders)
    return max(orders[c]["from"] for c in chs), min(orders[c]["to"] for c in chs)


def open_questions(brief: ReportBrief, catalog: dict) -> list[str]:
    qs = []
    lo, hi = sales_span(catalog["coverage"], brief.channels)
    span = f"{lo} to {hi}"
    types = catalog.get("report_types", {})
    if not brief.report_type:
        opts = " or ".join(f"**{k.replace('_', ' ')}** ({v[0].lower() + v[1:].rstrip('.')})" for k, v in types.items())
        qs.append(f"{REPORT_TYPE_QUESTION_KEY} would you like? {opts}.")
    if not brief.period_start:
        stock = brief.needs_stock_date() if brief.report_type else bool(catalog["coverage"].get("inventory"))
        what = "order period" + (" (the stock date defaults to its last day)" if stock else "")
        if brief.pending_quarter:
            qs.append(f"Which year do you mean for Q{brief.pending_quarter}? Orders are recorded "
                      f"from {span}.")
        elif brief.pending_month:
            qs.append(f"Which year do you mean for {calendar.month_name[brief.pending_month]}? Orders are recorded "
                      f"from {span}.")
        elif brief.relative_period:
            qs.append(f"These are historical data (orders recorded {span}), so “{brief.relative_period}” "
                      f"can't be resolved from today's date. Which {what} should I use?")
        else:
            qs.append(f"Which {what} should I use? Orders are recorded from {span}.")
    if brief.needs_stock_date() and not brief.cover_threshold_days:
        qs.append(f"Below how many **{THRESHOLD_QUESTION_KEY}** should a product with positive stock be flagged? "
                  f"Cover is estimated from the observed sales pace in the order period (units ordered ÷ days in the "
                  f"period). 14 days is a common choice.")
    return qs


# ---------- plan ----------

def plan_markdown(brief: ReportBrief, cov_warnings: list[str], catalog: dict) -> str:
    last = brief.period_last_day()
    chans = catalog.get("channels", [])
    joins = {j["id"]: j["meaning"] for j in catalog.get("joins", {}).get("approved", [])}
    lines = [f"**Dataset:** {catalog['dataset']['label']} · version `{brief.catalog_version}`.",
             f"**Order period:** orders dated {brief.period_start} to {last} ({brief.period_label}, "
             f"{brief.period_days()} days), by order date."]
    if brief.channels:
        lines.append(f"**Channels:** {brief.channel_text()} only.")
    elif len(chans) > 1:
        lines.append(f"**Channels:** {' and '.join(chans)} order lines combined with UNION ALL, each labelled with "
                     f"its channel.")
    else:
        lines.append(f"**Channels:** {' and '.join(chans)} (the only channel this dataset approves).")
    used = [m for jid, m in joins.items() if jid.endswith("_DimProduct") and
            (brief.needs_stock_date() or "Inventory" not in jid)]
    if brief.report_type == "stock_review":
        lines += [
            f"**Stock date:** the inventory snapshot on {brief.as_of_date} (one UnitsBalance per product).",
            "**Joins (approved in this dataset):** " + "; ".join(used) + ". Sales are aggregated by product before "
            "the stock join, so no order line is counted twice.",
            f"**Measures:** units ordered ({', '.join(chans)}, total), sales orders per product, closing "
            "UnitsBalance.",
            f"**Days of cover** = positive closing UnitsBalance ÷ (units ordered ÷ {brief.period_days()} days).",
            f"**Flags:** positive stock below **{brief.cover_threshold_days} days** of cover; **zero** stock and "
            f"**negative** balances flagged separately (no cover figure); products with orders but no stock record "
            f"reported as unknown inventory.",
        ]
        if brief.drilldown_planned():
            lines.append(
                f"**Conditional follow-up (at most one):** if at least {config.FOLLOWUP_MIN_NEGATIVE} product has a "
                f"negative balance, I'll pull its daily stock movements (units in, units out, lowest and highest "
                f"balance) from {brief.period_start} to {brief.as_of_date}, for up to {config.FOLLOWUP_MAX_PRODUCTS} "
                f"such products. Otherwise I'll say so and stop.")
        lines.append("**Downloads:** the PDF report; a ZIP with the full product stock review (all products, "
                     "unfiltered), a clearly labelled FILTERED list of products to review, and any follow-up movements.")
    elif brief.report_type == "gross_margin":
        cur = catalog["metrics"]["gross_margin_pct"]["currency_filter"]
        lines += [
            f"**Currency:** {cur['currency']} sales only (CurrencyKey = {cur['value']}, as confirmed by the data owner). "
            f"Order lines in other currencies are excluded, not converted.",
            "**Joins (approved in this dataset):** " + "; ".join(used) + ".",
            f"**Measure:** Gross margin % = 100 × (SUM(SalesAmount) − SUM(TotalProductCost)) ÷ SUM(SalesAmount) per "
            f"product, over {cur['currency']} order lines. Products whose {cur['currency']} sales total is zero or "
            f"negative are excluded. TotalProductCost is the recorded product cost only, not all business expenses.",
            "**Ranking:** products with their names, by gross margin %, highest first.",
            "**Downloads:** the PDF report and the ranked product table exactly as shown (CSV).",
        ]
    else:
        lines += [
            "**Joins (approved in this dataset):** " + "; ".join(used) + ".",
            f"**Measures:** units ordered ({', '.join(chans)}, total), sales orders and order lines by product.",
            "**Downloads:** the PDF report and the product table exactly as shown (CSV).",
        ]
    outside = catalog.get("joins", {}).get("outside_scope", [])
    unapproved = sorted({v["topic"] for v in catalog.get("unsupported", {}).values() if v.get("kind") == "metric"})
    lines.append("**Out of scope:** " + (f"{', '.join(outside)} stay outside the query (their joins need a separate "
                                          f"dataset approval). " if outside else "") +
                 (f"Not approved in this dataset: {', '.join(unapproved)}." if unapproved else ""))
    if cov_warnings:
        lines.append("**Data coverage notes:** " + " ".join(cov_warnings))
    lines.append("_Nothing has been queried yet. Click **Run report** to approve, or type a change to revise._")
    return "\n".join(lines)
