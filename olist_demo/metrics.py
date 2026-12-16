"""Python owns metric arithmetic: rates from counts, explicit zero-denominator handling, and the follow-up rule."""
from __future__ import annotations

import pandas as pd

from . import config


def rate(num, den) -> float | None:
    return None if not den else num / den


def add_rates(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    if {"signups_60d", "qualified_leads"} <= set(out.columns):
        out["signup_rate"] = [rate(n, d) for n, d in zip(out.signups_60d, out.qualified_leads)]
    if {"activated_sellers", "signed_sellers"} <= set(out.columns):
        out["activation_rate"] = [rate(n, d) for n, d in zip(out.activated_sellers, out.signed_sellers)]
    return out


def totals(df: pd.DataFrame) -> dict:
    t = {c: int(df[c].sum()) for c in ("qualified_leads", "signups_60d", "signed_sellers", "activated_sellers")
         if c in df.columns}
    if "signups_60d" in t:
        t["signup_rate"] = rate(t["signups_60d"], t["qualified_leads"])
    if "activated_sellers" in t:
        t["activation_rate"] = rate(t["activated_sellers"], t["signed_sellers"])
    return t


def fmt_rate(r: float | None, num=None, den=None) -> str:
    if r is None:
        return f"n/a (0 in denominator)"
    s = f"{r * 100:.1f}%"
    return f"{s} ({num}/{den})" if num is not None else s


def followup_rule_text() -> str:
    return (f"Candidate channels: not 'unknown', at least {config.DRILL_MIN_SIGNED_SELLERS} signed sellers. Trigger if the "
            f"lowest candidate activation rate is at least {config.DRILL_MIN_GAP_PTS:g} percentage points below the "
            f"overall activation rate of the channels in scope.")


def decide_followup(df: pd.DataFrame) -> dict:
    """Apply the pre-approved drill-down rule to the actual first-query result."""
    rule = followup_rule_text()
    if len(df) < 2:
        return {"triggered": False, "rule": rule,
                "reason": "Only one channel is in scope, so there is no other channel to compare its activation rate "
                          "with. No follow-up query was run."}
    t = totals(df)
    overall = t.get("activation_rate")
    if overall is None:
        return {"triggered": False, "rule": rule, "reason": "No signed sellers in scope; no follow-up query was run."}
    cand = df[(df.lead_source != "unknown") & (df.signed_sellers >= config.DRILL_MIN_SIGNED_SELLERS)].copy()
    if cand.empty:
        return {"triggered": False, "rule": rule, "overall_rate": overall,
                "reason": f"No channel has at least {config.DRILL_MIN_SIGNED_SELLERS} signed sellers; samples are too "
                          f"small to compare. No follow-up query was run."}
    cand["gap_pts"] = (overall - cand.activation_rate) * 100
    low = cand.sort_values(["activation_rate", "signed_sellers"], ascending=[True, False]).iloc[0]
    info = {"rule": rule, "overall_rate": overall, "candidate": low.lead_source,
            "candidate_rate": float(low.activation_rate), "candidate_signed": int(low.signed_sellers),
            "candidate_activated": int(low.activated_sellers), "gap_pts": float(low.gap_pts),
            "candidates_considered": cand.lead_source.tolist()}
    if low.gap_pts >= config.DRILL_MIN_GAP_PTS:
        info.update(triggered=True, reason=(
            f"{low.lead_source} has {int(low.signed_sellers)} signed sellers and an activation rate of "
            f"{low.activation_rate * 100:.1f}% vs {overall * 100:.1f}% overall ({low.gap_pts:.1f} points lower), "
            f"so its signed sellers were broken down by business segment."))
    else:
        info.update(triggered=False, reason=(
            f"The lowest qualifying channel ({low.lead_source}, {low.activation_rate * 100:.1f}%) is only "
            f"{low.gap_pts:.1f} points below the overall {overall * 100:.1f}%, under the "
            f"{config.DRILL_MIN_GAP_PTS:g}-point threshold. No follow-up query was run."))
    return info
