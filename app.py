"""NoCodeAnalytics: governed, no-code reporting over the approved scope of the active dataset configuration
(datasets/*.json, each approving part of a versioned catalog). Local Streamlit demo, branch
demo/adventureworks-ontology.

Run:  streamlit run app.py
"""
from __future__ import annotations

import uuid

import matplotlib.pyplot as plt
import pandas as pd
import streamlit as st

from nocodeanalytics import (catalog, charts, config, datasets, exports, graph, guardrails, ingest, llm, mcp_client,
                             metrics, reporting, tracing)
from nocodeanalytics.brief import ReportBrief
from nocodeanalytics.metrics import STATUS_LABELS

st.set_page_config(page_title="NoCodeAnalytics", page_icon="📊", layout="wide")

S = st.session_state
S.setdefault("messages", [])          # chat transcript: {"role", "content", "plan"?}
S.setdefault("brief", {})             # current typed brief
S.setdefault("pending", [])           # open clarifying questions
S.setdefault("dataset", datasets.default_id())   # the active dataset configuration
S.setdefault("catalog", None)         # the active dataset's approved catalog (get_reporting_catalog)
S.setdefault("plan_fp", None)         # fingerprint of the brief the current plan describes
S.setdefault("plan", None)            # the shown plan version (trusted server-side record; see guardrails.plan_record)
S.setdefault("plan_version", 0)       # plan versions shown within the current request
S.setdefault("approved_fp", None)     # fingerprint explicitly approved via "Run report"
S.setdefault("approved_plan", None)   # guardrails.ApprovedPlan of the last approval
S.setdefault("bundle", None)          # saved report results (browser + PDF + data all use this)
S.setdefault("view", "Chat" if datasets.is_active(S.dataset) else "Catalog")
S.setdefault("last_error", None)
S.setdefault("request_id", tracing.new_request_id())  # links chat turns, approval, run and exports in LangSmith
S.setdefault("turn", 0)               # chat turns within the current request
S.setdefault("approvals", 0)          # approvals within the current request
S.setdefault("session_id", uuid.uuid4().hex[:12])  # exports must match the session that ran the report
VIEWS = ["Catalog", "Chat", "Report"]


# ---------------- startup checks ----------------
missing = ingest.missing_files()
if missing:
    st.error("Missing AdventureWorksDW files: " + ", ".join(missing))
    st.code(ingest.DOWNLOAD_HELP.format(archive=config.ARCHIVE))
    st.stop()
if not config.DB_PATH.exists():
    with st.spinner("Staging the AdventureWorksDW files and building the local reporting database…"):
        ingest.build()


# ---------------- dataset switching ----------------
CONVERSATION_KEYS = ("messages", "brief", "pending", "plan_fp", "plan", "approved_fp", "approved_plan", "last_error")


def new_conversation():
    for k in CONVERSATION_KEYS:
        S[k] = [] if k in ("messages", "pending") else ({} if k == "brief" else None)
    S.request_id, S.turn, S.approvals, S.plan_version = tracing.new_request_id(), 0, 0, 0


def switch_dataset(new_id: str):
    """A different dataset is a different approved scope: the brief, any shown or approved plan and the cached
    catalog are dropped, so every report under the new dataset needs a fresh plan and a fresh approval."""
    if new_id == S.dataset:
        return
    had_plan = bool(S.plan or S.approved_plan)
    with tracing.request(S.request_id):
        guardrails.record("dataset", "dataset_switched", "dataset_changed", plan_id=(S.plan or {}).get("plan_id"),
                          detail=f"{S.dataset} -> {new_id}")
    S.dataset, S.catalog = new_id, None
    new_conversation()
    for k in ("confirm_fields", "confirm_names", "confirm_joins"):
        S.pop(k, None)
    S.messages.append({"role": "assistant", "content":
                       f"Switched to **{datasets.raw_config(new_id)['label']}**. "
                       + ("The previous plan and its approval don't carry over: " if had_plan else "")
                       + "ask for a report and approve its new plan."})
    S.view = "Chat" if datasets.is_active(new_id) else "Catalog"


# ---------------- sidebar ----------------
with st.sidebar:
    st.title("📊 NoCodeAnalytics")
    listing = datasets.listing()
    runnable = [d["dataset_id"] for d in listing if d["runnable"]]
    if S.dataset not in runnable:      # its configuration stopped validating: fall back, dropping its plan
        switch_dataset(datasets.default_id())
    labels = {d["dataset_id"]: d["label"] for d in listing}
    choice = st.selectbox("Dataset", runnable, index=runnable.index(S.dataset), format_func=lambda i: labels[i],
                          key="dataset_select")
    if choice != S.dataset:
        switch_dataset(choice)
        st.rerun()
    for d in listing:
        if not d["runnable"]:
            st.caption(f"Not available here: {d['label']} ({d['problem']})")
    active = datasets.is_active(S.dataset)
    st.caption(f"`{datasets.version_tag(S.dataset)}` · "
               + ("✅ activated" if active else "⚠️ not activated: review the mapping"))
    S.view = st.radio("View", VIEWS, index=VIEWS.index(S.view), horizontal=True)
    if st.button("New conversation", width="stretch"):
        new_conversation()
        S.bundle = None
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
        st.caption("Guardrail decisions (neutral labels; no message text)")
        st.dataframe(pd.DataFrame(guardrails.EVENTS[-30:]), hide_index=True, width="stretch")
        st.caption(f"LangSmith tracing: {tracing.status()}")
        st.caption(f"Request ID: `{S.request_id}`")
        st.caption(f"Dataset and catalog version: `{datasets.version_tag(S.dataset)}`")


def current_brief() -> ReportBrief:
    return ReportBrief(**S.brief)


def plan_live() -> bool:
    return bool(S.plan and S.approved_fp != S.plan["fingerprint"])


def reset_request():
    """Cancel: drop the brief, open questions and plan. The next message starts a new request."""
    S.brief, S.pending, S.plan_fp, S.plan = {}, [], None, None
    S.request_id, S.turn, S.approvals, S.plan_version = tracing.new_request_id(), 0, 0, 0


def handle_message(text: str):
    S.messages.append({"role": "user", "content": text})
    if not datasets.is_active(S.dataset):
        S.messages.append({"role": "assistant", "content": "This dataset isn't activated yet, so nothing was run. "
                           "Review and activate its mapping in the **Catalog** view first."})
        return
    if S.catalog and S.catalog.get("catalog", {}).get("version_tag") != datasets.version_tag(S.dataset):
        S.catalog = None   # the configuration or catalog changed: reload the approved scope
    with st.spinner("Thinking…"):
        try:
            S.turn += 1
            out = graph.run_intake(text, S.brief, S.pending, S.catalog, S.dataset, request_id=S.request_id,
                                   turn=S.turn, has_plan=plan_live())
        except Exception as e:  # noqa: BLE001 - controlled failure: nothing is queried
            S.messages.append({"role": "assistant", "content": f"Sorry, something went wrong, so nothing was run: {e}"})
            return
    if out.get("catalog"):
        S.catalog = out["catalog"]
    route = out.get("decision", {}).get("route")
    if route != "report":
        # Blocked, out of scope, unsupported, explanation, approval hint or clarification of an unclear message:
        # the brief, open questions and any live plan stay exactly as they were.
        S.messages.append({"role": "assistant", "content": out["reply"], "status": out["status"]})
        if route == "cancel":
            reset_request()
        return
    if out["request_id"] != S.request_id:  # coordinator saw a different investigation
        S.request_id, S.turn, S.approvals, S.plan_version = out["request_id"], 1, 0, 0
    new_brief = out["brief"]
    if ReportBrief(**new_brief).fingerprint() != current_brief().fingerprint():
        S.approved_fp = None  # a changed brief invalidates any prior approval
    S.brief, S.pending = new_brief, out.get("pending", [])
    msg = {"role": "assistant", "content": out["reply"], "status": out["status"]}
    if out["status"] == "plan":
        S.plan_version += 1
        S.plan = guardrails.plan_record(new_brief, S.request_id, S.plan_version)
        S.plan_fp = S.plan["fingerprint"]
        msg.update(plan=out["plan_md"], plan_fp=S.plan_fp, plan_id=S.plan["plan_id"])
    else:
        S.plan_fp, S.plan = None, None
    S.messages.append(msg)


def cancel_plan():
    with tracing.request(S.request_id):
        guardrails.record("approval", "plan_cancelled", "plan_cancelled", plan_id=(S.plan or {}).get("plan_id"))
    tracing.flush()
    reset_request()
    S.messages.append({"role": "assistant", "content": "Plan cancelled. Nothing was run. Tell me what you'd like to "
                                                       "report on next."})


def run_approved(clicked_fp: str):
    try:  # approval is bound to the exact plan version shown, the active dataset and its catalog version
        plan = guardrails.approve(S.plan, S.brief, clicked_fp, S.request_id, S.session_id, S.dataset, S.catalog)
    except guardrails.ApprovalRejected as e:
        with tracing.request(S.request_id):
            guardrails.record("approval", "approval_rejected", e.category, blocked=True, tool_action_blocked=True)
        tracing.flush()
        S.messages.append({"role": "assistant", "content": f"{e} Nothing was run. Please review the latest plan."})
        return
    S.approved_fp, S.approved_plan = plan.fingerprint, plan
    S.approvals += 1
    with st.status("Running the approved report…", expanded=True) as status:
        st.write("Querying the approved catalog relations through MCP and drafting findings. This can take a few "
                 "minutes on CPU.")
        out = graph.run_report(plan, S.catalog, S.dataset, approval_number=S.approvals)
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


# ---------------- catalog view: mapping preview and activation ----------------
def confirmations(e: dict) -> dict:
    concepts = ", ".join(v["label"] for v in e["concepts"].values())
    return {
        "fields": "The approved source tables, column order and original headers are the right fields for this "
                  "dataset.",
        "names": f"The business names and meanings ({concepts}) are correct.",
        "joins": "The approved joins are correct (facts join Product on ProductKey and Date on the named date role); "
                 "documented-only joins and external dimensions stay outside the query scope.",
    }


def _join_table(js: list[dict]) -> pd.DataFrame:
    return pd.DataFrame([{"join": j["id"], "from": f"{j['from_table']}.{j['from_column']}",
                          "to": f"{j['to_table']}.{j['to_column']}", "meaning": j["role"],
                          "cardinality": j["cardinality"]} for j in js])


def catalog_view():
    try:
        e = reporting.effective(S.dataset)
    except datasets.DatasetConfigError as ex:
        st.error(f"This dataset configuration is not valid against its catalog: {ex}")
        return
    cat = catalog.load(e["catalog_path"])
    ident = datasets.identity(S.dataset)
    st.header(f"{e['label']}: review the approved mapping before activating")
    st.markdown(e["description"])
    st.caption(f"Dataset `{S.dataset}` v{ident['dataset_version']} (config hash {ident['config_hash']}) · catalog "
               f"`{ident['ontology_id']}` v{ident['version']} (file hash {ident['catalog_hash']}) · source "
               f"{cat['source'].get('name', '')}")
    rec = datasets.activation(S.dataset)
    if rec:
        st.success(f"Activated {rec['activated_at']} for this exact dataset and catalog version. Reports can be "
                   f"requested in Chat.")
    else:
        st.warning("Not activated. Chat and report runs stay disabled for this dataset until the mapping below is "
                   "confirmed.")
    st.info("The catalog documents more than this dataset approves. Only the approved fields, joins and metrics "
            "can reach the agents and queries; everything else is shown for context only.")

    st.subheader("What this dataset approves")
    c1, c2 = st.columns(2)
    c1.markdown("**Reports:** " + "; ".join(k.replace("_", " ") for k in e["report_templates"]))
    c1.markdown("**Channels:** " + ", ".join(e["channel_list"]))
    c1.markdown("**Approved metrics:** " + "; ".join(f"{v['label']} (by {', '.join(v.get('can_group_by', []))})"
                                                    for v in e["metrics"].values()))
    c2.markdown("**Concepts in scope:** " + ", ".join(v["label"] for v in e["concepts"].values()))
    c2.markdown("**Documented but not approved:** " + ", ".join(
        [v["label"] for v in e["unapproved_concepts"].values()] + [v["label"] for v in e["unapproved_metrics"].values()]))
    cov = reporting.coverage(S.dataset)
    c2.markdown("**Date coverage:** " + "; ".join(f"{ch} orders {v['from']} to {v['to']}"
                                                  for ch, v in cov["orders"].items())
                + (f"; daily stock {cov['inventory']['from']} to {cov['inventory']['to']}" if cov["inventory"] else ""))

    st.subheader("Source fields → business names")
    used = reporting.used_columns(S.dataset)
    only_approved = st.toggle("Only the fields this dataset approves", value=True)
    rows = [r for r in datasets.mapping_preview(S.dataset, used) if r["approved_in_dataset"] or not only_approved]
    st.caption(f"{len(rows)} fields shown. Files are pipe-delimited and headerless, so the column order (ordinal) "
               f"comes from the catalog; the original headers are kept in every query and download.")
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch",
                 column_order=["table", "ordinal", "source_header", "type", "business_name", "meaning", "role",
                               "catalog_exposure", "approved_in_dataset", "used_in_this_report"])

    st.subheader("Joins")
    st.markdown("**Approved joins (inside the query scope)**")
    st.dataframe(_join_table(e["joins"]), hide_index=True, width="stretch")
    if e["documented_only_joins"]:
        st.markdown("**Documented in the catalog, not approved for this dataset**")
        st.dataframe(_join_table(e["documented_only_joins"]), hide_index=True, width="stretch")
    st.markdown("**Outside the query scope** (external dimensions; their joins need a separate dataset approval): "
                + ", ".join(f"`{x['table']}`" for x in e["external_dimensions"].values()))
    with st.expander("What the agents can query (approved relations)"):
        for rel, r in e["relations"].items():
            st.markdown(f"- **{rel}** ({r['concept']}, from {r['source']}): {', '.join(r['columns'])}")
            st.caption(r["description"])
    with st.expander("Cross-fact rules and approved metric definitions"):
        for x in e["cross_fact_rules"]:
            st.markdown(f"- {x}")
        for k, v in e["metrics"].items():
            st.markdown(f"- **{v['label']}** (`{k}`): {v['definition']}")

    st.subheader("Confirm and activate")
    checks = {k: st.checkbox(v, value=bool(rec), key=f"confirm_{k}") for k, v in confirmations(e).items()}
    c1, c2, _ = st.columns([1, 1, 3])
    if c1.button("Activate dataset", type="primary", disabled=not all(checks.values()) or bool(rec), key="activate"):
        rec = datasets.activate(S.dataset, [k for k, v in checks.items() if v])
        guardrails.record("catalog", "dataset_activated", "mapping_confirmed", count=len(rec["approved_fields"]),
                          detail=S.dataset)
        S.catalog = None   # reload the approved scope for the next chat turn
        S.view = "Chat"
        st.rerun()
    if rec and c2.button("Deactivate", key="deactivate"):
        datasets.deactivate(S.dataset)
        guardrails.record("catalog", "dataset_deactivated", "mapping_withdrawn", detail=S.dataset)
        st.rerun()


# ---------------- chat view ----------------
def chat_view():
    st.header(f"Ask for a report · {datasets.raw_config(S.dataset)['label']}")
    if not datasets.is_active(S.dataset):
        st.info("Review and activate this dataset's mapping first, so reports use confirmed fields and joins.")
        if st.button("Open the catalog review", key="to_catalog"):
            S.view = "Catalog"
            st.rerun()
        return
    if all(m["role"] == "assistant" for m in S.messages):
        ex = datasets.raw_config(S.dataset).get("examples", [])
        if ex:
            st.caption("e.g. " + " or ".join(f"“{x}”" for x in ex))
    for i, m in enumerate(S.messages):
        with st.chat_message(m["role"]):
            if m["content"] and m.get("status") == "blocked":
                st.error(m["content"])
            elif m["content"]:
                st.markdown(m["content"])
            if m.get("plan"):
                with st.container(border=True):
                    st.markdown("#### Proposed report" + (f" · plan {m['plan_id']}" if m.get("plan_id") else ""))
                    st.markdown(m["plan"])
                    live = m.get("plan_fp") == S.plan_fp and S.approved_fp != m.get("plan_fp")
                    if live:
                        c1, c2, c3 = st.columns([1, 1, 3])
                        if c1.button("▶ Run report", key=f"run_{i}", type="primary"):
                            run_approved(m["plan_fp"])
                            st.rerun()
                        if c2.button("✕ Cancel", key=f"cancel_{i}"):
                            cancel_plan()
                            st.rerun()
                        c3.caption("To revise, type the change below (e.g. “use 10 days” or “internet only”). "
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
def _fmt_table(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    if "review_status" in out:
        out["review_status"] = out["review_status"].map(lambda s: STATUS_LABELS.get(s, s).split(" (")[0])
    return out


def report_view(diag: bool):
    b = S.bundle
    if not b:
        st.info("No report yet. Ask for one in the Chat view and approve the plan.")
        return
    n, t, brief = b["narrative"], b["totals"], b["brief"]
    st.header(n["title"])
    st.caption(f"{(b.get('dataset') or {}).get('label', brief.get('dataset_id'))} · "
               f"Orders {b['period_start']} to {b['period_end_incl']} ({b['period_label']}) · channels: "
               f"{', '.join(brief['channels']) or b['chart_ctx'].get('channels', '')}"
               + (f" · stock on {brief['as_of_date']} · threshold {brief['cover_threshold_days']} days"
                  if brief.get("report_type") == "stock_review" else "")
               + f" · generated {b['created_at']} · run {b['run_id']} · approved plan {b.get('plan_id')}"
               + f" · version `{brief.get('catalog_version')}`"
               + (f" · LangSmith request ID `{b.get('request_id')}`" if tracing.enabled() else ""))
    for note in b.get("result_notes", []):
        st.error(note)
    for note in b.get("data_notes", []):
        st.warning(note)
    if brief.get("dataset_id") != S.dataset:
        st.info("This report was run on another dataset. It stays as it was approved; new requests use the "
                "active dataset and need their own approval.")
    elif current_brief().fingerprint() != b["brief_fingerprint"]:
        st.warning("You've changed the request since this report was run. This report shows the last approved run.")

    # downloads: built from the saved bundle only — no model call, no query
    c1, c2, _ = st.columns([1, 1, 2])
    sid = S.session_id  # captured now: the download callbacks run on another thread at click time
    c1.download_button("⬇ Download PDF", data=lambda: exports.traced_pdf(b, sid), file_name=exports.pdf_file(b),
                       mime="application/pdf", on_click="ignore", type="primary", key=f"pdf_{b['run_id']}")
    fn, mime = exports.data_file(b)
    c2.download_button("⬇ Download data", data=lambda: exports.traced_data(b, sid), file_name=fn, mime=mime,
                       on_click="ignore", key=f"data_{b['run_id']}",
                       help="ZIP of the full product table, a labelled FILTERED review list and any follow-up "
                            "movements" if fn.endswith(".zip") else "The exact result table used in the report")

    # KPIs
    if "stock_review" in b["tables"]:
        k = st.columns(5)
        k[0].metric("Products matched", f"{t['matched_products']:,}", "positive orders + stock record",
                    delta_color="off")
        k[1].metric(f"Below {t['cover_threshold_days']} days of cover", f"{t['below_threshold']:,}",
                    "positive stock", delta_color="off")
        k[2].metric("Zero stock", f"{t['zero_stock']:,}")
        k[3].metric("Negative balance", f"{t['negative_balance']:,}", "reconciliation exceptions", delta_color="off")
        k[4].metric("No stock record", f"{t['no_stock_record']:,}", "unknown inventory", delta_color="off")
        st.caption(f"Units ordered: {t['units_ordered']:,} ({metrics.units_text(t)}) · "
                   f"{t['products_to_review']} products to review · "
                   f"{t['covered']} at or above the threshold")
    elif "gross_margin" in b["tables"]:
        k = st.columns(4)
        k[0].metric("Products ranked", f"{t['products_ranked']:,}", f"{t['currency']} sales only", delta_color="off")
        k[1].metric("Overall gross margin", f"{t['overall_gross_margin_pct']}%")
        k[2].metric("Highest gross margin", f"{t['highest_gross_margin_pct']}%")
        k[3].metric("Lowest gross margin", f"{t['lowest_gross_margin_pct']}%")
        st.caption(f"{t['currency']} sales amount {t['sales_amount']:,.2f} · total product cost "
                   f"{t['total_product_cost']:,.2f} · lines in other currencies excluded, not converted · product "
                   f"cost only, not all business expenses")
    else:
        by = t.get("by_channel", {})
        k = st.columns(2 + len(by))
        k[0].metric("Products ordered", f"{t['products_with_orders']:,}")
        k[1].metric("Units ordered", f"{t['units_ordered']:,}")
        for i, (ch, v) in enumerate(by.items()):
            k[2 + i].metric(f"{ch} units", f"{v:,}")

    if n.get("summary"):
        st.markdown(n["summary"])
    for w in b["coverage_warnings"]:
        st.warning(w)

    # charts — same renderers and data as the PDF
    cols = st.columns(2)
    for i, cid in enumerate(n["charts"]):
        fig = charts.render(cid, b["tables"], b["chart_ctx"])
        cols[i % 2].pyplot(fig, width="stretch")
        plt.close(fig)

    tabs = exports.data_tables(b)
    if "products_to_review" in tabs:
        st.subheader(f"Products to review ({len(tabs['products_to_review'])})")
        st.dataframe(_fmt_table(tabs["products_to_review"]), hide_index=True, width="stretch")
        st.caption("Days of cover = positive closing UnitsBalance ÷ (units ordered ÷ days in the order period). Zero "
                   "and negative balances and missing stock records get no cover figure.")
        with st.expander(f"All products with orders ({len(tabs['stock_review'])}) — product_stock_review.csv"):
            st.dataframe(_fmt_table(tabs["stock_review"]), hide_index=True, width="stretch")
    if "gross_margin" in tabs:
        st.subheader(f"Gross margin % by product, highest first ({t['currency']} sales)")
        st.dataframe(tabs["gross_margin"], hide_index=True, width="stretch",
                     column_config={"gross_margin_pct": st.column_config.NumberColumn(format="%.1f%%")})
    if "sales_by_product" in tabs:
        st.subheader("Units ordered by product")
        st.dataframe(tabs["sales_by_product"].sort_values("units_ordered", ascending=False), hide_index=True,
                     width="stretch")

    st.subheader("Findings")
    for f in n["findings"]:
        tag = "🔎 Observed" if f["kind"] == "observed" else "💭 Hypothesis (not established by these data)"
        st.markdown(f"- **{tag}:** {f['text']}")
    if b.get("followup"):
        with st.container(border=True):
            st.markdown("**Follow-up check**")
            st.markdown(b["followup"]["reason"])
            st.caption("Rule (approved in the plan): " + b["followup"]["rule"])
            if "followup_movements" in tabs:
                st.dataframe(tabs["followup_movements"], hide_index=True, width="stretch")
    if n.get("recommendation"):
        st.success("**Recommendation:** " + n["recommendation"])
    if n.get("evidence_gap"):
        st.info("**Evidence gap:** " + n["evidence_gap"])

    with st.expander("Methodology and data limitations"):
        for v in b.get("metric_explanations", {}).values():
            st.markdown(f"- {v}")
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


if S.view == "Catalog":
    catalog_view()
elif S.view == "Chat":
    chat_view()
else:
    report_view(show_diag)
    if datasets.is_active(S.dataset) and (prompt := st.chat_input("Ask for a change or a new report…")):
        S.view = "Chat"
        handle_message(prompt)
        st.rerun()
