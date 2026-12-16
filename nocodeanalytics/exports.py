"""PDF and data exports built only from the saved report bundle (no model calls, no queries).

The download buttons call traced_pdf()/traced_data(), which first check that the bundle is an approved run of the
same session (guardrails.check_export). Data files keep the catalog's original column headers; derived columns use
lower-case names."""
from __future__ import annotations

import io
import json
import textwrap
import zipfile

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.backends.backend_pdf import PdfPages  # noqa: E402

from . import charts, guardrails, metrics, tracing  # noqa: E402
from .metrics import STATUS_LABELS  # noqa: E402

BRAND = "NoCodeAnalytics report"
REVIEW_STATUSES = ("negative_balance", "zero_stock", "below_threshold", "no_stock_record")

TABLE_FILES = {
    "stock_review": ("product_stock_review.csv",
                     "Every product with order lines in the period, with units by channel, closing balance, days of "
                     "cover and review status, exactly as used in the dashboard (unfiltered)."),
    "products_to_review": ("FILTERED_products_to_review.csv",
                           "FILTERED: only products flagged for review (negative balance, zero stock, positive stock "
                           "below the cover threshold, or no stock record). A subset of product_stock_review.csv."),
    "followup_movements": ("followup_negative_balance_movements.csv",
                           "Follow-up: stock movements in the period for products with a negative balance."),
    "gross_margin": ("gross_margin_by_product.csv",
                     "Gross margin % by product for one reporting currency (see the PDF), ranked highest first, "
                     "exactly as shown."),
    "sales_by_product": ("units_ordered_by_product.csv",
                         "Units ordered, orders and order lines by product and channel, exactly as shown."),
}


def table_filename(name: str) -> tuple[str, str]:
    return TABLE_FILES[name]


def data_tables(bundle: dict) -> dict:
    """The export tables, all taken from the bundle the dashboard shows. The filtered list is derived, never queried."""
    t = bundle["tables"]
    out = {}
    if "stock_review" in t:
        out["stock_review"] = t["stock_review"]
        out["products_to_review"] = t["stock_review"][t["stock_review"]["review_status"].isin(REVIEW_STATUSES)]
    for n in ("followup_movements", "sales_by_product", "gross_margin"):
        if n in t:
            out[n] = t[n]
    return out


def data_file(bundle: dict) -> tuple[str, str]:
    """(file name, mime) of the data download, without building it."""
    names = list(data_tables(bundle))
    if len(names) == 1:
        return table_filename(names[0])[0], "text/csv"
    return f"nocodeanalytics_data_{bundle['run_id']}.zip", "application/zip"


def _dataset_label(bundle: dict) -> str:
    return (bundle.get("dataset") or {}).get("label") or bundle["brief"].get("dataset_id") or "dataset"


def _channels(bundle: dict) -> str:
    return (", ".join(bundle["brief"]["channels"]) or " and ".join(bundle["totals"].get("by_channel", {}))
            or bundle.get("chart_ctx", {}).get("channels", ""))


def pdf_file(bundle: dict) -> str:
    return f"nocodeanalytics_report_{bundle['run_id']}.pdf"


def kpi_summary(bundle: dict) -> dict:
    """The headline figures every output shows, from the bundle totals."""
    t = bundle["totals"]
    keys = ("matched_products", "below_threshold", "zero_stock", "negative_balance", "no_stock_record", "covered",
            "products_to_review", "units_ordered", "products_with_orders", "products_ranked",
            "overall_gross_margin_pct", "highest_gross_margin_pct")
    return {**{k: t[k] for k in keys if k in t}, **{f"{c.lower()}_units": v for c, v in t.get("by_channel", {}).items()}}


def build_data(bundle: dict) -> tuple[bytes, str, str]:
    """One CSV when there is a single table, otherwise a ZIP of clearly named CSVs plus a manifest."""
    tabs = data_tables(bundle)
    if len(tabs) == 1:
        (name, df), = tabs.items()
        return df.to_csv(index=False).encode(), table_filename(name)[0], "text/csv"
    b = bundle["brief"]
    buf = io.BytesIO()
    manifest = [f"NoCodeAnalytics report — {_dataset_label(bundle)} — {bundle['period_label']} — run {bundle['run_id']}",
                f"Order period: {bundle['period_start']} to {bundle['period_end_incl']}; stock date: "
                f"{b.get('as_of_date')}; channels: {_channels(bundle)}; cover "
                f"threshold: {b.get('cover_threshold_days')} days",
                f"Dataset and catalog version: {b.get('catalog_version')}",
                f"Approved plan: {bundle.get('plan_id', 'n/a')} (version {bundle.get('plan_version', 'n/a')}), "
                f"request {bundle.get('request_id', 'n/a')}",
                f"Key figures: {json.dumps(kpi_summary(bundle))}"]
    manifest += [f"WARNING: {x}" for x in bundle.get("result_notes", [])] + [""]
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for n, df in tabs.items():
            fn, desc = table_filename(n)
            z.writestr(fn, df.to_csv(index=False))
            manifest.append(f"{fn}: {desc} ({len(df)} rows)")
        z.writestr("README.txt", "\n".join(manifest) + "\n")
    return buf.getvalue(), f"nocodeanalytics_data_{bundle['run_id']}.zip", "application/zip"


def _text_page(pdf, title: str, blocks: list[tuple[str, str]]):
    fig = plt.figure(figsize=(8.27, 11.69))
    fig.text(0.07, 0.975, BRAND, fontsize=9, color="#475569", va="top")
    y = 0.95
    fig.text(0.07, y, title, fontsize=14, fontweight="bold", va="top")
    y -= 0.05
    for kind, text in blocks:
        if kind == "h":
            y -= 0.012
            fig.text(0.07, y, text, fontsize=11.5, fontweight="bold", va="top")
            y -= 0.028
            continue
        for para in text.split("\n"):
            for line in textwrap.wrap(para, 98) or [""]:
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


def kpi_lines(bundle: dict) -> list[str]:
    t, b = bundle["totals"], bundle["brief"]
    if "stock_review" in bundle["tables"]:
        return [f"Products with positive orders and a stock record on {b['as_of_date']}: {t['matched_products']:,}",
                f"Positive stock below {t['cover_threshold_days']} days of cover: {t['below_threshold']:,}",
                f"Zero recorded stock: {t['zero_stock']:,}",
                f"Negative balances (stock reconciliation exceptions): {t['negative_balance']:,}",
                f"Products with orders but no stock record: {t['no_stock_record']:,}",
                f"Units ordered: {t['units_ordered']:,} ({metrics.units_text(t)})"]
    if "gross_margin" in bundle["tables"]:
        return [f"Currency: {t['currency']} sales only (CurrencyKey {t['currency_key']}); other currencies excluded",
                f"Products ranked: {t['products_ranked']:,}",
                f"{t['currency']} sales amount: {t['sales_amount']:,.2f}; total product cost: {t['total_product_cost']:,.2f}",
                f"Overall gross margin: {t['overall_gross_margin_pct']}% (highest {t['highest_gross_margin_pct']}%, "
                f"lowest {t['lowest_gross_margin_pct']}%)"]
    return [f"Products with orders: {t['products_with_orders']:,}",
            f"Units ordered: {t['units_ordered']:,} ({metrics.units_text(t)})",
            f"Order lines: {t['line_count']:,}"]


def _review_line(r) -> str:
    bal = "no record" if r.UnitsBalance != r.UnitsBalance else int(r.UnitsBalance)
    cover = f", {r.days_of_cover:.1f} days of cover" if r.days_of_cover == r.days_of_cover else ""
    name = r.EnglishProductName if isinstance(r.EnglishProductName, str) else "(no name)"
    return (f"{STATUS_LABELS[r.review_status].split(' (')[0]}: {name} [{int(r.ProductKey)}] — "
            f"{int(r.units_ordered)} ordered, balance {bal}{cover}")


def build_pdf(bundle: dict) -> bytes:
    buf = io.BytesIO()
    n, b = bundle["narrative"], bundle["brief"]
    with PdfPages(buf) as pdf:
        scope = (f"Orders {bundle['period_start']} to {bundle['period_end_incl']} ({bundle['period_label']}); "
                 f"channels: {_channels(bundle)}")
        if b.get("report_type") == "stock_review":
            scope += f"; stock on {b['as_of_date']}; cover threshold {b['cover_threshold_days']} days"
        if b.get("report_type") == "gross_margin":
            scope += f"; {bundle['totals']['currency']} sales only (CurrencyKey {bundle['totals']['currency_key']})"
        blocks = [
            ("p", scope + "."),
            ("p", f"Generated {bundle['created_at']} · run {bundle['run_id']} · approved plan "
                  f"{bundle.get('plan_id', 'n/a')} (version {bundle.get('plan_version', 'n/a')}) · catalog "
                  f"{b.get('catalog_version')}"),
            *([("h", "Incomplete results"), ("p", "\n".join(bundle["result_notes"]))]
              if bundle.get("result_notes") else []),
            ("h", "Key figures"), ("p", "\n".join(kpi_lines(bundle))),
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

        if "stock_review" in bundle["tables"]:
            df = data_tables(bundle)["products_to_review"]
            _text_page(pdf, f"Products to review ({len(df)})",
                       [("p", "\n".join(_review_line(r) for r in df.itertuples()))])

        meth = [("p", v.replace("**", "")) for v in bundle.get("metric_explanations", {}).values()]
        meth += [("h", "Follow-up rule"), ("p", bundle["followup"]["rule"] if bundle.get("followup") else "None planned.")]
        notes = bundle.get("coverage_warnings", []) + bundle["catalog_notes"]
        meth += [("h", "Data coverage and limitations"), ("p", "\n".join(f"• {x}" for x in notes))]
        meth += [("h", "Data files"),
                 ("p", "\n".join(f"• {table_filename(k)[0]}: {table_filename(k)[1]}" for k in data_tables(bundle)))]
        _text_page(pdf, "Methodology", meth)
        d = pdf.infodict()
        d["Title"] = n["title"]
        d["Subject"] = f"{_dataset_label(bundle)} {bundle['period_label']}"
        d["Author"] = d["Creator"] = "NoCodeAnalytics"
        # Machine-readable headline figures, so a check can confirm the PDF shows the dashboard's results.
        d["Keywords"] = f"run={bundle['run_id']}; " + "; ".join(f"{k}={v}" for k, v in kpi_summary(bundle).items())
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
                      "files": [{"name": table_filename(n)[0], "rows": int(len(df)), "columns": int(df.shape[1])}
                                for n, df in data_tables(bundle).items()],
                      "filtered_list_included": "products_to_review" in data_tables(bundle)}
    tracing.flush()
    return data
