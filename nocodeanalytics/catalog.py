"""Reading a versioned reporting catalog (ontology), e.g. catalog/adventureworksdw-ontology.json.

A catalog documents a source: concepts, tables and their physical columns (original headers, types, business
names), declared joins (including joins to dimensions outside any dataset), metric definitions and reference checks.
It is committed with the code. A catalog does not decide what may be reported: a dataset configuration approves a
subset of it (see datasets.py), and only that approved subset reaches the agents and the query layer.

Every function takes an optional catalog path; the default is config.CATALOG_PATH (the one the ingest builds from).
"""
from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from pathlib import Path

from . import config


def sqlite_type(sql_server_type: str) -> str:
    """SQLite storage type for a SQL Server column type from the catalog."""
    t = sql_server_type.lower()
    if t.startswith(("int", "smallint", "tinyint", "bigint", "bit")):
        return "INTEGER"
    if t.startswith(("money", "smallmoney", "float", "real", "decimal", "numeric")):
        return "REAL"
    if t.startswith(("varbinary", "binary", "image")):
        return "BLOB"
    return "TEXT"   # nvarchar, nchar, date, datetime


@lru_cache(maxsize=8)
def _load(path: str, mtime_ns: int, size: int) -> tuple[dict, str]:
    raw = open(path, "rb").read()
    return json.loads(raw.decode("utf-8")), hashlib.sha256(raw).hexdigest()


def _current(path: Path | None = None) -> tuple[dict, str]:
    p = Path(path or config.CATALOG_PATH)
    st = p.stat()   # any edit (time or size) reloads the file and changes its hash
    return _load(str(p), st.st_mtime_ns, st.st_size)


def load(path: Path | None = None) -> dict:
    return _current(path)[0]


def file_hash(path: Path | None = None) -> str:
    return _current(path)[1]


def identity(path: Path | None = None) -> dict:
    """The catalog id and version, and the exact file contents (hash prefix)."""
    c = load(path)
    return {"ontology_id": c["ontology_id"], "version": c["version"], "catalog_hash": file_hash(path)[:16]}


def version_tag(path: Path | None = None) -> str:
    i = identity(path)
    return f"{i['ontology_id']}@{i['version']}#{i['catalog_hash']}"


def table(name: str, path: Path | None = None) -> dict:
    return load(path)["tables"][name]


def columns(name: str, path: Path | None = None) -> list[dict]:
    """A table's physical columns in file order (the files are headerless; ordinal is authoritative)."""
    return sorted(table(name, path)["columns"], key=lambda c: c["ordinal"])


def column(name: str, source_column: str, path: Path | None = None) -> dict:
    return next(c for c in columns(name, path) if c["source_column"] == source_column)


def seeded_joins(path: Path | None = None) -> list[dict]:
    """Joins between tables loaded from the source archive. A dataset may approve some of them."""
    return [j for j in load(path)["joins"] if j["availability"] == "seeded"]


def external_joins(path: Path | None = None) -> list[dict]:
    """Declared joins to dimensions outside the loaded tables (customer, reseller, currency, ...): never queried."""
    return [j for j in load(path)["joins"] if j["availability"] != "seeded"]


def metrics(path: Path | None = None) -> dict:
    return load(path)["metrics"]


def reference_check(path: Path | None = None) -> dict:
    return load(path)["checks"]["inventory_demo_reference"]
