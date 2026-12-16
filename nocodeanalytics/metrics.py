"""Python owns metric arithmetic: sales pace, days of cover, the review flags and the follow-up rule.

Exception policy follows the catalog's days_of_stock_cover metric: a missing snapshot is unknown inventory, zero is
zero recorded stock, negative is a stock reconciliation exception, and no positive orders is no demand basis. None
of those get a cover figure."""
from __future__ import annotations

import re

import pandas as pd

from . import config

STATUS_ORDER = ["negative_balance", "zero_stock", "below_threshold", "no_stock_record", "covered",
                "no_positive_orders"]
STATUS_LABELS = {
    "negative_balance": "Negative balance (stock reconciliation exception)",
    "zero_stock": "Zero recorded stock",
    "below_threshold": "Positive stock below the cover threshold",
    "no_stock_record": "No stock record on the stock date (unknown inventory)",
    "covered": "Positive stock at or above the cover threshold",
    "no_positive_orders": "No positive orders in the period (no demand basis)",
}
REVIEW = {"negative_balance", "zero_stock", "below_threshold", "no_stock_record"}


def classify(df: pd.DataFrame, period_days: int, threshold: int) -> pd.DataFrame:
    """Add avg_daily_units, days_of_cover, review_status and review_flag to the stock review rows."""
    out = df.copy()
    units = pd.to_numeric(out["units_ordered"], errors="coerce")
    bal = pd.to_numeric(out["UnitsBalance"], errors="coerce")
    out["avg_daily_units"] = (units / period_days).where(units > 0)
    out["days_of_cover"] = (bal / out["avg_daily_units"]).where((bal > 0) & (units > 0))
    status = []
    for u, b, c in zip(units, bal, out["days_of_cover"]):
        if pd.isna(u) or u <= 0:
            status.append("no_positive_orders")
        elif pd.isna(b):
            status.append("no_stock_record")
        elif b < 0:
            status.append("negative_balance")
        elif b == 0:
            status.append("zero_stock")
        elif c < threshold:
            status.append("below_threshold")
        else:
            status.append("covered")
    out["review_status"] = status
    out["review_flag"] = out["review_status"].isin(REVIEW)
    out["avg_daily_units"] = out["avg_daily_units"].round(3)
    out["days_of_cover"] = out["days_of_cover"].round(1)
    rank = {s: i for i, s in enumerate(STATUS_ORDER)}
    out["_r"] = out["review_status"].map(rank)
    out = out.sort_values(["_r", "days_of_cover", "ProductKey"], na_position="last").drop(columns="_r")
    return out.reset_index(drop=True)


def channel_columns(df: pd.DataFrame) -> list[tuple[str, str]]:
    """(column, channel label) for the per-channel unit columns of a sales result (one per approved channel)."""
    return [(c, c[:-len("_units")].capitalize()) for c in df.columns if re.fullmatch(r"[a-z]+_units", str(c))]


def _channel_totals(df: pd.DataFrame) -> dict:
    by = {label: int(pd.to_numeric(df[col]).sum()) for col, label in channel_columns(df)}
    return {"by_channel": by, **{col: by[label] for col, label in channel_columns(df)}}


def units_text(totals: dict, thousands: bool = True) -> str:
    """'Internet 5,300, Reseller 10,129' (only the dataset's approved channels)."""
    return ", ".join(f"{k} {v:,}" if thousands else f"{k} {v}" for k, v in totals.get("by_channel", {}).items())


def stock_totals(df: pd.DataFrame, threshold: int) -> dict:
    counts = df["review_status"].value_counts()
    c = {s: int(counts.get(s, 0)) for s in STATUS_ORDER}
    matched = int(((pd.to_numeric(df["units_ordered"]) > 0) & df["UnitsBalance"].notna()).sum())
    return {"products_with_orders": int((pd.to_numeric(df["units_ordered"]) > 0).sum()),
            "matched_products": matched, **c,
            "products_to_review": int(df["review_flag"].sum()),
            **_channel_totals(df), "units_ordered": int(df["units_ordered"].sum()),
            "lines_missing_quantity": int(df["lines_missing_quantity"].sum()),
            "cover_threshold_days": threshold}


def sales_totals(df: pd.DataFrame) -> dict:
    return {"products_with_orders": int(len(df)), **_channel_totals(df), "units_ordered": int(df["units_ordered"].sum()),
            "line_count": int(df["line_count"].sum())}


def margin_totals(df: pd.DataFrame, currency: dict) -> dict:
    """Headline figures of a gross margin ranking (one reporting currency; nonpositive sales already excluded)."""
    sales = float(pd.to_numeric(df["sales_amount"]).sum())
    cost = float(pd.to_numeric(df["total_product_cost"]).sum())
    m = pd.to_numeric(df["gross_margin_pct"])
    return {"products_ranked": int(len(df)), "currency": currency["currency"], "currency_key": int(currency["value"]),
            "sales_amount": round(sales, 2), "total_product_cost": round(cost, 2),
            "overall_gross_margin_pct": round(100 * (sales - cost) / sales, 1) if sales > 0 else None,
            "highest_gross_margin_pct": round(float(m.max()), 1) if len(m) else None,
            "lowest_gross_margin_pct": round(float(m.min()), 1) if len(m) else None,
            "line_count": int(pd.to_numeric(df["line_count"]).sum())}


def followup_rule_text() -> str:
    return (f"If at least {config.FOLLOWUP_MIN_NEGATIVE} product with positive orders has a negative closing balance, "
            f"pull its daily stock movements from the period start to the stock date (up to "
            f"{config.FOLLOWUP_MAX_PRODUCTS} products, most negative first).")


def decide_followup(df: pd.DataFrame) -> dict:
    """Apply the pre-approved follow-up rule to the actual stock review result."""
    rule = followup_rule_text()
    neg = df[df["review_status"] == "negative_balance"].sort_values(["UnitsBalance", "ProductKey"])
    if len(neg) < config.FOLLOWUP_MIN_NEGATIVE:
        return {"triggered": False, "rule": rule,
                "reason": "No product with orders has a negative balance on the stock date, so no follow-up query "
                          "was run."}
    keys = [int(k) for k in neg["ProductKey"].head(config.FOLLOWUP_MAX_PRODUCTS)]
    return {"triggered": True, "rule": rule, "products": keys, "negative_count": int(len(neg)),
            "reason": f"{len(neg)} product{'s' if len(neg) != 1 else ''} with orders had a negative closing balance "
                      f"(a stock reconciliation exception), so {'their' if len(keys) != 1 else 'its'} daily stock "
                      f"movements were pulled for review."}
