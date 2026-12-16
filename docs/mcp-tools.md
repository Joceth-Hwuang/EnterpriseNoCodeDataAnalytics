# MCP tool catalogue

NoCodeAnalytics exposes **two read-only tools** through one FastMCP server (`nocodeanalytics/mcp_server.py`,
stdio transport). The app starts the server as a separate process. The server has no write tool, file tool, shell
tool or network tool.

Both tools take a `dataset` argument: the active dataset configuration (`datasets/<id>.json`). Everything a tool
returns or reads is limited to what that dataset approves from its catalog.

The agents never call tools directly. Each agent returns text or JSON, and a LangGraph step decides whether to
make a tool call on its behalf. Before anything is sent, every call passes the app's tool boundary
(`guardrails.check_tool_call`).

## Who uses which tool

```mermaid
flowchart LR
    subgraph Agents["Agents (qwen3:8b via Ollama): no direct tool access"]
        CO["Coordinator<br/>classifies each message,<br/>builds the brief"]
        SQ["SQL specialist<br/>drafts one SELECT"]
        RW["Report writer<br/>charts and findings"]
    end

    subgraph Graph["LangGraph steps (code) make the calls"]
        CAT["intake: catalog step"]
        MQ["run: main_query"]
        FQ["run: followup_query"]
    end

    BND{"Tool boundary<br/>guardrails.check_tool_call<br/>+ signed approval token"}

    subgraph Server["FastMCP server: separate process, read-only"]
        T1["get_reporting_catalog<br/>metadata only"]
        T2["run_readonly_query<br/>one SELECT over approved relations"]
    end

    DB[("SQLite<br/>adventureworks.db<br/>opened read-only")]

    CO -. "uses the catalog it receives" .- CAT
    SQ -- "SQL text" --> MQ
    SQ -- "SQL text" --> FQ
    RW -. "no tools: gets computed figures only" .- MQ
    CAT --> BND --> T1
    MQ --> BND
    FQ --> BND
    BND --> T2
    T1 --> DB
    T2 --> DB

    classDef agent fill:#e8f0fb,stroke:#3266ad;
    classDef gate fill:#fff4e5,stroke:#c05621;
    classDef tool fill:#e9f6ee,stroke:#2f855a;
    class CO,SQ,RW agent;
    class BND gate;
    class T1,T2 tool;
```

## The tools

| | `get_reporting_catalog` | `run_readonly_query` |
| --- | --- | --- |
| **Purpose** | Tells the coordinator what the active dataset can report on | Runs one SQL SELECT for an approved report |
| **Reads** | The dataset's approved scope and data coverage; no report rows | Report data, through the dataset's approved relations only |
| **Called by** | Intake `catalog` step, once per dataset version (cached; reloaded after a dataset switch or a file change) | Run steps `main_query` and `followup_query` |
| **Used for** | The coordinator's prompt, clarifying questions, gap replies, metric explanations | Trusted reference query and SQL specialist drafts |
| **When allowed** | Any time, including before approval | Only inside a running approved plan, within its exact scope |
| **Arguments** | `dataset` | `dataset`, `sql`, `period_start`, `period_end`, `as_of_date`, `channels`, `products`, plus the app's `approval` token |
| **Returns** | Dataset and catalog identity with the combined version tag; approved concepts, relations and fields, metrics (with `can_group_by`), report types, channels, coverage; approved, documented-only and out-of-scope joins; external dimensions with their joins; unapproved concepts and metrics; unsupported topics; vocabulary; exports, controls, notes | `ok`, `columns`, `rows`, `row_count`, `truncated`, coverage `warnings`, `elapsed_ms`; or a controlled `error` |
| **Limits** | — | 5,000-row cap, 10 s deadline, 8,000-character SQL cap |

### `run_readonly_query` arguments

| Argument | Meaning | Checked against the approved plan |
| --- | --- | --- |
| `dataset` | Active dataset id | Must equal the plan's dataset; the server also re-checks that it is activated for its current configuration and catalog |
| `sql` | One `SELECT` or `WITH` statement | Main step: the reference query must be the trusted one for the report type. The SQL specialist gets one draft and one repair per step. |
| `period_start`, `period_end` | Order period, start inclusive and end exclusive (`YYYY-MM-DD`) | Must equal the plan |
| `as_of_date` | Stock date for the inventory snapshot | Must equal the plan |
| `channels` | `[]` (all approved channels) or a subset of the dataset's approved channels | Must equal the plan |
| `products` | `ProductKey` list | Main step: must be empty. Follow-up step: must equal the list the follow-up rule registered. |
| `approval` | HMAC token from the app | The server refuses the call unless the token matches the plan, the dataset, the scope and the exact SQL |

## What a query can see: the approved relations

`run_readonly_query` never exposes warehouse tables. For each call it builds TEMP relations from vetted SQL templates
for the approved scope, keeping the catalog's original column headers. A relation is built only if the dataset
approves its tables and joins, and it carries only the dataset's approved columns. With
`adventureworksdw-sales-inventory` all five exist; with `adventureworksdw-internet-sales` only `product`, `date_dim`
and an Internet-only `sales_order_line` do.

| Relation | Concept | Built from | Columns available (when approved) |
| --- | --- | --- | --- |

| `product` | Product | `DimProduct` | ProductKey, ProductAlternateKey, EnglishProductName, Color, ModelName, ProductLine, Class, Style, Size, SafetyStockLevel, ReorderPoint, FinishedGoodsFlag, Status, StartDate, EndDate |
| `date_dim` | Date | `DimDate` | DateKey, FullDateAlternateKey, CalendarYear, CalendarQuarter, MonthNumberOfYear, EnglishMonthName, DayNumberOfMonth, FiscalYear, FiscalQuarter |
| `sales_order_line` | Sales Order Line | Each approved sales fact (`FactInternetSales`, `FactResellerSales`), UNION ALL | Channel, ProductKey, OrderDateKey, OrderDate, SalesOrderNumber, SalesOrderLineNumber, OrderQuantity; CurrencyKey, SalesAmount, TotalProductCost (approved only by `adventureworksdw-sales-inventory`, for gross margin %) |
| `inventory_snapshot` | Inventory Position | `FactProductInventory` on the stock date | ProductKey, DateKey, MovementDate, UnitsBalance |
| `inventory_movement` | Inventory Position | `FactProductInventory`, period start to stock date | ProductKey, DateKey, MovementDate, UnitsIn, UnitsOut, UnitsBalance |

The SQL authorizer, built from the dataset's approved relations, blocks everything else:
- raw warehouse tables and relations the dataset does not approve;
- external dimensions and their keys (customer, reseller, territory, promotion, currency, employee);
- prices, costs and sales amounts the dataset does not approve (`adventureworksdw-sales-inventory` approves `CurrencyKey`,
  `SalesAmount` and `TotalProductCost` for the USD gross margin; `adventureworksdw-internet-sales` approves none);
- withheld columns (photos, tracking and PO references);
- `sqlite_master`, writes, PRAGMA, ATTACH, multi-statement SQL and recursive SQL.

Joins may only equate columns that an approved catalog join connects (`ProductKey` with `ProductKey`; an order-date
key with `DateKey`). Comma, `CROSS` and `NATURAL` joins and joins without a condition are refused.

## Query specs the SQL specialist drafts for

| Spec | Used by | Output columns | Trusted reference |
| --- | --- | --- | --- |
| `stock_review` | Stock review, main step | ProductKey, ProductAlternateKey, EnglishProductName, one `<channel>_units` column per approved channel, units_ordered, order_count, lines_missing_quantity, UnitsBalance | `ref_stock_review(channels)` |
| `gross_margin` | Gross margin by product | ProductKey, ProductAlternateKey, EnglishProductName, sales_amount, total_product_cost, gross_margin_pct, line_count (USD only, nonpositive sales excluded, highest margin first) | `ref_gross_margin(currency_key)` |
| `sales_by_product` | Sales by product, main step | ProductKey, ProductAlternateKey, EnglishProductName, one `<channel>_units` column per approved channel, units_ordered, order_count, line_count | `ref_sales_by_product(channels)` |
| `stock_movements` | Stock review follow-up (negative balances) | ProductKey, EnglishProductName, days_recorded, units_in, units_out, lowest_balance, highest_balance | `REF_STOCK_MOVEMENTS` |

Each step runs the trusted reference query first. The specialist's draft is used only if its columns and rows equal
the reference. Otherwise the specialist gets one corrective retry. If the retry also fails, the reference result is
used and the activity log says so.
