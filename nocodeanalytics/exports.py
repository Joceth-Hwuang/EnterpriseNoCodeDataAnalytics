"""PDF and data exports built only from the saved report bundle (no model calls, no queries).

The download buttons call traced_pdf()/traced_data(), which first check that the bundle is an approved run of the
same session (guardrails.check_export)."""
from __future__ import annotations

import io
import textwrap
import zipfile

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.backends.backend_pdf import PdfPages  # noqa: E402

from . import charts, guardrails, reporting, tracing  # noqa: E402
from .metrics import fmt_rate  # noqa: E402

BRAND = "NoCodeAnalytics · Olist seller-funnel report"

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


def _data_tables(bundle: dict) -> list[str]:
    return [n for n in ("by_source", "segment_drilldown", "detail") if n in bundle["tables"]]


def data_file(bundle: dict) -> tuple[str, str]:
    """(file name, mime) of the data download, without building it."""
    names = _data_tables(bundle)
    if len(names) == 1:
        return table_filename(names[0], bundle)[0], "text/csv"
    return f"nocodeanalytics_data_{bundle['run_id']}.zip", "application/zip"


def pdf_file(bundle: dict) -> str:
    return f"nocodeanalytics_report_{bundle['run_id']}.pdf"


def build_data(bundle: dict) -> tuple[bytes, str, str]:
    """One CSV when there is a single table, otherwise a ZIP of clearly named CSVs plus a manifest."""
    names = _data_tables(bundle)
    if len(names) == 1:
        df = bundle["tables"][names[0]]
        return df.to_csv(index=False).encode(), table_filename(names[0], bundle)[0], "text/csv"
    buf = io.BytesIO()
    manifest = [f"NoCodeAnalytics report — Olist seller funnel — {bundle['period_label']} — run {bundle['run_id']}",
                f"Cohort: first contact {bundle['cohort_start']} to {bundle['cohort_end_incl']}; "
                f"sources: {', '.join(bundle['brief']['sources']) or 'all'}",
                f"Approved plan: {bundle.get('plan_id', 'n/a')} (version {bundle.get('plan_version', 'n/a')}), "
                f"request {bundle.get('request_id', 'n/a')}"]
    manifest += [f"WARNING: {x}" for x in bundle.get("result_notes", [])] + [""]
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for n in names:
            fn, desc = table_filename(n, bundle)
            z.writestr(fn, bundle["tables"][n].to_csv(index=False))
            manifest.append(f"{fn}: {desc} ({len(bundle['tables'][n])} rows)")
        z.writestr("README.txt", "\n".join(manifest) + "\n")
    return buf.getvalue(), f"nocodeanalytics_data_{bundle['run_id']}.zip", "application/zip"


def _text_page(pdf, title: str, blocks: list[tuple[str, str]]):
    fig = plt.figure(figsize=(8.27, 11.69))
    fig.text(0.07, 0.975, BRAND, fontsize=9, color="#475569", va="top")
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
                    fig.text(0.07, 0.975, BRAND, fontsize=9, color="#475569", va="top")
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
            ("p", f"Generated {bundle['created_at']} · run {bundle['run_id']} · approved plan "
                  f"{bundle.get('plan_id', 'n/a')} (version {bundle.get('plan_version', 'n/a')})"),
            *([("h", "Incomplete results"), ("p", "\n".join(bundle["result_notes"]))]
              if bundle.get("result_notes") else []),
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
            fig.text(0.99, 0.005, BRAND, fontsize=7, color="#475569", ha="right", va="bottom")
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
        d["Author"] = d["Creator"] = "NoCodeAnalytics"
    return buf.getvalue()


# ---------- traced entry points for the download buttons (run on click) ----------

def traced_pdf(bundle: dict, session_id: str | None = None) -> bytes:
    """Build the PDF and record basic export metadata (never file contents) against the request ID."""
    guardrails.check_export(bundle, session_id)
    with tracing.span("export_pdf", "chain", inputs={"run_id": bundle["run_id"], "format": "pdf"},
                      request_id=bundle.get("request_id"), metadata={"run_id": bundle["run_id"]}) as sp:
        data = build_pdf(bundle)
        sp.outputs = {"filename": pdf_file(bundle), "mime": "application/pdf", "bytes": len(data),
                      "plan_id": bundle.get("plan_id"), "complete": bundle.get("complete", True),
                      "charts": list(bundle["narrative"]["charts"]),
                      "has_recommendation": bool(bundle["narrative"].get("recommendation"))}
    tracing.flush()
    return data


def traced_data(bundle: dict, session_id: str | None = None) -> bytes:
    """Build the CSV/ZIP and record file names and row counts (never rows) against the request ID."""
    guardrails.check_export(bundle, session_id)
    with tracing.span("export_data", "chain", inputs={"run_id": bundle["run_id"], "format": "csv/zip"},
                      request_id=bundle.get("request_id"), metadata={"run_id": bundle["run_id"]}) as sp:
        data, fn, mime = build_data(bundle)
        sp.outputs = {"filename": fn, "mime": mime, "bytes": len(data),
                      "plan_id": bundle.get("plan_id"), "complete": bundle.get("complete", True),
                      "files": [{"name": table_filename(n, bundle)[0], "rows": int(len(bundle["tables"][n])),
                                 "columns": int(bundle["tables"][n].shape[1])} for n in _data_tables(bundle)],
                      "filtered_detail_included": "detail" in bundle["tables"]
                      and bundle["brief"].get("detail_extract") == "activated_sellers"}
    tracing.flush()
    return data
