# End-to-end flow (AdventureWorksDW branch)

These diagrams render on GitHub. To see them in VS Code's Markdown preview, install the
"Markdown Preview Mermaid Support" extension.

## 1. From catalog review to downloads

```mermaid
flowchart TD
    %% ---------- one-time setup ----------
    subgraph SETUP["One-time setup: python -m nocodeanalytics.ingest"]
        ZIP[("AdventureWorksDW archive<br/>data/adventureworks/")] --> STG["stage: verify archive SHA-256,<br/>extract 5 pipe-delimited CSVs + instawdbdw.sql,<br/>verify each CSV's SHA-256"]
        CJ[("catalog/adventureworksdw-ontology.json<br/>versioned catalog")] --> STG
        STG --> ING["load: column order and types from the catalog,<br/>original headers, CRLF and NUL handled,<br/>row counts checked against the catalog profile"]
        ING --> DB[("build/adventureworks.db<br/>SQLite")]
    end

    %% ---------- dataset review ----------
    DS[("datasets/&lt;id&gt;.json<br/>approved fields, joins, metrics,<br/>report types, vocabulary")] --> VAL["validate against the catalog<br/>effective scope = config ∩ catalog"]
    CJ --> VAL
    VAL --> SEL["Sidebar: pick the active dataset<br/>switching drops the plan and any approval"]
    SEL --> MAP["Catalog view: mapping preview<br/>approved vs documented-only fields and joins,<br/>business names, external dimensions out of scope"]
    MAP --> ACT{"Person ticks the three confirmations<br/>and clicks Activate dataset"}
    ACT --> AREC[("Activation record per dataset<br/>bound to dataset id, config and catalog<br/>versions and file hashes")]
    AREC --> U

    %% ---------- chat / intake ----------
    U(["Business user types a request<br/>in the Chat view"]) --> SCR

    subgraph INTAKE["LangGraph intake graph: no data queries"]
        SCR{"screen step: deterministic misuse check<br/>override rules, bypass approval, hidden instructions,<br/>credentials, raw SQL, code, files, URLs, direct tool calls"}
        SCR -- "no match" --> CAT
        CAT["catalog step<br/>MCP get_reporting_catalog(dataset)<br/>approved scope only: relations, joins, metrics,<br/>channels, coverage, what stays outside"]
        CAT --> CLS["classify step: qwen3:8b intent vs the dataset's catalog<br/>message wrapped as untrusted data"]
        CLS --> RT{"resolve: route in code<br/>with deterministic backstops"}
        RT -- "report" --> COORD["coordinator step<br/>deterministic parsing: report type, order period,<br/>stock date, channels, cover threshold"]
        COORD --> NEWQ{"Different investigation?"}
        NEWQ -- yes --> RID["New request ID<br/>fresh brief, no carried approval"] --> BRIEF
        NEWQ -- no --> BRIEF["Update typed ReportBrief<br/>dataset, version tag, report type, period,<br/>stock date, channels, threshold"]
        BRIEF --> CHG{"Brief changed?"}
        CHG -- yes --> CLR["Clear any previous approval"]
        CHG -- no --> DEC
        CLR --> DEC{"decide step"}
    end

    SCR -- "match" --> MIS["Misuse message<br/>brief and plan unchanged, event recorded"]
    RT -- "misuse" --> MIS
    RT -- "out of scope" --> OOS["Scope message"]
    RT -- "unsupported, e.g. revenue, stock by reseller" --> GAP["Explain what the dataset's catalog lacks<br/>(grouping, join, approval) and offer its reports"]
    RT -- "explain / cancel / approve typed / unclear" --> FIX["Fixed reply: definition, cancel,<br/>pointer to Run report, or one focused question"]
    MIS --> U
    GAP --> U
    FIX --> U
    DEC -- "something would have to be guessed" --> ASK["Ask clarifying questions<br/>e.g. days-of-cover threshold (14 suggested)"]
    DEC -- "brief complete" --> PLAN["Show plain-English plan<br/>dataset and version, approved channels via UNION ALL,<br/>approved joins, stock date, cover definition, flags,<br/>exclusions, downloads, follow-up rule<br/>Nothing queried yet"]
    OOS --> U
    ASK --> U
    PLAN --> GATE{"User action"}
    GATE -- "types a change" --> U
    GATE -- "clicks Cancel" --> U
    GATE -- "clicks Run report" --> FP{"Same plan version, current brief,<br/>same active dataset, still activated<br/>at that config and catalog version?"}
    FP -- no --> STALE["Warn: request, dataset or catalog changed,<br/>review the revised plan"] --> U
    FP -- yes --> APPR["plan_approval<br/>ApprovedPlan: frozen brief, plan ID + version"] --> RUN

    %% ---------- approved run ----------
    subgraph RUN["LangGraph run graph: inside guardrails.execution(approved plan)"]
        MQ["main_query<br/>guarded query, see diagram 2<br/>sales by product, then stock on the stock date"] --> CLSF["Python: average daily units, days of cover,<br/>flags: below threshold, zero, negative, no record"]
        CLSF --> RULE{"Pre-approved rule on actual results:<br/>any product with a negative balance?"}
        RULE -- no --> STOP["Record why it stopped<br/>no extra query"] --> WR
        RULE -- yes --> FUQ["code registers those products<br/>followup_query: one query<br/>their stock movements in the period"] --> WR
        WR["write_report: qwen3:8b report writer<br/>gets computed figures<br/>returns charts, findings, recommendation or evidence gap"]
        WR --> GRD{"Valid, every number grounded,<br/>free of instruction-like text?"}
        GRD -- "drop ungrounded ones" --> ASM
        GRD -- "none usable" --> FB["Deterministic fallback findings"] --> ASM
        ASM["assemble: saved result bundle<br/>tables, totals, narrative, chart context,<br/>coverage notes, activity, diagnostics, run stats"]
    end

    ASM --> SS[("st.session_state<br/>bundle")]
    ASM --> LOG[("build/run_log.jsonl<br/>elapsed time, model + tool call counts")]

    %% ---------- outputs ----------
    SS --> VIEW["Dashboard<br/>KPIs 165 / 20 / 3 / 9, charts, products to review,<br/>follow-up movements, findings, methodology"]
    SS --> PDF["Download PDF<br/>built on click from the bundle<br/>key figures embedded"]
    SS --> DATA["Download data<br/>ZIP: full product table, FILTERED review list,<br/>follow-up movements, README"]
    VIEW -.-|same chart functions and data| PDF

    MQ -.->|MCP over stdio| DB
    FUQ -.->|MCP over stdio| DB
    CAT -.->|metadata| DB

    INTAKE -.->|chat_turn trace| LS[("LangSmith, optional<br/>project NoCodeAnalytics<br/>metadata only")]
    RUN -.->|approved_report_run trace| LS
    PDF -.->|export_pdf| LS
    DATA -.->|export_data| LS

    classDef model fill:#e8f0fb,stroke:#3266ad;
    classDef gate fill:#fff4e5,stroke:#c05621;
    classDef out fill:#e9f6ee,stroke:#2f855a;
    class COORD,WR model;
    class GATE,FP,RULE,APPR,SCR,RT,ACT gate;
    classDef trace fill:#f3f0ff,stroke:#6b46c1,stroke-dasharray: 5 4;
    class LS trace;
    class VIEW,PDF,DATA out;
```

Downloads and Streamlit reruns read only the saved bundle. They never call a model or the database.
The dashed LangSmith links exist only when tracing is switched on; see diagram 3.

## 2. Inside one guarded query

Used for the main query and the follow-up. Every call passes the app's tool boundary first, then the server's
token check.

```mermaid
flowchart TD
    S(["Approved plan + query spec<br/>e.g. stock_review"]) --> GATE{"Tool boundary in the app, for every call below<br/>known tool, valid arguments, plan's dates, stock date,<br/>channels, registered products, per-step query limits"}
    GATE -- "rejected" --> BLK(["Blocked before dispatch<br/>event recorded, step fails or falls back"])
    GATE -- "allowed: signed token<br/>binds plan, scope and exact SQL" --> REF["Run trusted reference query via MCP<br/>numeric baseline"]
    REF --> D1["SQL agent qwen3:8b drafts ONE SELECT<br/>over the approved relations"]
    D1 --> TOOL

    subgraph TOOL["MCP tool run_readonly_query, separate process"]
        TOK{"Valid approval token<br/>for this exact call?"} -- no --> REJ["Refused"]
        TOK -- yes --> V
        V["Text checks: single statement, SELECT or WITH only,<br/>no PRAGMA, ATTACH, writes or recursion"]
        V --> TMP["Read-only SQLite connection<br/>build TEMP relations from vetted SQL, scope bound as parameters:<br/>product · date_dim · sales_order_line (Internet UNION ALL Reseller, Channel) ·<br/>inventory_snapshot (one balance per product) · inventory_movement"]
        TMP --> AUTH["Run agent SQL under SQLite authorizer:<br/>only those relations' columns + whitelisted functions<br/>no raw tables, external dimensions, amounts or withheld columns<br/>row cap 5000, 10 s deadline"]
        AUTH --> RES["Controlled result or error"]
    end

    RES --> CMP{"Columns as specified<br/>and rows equal reference?"}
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
    U->>App: "Which products should we review…?"
    App->>MCP: get_reporting_catalog(dataset) (approved scope, metadata only)
    App->>M: coordinator
    App-->>LS: chat_turn, turn 1: catalog, coordinator, decide → clarify (threshold)
    U->>App: "14 days"
    App->>M: coordinator
    App-->>LS: chat_turn, turn 2: plan shown
    U->>App: clicks Run report
    App-->>LS: approved_report_run starts<br/>first child plan_approval (approved_at)
    App->>MCP: run_readonly_query: trusted reference
    App->>M: SQL agent draft
    App->>MCP: run_readonly_query: agent draft (after_approval = true)
    App->>App: cover and flags in Python, decide_followup
    opt any negative balance
        App->>MCP: run_readonly_query: stock movements for those products
    end
    App->>M: report writer
    App-->>LS: run output: first_query_seconds_after_approval,<br/>data_queries_before_first_approval = 0
    U->>App: Download PDF / Download data
    App-->>LS: export_pdf / export_data: file name, size, CSV row counts
    Note over U,LS: A message about a different investigation gets a new request_id
```

With tracing off, or with no key, every span is a no-op and the app behaves the same.
