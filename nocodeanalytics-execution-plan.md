# NoCodeAnalytics execution plan

Give this file to Claude in the VS Code workspace and ask it to implement the plan in order. The target is one working local workshop demo on 16 December 2026, with roughly two hours available for the build. Start with one complete run through the app. Use the acceptance checks below to rehearse it.

## Product to demonstrate

A business user asks for an Olist seller-funnel report in chat. The app clarifies unresolved requirements, shows the proposed report in plain English, and waits for explicit approval. It then runs real SQL through MCP over local Olist data, builds a visual browser report, and offers two downloads.

| Output | Required behavior |
| --- | --- |
| Browser report | A report view in the same local Streamlit app, with the approved scope, KPI counts and rates, charts, a table, and evidence-based findings. Add a recommendation when the available evidence supports one. |
| Download PDF | Generate a PDF from the finished report when the user clicks. Include its title, date range, charts, methodology, findings, and any recommendation. |
| Download data | Export the exact result table used in the report as CSV. When several chart or detail tables are present, return one ZIP with clearly named CSV files. If the approved plan also requests a seller detail extract, include it as a separate CSV. |

The browser report, PDF, and underlying data download use the same saved report results. Clicking a download does not start a new model call or database query. Keep a developer diagnostics panel optional. The business user works in plain English and sees no SQL unless they explicitly open diagnostics.

## Scope and stack

- Support seller-funnel requests about lead cohorts, acquisition sources, signups, first sales, and seller business segments. Users can change the date window and source, rank channels, and request one relevant segment breakdown. Use fixed, clearly labeled chart styles. Defer unrelated business domains, formal IAM, ontology, vector retrieval, and cloud infrastructure.
- Run Streamlit on localhost, with Chat and Report views. Use LangGraph for orchestration and shared state, local Ollama for models, FastMCP over stdio for catalog and query tools, SQLite for reporting data, and Seaborn/Matplotlib for charts. Use Matplotlib `PdfPages` and an in-memory buffer for PDF export.
- Use three agents with separate contracts. Qwen `qwen3:8b` is the coordinator and report writer. Use the installed SQLCoder tag for SQL drafting if it returns correct SQLite results on the reference queries. Otherwise configure the SQL role to use `qwen3:8b`. Keep `qwen3:4b` as a latency fallback if available and adequate on the demo prompts. Check exact installed tags from the Ollama instance the app will use.
- The coordinator owns clarification, the plan, and the choice to follow up. The SQL agent drafts a single SQLite `SELECT` over the approved reporting interface. The report agent receives data and returns chart choices, labels, findings, and a recommendation or explicit evidence gap. Python calculates metrics and renders charts and exports. It does not execute model-generated Python.

## 1. Prepare and verify the data first

Look for these CSVs in `data/` before implementing the UI:

- `olist_marketing_qualified_leads_dataset.csv`
- `olist_closed_deals_dataset.csv`
- `olist_order_items_dataset.csv`
- `olist_orders_dataset.csv`

Use the CSVs downloaded from [Olist Marketing Funnel](https://www.kaggle.com/datasets/olistbr/marketing-funnel-olist) and [Olist Brazilian E-Commerce](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce). If the files are missing, report exactly which ones and give the existing download step. Continue work that is independent of the files. Keep input paths configurable and use real Olist results in the demo.

Profile date coverage, join coverage, repeated seller IDs, and missing sources. Join leads to deals on `mql_id`, deals to order items on `seller_id`, and items to orders on `order_id`. Start the funnel from distinct lead IDs and keep leads without a deal and sellers without an observed qualifying order. Collapse duplicate items from the same seller and order before identifying the first qualifying order. Keep missing origins as `Unknown` and display the bucket when relevant.

### Metric definitions

| Metric | Definition |
| --- | --- |
| Qualified leads | Distinct `mql_id` with first contact in the approved cohort. Q1 2018 means 1 January up to but excluding 1 April 2018. |
| Signup within 60 days | A lead with a recorded win from day 0 through day 60 after first contact. Signup rate uses all qualified leads in the selected cohort/source as its denominator. |
| Signed sellers for activation | Distinct sellers tied to a qualifying win. Within the entire approved date cohort, credit a seller to the earliest qualifying deal by `won_date`, then first contact date and `mql_id` to break ties. Apply any source filter after this attribution. Keep lead-level signup counts separate from seller-level attribution. |
| Activated seller | The earliest order for the credited seller placed at or after signing and within 30 days that ultimately has status `delivered`. The window uses purchase time, and an order delivered after day 30 can still qualify. |
| Activation rate | Activated sellers divided by all attributed signed sellers in scope. Keep signed sellers with no observed qualifying order in the denominator. Show counts beside all rates and handle zero denominators explicitly. |

Validate coverage for the full win and activation windows before interpreting a cohort. Show where the data cannot support a requested period or where match coverage limits interpretation. The datasets are historical and sampled. Treat a missing qualifying order as no activation observed in these data. Profitability and return on marketing spend require costs the report does not have.

Prepare a reporting view or trusted query layer that centralizes these definitions. Keep a lead-grain reporting relation and apply cohort-specific seller attribution in a trusted SQL step before optional channel filters. For example, the MCP tool can prepend a parameterized, vetted cohort CTE and expose its final relation to the generated `SELECT`. Project separate lead conversion flags and attributed seller/activation flags so the SQL agent can group results without reimplementing business rules. For a seller-segment drill-down, compare activation among signed sellers. Unsigned leads have no reliable seller segment in this funnel.

## 2. Build the reporting tools and two reference queries

- `get_reporting_catalog` returns metric definitions, approved fields, supported filters, and date coverage. It can run during clarification because it returns metadata only.
- `run_readonly_query` executes one validated `SELECT` through a read-only SQLite connection. Enforce the allowed relation, columns and operations in code, bind approved criteria as parameters where possible, cap results, and enforce a query deadline. Reject invalid or out-of-scope queries and return controlled errors. Keep raw source tables outside the agent query surface. The agent never gets a write tool.
- Write a simple reference query for Q1 2018 by lead source and one for a seller-segment drill-down. Use them as the numeric baseline for rehearsing the demo. Compare returned counts, denominators, and rates with the reference results. Default to one corrective SQL retry for a recoverable failure, within the same approved scope. Handle empty or truncated results explicitly.

## 3. Connect the conversation and approval gate

1. Capture the request in a typed report brief covering the cohort, metric, grouping, filters, report or extract intent, download scope, and any requested analysis.
2. Ask a focused clarifying question whenever the agent would otherwise have to guess about a business requirement. Keep answers across turns. An unsupported request gets a clear response describing the relevant metrics available. Given a historical dataset, clarify relative dates such as “last quarter” if they cannot be resolved from the request.
3. Show a plain-English plan with the date range, metrics and denominators, grouping, filters, what will be exported, and any proposed conditional drill-down. Offer **Run report** and a way to revise. Execute report queries after explicit approval. A changed brief invalidates its prior approval and produces a revised plan. Persist the plan and result in session state so Streamlit reruns and download clicks cannot run the query twice.
4. After approval, call the SQL specialist, validate its query through FastMCP, and store the returned data and an activity summary. If the user asked for analysis and approved a specific follow-up, permit one drill-down only when the first results meet its stated condition. An example is checking seller segments for a channel with a meaningful signup volume and low activation. Use an explicit sample threshold and comparison rule, document them in the plan, and select the candidate from the actual result. If the data do not meet the condition, report that and stop. Any different investigation starts a new request and requires a new approval.

## 4. Finish the report and exports

Start with two readable charts showing signup rate by source and activation rate by source. Display the underlying counts, units, date range, and denominator definitions. Add a small drill-down chart or table only when used. Ask the report agent to reference returned figures and keep observed differences distinct from hypotheses. The agent can suggest an onboarding pilot when the data justify investigating a gap, but the sample alone does not establish its cause.

Generate the PDF and the data download from one saved result bundle. Use fixed Matplotlib render functions and reuse the same chart specification and data for the browser and PDF. Keep the PDF button and the data button separate. If the user asks to “leave the duds out,” confirm whether that applies to a seller detail extract. Keep all relevant leads or sellers in the charts’ actual denominators and export the chart input tables exactly as used. Label any filtered detail CSV separately so it cannot be confused with the data behind the rates.

## Demo script and acceptance checks

1. **Messy request.** “Can you pull the Q1 seller numbers by channel? I need to know who actually did well. Leave the duds out of the download, but show me conversion rates. Flag anything we should follow up on.” Clarify the year, meaning of “did well,” and scope of the filtered detail export. Answer with Q1 2018, the agreed first-sale rule, and a detail extract of activated sellers alongside the unfiltered chart aggregates. Show the plan, approve it, then open the report and download both files.
2. **Correction.** “Actually, make it April 2018 and just paid search. Same thing.” Carry forward confirmed metrics and export scope. Use the actual source value from the catalog. Show a revised plan and require fresh approval. Check that approved changes reach the data and exports and that attribution still precedes channel filtering.
3. **Direct request.** “Count qualified leads first contacted from 1 January through 31 March 2018 by lead source and give me a CSV.” Show the simple plan for approval with no clarification needed. Run it without a second investigation.
4. **Evidence and gates.** On at least one rehearsed cohort, either show a genuine data-triggered drill-down or show the agent stating why it stopped. Verify that nothing queries the data before approval, that the PDF opens with the right visuals, and that the downloaded tables match the browser figures. Include signup/activation boundary cases from the metric definitions when checking the reference numbers. Record elapsed time and model/tool call counts locally.

## Build order and open risks

1. First 20 minutes: Confirm the files and model tags, then establish real query coverage. Start shaping the reference query immediately.
2. Next 30 minutes: Wire up ingestion, the reporting layer, FastMCP, and one approved query. Run it over the real data.
3. Next 35 minutes: Wire the three agents into the chat, clarification, approval, and browser report. Get the two downloads working on that run.
4. Final 25 minutes: Rehearse revision and the conditional follow-up. Verify PDF and data downloads against the result. Put startup commands, the required CSVs, model settings, and the demo script in the README.

The file download and model availability were discussed but have not been verified in the VS Code environment. The Q1 channel rankings and follow-up trigger have not been measured yet. Treat the clock, SQLCoder's SQLite behavior, and the availability of a useful segment drill-down as the main risks. Keep the required browser, PDF, and data outputs in the first full run and cut optional presentation polish or extra scenarios if time is tight. Keep the basic local app runnable with an editable model configuration and concrete instructions for launch.
