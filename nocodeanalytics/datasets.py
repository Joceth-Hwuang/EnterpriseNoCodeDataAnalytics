"""Dataset configurations: which part of a catalog (ontology) a dataset approves for reporting, and its activation.

A catalog documents everything it knows about a source: every physical column, every declared join (including joins
to dimensions that are not in the dataset), every metric. A dataset configuration (`datasets/<id>.json`) approves a
subset of it. The *effective scope* computed here (configuration ∩ catalog, validated) is the single source of truth
for what the agents, the routing rules, the query layer and the approval gate may use:

  approved tables and fields     only listed columns that exist in the catalog and are not withheld
  approved joins                 only `seeded` catalog joins between approved tables and fields
  approved metrics               only catalog metrics whose dependencies are approved
  channels, group-by dimensions  from the catalog attributes of the approved tables and metrics
  outside the scope              everything else the catalog documents: external dimensions (their joins need a
                                 separate dataset approval), documented-only joins, unapproved metrics and concepts

Activation is a local, git-ignored record that a person reviewed one dataset's mapping. It is bound to the dataset id,
the configuration's version and file hash, and the catalog's id, version and file hash, so any change to either file
needs a fresh review, and an approval made under one dataset never carries over to another.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
from functools import lru_cache
from pathlib import Path

from . import catalog, config

# Query runtimes installed on this branch. A dataset whose runtime lives elsewhere is listed but cannot be activated.
ENGINES = {"adventureworksdw"}


class DatasetConfigError(Exception):
    pass


@lru_cache(maxsize=16)
def _read(path: str, mtime_ns: int, size: int) -> tuple[dict, str]:
    raw = Path(path).read_bytes()
    return json.loads(raw.decode("utf-8")), hashlib.sha256(raw).hexdigest()


def _path(dataset_id: str) -> Path:
    p = config.DATASETS_DIR / f"{dataset_id}.json"
    if not p.exists():
        raise DatasetConfigError(f"Unknown dataset {dataset_id!r}.")
    return p


def _load(dataset_id: str) -> tuple[dict, str]:
    p = _path(dataset_id)
    st = p.stat()
    return _read(str(p), st.st_mtime_ns, st.st_size)


def raw_config(dataset_id: str) -> dict:
    return _load(dataset_id)[0]


def dataset_ids() -> list[str]:
    return sorted(p.stem for p in config.DATASETS_DIR.glob("*.json"))


def listing() -> list[dict]:
    """Every registered dataset configuration, with whether it can run on this branch."""
    out = []
    for i in dataset_ids():
        cfg = raw_config(i)
        try:
            scope(i)
            problem = None
        except DatasetConfigError as e:
            problem = str(e)
        out.append({"dataset_id": i, "label": cfg.get("label", i), "version": cfg.get("version"),
                    "runnable": problem is None, "problem": problem})
    return out


def default_id() -> str:
    want = os.getenv("NOCODEANALYTICS_DATASET", "").strip()
    runnable = [d["dataset_id"] for d in listing() if d["runnable"]]
    if want in runnable:
        return want
    return "adventureworksdw-sales-inventory" if "adventureworksdw-sales-inventory" in runnable else runnable[0]


def catalog_path(dataset_id: str) -> Path:
    return config.ROOT / raw_config(dataset_id)["catalog"]


# ---------------------------------------------------------------------------------------------------------------
# Effective scope
# ---------------------------------------------------------------------------------------------------------------

def scope(dataset_id: str) -> dict:
    cfg, cfg_hash = _load(dataset_id)
    cpath = config.ROOT / cfg.get("catalog", "") if cfg.get("catalog") else None
    st = cpath.stat() if cpath and cpath.exists() else None
    return _scope(dataset_id, cfg_hash, str(cpath), st.st_mtime_ns if st else 0, st.st_size if st else 0)


@lru_cache(maxsize=16)
def _scope(dataset_id: str, cfg_hash: str, cpath: str, mtime_ns: int, size: int) -> dict:
    cfg = raw_config(dataset_id)
    engine = cfg.get("runtime", {}).get("engine")
    if engine not in ENGINES:
        where = cfg.get("runtime", {}).get("available_on")
        raise DatasetConfigError(f"The {engine!r} query runtime is not installed on this branch"
                                 + (f" (it is on {where})" if where else "") + ".")
    if not mtime_ns:
        raise DatasetConfigError(f"Catalog {cfg.get('catalog')!r} not found.")
    path = Path(cpath)
    cat = catalog.load(path)
    problems = []

    # approved tables and fields
    tables: dict[str, list[str]] = {}
    for t, cols in cfg.get("approved_fields", {}).items():
        if t not in cat["tables"]:
            problems.append(f"table {t} is not in the catalog")
            continue
        documented = {c["source_column"]: c for c in catalog.columns(t, path)}
        for c in cols:
            if c not in documented:
                problems.append(f"{t}.{c} is not documented in the catalog")
            elif documented[c]["exposure"] == "withheld":
                problems.append(f"{t}.{c} is withheld by the catalog and cannot be approved")
        tables[t] = [c["source_column"] for c in catalog.columns(t, path) if c["source_column"] in cols]

    # approved joins: seeded catalog joins between approved tables and fields only
    by_id = {j["id"]: j for j in cat["joins"]}
    joins = []
    for jid in cfg.get("approved_joins", []):
        j = by_id.get(jid)
        if not j:
            problems.append(f"join {jid} is not in the catalog")
        elif j["availability"] != "seeded":
            problems.append(f"join {jid} needs a separate dataset approval ({j['availability']})")
        elif j["from_table"] not in tables or j["to_table"] not in tables:
            problems.append(f"join {jid} connects a table this dataset does not approve")
        elif j["from_column"] not in tables[j["from_table"]] or j["to_column"] not in tables[j["to_table"]]:
            problems.append(f"join {jid} uses a field this dataset does not approve")
        else:
            joins.append(j)
    approved_ids = {j["id"] for j in joins}

    # approved metrics: catalog metrics whose dependencies and source fields are approved too
    m_concepts = metric_concepts(cat)
    approved_props = {c["canonical_property"] for t, cols in tables.items()
                      for c in catalog.columns(t, path) if c["source_column"] in cols}
    metrics = {}
    for m in cfg.get("approved_metrics", []):
        if m not in cat["metrics"]:
            problems.append(f"metric {m} is not in the catalog")
            continue
        md = cat["metrics"][m]
        missing = [d for d in md.get("dependencies") or [] if d not in cfg["approved_metrics"]]
        if missing:
            problems.append(f"metric {m} depends on unapproved metrics {missing}")
        needed = [md.get("source_property"), md.get("cost_property"), (md.get("currency_filter") or {}).get("source_property")]
        for prop in [x for x in needed if x and x not in approved_props]:
            problems.append(f"metric {m} needs the field {prop}, which this dataset does not approve")
        if not set(m_concepts[m]) <= {cat["tables"][t]["concept"] for t in tables}:
            problems.append(f"metric {m} needs concepts {m_concepts[m]} that this dataset does not include")
        metrics[m] = {**md, "concepts": m_concepts[m]}
    if problems:
        raise DatasetConfigError("; ".join(problems))

    concepts = {cid: c for cid, c in cat["concepts"].items()
                if any(cat["tables"][t]["concept"] == cid for t in tables)}
    # channels: the catalog's channel attribute of approved fact tables joined to an approved product dimension
    channels = {cat["tables"][t]["channel"]: t for t in tables
                if cat["tables"][t].get("channel") and any(j["from_table"] == t for j in joins)}
    # columns that may be equated in a join: those referencing the same approved target key
    key_groups: dict[str, set[str]] = {}
    for j in joins:
        g = key_groups.setdefault(f"{j['to_table']}.{j['to_column']}", set())
        g.update({j["from_column"], j["to_column"]})
    external = {}
    for j in cat["joins"]:
        if j["id"] in approved_ids or j["to_table"] in tables:
            continue
        e = external.setdefault(j["role"], {"role": j["role"], "table": j["to_table"], "joins": []})
        e["joins"].append(j["id"])
    voc = cfg.get("vocabulary", {})
    return {
        "identity": identity(dataset_id),
        "dataset_id": dataset_id, "label": cfg.get("label", dataset_id), "description": cfg.get("description", ""),
        "examples": cfg.get("examples", []), "engine": engine,
        "catalog_path": path,
        "tables": tables, "joins": joins, "key_groups": key_groups,
        "documented_only_joins": [j for j in cat["joins"] if j["availability"] == "seeded" and j["id"] not in approved_ids],
        "external_dimensions": external,
        "metrics": metrics,
        "unapproved_metrics": {m: {**v, "concepts": m_concepts[m], **cfg.get("unapproved_metric_notes", {}).get(m, {})}
                               for m, v in cat["metrics"].items() if m not in metrics},
        "concepts": concepts,
        "unapproved_concepts": {cid: {**c, "terms": sorted({*(a.lower() for a in c.get("aliases", [])),
                                                            *voc.get("concepts", {}).get(cid, [])})}
                                for cid, c in cat["concepts"].items() if cid not in concepts},
        "concept_terms": {cid: sorted({c["label"].lower(), *(a.lower() for a in c.get("aliases", [])),
                                       *voc.get("concepts", {}).get(cid, [])}) for cid, c in cat["concepts"].items()},
        "catalog_joins": cat["joins"],
        "channels": channels,
        "group_by": {m: list(v.get("can_group_by") or []) for m, v in metrics.items()},
        "report_types": list(cfg.get("report_types", [])),
        "vocabulary": voc,
        "unsupported_topics": cfg.get("unsupported_topics", {}),
        "cross_fact_rules": cat.get("cross_fact_rules", []),
    }


def metric_concepts(cat: dict) -> dict[str, list[str]]:
    """The concepts each catalog metric reads, derived from the catalog alone: the table that holds its source
    property, else its dependencies, else the concepts of other metrics with the same date role."""
    prop_concept = {c["canonical_property"]: t["concept"] for t in cat["tables"].values() for c in t["columns"]}
    out: dict[str, set] = {}
    for m, v in cat["metrics"].items():
        if v.get("source_property") in prop_concept:
            out[m] = {prop_concept[v["source_property"]]}
    by_role: dict[str, set] = {}
    for m, v in cat["metrics"].items():
        if m in out:
            by_role.setdefault(v.get("date_role"), set()).update(out[m])
    for m, v in cat["metrics"].items():
        if m not in out:
            deps = set().union(*(out.get(d, set()) for d in v.get("dependencies") or []))
            out[m] = deps or by_role.get(v.get("date_role"), set())
    return {m: sorted(c) for m, c in out.items()}


# ---------------------------------------------------------------------------------------------------------------
# Identity and activation
# ---------------------------------------------------------------------------------------------------------------

def identity(dataset_id: str) -> dict:
    cfg, cfg_hash = _load(dataset_id)
    out = {"dataset_id": dataset_id, "dataset_version": cfg.get("version"), "config_hash": cfg_hash[:16]}
    if cfg.get("catalog") and (config.ROOT / cfg["catalog"]).exists():
        out.update(catalog.identity(config.ROOT / cfg["catalog"]))
    return out


def version_tag(dataset_id: str) -> str:
    """What a plan and its approval are bound to: dataset, configuration version and hash, catalog version and hash."""
    i = identity(dataset_id)
    return (f"{i['dataset_id']}@{i['dataset_version']}#{i['config_hash']}"
            f"|{i.get('ontology_id')}@{i.get('version')}#{i.get('catalog_hash')}")


def _records() -> dict:
    try:
        recs = json.loads(config.CATALOG_ACTIVATION.read_text())
    except (OSError, ValueError):
        return {}
    return recs if isinstance(recs, dict) and all(isinstance(v, dict) for v in recs.values()) else {}


def activation(dataset_id: str) -> dict | None:
    """The dataset's activation record, if it matches the current configuration and catalog exactly."""
    rec = _records().get(dataset_id)
    try:
        ident = identity(dataset_id)
    except DatasetConfigError:
        return None
    return rec if rec and all(rec.get(k) == v for k, v in ident.items()) else None


def is_active(dataset_id: str) -> bool:
    return activation(dataset_id) is not None


def activate(dataset_id: str, confirmed: list[str]) -> dict:
    s = scope(dataset_id)        # only a valid, runnable configuration can be activated
    rec = {**identity(dataset_id), "activated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
           "confirmed": confirmed,
           "approved_fields": sorted(f"{t}.{c}" for t, cols in s["tables"].items() for c in cols),
           "approved_joins": [j["id"] for j in s["joins"]], "approved_metrics": sorted(s["metrics"])}
    recs = _records()
    recs[dataset_id] = rec
    config.CATALOG_ACTIVATION.parent.mkdir(parents=True, exist_ok=True)
    config.CATALOG_ACTIVATION.write_text(json.dumps(recs, indent=2))
    return rec


def deactivate(dataset_id: str | None = None) -> None:
    """Withdraw one dataset's activation (or all of them)."""
    recs = _records()
    if dataset_id is None:
        recs = {}
    else:
        recs.pop(dataset_id, None)
    if recs:
        config.CATALOG_ACTIVATION.write_text(json.dumps(recs, indent=2))
    else:
        config.CATALOG_ACTIVATION.unlink(missing_ok=True)


def mapping_preview(dataset_id: str, used: set[tuple[str, str]] | None = None) -> list[dict]:
    """Every documented column of the dataset's catalog tables, marked approved or documented-only."""
    s = scope(dataset_id)
    rows = []
    for name in catalog.load(s["catalog_path"])["tables"]:
        for c in catalog.columns(name, s["catalog_path"]):
            approved = c["source_column"] in s["tables"].get(name, [])
            rows.append({"table": name, "ordinal": c["ordinal"], "source_header": c["source_column"],
                         "type": c["sql_server_type"], "business_name": c["label"],
                         "property": c["canonical_property"], "role": c["role"], "meaning": c["definition"],
                         "catalog_exposure": c["exposure"],
                         "approved_in_dataset": approved,
                         "used_in_this_report": bool(used and (name, c["source_column"]) in used)})
    return rows
