"""End-to-end demo rehearsal through the real Streamlit app (live Ollama + MCP). Slow: several minutes on CPU.

Run:  python tests/rehearse_demo.py [output_dir]
Saves each run's PDF and data download to output_dir and prints acceptance checks.
"""
from __future__ import annotations

import io
import sys
import time
import zipfile
from pathlib import Path

import pandas as pd
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from nocodeanalytics import exports, llm, mcp_client, reporting  # noqa: E402

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "build" / "rehearsal")
OUT.mkdir(parents=True, exist_ok=True)
CHECKS: list[tuple[bool, str]] = []


def check(ok, what):
    CHECKS.append((bool(ok), what))
    print(("  PASS " if ok else "  FAIL ") + what, flush=True)


def data_queries():
    return [c for c in mcp_client.CALL_LOG if c["tool"] == "run_readonly_query"]


def say(at, text):
    print(f"\n>>> USER: {text}", flush=True)
    if at.session_state["view"] != "Chat":  # after a run the app shows the Report view
        at.session_state["view"] = "Chat"
        at.run(timeout=900)
    t0 = time.monotonic()
    at.chat_input[0].set_value(text).run(timeout=900)
    last = at.session_state["messages"][-1]
    print(f"<<< ASSISTANT ({time.monotonic() - t0:.0f}s): {last['content'][:700]}")
    if last.get("plan"):
        print("    [PLAN]\n    " + last["plan"].replace("\n", "\n    "))
    return last


def approve(at):
    msgs = at.session_state["messages"]
    idx = max(i for i, m in enumerate(msgs) if m.get("plan"))
    t0 = time.monotonic()
    at.button(key=f"run_{idx}").click().run(timeout=1800)
    print(f"    [RUN] {time.monotonic() - t0:.0f}s", flush=True)
    return at.session_state["bundle"]


def verify_exports(b, tag):
    # Same calls as the app's download buttons (traced as export_pdf / export_data when tracing is on)
    pdf = exports.traced_pdf(b)
    (OUT / f"{tag}.pdf").write_bytes(pdf)
    check(pdf[:5] == b"%PDF-" and len(pdf) > 10_000, f"{tag}: PDF generated ({len(pdf):,} bytes)")
    data = exports.traced_data(b)
    fn, mime = exports.data_file(b)
    (OUT / f"{tag}_{fn}").write_bytes(data)
    if fn.endswith(".zip"):
        z = zipfile.ZipFile(io.BytesIO(data))
        names = z.namelist()
        got = pd.read_csv(z.open("chart_data_by_lead_source.csv"))
    else:
        names = [fn]
        got = pd.read_csv(io.BytesIO(data))
    exp = b["tables"]["by_source"]
    same = got.round(10).equals(exp.reset_index(drop=True).round(10).astype(got.dtypes.to_dict()))
    check(same, f"{tag}: downloaded chart table equals the browser table ({fn}: {names})")
    return names


def ref_rows(start, end, sources=None):
    r = reporting.run_readonly_query(reporting.REF_BY_SOURCE, start, end, sources)
    return pd.DataFrame(r["rows"], columns=r["columns"]).set_index("lead_source")


def main():
    t_all = time.monotonic()
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=900)
    at.run()

    print("\n=== 1. Messy request ===")
    q0 = len(data_queries())
    m = say(at, "Can you pull the Q1 seller numbers by channel? I need to know who actually did well. Leave the duds "
                "out of the download, but show me conversion rates. Flag anything we should follow up on.")
    check("year" in m["content"].lower(), "asks which year for Q1")
    check("did well" in m["content"].lower(), "asks what 'did well' means")
    check("activated sellers" in m["content"].lower(), "asks about the filtered detail export scope")
    m = say(at, "2018. Did well means the seller made a first sale within 30 days, but show me both rates. And yes, "
                "the download should list only the activated sellers.")
    check(m.get("plan"), "shows a plan after clarification")
    check(len(data_queries()) == q0, "no data query before approval")
    b = approve(at)
    check(b and b["period_label"] == "Q1 2018", "report bundle saved for Q1 2018")
    ref = ref_rows("2018-01-01", "2018-04-01")
    bs = b["tables"]["by_source"].set_index("lead_source")
    check(bs[ref.columns].equals(ref.loc[bs.index]), "browser figures match the Q1 reference query")
    check(b["brief"]["detail_extract"] == "activated_sellers" and (b["tables"]["detail"].activated_30d == 1).all(),
          f"detail extract is activated sellers only ({len(b['tables']['detail'])} rows); chart table unfiltered")
    check(b["followup"] is not None, f"follow-up decided: {b['followup']['reason'] if b['followup'] else None}")
    names = verify_exports(b, "1_q1_2018")
    check(any("FILTERED" in n for n in names), "filtered detail CSV is labelled separately in the ZIP")
    print("    findings:", *[f"\n     - [{f['kind']}] {f['text']}" for f in b["narrative"]["findings"]])
    print("    recommendation:", b["narrative"]["recommendation"], "| gap:", b["narrative"]["evidence_gap"])
    print("    stats:", b["stats"])

    print("\n=== 2. Correction ===")
    q0 = len(data_queries())
    m = say(at, "Actually, make it April 2018 and just paid search. Same thing.")
    check(m.get("plan") and "paid_search" in m["plan"] and "April 2018" in m["plan"], "revised plan for April 2018 paid_search")
    check(at.session_state["approved_fp"] is None, "changed brief invalidated the prior approval")
    check(len(data_queries()) == q0, "no data query before fresh approval")
    b = approve(at)
    bs = b["tables"]["by_source"].set_index("lead_source")
    ref = ref_rows("2018-04-01", "2018-05-01", ["paid_search"])
    full = ref_rows("2018-04-01", "2018-05-01")
    check(list(bs.index) == ["paid_search"] and bs[ref.columns].equals(ref), "April paid_search figures match reference")
    check(tuple(ref.loc["paid_search"]) == tuple(full.loc["paid_search"]), "attribution precedes channel filtering")
    check(b["brief"]["detail_extract"] == "activated_sellers", "export scope carried forward")
    check(b["followup"] and not b["followup"]["triggered"], f"follow-up stopped: {b['followup']['reason'] if b['followup'] else None}")
    verify_exports(b, "2_apr_2018_paid_search")
    print("    stats:", b["stats"])

    print("\n=== 3. Direct request ===")
    q0 = len(data_queries())
    m = say(at, "Count qualified leads first contacted from 1 January through 31 March 2018 by lead source and give me a CSV.")
    check(m.get("plan"), "plan shown with no clarification")
    check(len(data_queries()) == q0, "no data query before approval")
    b = approve(at)
    check(b["followup"] is None and "segment_drilldown" not in b["tables"], "no second investigation")
    check(list(b["tables"]["by_source"].columns[:2]) == ["lead_source", "qualified_leads"]
          and b["totals"]["qualified_leads"] == 3343, "qualified leads by source (3,343 total)")
    names = verify_exports(b, "3_direct_q1_leads")
    check(len(names) == 1 and names[0].endswith(".csv"), "single CSV download")
    print("    stats:", b["stats"])

    print(f"\n=== Summary: {sum(ok for ok, _ in CHECKS)}/{len(CHECKS)} checks passed; "
          f"{time.monotonic() - t_all:.0f}s total; model calls {llm.STATS['model_calls']}; "
          f"MCP calls {len(mcp_client.CALL_LOG)}. Outputs in {OUT}")
    for ok, what in CHECKS:
        if not ok:
            print("  FAILED:", what)


if __name__ == "__main__":
    main()
