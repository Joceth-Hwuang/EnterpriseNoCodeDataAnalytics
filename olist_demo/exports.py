"""PDF and data exports built only from the saved report bundle (no model calls, no queries)."""
from __future__ import annotations

import io
import textwrap
import zipfile

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.backends.backend_pdf import PdfPages  # noqa: E402

from . import charts, reporting  # noqa: E402
from .metrics import fmt_rate  # noqa: E402

TABLE_FILES = {
    "by_source": ("chart_data_by_lead_source.csv",
                  "Counts and rates by lead source exactly as used in the charts (all leads/sellers, unfiltered)."),
    "segment_drilldown": ("chart_data_segment_drilldown.csv",
                          "Drill-down: signed sellers and activation by business segment for the flagged channel."),
    "detail": ("detail_sellers.csv", "Seller detail extract."),
}


def table_filename(name: str, bundle: dict) -> tuple[str, str]:
    fn, desc = TABLE_FILES[name]
    if name == "segment_drilldown":
        fn = f"chart_data_segment_drilldown_{bundle['followup']['candidate']}.csv"
    if name == "detail":
        if bundle["brief"]["detail_extract"] == "activated_sellers":
            fn = "FILTERED_detail_activated_sellers_only.csv"
            desc = ("FILTERED seller detail: activated sellers only, as requested. Not the basis of any rate; "
                    "the rates use chart_data_by_lead_source.csv.")
        else:
            fn = "detail_all_signed_sellers.csv"
            desc = "Seller detail: all signed (attributed) sellers in scope."
    return fn, desc


def build_data(bundle: dict) -> tuple[bytes, str, str]:
    """One CSV when there is a single table, otherwise a ZIP of clearly named CSVs plus a manifest."""
    names = [n for n in ("by_source", "segment_drilldown", "detail") if n in bundle["tables"]]
    if len(names) == 1:
        df = bundle["tables"][names[0]]
        return df.to_csv(index=False).encode(), table_filename(names[0], bundle)[0], "text/csv"
    buf = io.BytesIO()
    manifest = [f"Olist seller funnel report — {bundle['period_label']} — run {bundle['run_id']}",
                f"Cohort: first contact {bundle['cohort_start']} to {bundle['cohort_end_incl']}; "
                f"sources: {', '.join(bundle['brief']['sources']) or 'all'}", ""]
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for n in names:
            fn, desc = table_filename(n, bundle)
            z.writestr(fn, bundle["tables"][n].to_csv(index=False))
            manifest.append(f"{fn}: {desc} ({len(bundle['tables'][n])} rows)")
        z.writestr("README.txt", "\n".join(manifest) + "\n")
    return buf.getvalue(), f"olist_seller_funnel_{bundle['run_id']}.zip", "application/zip"


def _text_page(pdf, title: str, blocks: list[tuple[str, str]]):
    fig = plt.figure(figsize=(8.27, 11.69))
    y = 0.95
    fig.text(0.07, y, title, fontsize=15, fontweight="bold", va="top")
    y -= 0.05
    for kind, text in blocks:
        if kind == "h":
            y -= 0.012
            fig.text(0.07, y, text, fontsize=11.5, fontweight="bold", va="top")
            y -= 0.028
            continue
        for para in text.split("\n"):
            wrapped = textwrap.wrap(para, 98) or [""]
            for line in wrapped:
                if y < 0.05:
                    pdf.savefig(fig)
                    plt.close(fig)
                    fig = plt.figure(figsize=(8.27, 11.69))
                    y = 0.95
                fig.text(0.07, y, line, fontsize=9.2, va="top", family="DejaVu Sans")
                y -= 0.018
        y -= 0.006
    pdf.savefig(fig)
    plt.close(fig)


def build_pdf(bundle: dict) -> bytes:
    buf = io.BytesIO()
    n = bundle["narrative"]
    t = bundle["totals"]
    with PdfPages(buf) as pdf:
        kpi = [f"Qualified leads: {t['qualified_leads']:,}"]
        if "signup_rate" in t:
            kpi.append(f"Signup rate (60 days): {fmt_rate(t['signup_rate'], t['signups_60d'], t['qualified_leads'])}")
        if "activation_rate" in t:
            kpi.append(f"Activation rate (30 days): "
                       f"{fmt_rate(t['activation_rate'], t['activated_sellers'], t['signed_sellers'])}")
        blocks = [
            ("p", f"Date range: first contact {bundle['cohort_start']} to {bundle['cohort_end_incl']} "
                  f"({bundle['period_label']}).  Sources: {', '.join(bundle['brief']['sources']) or 'all lead sources'}."),
            ("p", f"Generated {bundle['created_at']} · run {bundle['run_id']}"),
            ("h", "Key figures"), ("p", "\n".join(kpi)),
            ("h", "Summary"), ("p", n.get("summary", "")),
            ("h", "Findings"),
            ("p", "\n".join(f"• [{f['kind']}] {f['text']}" for f in n["findings"])),
        ]
        if bundle.get("followup"):
            blocks += [("h", "Follow-up check"), ("p", bundle["followup"]["reason"])]
        if n.get("recommendation"):
            blocks += [("h", "Recommendation"), ("p", n["recommendation"])]
        if n.get("evidence_gap"):
            blocks += [("h", "Evidence gap"), ("p", n["evidence_gap"])]
        _text_page(pdf, n["title"], blocks)

        ctx = bundle["chart_ctx"]
        for cid in n["charts"]:
            fig = charts.render(cid, bundle["tables"], ctx)
            pdf.savefig(fig)
            plt.close(fig)

        meth = [("p", f"{k}: {v}") for k, v in reporting.METRICS.items()]
        meth += [("h", "Follow-up rule"), ("p", bundle["followup"]["rule"] if bundle.get("followup") else "Not requested.")]
        notes = bundle.get("coverage_warnings", []) + bundle["catalog_notes"]
        meth += [("h", "Data coverage and limitations"), ("p", "\n".join(f"• {x}" for x in notes))]
        meth += [("h", "Data files"),
                 ("p", "\n".join(f"• {table_filename(k, bundle)[0]}: {table_filename(k, bundle)[1]}"
                                 for k in bundle["tables"]))]
        _text_page(pdf, "Methodology", meth)
        d = pdf.infodict()
        d["Title"] = n["title"]
        d["Subject"] = f"Olist seller funnel {bundle['period_label']}"
    return buf.getvalue()
