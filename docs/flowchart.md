# End-to-end flow

These diagrams render on GitHub. To see them in VS Code's Markdown preview, install the
"Markdown Preview Mermaid Support" extension.

## 1. From chat message to downloads

```mermaid
flowchart TD
    %% ---------- one-time setup ----------
    subgraph SETUP["One-time setup: python -m nocodeanalytics.ingest"]
        CSV[("4 Olist CSVs in data/")] --> ING["ingest.py<br/>load raw tables, collapse duplicate order items,<br/>build lead_base + seller_orders, profile coverage"]
        ING --> DB[("build/olist_reporting.db<br/>SQLite")]
    end

    %% ---------- chat / intake ----------
    U(["Business user types a request<br/>in the Chat view"]) --> INTAKE

    subgraph INTAKE["LangGraph intake graph: no data queries"]
        CAT["catalog step<br/>MCP get_reporting_catalog<br/>metadata only: fields, metrics, sources, coverage"]
        CAT --> COORD["coordinator step: qwen3:8b<br/>classifies intent: new request, revision, answer, out of scope<br/>+ deterministic parsing of dates and source names"]
        COORD --> NEWQ{"Different investigation?"}
        NEWQ -- yes --> RID["New request ID<br/>fresh brief, no carried approval"] --> BRIEF
        NEWQ -- no --> BRIEF["Update typed ReportBrief<br/>cohort, sources, metrics, detail extract, follow-up request"]
        BRIEF --> CHG{"Brief changed?"}
        CHG -- yes --> CLR["Clear any previous approval"]
        CHG -- no --> DEC
        CLR --> DEC{"decide step"}
    end

    DEC -- "out of scope, e.g. ROI" --> OOS["Reply: what this data can report<br/>and why the request is not supported"]
    DEC -- "something would have to be guessed" --> ASK["Ask clarifying questions<br/>year? meaning of did well? filtered download scope?"]
    DEC -- "brief complete" --> PLAN["Show plain-English plan<br/>dates, metrics + denominators, grouping, filters,<br/>downloads, conditional follow-up rule<br/>Nothing queried yet"]
    OOS --> U
    ASK --> U
    PLAN --> GATE{"User action"}
    GATE -- "types a change" --> U
    GATE -- "clicks Run report" --> FP{"Plan fingerprint =<br/>current brief?"}
    FP -- no --> STALE["Warn: request changed,<br/>review the revised plan"] --> U
    FP -- yes --> APPR["plan_approval<br/>approval time recorded<br/>against the request ID"] --> RUN

    %% ---------- approved run ----------
    subgraph RUN["LangGraph run graph: only after explicit approval"]
        MQ["main_query<br/>guarded query, see diagram 2"] --> RATES["Python computes rates from counts<br/>zero denominators shown as n/a"]
        RATES --> FUQ{"Follow-up requested<br/>and activation in scope?"}
        FUQ -- no --> DET
        FUQ -- yes --> RULE{"Pre-approved rule on actual results:<br/>channel not unknown, at least 20 signed sellers,<br/>activation at least 5 pts below overall?"}
        RULE -- "no, or only one channel" --> STOP["Record why it stopped<br/>no extra query"] --> DET
        RULE -- yes --> DRILL["followup_query: one drill-down<br/>activation by business segment<br/>for the flagged channel"] --> DET
        DET{"Seller detail<br/>extract requested?"}
        DET -- yes --> DQ["Vetted detail query via MCP<br/>e.g. activated sellers only"] --> WR
        DET -- no --> WR
        WR["write_report: qwen3:8b report writer<br/>gets pre-ranked figures, small samples marked<br/>returns charts, findings, recommendation or evidence gap"]
        WR --> GRD{"Findings quote only<br/>figures it was given?"}
        GRD -- "drop ungrounded ones" --> ASM
        GRD -- "none usable" --> FB["Deterministic fallback findings"] --> ASM
        ASM["assemble: saved result bundle<br/>tables, totals, narrative, chart context,<br/>coverage notes, activity, diagnostics, run stats"]
    end

    ASM --> SS[("st.session_state<br/>bundle")]
    ASM --> LOG[("build/run_log.jsonl<br/>elapsed time, model + tool call counts")]

    %% ---------- outputs ----------
    SS --> VIEW["Report view<br/>KPIs, charts, results table, findings,<br/>follow-up result, detail preview, methodology"]
    SS --> PDF["Download PDF<br/>built on click with PdfPages from the bundle"]
    SS --> DATA["Download data<br/>one CSV, or a ZIP of named CSVs + README<br/>FILTERED detail file labelled separately"]
    VIEW -.-|same chart functions and data| PDF

    MQ -.->|MCP over stdio| DB
    DRILL -.->|MCP over stdio| DB
    DQ -.->|MCP over stdio| DB
    CAT -.->|metadata| DB

    INTAKE -.->|chat_turn trace| LS[("LangSmith, optional<br/>project NoCodeAnalytics<br/>metadata only")]
    RUN -.->|approved_report_run trace| LS
    PDF -.->|export_pdf| LS
    DATA -.->|export_data| LS

    classDef model fill:#e8f0fb,stroke:#3266ad;
    classDef gate fill:#fff4e5,stroke:#c05621;
    classDef out fill:#e9f6ee,stroke:#2f855a;
    class COORD,WR model;
    class GATE,FP,RULE,APPR gate;
    classDef trace fill:#f3f0ff,stroke:#6b46c1,stroke-dasharray: 5 4;
    class LS trace;
    class VIEW,PDF,DATA out;
```

Downloads and Streamlit reruns read only the saved bundle. They never call a model or the database.
The dashed LangSmith links exist only when tracing is switched on; see diagram 3.

## 2. Inside one guarded query

Used for the main query and the drill-down. The seller detail extract uses the same MCP tool with a vetted
query and no agent step.

```mermaid
flowchart TD
    S(["Approved brief + query spec<br/>e.g. by_source_funnel"]) --> REF["Run trusted reference query via MCP<br/>numeric baseline"]
    REF --> D1["SQL agent qwen3:8b drafts ONE SELECT<br/>over relation funnel, counts only"]
    D1 --> TOOL

    subgraph TOOL["MCP tool run_readonly_query, separate process"]
        V["Text checks: single statement, SELECT or WITH only,<br/>no PRAGMA, ATTACH, writes or recursion"]
        V --> TMP["Read-only SQLite connection<br/>build TEMP funnel from vetted cohort SQL,<br/>dates + sources bound as parameters"]
        TMP --> ATT["Seller attribution over the WHOLE date cohort,<br/>THEN the source filter"]
        ATT --> AUTH["Run agent SQL under SQLite authorizer:<br/>only funnel columns + whitelisted functions<br/>row cap 5000, 10 s deadline"]
        AUTH --> RES["Controlled result or error"]
    end

    RES --> CMP{"Columns as specified<br/>and counts equal reference?"}
    CMP -- yes --> OK(["Use agent result"])
    CMP -- "no, first attempt" --> D2["Send the reason back:<br/>one corrective retry"] --> TOOL
    CMP -- "no, after retry" --> USE_REF(["Use reference result<br/>and say so in the activity log"])
```

## 3. What LangSmith records for one request (optional)

Only when `LANGSMITH_TRACING=true` and `LANGSMITH_API_KEY` are set in `.env`. All traces carry the same
`request_id` (also set as `thread_id`), so one filter or one Threads entry shows the whole request. Spans
record sizes, counts, timings, statuses and the report scope. They never record prompts, SQL, result rows or
file contents, unless `NOCODEANALYTICS_TRACE_CONTENT=true`.

```mermaid
sequenceDiagram
    autonumber
    actor U as Business user
    participant App as Streamlit + LangGraph
    participant M as Models (Ollama)
    participant MCP as FastMCP / SQLite
    participant LS as LangSmith (NoCodeAnalytics)

    Note over App,LS: request_id = 0acb07b3cd62 (example)
    U->>App: messy request
    App->>MCP: get_reporting_catalog (metadata only)
    App->>M: coordinator
    App-->>LS: chat_turn, turn 1: catalog, coordinator, decide → clarify
    U->>App: answers
    App->>M: coordinator
    App-->>LS: chat_turn, turn 2: plan shown
    U->>App: clicks Run report
    App-->>LS: approved_report_run starts<br/>first child plan_approval (approved_at)
    App->>MCP: run_readonly_query: trusted reference
    App->>M: SQL agent draft
    App->>MCP: run_readonly_query: agent draft (after_approval = true)
    App->>App: decide_followup: pre-approved rule
    opt rule triggers
        App->>MCP: run_readonly_query: one drill-down
    end
    opt detail extract requested
        App->>MCP: run_readonly_query: vetted detail extract
    end
    App->>M: report writer
    App-->>LS: run output: first_query_seconds_after_approval,<br/>data_queries_before_first_approval = 0
    U->>App: Download PDF / Download data
    App-->>LS: export_pdf / export_data: file name, size, CSV row counts
    Note over U,LS: A message about a different investigation gets a new request_id
```

With tracing off, or with no key, every span is a no-op and the app behaves the same.
