"""Editable settings. Every value can be overridden with an environment variable."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Input CSVs (Kaggle: olistbr/marketing-funnel-olist and olistbr/brazilian-ecommerce)
DATA_DIR = Path(os.getenv("OLIST_DATA_DIR", ROOT / "data"))
CSV_FILES = {
    "leads": os.getenv("OLIST_LEADS_CSV", "olist_marketing_qualified_leads_dataset.csv"),
    "deals": os.getenv("OLIST_DEALS_CSV", "olist_closed_deals_dataset.csv"),
    "order_items": os.getenv("OLIST_ITEMS_CSV", "olist_order_items_dataset.csv"),
    "orders": os.getenv("OLIST_ORDERS_CSV", "olist_orders_dataset.csv"),
}

# Built reporting database (rebuilt by `python -m olist_demo.ingest`)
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
