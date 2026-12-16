"""Stage the AdventureWorksDW files and load the five in-scope tables into a local SQLite reporting database.

    python -m nocodeanalytics.ingest            # stage from the archive if needed, then build build/adventureworks.db

The files are pipe-delimited and headerless. Columns are read by ordinal and named with the original source headers
from the catalog, with SQLite types derived from the catalog's SQL Server types (instawdbdw.sql is the schema
reference). Blank or NUL-only fields load as NULL, as the catalog's profile does. Checksums from the catalog are
verified before anything is loaded. Only DimProduct, DimDate, FactInternetSales, FactResellerSales and
FactProductInventory are loaded; every other archive file stays outside the reporting database.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import zipfile

from . import catalog, config
from .log import log

DOWNLOAD_HELP = (
    "Put the AdventureWorksDW archive at {archive}\n"
    "(AdventureWorksDW-data-warehouse-install-script.zip from Microsoft's sql-server-samples releases), or set\n"
    "AW_ARCHIVE to its path. Then run:  python -m nocodeanalytics.ingest"
)


def _sha256(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def staged_files() -> dict:
    return {t: config.DATA_DIR / catalog.table(t)["file"] for t in config.TABLES}


def missing_files() -> list[str]:
    """Files still needed: none when the five CSVs are staged or the archive is there to stage them from."""
    missing = [p.name for p in staged_files().values() if not p.exists()]
    return [] if not missing or config.ARCHIVE.exists() else missing


def stage() -> list[str]:
    """Extract the five tables' CSVs (and the schema reference) from the archive. Verifies every checksum."""
    cat = catalog.load()
    targets = staged_files()
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    if any(not p.exists() for p in targets.values()):
        if not config.ARCHIVE.exists():
            raise FileNotFoundError(DOWNLOAD_HELP.format(archive=config.ARCHIVE))
        got = _sha256(config.ARCHIVE)
        if got != cat["source"]["archive_sha256"]:
            raise ValueError(f"Archive checksum {got[:12]}… does not match the catalog; refusing to load it.")
        with zipfile.ZipFile(config.ARCHIVE) as z:
            for name in [p.name for p in targets.values()] + ["instawdbdw.sql"]:
                member = next(m for m in z.namelist() if m.rsplit("/", 1)[-1] == name)
                (config.DATA_DIR / name).write_bytes(z.read(member))
        log.info("Staged %d files from %s", len(targets) + 1, config.ARCHIVE.name)
    problems = [f"{t}: checksum does not match the catalog" for t, p in targets.items()
                if _sha256(p) != catalog.table(t)["sha256"]]
    if problems:
        raise ValueError("; ".join(problems))
    return [p.name for p in targets.values()]


def _converter(sql_type: str):
    kind = catalog.sqlite_type(sql_type)
    if kind == "INTEGER":
        return int
    if kind == "REAL":
        return float
    return str


def _rows(path, cols):
    convs = [_converter(c["sql_server_type"]) for c in cols]
    with open(path, "rb") as fh:
        for n, raw in enumerate(fh, 1):
            line = raw.rstrip(b"\n").rstrip(b"\r").decode("utf-8")   # CRLF rows (DimProduct) end like LF rows
            fields = line.split("|")
            if len(fields) != len(cols):
                raise ValueError(f"{path.name} line {n}: {len(fields)} fields, catalog has {len(cols)} columns")
            out = []
            for v, conv in zip(fields, convs):
                if v == "" or set(v) == {"\x00"}:          # blank or NUL-only placeholder: missing
                    out.append(None)
                else:
                    out.append(conv(v))
            yield out


def build(db_path=None) -> dict:
    stage()
    db_path = db_path or config.DB_PATH
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = db_path.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    con = sqlite3.connect(tmp)
    counts = {}
    for name, path in staged_files().items():
        cols = catalog.columns(name)
        ddl = ", ".join(f'"{c["source_column"]}" {catalog.sqlite_type(c["sql_server_type"])}' for c in cols)
        con.execute(f'CREATE TABLE "{name}" ({ddl})')
        q = f'INSERT INTO "{name}" VALUES ({",".join("?" * len(cols))})'
        con.executemany(q, _rows(path, cols))
        counts[name] = con.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
        expected = catalog.table(name)["profile"]["rows"]
        if counts[name] != expected:
            raise ValueError(f"{name}: loaded {counts[name]} rows, catalog profile says {expected}")
        log.info("Loaded %s: %d rows", name, counts[name])
    con.execute('CREATE INDEX ix_fis_order ON "FactInternetSales" ("OrderDateKey", "ProductKey")')
    con.execute('CREATE INDEX ix_frs_order ON "FactResellerSales" ("OrderDateKey", "ProductKey")')
    con.execute('CREATE UNIQUE INDEX ix_inv ON "FactProductInventory" ("DateKey", "ProductKey")')
    meta = profile(con, counts)
    con.execute("CREATE TABLE report_meta (key TEXT PRIMARY KEY, value TEXT)")
    con.executemany("INSERT INTO report_meta VALUES (?, ?)", [(k, json.dumps(v)) for k, v in meta.items()])
    con.commit()
    con.close()
    tmp.replace(db_path)
    return meta


def profile(con, counts: dict) -> dict:
    one = lambda q: con.execute(q).fetchone()  # noqa: E731
    k2d = lambda k: f"{str(k)[:4]}-{str(k)[4:6]}-{str(k)[6:]}" if k else None  # noqa: E731
    meta = {"rows": counts, **catalog.identity()}
    for name, label in (("FactInternetSales", "internet"), ("FactResellerSales", "reseller")):
        lo, hi = one(f'SELECT MIN("OrderDateKey"), MAX("OrderDateKey") FROM "{name}"')
        meta[f"{label}_orders_from"], meta[f"{label}_orders_to"] = k2d(lo), k2d(hi)
    lo, hi = one('SELECT MIN("DateKey"), MAX("DateKey") FROM "FactProductInventory"')
    meta["inventory_from"], meta["inventory_to"] = k2d(lo), k2d(hi)
    lo, hi = one('SELECT MIN("DateKey"), MAX("DateKey") FROM "DimDate"')
    meta["calendar_from"], meta["calendar_to"] = k2d(lo), k2d(hi)
    meta["negative_stock_rows"] = one('SELECT COUNT(*) FROM "FactProductInventory" WHERE "UnitsBalance" < 0')[0]
    meta["zero_stock_rows"] = one('SELECT COUNT(*) FROM "FactProductInventory" WHERE "UnitsBalance" = 0')[0]
    meta["reseller_missing_quantity_rows"] = one('SELECT COUNT(*) FROM "FactResellerSales" WHERE "OrderQuantity" IS NULL')[0]
    meta["product_nul_name_rows"] = one('SELECT COUNT(*) FROM "DimProduct" WHERE "SpanishProductName" IS NULL '
                                        'OR "FrenchProductName" IS NULL')[0]
    meta["repeated_product_codes"] = one('SELECT COUNT(*) FROM (SELECT "ProductAlternateKey" FROM "DimProduct" '
                                         'GROUP BY 1 HAVING COUNT(*) > 1)')[0]
    meta["channels"] = ["Internet", "Reseller"]
    return meta


def main():
    meta = build()
    print(json.dumps(meta, indent=2))


if __name__ == "__main__":
    main()
