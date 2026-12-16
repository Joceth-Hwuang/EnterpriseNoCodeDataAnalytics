"""Fixed, labelled chart renderers. The same functions and data feed the browser report and the PDF."""
from __future__ import annotations

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402
import seaborn as sns  # noqa: E402

BLUE, GREEN, GREY, AMBER = "#3266ad", "#2f855a", "#6b7280", "#c05621"
sns.set_theme(style="whitegrid", context="notebook")


def _rate_bars(df: pd.DataFrame, rate_col: str, num_col: str, den_col: str, label_col: str, title: str,
               color: str, xlabel: str, highlight: str | None = None):
    d = df.copy()
    d["_pct"] = d[rate_col].astype(float).fillna(0) * 100
    d = d.sort_values("_pct", ascending=False)
    fig, ax = plt.subplots(figsize=(8, 0.42 * len(d) + 1.6))
    colors = [AMBER if highlight and v == highlight else color for v in d[label_col]]
    sns.barplot(data=d, y=label_col, x="_pct", hue=label_col, palette=colors, legend=False, ax=ax, orient="h")
    top = max(d["_pct"].max(), 1)
    for i, (_, r) in enumerate(d.iterrows()):
        txt = "n/a (0 in denominator)" if pd.isna(r[rate_col]) else f"{r['_pct']:.1f}%  ({int(r[num_col])}/{int(r[den_col])})"
        ax.text(r["_pct"] + top * 0.01, i, txt, va="center", fontsize=9)
    ax.set_xlim(0, top * 1.35)
    ax.set_xlabel(xlabel)
    ax.set_ylabel("")
    ax.set_title(title, loc="left", fontsize=12, fontweight="bold")
    fig.tight_layout()
    return fig


def signup_rate_by_source(t: dict, ctx: dict):
    return _rate_bars(t["by_source"], "signup_rate", "signups_60d", "qualified_leads", "lead_source",
                      f"Signup rate by lead source — {ctx['period']}", BLUE,
                      "% of qualified leads signed within 60 days (signups / qualified leads)")


def activation_rate_by_source(t: dict, ctx: dict):
    return _rate_bars(t["by_source"], "activation_rate", "activated_sellers", "signed_sellers", "lead_source",
                      f"Activation rate by lead source — {ctx['period']}", GREEN,
                      "% of signed sellers with a delivered first order within 30 days (activated / signed)",
                      highlight=ctx.get("highlight"))


def leads_by_source(t: dict, ctx: dict):
    d = t["by_source"].sort_values("qualified_leads", ascending=False)
    fig, ax = plt.subplots(figsize=(8, 0.42 * len(d) + 1.6))
    sns.barplot(data=d, y="lead_source", x="qualified_leads", color=GREY, ax=ax, orient="h")
    for i, v in enumerate(d.qualified_leads):
        ax.text(v + d.qualified_leads.max() * 0.01, i, f"{int(v):,}", va="center", fontsize=9)
    ax.set_xlim(0, d.qualified_leads.max() * 1.15)
    ax.set_xlabel("Qualified leads (count)")
    ax.set_ylabel("")
    ax.set_title(f"Qualified leads by lead source — {ctx['period']}", loc="left", fontsize=12, fontweight="bold")
    fig.tight_layout()
    return fig


def segment_activation(t: dict, ctx: dict):
    return _rate_bars(t["segment_drilldown"], "activation_rate", "activated_sellers", "signed_sellers",
                      "business_segment", f"Drill-down: activation by business segment — {ctx.get('highlight')}",
                      AMBER, "% of signed sellers activated within 30 days (activated / signed)")


CHARTS = {
    "signup_rate_by_source": (signup_rate_by_source, "by_source", "signup_rate"),
    "activation_rate_by_source": (activation_rate_by_source, "by_source", "activation_rate"),
    "leads_by_source": (leads_by_source, "by_source", "qualified_leads"),
    "segment_activation": (segment_activation, "segment_drilldown", "activation_rate"),
}


def available_charts(tables: dict) -> list[str]:
    out = []
    for cid, (_, table, col) in CHARTS.items():
        if table in tables and col in tables[table].columns:
            out.append(cid)
    return out


def render(chart_id: str, tables: dict, ctx: dict):
    return CHARTS[chart_id][0](tables, ctx)
