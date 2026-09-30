import json
from unittest.mock import Mock

import pandas as pd
import pytest

from src.domain.forecasting import expected_demand_for_pairs
from src.domain.stock_balance import EPS, find_stock_imbalances
from src.tools import stock_balance


@pytest.fixture
def frames():
    tx = pd.DataFrame(
        {
            "branch": ["A", "A", "A"],
            "sku": ["01", "02", "02"],
            "datetime": pd.to_datetime(["2026-09-01", "2026-09-01", "2026-09-10"], utc=True),
            "quantity": [84.0, 10.0, -10.0],
        }
    )
    inv = pd.DataFrame(
        {
            "branch": ["A", "A", "B"],
            "sku": ["01", "02", "03"],
            "current_stock": [100.0, 10.0, 5.0],
            "reserved_qty": [20.0, 0.0, 0.0],
            "incoming_qty": [0.0, 0.0, 0.0],
        }
    )
    return tx, inv


def test_balances_and_history(frames):
    tx, inv = frames
    result = find_stock_imbalances(tx, inv, 14)
    assert result["matched_pairs"] == 3
    rows = result["imbalances"]
    assert rows[0]["projected_balance"] == pytest.approx(-37.6)
    assert rows[0]["imbalance_units"] == pytest.approx(37.6)
    assert rows[0]["status"] == "deficit"
    assert rows[1]["expected_demand_units"] == 0
    assert rows[1]["has_sales_history"] is True
    assert rows[2]["has_sales_history"] is False
    assert rows[2]["status"] == "surplus"
    inv.loc[0, "incoming_qty"] = 40
    assert find_stock_imbalances(tx, inv, 14)["imbalances"][0][
        "projected_balance"
    ] == pytest.approx(2.4)


@pytest.mark.parametrize(
    "balance, status",
    [
        (0.0, None),
        (EPS / 2, None),
        (-EPS / 2, None),
        (EPS, "surplus"),
        (-EPS, "deficit"),
    ],
)
def test_tolerance(frames, balance, status):
    tx, inv = frames
    inv.loc[2, "current_stock"] = balance
    result = find_stock_imbalances(tx, inv, 14, branch_id="B")
    assert result["matched_pairs"] == 1
    rows = result["imbalances"]
    assert [row["status"] for row in rows] == ([] if status is None else [status])


@pytest.mark.parametrize(
    "branch, sku, count",
    [
        (None, None, 3),
        ("A", None, 2),
        (None, "01", 1),
        ("A", "01", 1),
        ("Z", None, 0),
        ("A", "nonexistent", 0),
    ],
)
def test_filters(frames, branch, sku, count):
    result = find_stock_imbalances(*frames, 2, branch, sku, period_unit="weeks")
    assert result["matched_pairs"] == count
    assert len(result["imbalances"]) == count


def test_duplicates_rejected_before_scope_filter(frames):
    tx, inv = frames
    with pytest.raises(ValueError, match="Duplicate"):
        find_stock_imbalances(tx, pd.concat([inv, inv.iloc[[2]]]), 14, branch_id="A")


def test_history_window_and_empty_history(frames):
    tx, inv = frames
    result = expected_demand_for_pairs(tx, inv[["branch", "sku"]], 7, "2026-09-02", "2026-09-09")
    assert not result["has_sales_history"].any()
    assert (result["expected_demand_units"] == 0).all()
    with pytest.raises(ValueError):
        find_stock_imbalances(tx.iloc[:0], inv, 14)
    assert find_stock_imbalances(tx, inv.iloc[:0], 14) == {"matched_pairs": 0, "imbalances": []}
    with pytest.raises(ValueError, match="No sales history"):
        find_stock_imbalances(
            tx.iloc[:0], inv, 14, start_date="2026-09-01", end_date="2026-09-10"
        )


def test_tool_loads_once_and_returns_json(monkeypatch, frames):
    tx, inv = frames
    history, stock = Mock(return_value=tx), Mock(return_value=inv)
    monkeypatch.setattr(stock_balance, "load_transactions", history)
    monkeypatch.setattr(stock_balance, "load_inventory", stock)
    result = json.loads(
        stock_balance.find_stock_imbalances.invoke(
            {"forecast_period": 1, "period_unit": "months", "month": "Feb"}
        )
    )
    history.assert_called_once_with()
    stock.assert_called_once_with()
    assert result["matched_pairs"] == 3
    assert result["imbalances"][0]["forecast_horizon_days"] == 28
    assert set(result["imbalances"][0]) == {
        "product_name",
        "branch",
        "sku",
        "forecast_horizon_days",
        "available_stock",
        "incoming_qty",
        "expected_demand_units",
        "safety_stock",
        "projected_balance",
        "status",
        "imbalance_units",
        "has_sales_history",
    }


@pytest.mark.parametrize("product, matched", [("03", 1)])
def test_tool_distinguishes_balanced_from_no_match(monkeypatch, frames, product, matched):
    tx, inv = frames
    inv.loc[2, "current_stock"] = 0
    monkeypatch.setattr(stock_balance, "load_transactions", lambda: tx)
    monkeypatch.setattr(stock_balance, "load_inventory", lambda: inv)
    result = json.loads(
        stock_balance.find_stock_imbalances.invoke(
            {"forecast_period": 14, "branch_id": "B", "product_id": product}
        )
    )
    assert result == {"matched_pairs": matched, "imbalances": [], "largest_surplus": None}


def test_tool_rejects_unknown_product(monkeypatch, frames):
    # Requirement change: an unknown SKU is an error, not matched_pairs=0.
    from langchain_core.tools import ToolException

    tx, inv = frames
    monkeypatch.setattr(stock_balance, "load_transactions", lambda: tx)
    monkeypatch.setattr(stock_balance, "load_inventory", lambda: inv)
    with pytest.raises(ToolException, match="Unknown sku: 'missing'"):
        stock_balance.find_stock_imbalances.invoke(
            {"forecast_period": 14, "branch_id": "B", "product_id": "missing"}
        )


def test_count_includes_balanced_pairs(frames):
    tx, inv = frames
    inv.loc[2, "current_stock"] = 0
    result = find_stock_imbalances(tx, inv, 14)
    assert result["matched_pairs"] == 3
    assert len(result["imbalances"]) == 2
