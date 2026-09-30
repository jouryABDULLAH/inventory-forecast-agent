"""Largest surplus is ranked from the complete filtered assessment, without mutation."""

import json
from copy import deepcopy

import pandas as pd
import pytest

from src.domain.stock_balance import largest_surplus
from src.tools import stock_balance


def test_ties_stable_and_no_mutation():
    rows = [dict(branch=branch, sku=sku, product_name=sku, status="surplus",
                 projected_balance=63, forecast_horizon_days=14)
            for branch, sku in [("Z", "rice"), ("A", "water"), ("A", "rice")]]
    before = deepcopy(rows)
    result = largest_surplus(rows)
    assert result["units"] == 63
    assert [(r["branch"], r["sku"]) for r in result["pairs"]] == [
        ("A", "rice"), ("A", "water"), ("Z", "rice")]
    assert rows == before


@pytest.mark.parametrize("rows", [[], [{"status": "deficit", "projected_balance": -100}]])
def test_no_surplus(rows):
    assert largest_surplus(rows) is None


@pytest.mark.parametrize("filters,units,branch,sku", [
    ({}, 199, "A", "water"),
    ({"product_id": "rice"}, 4, "B", "rice"),
    ({"product_id": "rice", "branch_id": "A"}, 1, "A", "rice"),
    ({"branch_id": "C", "product_id": "rice"}, None, None, None),
    ({"branch_id": "C", "product_id": "water"}, None, None, None),
])
def test_tool_ranks_after_filtering_and_uses_demand(monkeypatch, filters, units, branch, sku):
    tx = pd.DataFrame({"branch": ["A", "B", "A", "C"],
                       "sku": ["rice", "rice", "water", "rice"],
                       "product_name": ["Rice", "Rice", "Water", "Rice"],
                       "quantity": [9, 1, 1, 1],
                       "datetime": pd.to_datetime(["2026-09-01"] * 4, utc=True)})
    inv = tx[["branch", "sku"]].copy()
    inv["current_stock"] = [10, 5, 200, 0]
    inv["reserved_qty"] = 0
    inv["incoming_qty"] = 0
    monkeypatch.setattr(stock_balance, "load_transactions", lambda: tx)
    monkeypatch.setattr(stock_balance, "load_inventory", lambda: inv)
    result = json.loads(stock_balance.find_stock_imbalances.invoke({
        "forecast_period": 1, **filters,
    }))
    largest = result["largest_surplus"]
    if units is None:
        assert largest is None
    else:
        assert largest == {
            "scope": {"branch_id": filters.get("branch_id"),
                      "product_id": filters.get("product_id"), "forecast_horizon_days": 1},
            "units": units,
            "pairs": [{"branch": branch, "sku": sku,
                       "product_name": "Rice" if sku == "rice" else "Water"}],
        }
