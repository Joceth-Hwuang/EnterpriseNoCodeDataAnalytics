"""Reference-number and safety tests for the AdventureWorksDW load and the trusted reporting layer.

Real-data tests re-derive the October 2013 stock review independently with pandas from the raw pipe-delimited files
and compare it with the SQL layer and the catalog's checked reference. Synthetic tests cover the cover-classification
edge cases from the catalog's exception policy.
"""
from __future__ import annotations

import csv
import shutil
import sqlite3

import pandas as pd
import pytest

from nocodeanalytics import catalog, config, datasets, ingest, metrics, reporting
from nocodeanalytics.brief import ReportBrief, parse_as_of, parse_channels, parse_period, parse_threshold

from conftest import IS, SI

needs_db = pytest.mark.skipif(not config.DB_PATH.exists(), reason="reporting DB not built (python -m nocodeanalytics.ingest)")
OCT = ("2013-10-01", "2013-11-01", "2013-10-31")
BOTH = ["Internet", "Reseller"]
ALIASES = datasets.raw_config(SI)["vocabulary"]["channels"]


def rows(res):
    assert res["ok"], res.get("error")
    return pd.DataFrame(res["rows"], columns=res["columns"])


# ---------- independent pandas implementation from the raw files ----------

def raw(table: str, cols: list[str]) -> pd.DataFrame:
    spec = catalog.columns(table)
    idx = [next(c["ordinal"] - 1 for c in spec if c["source_column"] == x) for x in cols]
    df = pd.read_csv(config.DATA_DIR / catalog.table(table)["file"], sep="|", header=None, usecols=idx,
                     quoting=csv.QUOTE_NONE, dtype=str, encoding="utf-8")
    df.columns = [spec[i]["source_column"] for i in sorted(idx)]
    return df


def pandas_stock_review(start_key: int, end_key: int, as_of_key: int, threshold: int, days: int) -> pd.DataFrame:
    parts = []
    for t in ("FactInternetSales", "FactResellerSales"):
        d = raw(t, ["ProductKey", "OrderDateKey", "OrderQuantity"]).astype(int)
        parts.append(d[(d.OrderDateKey >= start_key) & (d.OrderDateKey < end_key)])
    sales = pd.concat(parts).groupby("ProductKey")["OrderQuantity"].sum().rename("units").reset_index()
    inv = raw("FactProductInventory", ["ProductKey", "DateKey", "UnitsBalance"]).astype(int)
    inv = inv[inv.DateKey == as_of_key][["ProductKey", "UnitsBalance"]]
    m = sales[sales.units > 0].merge(inv, on="ProductKey", how="left")
    pace = m.units / days
    m["status"] = "covered"
    m.loc[m.UnitsBalance.isna(), "status"] = "no_stock_record"
    m.loc[m.UnitsBalance < 0, "status"] = "negative_balance"
    m.loc[m.UnitsBalance == 0, "status"] = "zero_stock"
    m.loc[(m.UnitsBalance > 0) & (m.UnitsBalance / pace < threshold), "status"] = "below_threshold"
    return m


_CACHE = {}


@pytest.fixture
def stock_review():
    if "sr" not in _CACHE:      # needs the per-test activation, so it is function-scoped and cached here
        _CACHE["sr"] = metrics.classify(rows(reporting.run_readonly_query(SI, reporting.ref_stock_review(BOTH), *OCT)),
                                        31, 14)
    return _CACHE["sr"]


# ---------- load ----------

@needs_db
def test_loaded_row_counts_match_the_catalog_profiles():
    meta = reporting.meta()
    for t in config.TABLES:
        assert meta["rows"][t] == catalog.table(t)["profile"]["rows"], t


@needs_db
def test_tables_keep_the_original_headers_in_file_order():
    con = sqlite3.connect(f"file:{config.DB_PATH}?mode=ro", uri=True)
    for t in config.TABLES:
        got = [r[1] for r in con.execute(f'PRAGMA table_info("{t}")')]
        assert got == [c["source_column"] for c in catalog.columns(t)], t
    con.close()


@needs_db
def test_nul_only_fields_load_as_missing():
    con = sqlite3.connect(f"file:{config.DB_PATH}?mode=ro", uri=True)
    for col in ("SpanishProductName", "FrenchProductName"):
        assert con.execute(f"SELECT COUNT(*) FROM DimProduct WHERE instr({col}, char(0)) > 0").fetchone()[0] == 0
    nulls = con.execute("SELECT COUNT(*) FROM DimProduct WHERE SpanishProductName IS NULL").fetchone()[0]
    con.close()
    assert nulls >= reporting.meta()["product_nul_name_rows"] > 0


def test_catalog_types_map_to_sqlite():
    assert catalog.sqlite_type("int") == "INTEGER" and catalog.sqlite_type("money") == "REAL"
    assert catalog.sqlite_type("nvarchar(50)") == "TEXT" and catalog.sqlite_type("varbinary(max)") == "BLOB"


def test_rows_parser_handles_crlf_nul_and_field_count(tmp_path):
    cols = [{"ordinal": 1, "source_column": "K", "sql_server_type": "int"},
            {"ordinal": 2, "source_column": "N", "sql_server_type": "nvarchar(10)"}]
    p = tmp_path / "x.csv"
    p.write_bytes(b"1|abc\r\n2|\x00\r\n3|\n")
    assert list(ingest._rows(p, cols)) == [[1, "abc"], [2, None], [3, None]]
    p.write_bytes(b"1|a|extra\n")
    with pytest.raises(ValueError):
        list(ingest._rows(p, cols))


# ---------- the reference report ----------

@needs_db
def test_stock_review_matches_the_catalog_reference(stock_review):
    ref = catalog.reference_check()
    t = metrics.stock_totals(stock_review, 14)
    assert t["matched_products"] == ref["matched_products_with_positive_orders"] == 165
    assert t["below_threshold"] == ref["positive_stock_below_14_days_of_cover"] == 20
    assert t["zero_stock"] == ref["zero_stock"] == 3
    assert t["negative_balance"] == ref["negative_stock"] == 9
    assert t["no_stock_record"] == 0 and t["covered"] == 133
    assert (t["internet_units"], t["reseller_units"]) == (5300, 10129)
    assert t["by_channel"] == {"Internet": 5300, "Reseller": 10129}


@needs_db
def test_stock_review_matches_an_independent_pandas_build(stock_review):
    ref = pandas_stock_review(20131001, 20131101, 20131031, 14, 31)
    a = stock_review.set_index("ProductKey")[["units_ordered", "UnitsBalance", "review_status"]].sort_index()
    b = ref.set_index("ProductKey")[["units", "UnitsBalance", "status"]].sort_index()
    assert list(a.index) == list(b.index)
    assert (a.units_ordered.values == b.units.values).all()
    assert (a.UnitsBalance.values == b.UnitsBalance.values).all()
    assert (a.review_status.values == b.status.values).all()


@needs_db
def test_channel_and_product_filters():
    inet = rows(reporting.run_readonly_query(SI, "SELECT SUM(OrderQuantity) AS u FROM sales_order_line", *OCT,
                                             channels=["Internet"]))
    assert inet.u[0] == 5300
    some = rows(reporting.run_readonly_query(SI, reporting.REF_STOCK_MOVEMENTS, *OCT, products=[214, 217]))
    assert set(some.ProductKey) <= {214, 217}


@needs_db
def test_one_stock_record_per_product_on_the_stock_date():
    d = rows(reporting.run_readonly_query(SI, "SELECT ProductKey, COUNT(*) AS n FROM inventory_snapshot "
                                          "GROUP BY ProductKey HAVING n > 1", *OCT))
    assert d.empty


# ---------- guarded execution ----------

@needs_db
@pytest.mark.parametrize("sql", [
    "SELECT * FROM main.DimProduct",                      # raw warehouse table
    "SELECT * FROM FactInternetSales",
    "SELECT * FROM DimCustomer",                          # external dimension: never loaded
    "SELECT CustomerKey FROM sales_order_line",           # external key: not exposed
    "SELECT LargePhoto FROM product",                     # withheld column
    "SELECT ListPrice FROM product",                       # price: currency not confirmed
    "SELECT name FROM sqlite_master",
    "DELETE FROM product",
    "SELECT 1; SELECT 2",
    "WITH RECURSIVE r(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM r) SELECT * FROM r",
    "SELECT load_extension('x') FROM product",
    # joins may only equate keys that an approved catalog join connects
    "SELECT 1 FROM product p JOIN sales_order_line s ON p.ProductKey = s.OrderQuantity",
    "SELECT 1 FROM product, sales_order_line",
    "SELECT 1 FROM product p CROSS JOIN inventory_snapshot i",
    "SELECT 1 FROM product p NATURAL JOIN inventory_snapshot i",
    "SELECT 1 FROM product p JOIN sales_order_line s",
])
def test_queries_outside_the_approved_relations_are_rejected(sql):
    res = reporting.run_readonly_query(SI, sql, *OCT)
    assert not res["ok"] and res["error"]


@pytest.mark.parametrize("scope", [
    ("2013-10-01", "2013-10-01", "2013-10-31", None, None),       # empty period
    ("2012-01-01", "2014-01-01", "2013-10-31", None, None),       # over 400 days
    ("2013-10-01", "2013-11-01", "2013-10-31", ["Store"], None),  # unknown channel
    ("2013-10-01", "2013-11-01", "2013-10-31", None, ["214"]),    # products must be integers
    ("2013-10-01", "2013-11-01", "not-a-date", None, None),
])
def test_scope_is_validated(scope):
    res = reporting.run_readonly_query(SI, "SELECT 1 FROM product", *scope)
    assert not res["ok"] and res["error"].startswith("rejected")


@needs_db
def test_catalog_metadata_lists_scope_and_external_dimensions():
    cat = reporting.get_reporting_catalog(SI)
    assert cat["catalog"]["catalog_hash"] == catalog.file_hash()[:16]
    assert cat["catalog"]["version_tag"] == datasets.version_tag(SI)
    assert set(cat["relations"]) == set(reporting.RELATION_TEMPLATES)
    assert "DimCustomer" in cat["joins"]["outside_scope"] and "DimReseller" in cat["joins"]["outside_scope"]
    assert {j["id"] for j in cat["joins"]["approved"]} == set(datasets.raw_config(SI)["approved_joins"])
    # seeded catalog joins the dataset does not approve (due and ship date roles) are documented only
    assert {j["id"] for j in cat["joins"]["documented_only"]} == \
        {j["id"] for j in catalog.seeded_joins()} - set(datasets.raw_config(SI)["approved_joins"])
    assert cat["supported_filters"]["channels"] == BOTH
    assert "recorded_sales_amount" not in cat["metrics"] and "metric:recorded_sales_amount" in cat["unsupported"]


# ---------- Gross margin % (USD) ----------

def pandas_gross_margin(start_key: int, end_key: int, currency_key: int) -> pd.DataFrame:
    parts = []
    for t in ("FactInternetSales", "FactResellerSales"):
        d = raw(t, ["ProductKey", "OrderDateKey", "CurrencyKey", "TotalProductCost", "SalesAmount"])
        d = d.astype({"ProductKey": int, "OrderDateKey": int, "CurrencyKey": int,
                      "TotalProductCost": float, "SalesAmount": float})
        parts.append(d[(d.OrderDateKey >= start_key) & (d.OrderDateKey < end_key) & (d.CurrencyKey == currency_key)])
    g = pd.concat(parts).groupby("ProductKey")[["SalesAmount", "TotalProductCost"]].sum()
    g = g[g.SalesAmount > 0]
    g["margin"] = 100 * (g.SalesAmount - g.TotalProductCost) / g.SalesAmount
    return g


@needs_db
def test_gross_margin_matches_an_independent_pandas_build():
    cur = reporting.margin_currency(SI)
    assert (cur["value"], cur["currency"]) == (100, "USD")
    got = rows(reporting.run_readonly_query(SI, reporting.ref_gross_margin(cur["value"]), *OCT)).set_index("ProductKey")
    exp = pandas_gross_margin(20131001, 20131101, 100)
    assert sorted(got.index) == sorted(exp.index) and len(got) == 163
    assert ((got.gross_margin_pct - exp.margin.reindex(got.index)).abs() < 1e-9).all()
    assert list(got.gross_margin_pct) == sorted(got.gross_margin_pct, reverse=True)     # ranked highest first
    assert got.EnglishProductName.notna().all()
    t = metrics.margin_totals(got.reset_index(), cur)
    assert t["products_ranked"] == 163 and t["currency"] == "USD"
    assert t["highest_gross_margin_pct"] == 62.6 and t["lowest_gross_margin_pct"] == -285.6


def test_gross_margin_needs_its_currency_and_cost_fields_approved(tmp_path, monkeypatch):
    import json
    cfg = datasets.raw_config(SI)
    cfg = {**cfg, "catalog": str(config.CATALOG_PATH), "approved_fields": {
        **cfg["approved_fields"], "FactInternetSales": [c for c in cfg["approved_fields"]["FactInternetSales"]
                                                        if c != "CurrencyKey"],
        "FactResellerSales": [c for c in cfg["approved_fields"]["FactResellerSales"] if c != "CurrencyKey"]}}
    monkeypatch.setattr(config, "DATASETS_DIR", tmp_path)
    (tmp_path / "no_currency.json").write_text(json.dumps(cfg))
    with pytest.raises(datasets.DatasetConfigError, match="currency_key"):
        reporting.effective("no_currency")


# ---------- the approved dataset is the source of truth ----------

@needs_db
def test_a_narrower_dataset_exposes_only_what_it_approves():
    cat = reporting.get_reporting_catalog(IS)
    assert set(cat["relations"]) == {"product", "date_dim", "sales_order_line"}
    assert list(cat["report_types"]) == ["sales_by_product"] and cat["channels"] == ["Internet"]
    assert cat["coverage"]["inventory"] is None and list(cat["coverage"]["orders"]) == ["Internet"]
    assert set(cat["metrics"]) == {"sales_line_count", "order_count", "units_ordered"}
    assert "InventoryPosition" in cat["unapproved_concepts"]
    for sql in ("SELECT * FROM inventory_snapshot", "SELECT UnitsBalance FROM inventory_movement",
                "SELECT SalesAmount FROM sales_order_line", "SELECT CurrencyKey FROM sales_order_line"):
        assert not reporting.run_readonly_query(IS, sql, *OCT)["ok"]
    res = reporting.run_readonly_query(IS, "SELECT 1 FROM product", *OCT, channels=["Reseller"])
    assert not res["ok"] and "not approved" in res["error"]
    d = rows(reporting.run_readonly_query(IS, reporting.ref_sales_by_product(["Internet"]), *OCT))
    assert "reseller_units" not in d.columns and int(d.internet_units.sum()) == 5300


def test_dataset_configurations_are_validated_against_the_catalog(tmp_path, monkeypatch):
    import json
    good = datasets.raw_config(IS)
    monkeypatch.setattr(config, "DATASETS_DIR", tmp_path)
    cases = {
        "withheld": {**good, "approved_fields": {**good["approved_fields"],
                                                 "FactInternetSales": ["ProductKey", "CarrierTrackingNumber"]}},
        "external_join": {**good, "approved_joins": [*good["approved_joins"], "FK_FactInternetSales_DimCustomer"]},
        "unapproved_table_join": {**good, "approved_joins": [*good["approved_joins"], "FK_FactResellerSales_DimProduct"]},
        "metric_dependency": {**good, "approved_metrics": [*good["approved_metrics"], "days_of_stock_cover"]},
        "report_type": {**good, "report_types": ["stock_review"]},
        "no_runtime": {**good, "runtime": {"engine": "another_engine"}},
    }
    for name, cfg in cases.items():
        cfg = {**cfg, "catalog": str(config.CATALOG_PATH)}
        (tmp_path / f"{name}.json").write_text(json.dumps(cfg))
        with pytest.raises(datasets.DatasetConfigError):
            reporting.effective(name)
        assert not datasets.listing()[[d["dataset_id"] for d in datasets.listing()].index(name)]["runnable"] \
            or name == "report_type"


# ---------- classification edge cases (catalog exception policy) ----------

def test_classification_edge_cases():
    df = pd.DataFrame({"ProductKey": [1, 2, 3, 4, 5, 6, 7],
                       "internet_units": [31, 31, 31, 31, 31, 0, 31], "reseller_units": [0] * 7,
                       "units_ordered": [31, 31, 31, 31, 31, 0, 31],
                       "lines_missing_quantity": [0] * 7,
                       "UnitsBalance": [14, 13, 0, -5, None, 10, 100]})
    out = metrics.classify(df, 31, 14).set_index("ProductKey")
    assert out.loc[1, "review_status"] == "covered" and out.loc[1, "days_of_cover"] == 14.0   # boundary: not below
    assert out.loc[2, "review_status"] == "below_threshold"
    assert out.loc[3, "review_status"] == "zero_stock" and pd.isna(out.loc[3, "days_of_cover"])
    assert out.loc[4, "review_status"] == "negative_balance" and pd.isna(out.loc[4, "days_of_cover"])
    assert out.loc[5, "review_status"] == "no_stock_record"
    assert out.loc[6, "review_status"] == "no_positive_orders"
    assert out.loc[7, "review_status"] == "covered"
    t = metrics.stock_totals(out.reset_index(), 14)
    assert t["matched_products"] == 5 and t["products_to_review"] == 4
    f = metrics.decide_followup(out.reset_index())
    assert f["triggered"] and f["products"] == [4]
    assert not metrics.decide_followup(out.reset_index().query("ProductKey != 4"))["triggered"]


# ---------- brief parsing ----------

def test_brief_parsing():
    b = ReportBrief()
    p = parse_period("Which products should we review based on October 2013 sales and month-end stock?", b)
    assert (p["period_start"], p["period_end"], p["period_label"]) == ("2013-10-01", "2013-11-01", "October 2013")
    assert parse_period("units for Q3 2013", b)["period_end"] == "2013-10-01"
    assert parse_period("sales from 1 September to 15 October 2013", b)["period_start"] == "2013-09-01"
    assert parse_as_of("October 2013 sales, stock as of 31 October 2013") == "2013-10-31"
    assert parse_as_of("stock on 2013-10-15") == "2013-10-15"
    assert parse_threshold("use a 14-day threshold") == 14
    assert parse_threshold("flag anything under 10 days of cover") == 10
    assert parse_threshold("14", answering=True) == 14 and parse_threshold("14") is None
    assert parse_threshold("orders in the last 30 days") is None
    assert parse_channels("internet only", ALIASES, BOTH) == ["Internet"]
    assert parse_channels("just reseller sales", ALIASES, BOTH) == ["Reseller"]
    assert parse_channels("combine internet and reseller", ALIASES, BOTH) == []
    assert parse_channels("October 2013 sales", ALIASES, BOTH) is None
    assert parse_channels("excluding online", ALIASES, BOTH) == ["Reseller"]
    # a channel the dataset does not approve is still recognised, so it can be refused with a reason
    assert parse_channels("reseller only", ALIASES, ["Internet"]) == ["Reseller"]


# ---------- dataset activation ----------

def test_activation_is_bound_to_the_dataset_and_its_catalog_file(tmp_path, monkeypatch):
    import json
    cat_copy = tmp_path / "catalog.json"
    shutil.copy(config.CATALOG_PATH, cat_copy)
    ds_dir = tmp_path / "datasets"
    ds_dir.mkdir()
    cfg = {**datasets.raw_config(IS), "catalog": str(cat_copy)}
    (ds_dir / f"{IS}.json").write_text(json.dumps(cfg))
    monkeypatch.setattr(config, "DATASETS_DIR", ds_dir)
    monkeypatch.setattr(config, "CATALOG_ACTIVATION", tmp_path / "activation.json")
    assert not datasets.is_active(IS)
    rec = datasets.activate(IS, ["fields", "names", "joins"])
    assert datasets.is_active(IS) and rec["approved_joins"] == cfg["approved_joins"]
    assert "FactInternetSales.CustomerKey" not in rec["approved_fields"]
    tag = datasets.version_tag(IS)
    cat_copy.write_text(cat_copy.read_text().replace('"version": "', '"version": "x', 1))
    assert not datasets.is_active(IS) and datasets.version_tag(IS) != tag   # any catalog edit: fresh review
    datasets.activate(IS, ["fields"])
    cfg["approved_metrics"] = ["units_ordered"]                              # narrowing the approved scope too
    (ds_dir / f"{IS}.json").write_text(json.dumps(cfg))
    assert not datasets.is_active(IS)
    datasets.deactivate(IS)
    assert IS not in json.loads((tmp_path / "activation.json").read_text())   # other datasets keep their records


def test_activation_records_are_per_dataset():
    assert datasets.is_active(SI) and datasets.is_active(IS)
    datasets.deactivate(IS)
    assert datasets.is_active(SI) and not datasets.is_active(IS)
    assert datasets.version_tag(SI) != datasets.version_tag(IS)


def test_mapping_preview_marks_approved_and_used_fields_and_keeps_headers():
    prev = datasets.mapping_preview(IS, reporting.used_columns(IS))
    approved = [r for r in prev if r["approved_in_dataset"]]
    used = [r for r in prev if r["used_in_this_report"]]
    assert {r["table"] for r in approved} == {"DimProduct", "DimDate", "FactInternetSales"}
    assert {r["table"] for r in used} <= {r["table"] for r in approved}
    assert all(r["catalog_exposure"] != "withheld" for r in approved)
    assert {"source_header", "business_name", "meaning"} <= set(prev[0])
    assert not any(r["source_header"] in ("ListPrice", "StandardCost", "UnitCost", "SalesAmount") for r in approved)
    assert any(r["table"] == "FactProductInventory" for r in prev)          # documented, not approved
