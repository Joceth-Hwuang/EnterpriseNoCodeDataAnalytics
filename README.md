# Olist seller-funnel reporting assistant (local demo)

A business user asks for an Olist seller-funnel report in plain English. The app clarifies anything it would
otherwise have to guess, shows a plain-English plan, and waits for **Run report**. Only then does it run SQL
through MCP over local Olist data. It shows a browser report and offers two downloads: a PDF and the data.
Both downloads come from the same saved run, so clicking them starts no new model call or query.

## Quick start

```bash
# 1. Python env (Python 3.12+; tested on 3.14)
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 2. Data: put the four CSVs in data/ (see below), then build the reporting DB (~2 s)
python -m olist_demo.ingest

# 3. Models: Ollama must be running locally with qwen3:8b
ollama pull qwen3:8b
ollama list            # check exact tags on the instance the app will use

# 4. Run
streamlit run app.py   # then open http://localhost:8501 in your browser
```

The app builds the database itself on first launch if `build/olist_reporting.db` is missing.
`.streamlit/config.toml` runs Streamlit headless, because WSL has no browser launcher. Open the URL yourself;
from Windows, `localhost` reaches the WSL server.

### Required CSVs (`data/`)

| File | Kaggle dataset |
| --- | --- |
| `olist_marketing_qualified_leads_dataset.csv` | [Olist Marketing Funnel](https://www.kaggle.com/datasets/olistbr/marketing-funnel-olist) |
| `olist_closed_deals_dataset.csv` | Olist Marketing Funnel |
| `olist_order_items_dataset.csv` | [Olist Brazilian E-Commerce](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce) |
| `olist_orders_dataset.csv` | Olist Brazilian E-Commerce |

```bash
kaggle datasets download -d olistbr/marketing-funnel-olist -p data --unzip
kaggle datasets download -d olistbr/brazilian-ecommerce -p data --unzip
```

Paths are configurable with `OLIST_DATA_DIR`, `OLIST_LEADS_CSV`, `OLIST_DEALS_CSV`, `OLIST_ITEMS_CSV`,
`OLIST_ORDERS_CSV` and `OLIST_DB_PATH`.

### Model settings

All three roles default to `qwen3:8b`. Change them with environment variables, for example:

```bash
COORDINATOR_MODEL=qwen3:8b SQL_MODEL=qwen3:8b REPORT_MODEL=qwen3:8b streamlit run app.py
```

| Role | Default | Notes |
| --- | --- | --- |
| Coordinator | `qwen3:8b` | Handles clarification, the brief and the plan. Thinking mode is off for speed. |
| SQL specialist | `qwen3:8b` | `sqlcoder:7b` was tested on the three reference tasks and failed all three: it invented a column, called a nonexistent function, and added a 2019–2020 date filter. Qwen matched all three. |
| Report writer | `qwen3:8b` | `qwen3:4b` is not installed here, so there is no smaller latency fallback. |

Other settings: `OLLAMA_HOST`, `MODEL_TIMEOUT_S`, `QUERY_ROW_CAP` (5000), `QUERY_DEADLINE_S` (10), and the
follow-up rule `DRILL_MIN_SIGNED_SELLERS` (20) and `DRILL_MIN_GAP_PTS` (5). All are in `olist_demo/config.py`.

## How it works

The full end-to-end flowchart, plus a zoomed-in view of one guarded query, is in
[docs/flowchart.md](docs/flowchart.md). A slide-ready version (1920×1080) is
[docs/olist-workflow.svg](docs/olist-workflow.svg); regenerate it with `python docs/make_workflow_svg.py`.
In summary:

```mermaid
flowchart LR
    U(["User message"]) --> I["Intake graph<br/>catalog metadata → coordinator qwen3:8b → typed brief"]
    I --> Q{"Complete?"}
    Q -- "needs clarification" --> A["Clarifying questions"] --> U
    Q -- "out of scope" --> X["Explain supported metrics"] --> U
    Q -- yes --> P["Plain-English plan<br/>nothing queried"]
    P -- "change typed" --> U
    P -- "Run report" --> R["Run graph<br/>SQL agent → MCP guarded query → Python rates<br/>→ optional one drill-down → detail extract<br/>→ report writer"]
    R --> B[("Saved bundle")]
    B --> V["Report view"]
    B --> D1["Download PDF"]
    B --> D2["Download data<br/>CSV or ZIP"]
    R -.->|FastMCP stdio| DB[("SQLite<br/>read-only")]
```

- **Trusted query layer** (`olist_demo/reporting.py`). For each query the tool builds a TEMP relation `funnel`
  (one row per lead) from vetted SQL, with the approved dates and sources bound as parameters. Seller
  attribution happens across the whole date cohort *before* the source filter. Agent SQL runs under a SQLite
  authorizer that allows reads only from `funnel`'s listed columns and a whitelist of functions. Writes, raw
  tables, `sqlite_master`, PRAGMA, multi-statement and recursive SQL are rejected. A row cap and a query
  deadline apply.
- **SQL specialist**. Drafts one SELECT for a named query spec. The result is compared with a trusted
  reference query. On a mismatch or error the specialist gets one corrective retry. If the retry also fails,
  the reference result is used and the activity log says so.
- **Python** computes every rate (zero denominators show as "n/a"), applies the follow-up rule, renders the
  charts and builds the exports. It never runs model-generated Python.
- **Report writer**. Receives pre-ranked figures with small samples marked. Returns chart choices from a fixed
  set, findings tagged *observed* or *hypothesis*, and either a recommendation or an evidence gap. Any finding
  that quotes a percentage not present in the figures is dropped.
- **Approval gate**. Any change to the brief produces a new fingerprint, which clears the previous approval
  and shows a revised plan. The plan and the result bundle are kept in `st.session_state`, so reruns and
  download clicks never query again. The diagnostics panel lists every MCP call with its phase.

### Project layout

| Path | Purpose |
| --- | --- |
| `app.py` | Streamlit UI: the Chat and Report views, the approval gate, downloads and diagnostics |
| `olist_demo/config.py` | Editable settings: paths, models, guardrails and the follow-up rule (env-overridable) |
| `olist_demo/ingest.py` | Builds the SQLite reporting DB from the CSVs and profiles coverage |
| `olist_demo/reporting.py` | Trusted layer: metric definitions, cohort and attribution SQL, guarded executor, reference queries |
| `olist_demo/mcp_server.py`, `mcp_client.py` | FastMCP stdio server (two read-only tools) and a persistent sync client |
| `olist_demo/brief.py` | Typed `ReportBrief`, date and source parsing, clarifying questions, plan text |
| `olist_demo/coordinator.py` | Coordinator agent: turns each message into brief updates and picks the next step |
| `olist_demo/sql_agent.py` | SQL specialist: query specs, drafting, and result checks against the reference |
| `olist_demo/report_agent.py` | Report writer: findings, recommendation or evidence gap, grounding check, fallback |
| `olist_demo/graph.py` | LangGraph intake and run graphs, run telemetry |
| `olist_demo/metrics.py`, `charts.py`, `exports.py` | Rates and the follow-up rule, fixed chart renderers, PDF and CSV/ZIP export |
| `olist_demo/llm.py`, `log.py` | Ollama wrapper with call counting; terminal progress logging |
| `tests/test_reporting.py` | Fast unit tests: reference numbers, boundary cases, guardrails |
| `tests/rehearse_demo.py` | End-to-end demo rehearsal through the real app (live models) |
| `docs/flowchart.md` | End-to-end flowchart (Mermaid) |
| `docs/olist-workflow.svg`, `make_workflow_svg.py` | Presentation workflow diagram and its generator |

### Metric definitions

| Metric | Definition |
| --- | --- |
| Qualified leads | Distinct `mql_id` first contacted in `[start, end)`. Q1 2018 = 1 Jan up to but excluding 1 Apr 2018. |
| Signup (60 days) | Recorded win from day 0 through day 60 after first contact. The rate's denominator is all qualified leads. |
| Signed sellers | Distinct sellers, each credited to its earliest qualifying win in the cohort (ties broken by first contact, then `mql_id`). The source filter is applied after attribution. |
| Activated seller | The seller's earliest order that was placed at or after signing, within 30 days (by purchase time), and ultimately delivered. Duplicate items in one order are collapsed. |
| Activation rate | Activated ÷ all signed sellers. Signed sellers with no observed order stay in the denominator. |

### Data profile (as built)

- 8,000 leads (first contact 2017-06-14 → 2018-05-31). 842 deals, all matched to a lead. No seller ID repeats
  across deals.
- 60 leads have no origin; they are grouped with the dataset's own `unknown` origin (1,099 leads).
- Only 380 of 842 signed sellers appear in the order sample at all, so activation is a lower bound.
- Dense order coverage ends 2018-08-31. Later cohorts get a coverage warning.
- One deal is dated before its lead's first contact; the day 0–60 window excludes it.

## Reference numbers (rehearsal baseline)

Q1 2018 (first contact 2018-01-01 to 2018-03-31), by lead source:

| Source | Leads | Signups ≤60d | Signup rate | Signed sellers | Activated ≤30d | Activation rate |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| organic_search | 1,043 | 121 | 11.6% | 121 | 18 | 14.9% |
| paid_search | 644 | 76 | 11.8% | 76 | 16 | 21.1% |
| unknown | 514 | 98 | 19.1% | 98 | 16 | 16.3% |
| social | 457 | 29 | 6.3% | 29 | 2 | 6.9% |
| direct_traffic | 227 | 29 | 12.8% | 29 | 5 | 17.2% |
| email | 203 | 7 | 3.4% | 7 | 1 | 14.3% |
| referral | 113 | 6 | 5.3% | 6 | 2 | 33.3% |
| other | 77 | 2 | 2.6% | 2 | 0 | 0.0% |
| display | 45 | 2 | 4.4% | 2 | 0 | 0.0% |
| other_publicities | 20 | 3 | 15.0% | 3 | 0 | 0.0% |
| **Total** | **3,343** | **373** | **11.2%** | **373** | **60** | **16.1%** |

- **Follow-up trigger (Q1 2018):** social has 29 signed sellers and 6.9% activation, 9.2 points below the 16.1%
  overall rate. That triggers one business-segment drill-down for social.
- **April 2018, paid_search only:** 272 leads, 39 signups (14.3%), 7 of 39 activated (17.9%). These are the
  same as the paid_search row of the unfiltered April run. With only one channel in scope the follow-up rule
  has nothing to compare against, so it stops and says so.
- `pytest tests` checks these numbers against an independent pandas implementation. It also covers the
  boundary cases (day 60 vs 61, a win before first contact, a first sale at exactly +30 days vs +30 days + 1s,
  late delivery, a cancelled first order, duplicate items, earliest-win attribution) and the guardrails.

## Demo script

1. **Messy request:** “Can you pull the Q1 seller numbers by channel? I need to know who actually did well.
   Leave the duds out of the download, but show me conversion rates. Flag anything we should follow up on.”
   The app asks for the year, what “did well” means, and whether the filtered download means an
   activated-sellers-only detail file. Answer: “2018. Did well means the seller made a first sale within 30
   days, but show me both rates. And yes, the download should list only the activated sellers.” Review the
   plan, click **Run report**, then open the **Report** view and download both files. The ZIP holds the
   unfiltered chart tables, the social drill-down and `FILTERED_detail_activated_sellers_only.csv`.
2. **Correction:** “Actually, make it April 2018 and just paid search. Same thing.” A revised plan appears and
   the old approval no longer applies. Run it. The follow-up rule stops and explains why.
3. **Direct request:** “Count qualified leads first contacted from 1 January through 31 March 2018 by lead
   source and give me a CSV.” A plan appears with no clarifying questions. Run it to get a single CSV.
4. **Evidence and gates:** turn on **Developer diagnostics** in the sidebar. The MCP call log shows
   `run_readonly_query` only in the `run (approved)` phase. The report's diagnostics expander shows the
   agent's SQL, the reference SQL and run stats. Every run appends elapsed time and model/tool call counts to
   `build/run_log.jsonl`.

## Testing

| Command | What it does | Time |
| --- | --- | --- |
| `pytest tests` | Checks the SQL numbers against an independent pandas implementation, plus boundary cases and guardrails. No models. | ~2 s |
| `python tests/rehearse_demo.py` | Drives the real app through the three demo conversations with live models and MCP. Checks clarification, approval gating, revision, figures vs reference, attribution order, follow-up trigger and stop, filtered export labelling, and that downloads equal the browser tables. Saves the PDFs and data to `build/rehearsal/`. | ~11 min on CPU |

Last rehearsal (16 Dec 2026): **28/28 checks passed**. Runs took 249 s (Q1 with drill-down), 118 s (April paid
search) and 117 s (direct leads CSV), with 11 model calls and 11 MCP calls in total.

## Watching the backend

The terminal running `streamlit run app.py` logs each step: the graph steps, every model call with its role
and duration, and every MCP tool call with its phase and row count. Set `OLIST_LOG_LEVEL=DEBUG` to also print
raw model output. In a second terminal, `ollama ps` shows the loaded model and whether it runs on CPU or GPU,
and `journalctl -u ollama -f` follows the Ollama server log.

## Troubleshooting

| Symptom | Cause and fix |
| --- | --- |
| `gio: http://localhost:8501: Operation not supported` | Streamlit tried to open a browser in WSL. Harmless; already disabled by `.streamlit/config.toml`. Open the URL yourself. |
| A chat reply takes a long time | `qwen3:8b` is generating on CPU. Watch the Streamlit terminal log; `ollama ps` should list the model. The first message after 30 idle minutes also reloads the model. |
| `Missing Olist CSV files` page | Put the four CSVs in `data/` (see above) or set `OLIST_DATA_DIR`. |
| Model shows `not installed` in diagnostics | `ollama pull qwen3:8b`, or point the `*_MODEL` env vars at an installed tag. |
| Numbers look wrong after replacing CSVs | Rebuild with `python -m olist_demo.ingest`, then restart the app. |

## Timing and risks

- With no GPU visible to Ollama, `qwen3:8b` runs on CPU. Each clarification turn takes about 20–45 s, and a
  full approved run (SQL agent, drill-down, report writer) takes about 2–4 minutes. Warm the model before
  presenting by sending one message.
- Report-writer findings are model text. They are limited to the given figures and checked for quoted
  percentages, but rank or comparison wording should still be read once before presenting.
- Out of scope: costs, ROI and profitability (no cost data), other business domains, IAM and cloud deployment.
