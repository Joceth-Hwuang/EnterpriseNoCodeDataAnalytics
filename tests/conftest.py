"""Shared fixtures: every test runs against its own temporary activation record, with both AdventureWorksDW dataset
configurations activated (tests that need an inactive dataset deactivate it themselves)."""
from __future__ import annotations

import pytest

from nocodeanalytics import config, datasets

SI = "adventureworksdw-sales-inventory"     # stock review + sales by product, Internet and Reseller
IS = "adventureworksdw-internet-sales"      # sales by product, Internet only, no inventory


@pytest.fixture(autouse=True)
def activated(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CATALOG_ACTIVATION", tmp_path / "activation.json")
    for d in (SI, IS):
        datasets.activate(d, ["fields", "names", "joins"])
    yield
