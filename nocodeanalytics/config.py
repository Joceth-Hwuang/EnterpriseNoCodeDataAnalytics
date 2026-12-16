"""Editable settings. Every value can be overridden with an environment variable."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Local secrets/settings: values in a project .env fill in anything not already set in the environment.
try:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env", override=False)
except ImportError:  # python-dotenv missing: environment variables still work
    pass

# Optional LangSmith tracing (see nocodeanalytics/tracing.py and .env.example)
LANGSMITH_TRACING_REQUESTED = os.getenv("LANGSMITH_TRACING", "false").strip().lower() == "true"
LANGSMITH_API_KEY = os.getenv("LANGSMITH_API_KEY", "").strip()
LANGSMITH_PROJECT = os.getenv("LANGSMITH_PROJECT", "").strip() or "NoCodeAnalytics"
LANGSMITH_ENDPOINT = os.getenv("LANGSMITH_ENDPOINT", "").strip()
TRACE_CONTENT = os.getenv("NOCODEANALYTICS_TRACE_CONTENT", "false").strip().lower() == "true"
# The app sends its own metadata-only spans. Library auto-tracing would upload full LangGraph state
# (including result rows), so it is switched off here regardless of the flag above.
for _var in ("LANGSMITH_TRACING", "LANGSMITH_TRACING_V2", "LANGCHAIN_TRACING_V2", "LANGCHAIN_TRACING"):
    os.environ[_var] = "false"

# Input CSVs (Kaggle: olistbr/marketing-funnel-olist and olistbr/brazilian-ecommerce)
DATA_DIR = Path(os.getenv("OLIST_DATA_DIR", ROOT / "data"))
CSV_FILES = {
    "leads": os.getenv("OLIST_LEADS_CSV", "olist_marketing_qualified_leads_dataset.csv"),
    "deals": os.getenv("OLIST_DEALS_CSV", "olist_closed_deals_dataset.csv"),
    "order_items": os.getenv("OLIST_ITEMS_CSV", "olist_order_items_dataset.csv"),
    "orders": os.getenv("OLIST_ORDERS_CSV", "olist_orders_dataset.csv"),
}

# Built reporting database (rebuilt by `python -m nocodeanalytics.ingest`)
DB_PATH = Path(os.getenv("OLIST_DB_PATH", ROOT / "build" / "olist_reporting.db"))
RUN_LOG = Path(os.getenv("OLIST_RUN_LOG", ROOT / "build" / "run_log.jsonl"))

# Models (check installed tags with `ollama list`)
OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://localhost:11434")
COORDINATOR_MODEL = os.getenv("COORDINATOR_MODEL", "qwen3:8b")
SQL_MODEL = os.getenv("SQL_MODEL", "qwen3:8b")
REPORT_MODEL = os.getenv("REPORT_MODEL", "qwen3:8b")
MODEL_TIMEOUT_S = float(os.getenv("MODEL_TIMEOUT_S", "240"))

# Business rules
SIGNUP_WINDOW_DAYS = 60
ACTIVATION_WINDOW_DAYS = 30

# Query guardrails
QUERY_ROW_CAP = int(os.getenv("QUERY_ROW_CAP", "5000"))
QUERY_DEADLINE_S = float(os.getenv("QUERY_DEADLINE_S", "10"))

# Conditional drill-down rule (shown verbatim in the plan)
DRILL_MIN_SIGNED_SELLERS = int(os.getenv("DRILL_MIN_SIGNED_SELLERS", "20"))
DRILL_MIN_GAP_PTS = float(os.getenv("DRILL_MIN_GAP_PTS", "5"))

# Guardrails
MAX_MESSAGE_CHARS = int(os.getenv("MAX_MESSAGE_CHARS", "2000"))   # longer chat messages are refused before any model call
MAX_SQL_CHARS = int(os.getenv("MAX_SQL_CHARS", "8000"))           # longer agent SQL is refused before dispatch
