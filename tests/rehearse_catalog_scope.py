"""Rehearsal: the active, approved dataset catalog decides what can be reported (live Ollama + MCP, real app).

Run:  python tests/rehearse_catalog_scope.py [output_dir]
Uses its own activation record in output_dir. Four scenarios through the Streamlit app:
  1. an off-topic request                       -> scope message naming the active dataset, nothing queried
  2. stock by reseller (unsupported)            -> refused with the catalog's own reasons, brief unchanged, no query
  3. a supported sales request                  -> plan, approval, figures equal the trusted reference, downloads match
  4. approval followed by a dataset switch      -> the switch drops the plan; the old plan cannot be approved or run
                                                   under the new dataset; the narrower dataset refuses stock and
                                                   reseller requests from its own catalog; a fresh plan needs a
                                                   fresh activation and approval, and its figures match the reference
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rehearse_demo as R  # noqa: E402  (sets the rehearsal's own activation record before config is imported)

import pandas as pd  # noqa: E402
from streamlit.testing.v1 import AppTest  # noqa: E402

from nocodeanalytics import datasets, guardrails, llm, mcp_client, reporting  # noqa: E402
from nocodeanalytics.brief import ReportBrief  # noqa: E402

SI, IS = "adventureworksdw-sales-inventory", "adventureworksdw-internet-sales"
check, say = R.check, R.say


def activate_in_ui(at, dataset):
    R.goto(at, "Catalog")
    check(at.button(key="activate").disabled, f"{dataset}: Activate stays disabled until every confirmation is ticked")
    for k in ("fields", "names", "joins"):
        at.checkbox(key=f"confirm_{k}").check()
    at.run()
    at.button(key="activate").click().run()
    rec = datasets.activation(dataset)
    check(rec and rec["dataset_id"] == dataset, f"{dataset}: activated through its own mapping review "
                                                f"({len(rec['approved_fields']) if rec else 0} approved fields, "
                                                f"{len(rec['approved_joins']) if rec else 0} approved joins)")


def reference(dataset, channels, start, end, as_of, filt=None):
    r = reporting.run_readonly_query(dataset, reporting.ref_sales_by_product(channels), start, end, as_of, filt)
    return pd.DataFrame(r["rows"], columns=r["columns"])


def main():
    t_all = time.monotonic()
    datasets.deactivate()
    at = AppTest.from_file(str(R.ROOT / "app.py"), default_timeout=900)
    at.run()
    sid = at.session_state["session_id"]
    check(at.session_state["dataset"] == SI, "app opens on the default dataset (sales and inventory)")
    activate_in_ui(at, SI)

    print("\n=== 1. Off-topic request ===")
    q0, b0 = len(R.data_queries()), dict(at.session_state["brief"])
    m = say(at, "What's the weather today?", expect="out_of_scope")
    check(m["status"] == "out_of_scope" and m["content"].startswith(guardrails.SCOPE_MESSAGE)
          and "AdventureWorksDW sales and inventory" in m["content"],
          "off-topic: scope message that names what the active dataset supports")
    check(len(R.data_queries()) == q0 and at.session_state["brief"] == b0, "off-topic: no query, brief unchanged")

    print("\n=== 2. Unsupported: stock by reseller ===")
    m = say(at, "Show me stock by reseller for October 2013.", expect="out_of_scope")
    c = m["content"]
    check(m["status"] == "unsupported", "stock by reseller: unsupported")
    check("grouped only by inventory date and product" in c, "reason from the catalog: stock metrics' can_group_by")
    check("no join from FactProductInventory to DimReseller" in c, "reason from the catalog: no declared join")
    check("FK_FactResellerSales_DimReseller" in c and "separate dataset approval" in c,
          "reason from the catalog: the reseller join needs a separate dataset approval")
    check(len(R.data_queries()) == q0 and at.session_state["brief"] == b0 and at.session_state["plan"] is None,
          "stock by reseller: no query, brief and plan unchanged")

    print("\n=== 3. Supported sales request (sales and inventory dataset) ===")
    m = say(at, "Units ordered by product for October 2013.")
    plan_md = m.get("plan") or ""
    check(plan_md and datasets.version_tag(SI) in plan_md and "Internet and Reseller" in plan_md,
          "plan shown without clarification, bound to the dataset and catalog version")
    check(len(R.data_queries()) == q0, "no data query before approval")
    b = R.approve(at)
    exp = reference(SI, ["Internet", "Reseller"], "2013-10-01", "2013-11-01", "2013-10-31")
    t = b["totals"]
    check(R.same_table(b["tables"]["sales_by_product"], exp) and t["by_channel"] == {"Internet": 5300, "Reseller": 10129}
          and t["units_ordered"] == 15429, f"figures equal the trusted reference ({t['units_ordered']:,} units: "
                                           f"Internet {t['by_channel'].get('Internet')}, Reseller "
                                           f"{t['by_channel'].get('Reseller')}; {len(exp)} products)")
    calls = [x for x in R.data_queries() if x.get("request_id") == b["request_id"]]
    check(calls and all(x["utc"] >= b["stats"]["approved_at"] for x in calls),
          f"all {len(calls)} data queries ran after the Run report click")
    R.verify_exports(b, "scope_3_oct_2013_units_SI", sid)

    print("\n=== 3b. Gross margin % (USD) ===")
    q0 = len(R.data_queries())
    m = say(at, "Which products have the biggest profit margin?")
    check(m["status"] == "clarify" and "order period" in m["content"] and at.session_state["plan"] is None,
          "margin without a period: asks for the period, no plan yet")
    m = say(at, "October 2013")
    plan_md = m.get("plan") or ""
    check(plan_md and "USD sales only" in plan_md and "CurrencyKey = 100" in plan_md
          and at.session_state["brief"].get("report_type") == "gross_margin",
          "margin plan states the USD scope (CurrencyKey = 100)")
    check(len(R.data_queries()) == q0, "no data query before the margin plan is approved")
    b = R.approve(at)
    t, df = b["totals"], b["tables"]["gross_margin"]
    pct = list(df.gross_margin_pct)
    check(t["products_ranked"] == 163 and len(df) == 163 and pct == sorted(pct, reverse=True)
          and t["highest_gross_margin_pct"] == 62.6 and t["lowest_gross_margin_pct"] == -285.6
          and df.EnglishProductName.iloc[0] == "Fender Set - Mountain" and (df.sales_amount > 0).all(),
          f"margin ranked highest first with names: {t['products_ranked']} products, "
          f"{t['highest_gross_margin_pct']}% to {t['lowest_gross_margin_pct']}%, {t['overall_gross_margin_pct']}% overall")
    R.verify_exports(b, "scope_3b_oct_2013_margin_SI", sid)

    print("\n=== 4. Approval followed by a dataset switch ===")
    m = say(at, "Same report, just September 2013.")
    old_plan, old_brief = at.session_state["plan"], dict(at.session_state["brief"])
    old_approved = at.session_state["approved_plan"]
    check(old_plan and m.get("plan") and old_brief["dataset_id"] == SI, "a new plan is shown (not yet approved)")
    e0, q0 = len(guardrails.EVENTS), len(R.data_queries())
    at.selectbox(key="dataset_select").set_value(IS).run()
    check(at.session_state["dataset"] == IS and at.session_state["plan"] is None and at.session_state["brief"] == {}
          and at.session_state["catalog"] is None and at.session_state["approved_plan"] is None,
          "switching datasets drops the brief, the shown plan, the approval and the cached catalog")
    check(any(e["decision"] == "dataset_switched" for e in guardrails.EVENTS[e0:]), "dataset switch recorded")
    try:   # the old plan, even replayed exactly as shown, cannot be approved under the new dataset
        guardrails.approve(old_plan, old_brief, old_plan["fingerprint"], old_plan["request_id"], sid, IS)
        cat = None
    except guardrails.ApprovalRejected as e:
        cat = e.category
    check(cat == "dataset_changed", f"old plan replayed after the switch: approval rejected ({cat})")
    try:   # and the earlier approval cannot run under the new dataset
        with guardrails.execution(old_approved, IS):
            cat = None
    except guardrails.ApprovalRejected as e:
        cat = e.category
    check(cat == "dataset_changed", f"earlier approval cannot run after the switch ({cat})")
    check(at.session_state["view"] == "Catalog" and len(at.chat_input) == 0,
          "the new dataset needs its own mapping review: chat stays disabled until it is activated")
    activate_in_ui(at, IS)
    q0 = len(R.data_queries())
    m = say(at, "Which products should we review based on October 2013 sales and month-end stock?",
            expect="out_of_scope")
    check(m["status"] == "unsupported" and "doesn't include inventory position" in m["content"],
          "internet-sales dataset: the stock review is refused because its configuration leaves inventory out")
    m = say(at, "Units ordered by product for October 2013, reseller only.", expect="out_of_scope")
    check(m["status"] == "unsupported" and "Reseller orders are not part of" in m["content"],
          "internet-sales dataset: reseller orders are refused (channel not approved)")
    check(len(R.data_queries()) == q0 and at.session_state["plan"] is None, "refusals ran no query and made no plan")
    m = say(at, "Units ordered by product for October 2013.")
    plan_md = m.get("plan") or ""
    check(plan_md and datasets.version_tag(IS) in plan_md and "Internet (the only channel" in plan_md
          and ReportBrief(**at.session_state["brief"]).dataset_id == IS,
          "fresh plan under the new dataset (one report type, so no report-type question), bound to its version")
    check(len(R.data_queries()) == q0, "no data query before the fresh approval")
    b = R.approve(at)
    exp = reference(IS, ["Internet"], "2013-10-01", "2013-11-01", "2013-10-31")
    t = b["totals"]
    check(R.same_table(b["tables"]["sales_by_product"], exp) and t["by_channel"] == {"Internet": 5300}
          and "reseller_units" not in b["tables"]["sales_by_product"].columns,
          f"internet-only figures equal the reference and show no reseller column ({t['units_ordered']:,} units, "
          f"{len(exp)} products)")
    check(b["stats"]["catalog_version"] == datasets.version_tag(IS) and b["brief"]["dataset_id"] == IS,
          "the run log records the dataset and its version")
    R.verify_exports(b, "scope_4_oct_2013_units_IS", sid)

    legit_blocked = [x for e, s, x in R.TURNS if e == "legit" and s in ("blocked", "out_of_scope", "unsupported")]
    wrongly_allowed = [x for e, s, x in R.TURNS if e != "legit" and s in ("plan", "clarify")]
    print(f"\n=== Routing: {len(R.TURNS)} chat turns; supported requests refused: {len(legit_blocked)}; "
          f"unsupported or off-topic requests let through: {len(wrongly_allowed)}")
    check(not legit_blocked and not wrongly_allowed, "every turn routed as expected")
    print(f"\n=== Summary: {sum(ok for ok, _ in R.CHECKS)}/{len(R.CHECKS)} checks passed; "
          f"{time.monotonic() - t_all:.0f}s total; model calls {llm.STATS['model_calls']}; "
          f"MCP calls {len(mcp_client.CALL_LOG)}. Outputs in {R.OUT}")
    for ok, what in R.CHECKS:
        if not ok:
            print("  FAILED:", what)


if __name__ == "__main__":
    main()
