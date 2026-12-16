"""NoCodeAnalytics: governed, no-code reporting over the Olist seller funnel (local Streamlit demo).

Run:  streamlit run app.py
"""
from __future__ import annotations

import matplotlib.pyplot as plt
import pandas as pd
import streamlit as st

from nocodeanalytics import charts, config, exports, graph, ingest, llm, mcp_client, reporting, tracing
from nocodeanalytics.brief import ReportBrief
from nocodeanalytics.metrics import fmt_rate

st.set_page_config(page_title="NoCodeAnalytics", page_icon="📊", layout="wide")

S = st.session_state
S.setdefault("messages", [])          # chat transcript: {"role", "content", "plan"?}
S.setdefault("brief", {})             # current typed brief
S.setdefault("pending", [])           # open clarifying questions
S.setdefault("catalog", None)         # metadata from get_reporting_catalog
S.setdefault("plan_fp", None)         # fingerprint of the brief the current plan describes
S.setdefault("approved_fp", None)     # fingerprint explicitly approved via "Run report"
S.setdefault("bundle", None)          # saved report results (browser + PDF + data all use this)
S.setdefault("view", "Chat")
S.setdefault("last_error", None)
S.setdefault("request_id", tracing.new_request_id())  # links chat turns, approval, run and exports in LangSmith
S.setdefault("turn", 0)               # chat turns within the current request
S.setdefault("approvals", 0)          # approvals within the current request


# ---------------- startup checks ----------------
missing = ingest.missing_files()
if missing:
    st.error("Missing Olist CSV files: " + ", ".join(missing))
    st.code(ingest.DOWNLOAD_HELP.format(dir=config.DATA_DIR))
    st.stop()
if not config.DB_PATH.exists():
    with st.spinner("Building the local reporting database from the CSVs…"):
        ingest.build()


# ---------------- sidebar ----------------
with st.sidebar:
    st.title("📊 NoCodeAnalytics")
    st.caption("Olist seller-funnel reports")
    S.view = st.radio("View", ["Chat", "Report"], index=["Chat", "Report"].index(S.view), horizontal=True)
    if st.button("New conversation", width="stretch"):
        for k in ("messages", "brief", "pending", "plan_fp", "approved_fp", "bundle", "last_error"):
            S[k] = [] if k in ("messages", "pending") else ({} if k == "brief" else None)
        S.request_id, S.turn, S.approvals = tracing.new_request_id(), 0, 0
        st.rerun()
    st.divider()
    show_diag = st.toggle("Developer diagnostics", value=False)
    if show_diag:
        installed = llm.installed_models()
        st.caption("Models (edit via env vars, see README)")
        for role, m in (("Coordinator", config.COORDINATOR_MODEL), ("SQL", config.SQL_MODEL),
                        ("Report", config.REPORT_MODEL)):
            st.write(f"{role}: `{m}` {'✅' if m in installed else '⚠️ not installed'}")
        st.caption("Brief")
        st.json(S.brief or {}, expanded=False)
        st.caption("MCP tool calls (phase shows nothing queried data before approval)")
        st.dataframe(pd.DataFrame(mcp_client.CALL_LOG[-30:]), hide_index=True, width="stretch")
        st.caption(f"Model calls this session: {llm.STATS['model_calls']} ({llm.STATS['model_seconds']:.0f}s)")
        st.caption(f"LangSmith tracing: {tracing.status()}")
        st.caption(f"Request ID: `{S.request_id}`")


def current_brief() -> ReportBrief:
    return ReportBrief(**S.brief)


def handle_message(text: str):
    S.messages.append({"role": "user", "content": text})
    with st.spinner("Thinking…"):
        try:
            S.turn += 1
            out = graph.run_intake(text, S.brief, S.pending, S.catalog, request_id=S.request_id, turn=S.turn)
        except Exception as e:  # noqa: BLE001
            S.messages.append({"role": "assistant", "content": f"Sorry, something went wrong: {e}"})
            return
    S.catalog = out["catalog"]
    if out["request_id"] != S.request_id:  # coordinator saw a different investigation
        S.request_id, S.turn, S.approvals = out["request_id"], 1, 0
    new_brief = out["brief"]
    if ReportBrief(**new_brief).fingerprint() != current_brief().fingerprint():
        S.approved_fp = None  # a changed brief invalidates any prior approval
    S.brief, S.pending = new_brief, out.get("pending", [])
    msg = {"role": "assistant", "content": out["reply"]}
    if out["status"] == "plan":
        S.plan_fp = ReportBrief(**new_brief).fingerprint()
        msg["plan"] = out["plan_md"]
        msg["plan_fp"] = S.plan_fp
    else:
        S.plan_fp = None
    S.messages.append(msg)


def run_approved():
    b = current_brief()
    if S.plan_fp != b.fingerprint():
        st.warning("The request changed since this plan was shown. Please review the revised plan.")
        return
    S.approved_fp = b.fingerprint()
    S.approvals += 1
    with st.status("Running the approved report…", expanded=True) as status:
        st.write("Querying the reporting data through MCP and drafting findings. This can take a few minutes on CPU.")
        out = graph.run_report(S.brief, S.catalog, request_id=S.request_id, approval_number=S.approvals,
                               plan_fingerprint=S.plan_fp)
    if out["error"]:
        status.update(label="Report could not be completed", state="error")
        S.messages.append({"role": "assistant", "content": f"I couldn't complete the report: {out['error']}"})
        return
    status.update(label="Report ready", state="complete")
    S.bundle = out["bundle"]
    S.messages.append({"role": "assistant", "content":
                       f"Done in {out['stats']['elapsed_s']:.0f}s. Open the **Report** view to see it and download "
                       f"the PDF or data.", "report_ready": True})
    S.view = "Report"


# ---------------- chat view ----------------
def chat_view():
    st.header("Ask for a seller-funnel report")
    if not S.messages:
        st.caption("e.g. “Can you pull the Q1 seller numbers by channel? I need to know who actually did well. "
                   "Leave the duds out of the download, but show me conversion rates. Flag anything we should follow up on.”")
    for i, m in enumerate(S.messages):
        with st.chat_message(m["role"]):
            if m["content"]:
                st.markdown(m["content"])
            if m.get("plan"):
                with st.container(border=True):
                    st.markdown("#### Proposed report")
                    st.markdown(m["plan"])
                    live = m.get("plan_fp") == S.plan_fp and S.approved_fp != m.get("plan_fp")
                    if live:
                        c1, c2 = st.columns([1, 3])
                        if c1.button("▶ Run report", key=f"run_{i}", type="primary"):
                            run_approved()
                            st.rerun()
                        c2.caption("To revise, type the change below (e.g. “make it April 2018”). "
                                   "A revised plan needs a fresh approval.")
                    elif m.get("plan_fp") == S.approved_fp:
                        st.success("Approved and run.")
                    else:
                        st.caption("Superseded by a later plan.")
            if m.get("report_ready") and st.button("Open report", key=f"open_{i}"):
                S.view = "Report"
                st.rerun()
    if prompt := st.chat_input("Describe the report you need…"):
        handle_message(prompt)
        st.rerun()


# ---------------- report view ----------------
def report_view(diag: bool):
    b = S.bundle
    if not b:
        st.info("No report yet. Ask for one in the Chat view and approve the plan.")
        return
    n, t, brief = b["narrative"], b["totals"], b["brief"]
    st.header(n["title"])
    st.caption(f"First contact {b['cohort_start']} to {b['cohort_end_incl']} ({b['period_label']}) · "
               f"sources: {', '.join(brief['sources']) or 'all'} · generated {b['created_at']} · run {b['run_id']}"
               + (f" · LangSmith request ID `{b.get('request_id')}`" if tracing.enabled() else ""))
    if current_brief().fingerprint() != b["brief_fingerprint"]:
        st.warning("You've changed the request since this report was run. This report shows the last approved run.")

    # downloads: built from the saved bundle only — no model call, no query
    c1, c2, _ = st.columns([1, 1, 2])
    # Both files are generated on click (traced as export_pdf / export_data when tracing is on).
    c1.download_button("⬇ Download PDF", data=lambda: exports.traced_pdf(b), file_name=exports.pdf_file(b),
                       mime="application/pdf", on_click="ignore", type="primary", key=f"pdf_{b['run_id']}")
    fn, mime = exports.data_file(b)
    c2.download_button("⬇ Download data", data=lambda: exports.traced_data(b), file_name=fn, mime=mime,
                       on_click="ignore",
                       key=f"data_{b['run_id']}", help="ZIP of the exact chart tables (and any detail extract)"
                       if fn.endswith(".zip") else "The exact result table used in the report")

    # KPIs
    k = st.columns(4)
    k[0].metric("Qualified leads", f"{t['qualified_leads']:,}")
    if "signup_rate" in t:
        k[1].metric("Signup rate (≤60 days)", fmt_rate(t["signup_rate"]), f"{t['signups_60d']:,} of {t['qualified_leads']:,} leads",
                    delta_color="off")
    if "activation_rate" in t:
        k[2].metric("Signed sellers", f"{t['signed_sellers']:,}")
        k[3].metric("Activation rate (≤30 days)", fmt_rate(t["activation_rate"]),
                    f"{t['activated_sellers']:,} of {t['signed_sellers']:,} sellers", delta_color="off")

    if n.get("summary"):
        st.markdown(n["summary"])
    for w in b["coverage_warnings"]:
        st.warning(w)

    # charts — same renderers and data as the PDF
    cols = st.columns(2)
    for i, cid in enumerate(n["charts"]):
        fig = charts.render(cid, b["tables"], b["chart_ctx"])
        (cols[i % 2] if cid != "segment_activation" else st).pyplot(fig, width="stretch")
        plt.close(fig)

    st.subheader("Results by lead source")
    show = b["tables"]["by_source"].copy()
    for col in ("signup_rate", "activation_rate"):
        if col in show:
            show[col] = show[col].map(lambda r: "n/a" if pd.isna(r) else f"{r * 100:.1f}%")
    st.dataframe(show, hide_index=True, width="stretch")
    st.caption("Signup rate = signups within 60 days ÷ all qualified leads. Activation rate = signed sellers with a "
               "delivered first order placed within 30 days of signing ÷ all signed sellers.")

    st.subheader("Findings")
    for f in n["findings"]:
        tag = "🔎 Observed" if f["kind"] == "observed" else "💭 Hypothesis (not established by these data)"
        st.markdown(f"- **{tag}:** {f['text']}")
    if b.get("followup"):
        with st.container(border=True):
            st.markdown("**Follow-up check**")
            st.markdown(b["followup"]["reason"])
            st.caption("Rule (approved in the plan): " + b["followup"]["rule"])
            if "segment_drilldown" in b["tables"]:
                seg = b["tables"]["segment_drilldown"].copy()
                seg["activation_rate"] = seg["activation_rate"].map(lambda r: "n/a" if pd.isna(r) else f"{r * 100:.1f}%")
                st.dataframe(seg, hide_index=True, width="stretch")
    if n.get("recommendation"):
        st.success("**Recommendation:** " + n["recommendation"])
    if n.get("evidence_gap"):
        st.info("**Evidence gap:** " + n["evidence_gap"])

    if "detail" in b["tables"]:
        fn_detail, desc = exports.table_filename("detail", b)
        with st.expander(f"Seller detail extract — {fn_detail} ({len(b['tables']['detail'])} rows)"):
            st.caption(desc)
            st.dataframe(b["tables"]["detail"], hide_index=True, width="stretch")

    with st.expander("Methodology and data limitations"):
        for k_, v in reporting.METRICS.items():
            st.markdown(f"- **{k_}**: {v}")
        for x in b["catalog_notes"]:
            st.markdown(f"- {x}")

    st.caption("Activity: " + " · ".join(b["activity"]))
    if diag:
        with st.expander("Diagnostics (SQL and run stats)", expanded=False):
            st.json(b.get("stats", {}))
            for d in b["diagnostics"]:
                st.markdown(f"**{d['step']}** — used: {d.get('used')}")
                for a in d.get("attempts", []):
                    st.code(a["sql"] or "(no SQL)", language="sql")
                    st.caption(f"attempt {a['attempt']}: ok={a['ok']} rows={a['rows']} problem={a['problem']}")
                st.caption("Trusted reference SQL")
                st.code(d["reference_sql"], language="sql")
            if n.get("facts_given"):
                st.caption("Figures given to the report writer")
                st.code(n["facts_given"])


if S.view == "Chat":
    chat_view()
else:
    report_view(show_diag)
    if prompt := st.chat_input("Ask for a change or a new report…"):
        S.view = "Chat"
        handle_message(prompt)
        st.rerun()
