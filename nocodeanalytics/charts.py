"""Fixed, labelled chart renderers. The same functions and data feed the browser report and the PDF."""
from __future__ import annotations

import textwrap

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402
import seaborn as sns  # noqa: E402

from . import metrics  # noqa: E402
from .metrics import STATUS_ORDER  # noqa: E402

BLUE, GREEN, GREY, AMBER, RED, TEAL = "#3266ad", "#2f855a", "#6b7280", "#c05621", "#b91c1c", "#0f766e"
STATUS_COLORS = {"negative_balance": RED, "zero_stock": AMBER, "below_threshold": "#d69e2e",
                 "no_stock_record": GREY, "covered": GREEN, "no_positive_orders": "#9ca3af"}
SHORT = {"negative_balance": "Negative balance", "zero_stock": "Zero stock", "below_threshold": "Below threshold",
         "no_stock_record": "No stock record", "covered": "At or above threshold",
         "no_positive_orders": "No positive orders"}
sns.set_theme(style="whitegrid", context="notebook")


def product_label(r) -> str:
    name = str(r["EnglishProductName"]) if pd.notna(r["EnglishProductName"]) else "(no name)"
    return f"{name[:34]} [{int(r['ProductKey'])}]"


def _finish(fig, ax, title: str, xlabel: str):
    ax.set_xlabel("\n".join(textwrap.wrap(xlabel, 75)))
    ax.set_ylabel("")
    ax.set_title("\n".join(textwrap.wrap(title, 62)), loc="left", fontsize=11.5, fontweight="bold")
    fig.tight_layout()
    return fig


def review_status_counts(t: dict, ctx: dict):
    df = t["stock_review"]
    counts = df["review_status"].value_counts()
    rows = [(SHORT[s], int(counts.get(s, 0)), STATUS_COLORS[s]) for s in STATUS_ORDER
            if counts.get(s, 0) or s in ("negative_balance", "zero_stock", "below_threshold", "covered")]
    fig, ax = plt.subplots(figsize=(8, 0.5 * len(rows) + 1.6))
    ax.barh([r[0] for r in rows][::-1], [r[1] for r in rows][::-1], color=[r[2] for r in rows][::-1])
    top = max(max(r[1] for r in rows), 1)
    for i, r in enumerate(rows[::-1]):
        ax.text(r[1] + top * 0.01, i, f"{r[1]:,}", va="center", fontsize=9)
    ax.set_xlim(0, top * 1.15)
    return _finish(fig, ax, f"Stock status of products ordered in {ctx['period']}",
                   f"Products · stock on {ctx['as_of']} · threshold {ctx['threshold']} days of cover")


def lowest_cover(t: dict, ctx: dict):
    df = t["stock_review"]
    d = df[df["days_of_cover"].notna()].sort_values("days_of_cover").head(25)
    fig, ax = plt.subplots(figsize=(8, 0.34 * len(d) + 1.8))
    labels = [product_label(r) for _, r in d.iterrows()]
    colors = [STATUS_COLORS["below_threshold"] if s == "below_threshold" else GREEN for s in d["review_status"]]
    ax.barh(labels[::-1], list(d["days_of_cover"])[::-1], color=colors[::-1])
    top = max(float(d["days_of_cover"].max()) if len(d) else 1, ctx["threshold"] * 1.2)
    for i, (_, r) in enumerate(list(d.iterrows())[::-1]):
        ax.text(r["days_of_cover"] + top * 0.01, i, f"{r['days_of_cover']:.1f} d  (stock {int(r['UnitsBalance'])}, "
                f"{int(r['units_ordered'])} ordered)", va="center", fontsize=8)
    ax.axvline(ctx["threshold"], color=RED, ls="--", lw=1.2)
    ax.text(ctx["threshold"], len(d) - 0.4, f" {ctx['threshold']}-day threshold", color=RED, fontsize=8, va="bottom")
    ax.set_xlim(0, top * 1.45)
    ax.tick_params(axis="y", labelsize=8)
    return _finish(fig, ax, "Lowest estimated days of stock cover (positive stock)",
                   f"Days of cover = closing stock ÷ average daily units ordered in {ctx['period']}")


def _stacked_channels(ax, d, labels) -> list[float]:
    """Stacked horizontal bars, one segment per approved channel column. Returns each bar's end."""
    left = [0.0] * len(d)
    for (col, label), color in zip(metrics.channel_columns(d), [BLUE, TEAL, GREY, RED]):
        vals = [float(v) for v in list(d[col])[::-1]]
        ax.barh(labels, vals, left=left, color=color, label=label)
        left = [a + b for a, b in zip(left, vals)]
    return left


def flagged_channel_units(t: dict, ctx: dict):
    df = t["stock_review"]
    d = df[df["review_status"].isin(["negative_balance", "zero_stock", "below_threshold"])]
    n_flagged = len(d)
    d = d.sort_values("units_ordered", ascending=False).head(25)
    fig, ax = plt.subplots(figsize=(8, 0.34 * len(d) + 1.8))
    labels = [product_label(r) for _, r in d.iterrows()][::-1]
    ends = _stacked_channels(ax, d, labels)
    for i, (e, s) in enumerate(zip(ends, list(d["review_status"])[::-1])):
        ax.text(e + 1, i, {"negative_balance": "negative", "zero_stock": "zero", "below_threshold": "low cover"}[s],
                va="center", fontsize=8, color=STATUS_COLORS[s])
    ax.legend(loc="lower right", fontsize=8)
    ax.tick_params(axis="y", labelsize=8)
    ax.set_xlim(0, max((d["units_ordered"].max() if len(d) else 1) * 1.25, 1))
    title = "Flagged products: units ordered by channel" + (" (top 25 by units)" if n_flagged > 25 else "")
    return _finish(fig, ax, title, f"Units ordered in {ctx['period']}")


def negative_balance_movements(t: dict, ctx: dict):
    d = t["followup_movements"].copy()
    neg = t["stock_review"].set_index("ProductKey")["UnitsBalance"]
    d["closing"] = d["ProductKey"].map(neg)
    d = d.sort_values("lowest_balance")
    fig, ax = plt.subplots(figsize=(8, 0.4 * len(d) + 1.8))
    labels = [product_label(r) for _, r in d.iterrows()][::-1]
    ax.barh(labels, list(d["lowest_balance"])[::-1], color=RED, label="Lowest daily balance")
    ax.scatter(list(d["closing"])[::-1], labels, color="black", zorder=3, s=18, label=f"Balance on {ctx['as_of']}")
    for i, (_, r) in enumerate(list(d.iterrows())[::-1]):
        ax.text(0, i, f"  in {int(r['units_in'])}, out {int(r['units_out'])}", va="center", fontsize=8)
    ax.axvline(0, color=GREY, lw=1)
    ax.legend(loc="lower left", fontsize=8)
    ax.tick_params(axis="y", labelsize=8)
    lo = float(d["lowest_balance"].min()) if len(d) else -1
    ax.set_xlim(lo * 1.2, abs(lo) * 0.9)
    return _finish(fig, ax, "Follow-up: stock movements of negative-balance products",
                   f"Units ({ctx['period_start']} to {ctx['as_of']})")


def units_by_product(t: dict, ctx: dict):
    d = t["sales_by_product"].sort_values("units_ordered", ascending=False).head(20)
    fig, ax = plt.subplots(figsize=(8, 0.34 * len(d) + 1.8))
    labels = [product_label(r) for _, r in d.iterrows()][::-1]
    ends = _stacked_channels(ax, d, labels)
    for i, e in enumerate(ends):
        ax.text(e + 1, i, f"{int(e):,}", va="center", fontsize=8)
    ax.legend(loc="lower right", fontsize=8)
    ax.tick_params(axis="y", labelsize=8)
    ax.set_xlim(0, max((d["units_ordered"].max() if len(d) else 1) * 1.15, 1))
    return _finish(fig, ax, f"Top products by units ordered — {ctx['period']}", "Units ordered")


def margin_by_product(t: dict, ctx: dict):
    d = t["gross_margin"].sort_values(["gross_margin_pct", "ProductKey"], ascending=[False, True]).head(20)
    fig, ax = plt.subplots(figsize=(8, 0.34 * len(d) + 1.8))
    labels = [product_label(r) for _, r in d.iterrows()][::-1]
    vals = [float(v) for v in list(d["gross_margin_pct"])[::-1]]
    ax.barh(labels, vals, color=[BLUE if v >= 0 else RED for v in vals])
    for i, v in enumerate(vals):
        ax.text(max(v, 0) + 0.5, i, f"{v:.1f}%", va="center", fontsize=8)
    ax.axvline(0, color=GREY, lw=1)
    ax.tick_params(axis="y", labelsize=8)
    ax.set_xlim(min(0, min(vals, default=0) * 1.15), max(max(vals, default=1) * 1.18, 1))
    return _finish(fig, ax, f"Highest gross margin % by product — {ctx['period']}",
                   f"Gross margin % ({ctx.get('currency', 'USD')} sales only)")


CHARTS = {
    "review_status_counts": (review_status_counts, "stock_review"),
    "lowest_cover": (lowest_cover, "stock_review"),
    "flagged_channel_units": (flagged_channel_units, "stock_review"),
    "negative_balance_movements": (negative_balance_movements, "followup_movements"),
    "units_by_product": (units_by_product, "sales_by_product"),
    "margin_by_product": (margin_by_product, "gross_margin"),
}
REQUIRED = ["review_status_counts", "lowest_cover", "negative_balance_movements", "units_by_product",
            "margin_by_product"]


def available_charts(tables: dict) -> list[str]:
    return [cid for cid, (_, table) in CHARTS.items() if table in tables and len(tables[table])]


def render(chart_id: str, tables: dict, ctx: dict):
    return CHARTS[chart_id][0](tables, ctx)
