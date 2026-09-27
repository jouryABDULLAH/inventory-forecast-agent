"""Product labels propagate without changing calculations or adding reads."""

import json
from unittest.mock import Mock

import pandas as pd
import pytest
from langchain_core.tools import ToolException

from src.domain import forecasting, inventory, purchasing, stock_balance
from src.domain.products import product_names_by_sku
from src.tools import sales


@pytest.fixture
def frames():
    tx = pd.DataFrame(
        {
            "branch": ["Riyadh", "Qassim"],
            "sku": ["X", "X"],
            "product_name": ["Zebra", "Alpha"],
            "quantity": [100.0, 100.0],
            "datetime": pd.to_datetime(["2026-09-01", "2026-09-10"], utc=True),
        }
    )
    inv = pd.DataFrame(
        {
            "branch": ["Riyadh", "Qassim", "Jeddah"],
            "sku": ["X", "X", "UNKNOWN"],
            "current_stock": [0.0, 160.0, 10.0],
            "reserved_qty": [0.0, 0.0, 0.0],
            "incoming_qty": [0.0, 0.0, 0.0],
        }
    )
    return tx, inv


def test_lookup_missing_blank_and_conflicting_names(frames):
    tx, _ = frames
    before = tx.copy(deep=True)
    assert product_names_by_sku(tx) == {"X": "Alpha"}
    assert product_names_by_sku(tx.iloc[::-1]) == {"X": "Alpha"}
    pd.testing.assert_frame_equal(tx, before)
    tx["product_name"] = [None, "  "]
    assert product_names_by_sku(tx) == {}
    assert product_names_by_sku(tx.drop(columns="product_name")) == {}


def test_forecast_and_coverage_names(frames):
    tx, inv = frames
    demand = forecasting.expected_demand_for_pairs(tx, inv[["branch", "sku"]], 10)
    assert demand["product_name"].tolist() == ["Alpha", "Alpha", None]
    assert (
        "product_name"
        in forecasting.expected_demand_for_pairs(tx, inv.iloc[:0][["branch", "sku"]], 10).columns
    )
    result = forecasting.forecast_demand(tx, 10, start_date="2026-09-01", end_date="2026-09-01")
    assert all(row["product_name"] == "Alpha" for row in result)
    assert inventory.calculate_stock_coverage(tx, inv, "Qassim", "X")["product_name"] == "Alpha"
    assert inventory.calculate_stock_coverage(tx, inv, "Jeddah")[0]["product_name"] is None
    slow = inventory.find_slow_moving_items(tx, inv, threshold_days=1)
    assert {r["sku"]: r["product_name"] for r in slow["items"]} == {"X": "Alpha", "UNKNOWN": None}


def test_labels_survive_redistribution_and_purchasing(frames):
    tx, inv = frames
    assessment = stock_balance.find_stock_imbalances(tx, inv, 10)
    assert all(r["product_name"] == "Alpha" for r in assessment["imbalances"] if r["sku"] == "X")
    plan = stock_balance.recommend_redistribution(tx, inv, 10)
    assert plan["transfers"][0]["product_name"] == "Alpha"
    assert plan["remaining_deficits"][0]["product_name"] == "Alpha"
    assert (
        purchasing.propose_purchase_request(plan)["purchase_requests"][0]["product_name"] == "Alpha"
    )


@pytest.mark.parametrize(
    "tool", [sales.calculate_daily_units_average, sales.calculate_weekly_units_average]
)
@pytest.mark.parametrize("sku, expected", [("X", "Alpha"), ("missing", None), (None, None)])
def test_average_tool_names_one_load(frames, monkeypatch, tool, sku, expected):
    # Ensure the source actually covers a complete Sunday-Saturday week.
    frames[0].loc[1, "datetime"] = pd.Timestamp("2026-09-12", tz="UTC")
    loader = Mock(return_value=frames[0])
    monkeypatch.setattr(sales, "load_transactions", loader)
    if sku == "missing":
        with pytest.raises(ToolException, match="Unknown sku"):
            tool.invoke({"product_id": sku, "end_date": "2026-09-12"})
        loader.assert_called_once_with()
        return
    result = json.loads(tool.invoke({"product_id": sku, "end_date": "2026-09-12"}))
    assert result["product_name"] == expected
    loader.assert_called_once_with()
