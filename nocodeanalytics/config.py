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

# AdventureWorksDW demo data (Microsoft sample warehouse). The archive and the extracted files stay out of Git.
DATA_DIR = Path(os.getenv("AW_DATA_DIR", ROOT / "data" / "adventureworks"))
ARCHIVE = Path(os.getenv("AW_ARCHIVE", DATA_DIR / "AdventureWorksDW-data-warehouse-install-script.zip"))
# Versioned reporting catalog (ontology). Committed with the code; its file hash is part of every approval.
CATALOG_PATH = Path(os.getenv("AW_CATALOG", ROOT / "catalog" / "adventureworksdw-ontology.json"))
# Dataset configurations: each approves a subset of a catalog for reporting (see nocodeanalytics/datasets.py).
DATASETS_DIR = Path(os.getenv("NOCODEANALYTICS_DATASETS_DIR", ROOT / "datasets"))
# The five tables loaded from the archive for this use case (all other archive files stay outside the reporting catalog)
TABLES = ["DimProduct", "DimDate", "FactInternetSales", "FactResellerSales", "FactProductInventory"]

# Built reporting database (rebuilt by `python -m nocodeanalytics.ingest`) and local, git-ignored state
DB_PATH = Path(os.getenv("AW_DB_PATH", ROOT / "build" / "adventureworks.db"))
RUN_LOG = Path(os.getenv("AW_RUN_LOG", ROOT / "build" / "run_log.jsonl"))
# Per-dataset activation records (a person's review of each dataset's mapping), keyed by dataset id
CATALOG_ACTIVATION = Path(os.getenv("AW_CATALOG_ACTIVATION", ROOT / "build" / "catalog_activation.json"))

# Models (check installed tags with `ollama list`)
OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://localhost:11434")
COORDINATOR_MODEL = os.getenv("COORDINATOR_MODEL", "qwen3:8b")
SQL_MODEL = os.getenv("SQL_MODEL", "qwen3:8b")
REPORT_MODEL = os.getenv("REPORT_MODEL", "qwen3:8b")
MODEL_TIMEOUT_S = float(os.getenv("MODEL_TIMEOUT_S", "240"))

# Query guardrails
QUERY_ROW_CAP = int(os.getenv("QUERY_ROW_CAP", "5000"))
QUERY_DEADLINE_S = float(os.getenv("QUERY_DEADLINE_S", "10"))

# Conditional follow-up rule (shown verbatim in the plan): inventory movements for negative closing balances
FOLLOWUP_MIN_NEGATIVE = int(os.getenv("FOLLOWUP_MIN_NEGATIVE", "1"))
FOLLOWUP_MAX_PRODUCTS = int(os.getenv("FOLLOWUP_MAX_PRODUCTS", "50"))

# Guardrails
MAX_MESSAGE_CHARS = int(os.getenv("MAX_MESSAGE_CHARS", "2000"))   # longer chat messages are refused before any model call
MAX_SQL_CHARS = int(os.getenv("MAX_SQL_CHARS", "8000"))           # longer agent SQL is refused before dispatch
