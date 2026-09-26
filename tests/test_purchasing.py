"""Purchase proposals exercise real redistribution with controlled stock."""

import json
from unittest.mock import Mock

import pandas as pd
import pytest
from langchain_core.tools import ToolException
from pydantic import ValidationError

from src.tools import purchasing


@pytest.fixture
def sources(monkeypatch):
    tx = pd.DataFrame(
        {
            "branch": ["Riyadh", "Qassim"],
            "sku": ["X", "X"],
            "quantity": [100.0, 100.0],
            "datetime": pd.to_datetime(["2026-09-01"] * 2, utc=True),
        }
    )
    inv = pd.DataFrame(
        {
            "branch": ["Riyadh", "Qassim"],
            "sku": ["X", "X"],
            "current_stock": [0.0, 160.0],
            "reserved_qty": [0.0, 0.0],
            "incoming_qty": [0.0, 0.0],
        }
    )
    loaders = Mock(return_value=tx), Mock(return_value=inv)
    monkeypatch.setattr(purchasing, "load_transactions", loaders[0])
    monkeypatch.setattr(purchasing, "load_inventory", loaders[1])
    return tx, inv, loaders


def invoke(**kwargs):
    return json.loads(purchasing.propose_purchase_request.invoke({"forecast_period": 1, **kwargs}))


def test_partial_coverage_and_read_only(sources):
    tx, inv, loaders = sources
    tx_before, inv_before = tx.copy(deep=True), inv.copy(deep=True)
    assert invoke(target_branch_id="Riyadh") == {
        "horizon_days": 1,
        "branch_scope": "Riyadh",
        "summary": {
            "shortages_found": 1,
            "covered_by_transfer": 0,
            "partially_covered": 1,
            "need_purchase": 1,
            "transfer_count": 1,
        },
        "transfers": [
            {
                "product": None, "sku": "X",
                "from_branch": "Qassim", "to_branch": "Riyadh", "quantity": 60,
                "donor_status": "normal",
                "source_reason": "فائض متاح: 60 وحدة",
            }
        ],
        "purchase_orders": [
            {
                "product": None, "sku": "X", "branch": "Riyadh", "quantity": 40,
                "basis": {
                    "expected_demand": 100, "available": 0,
                    "incoming": 0, "received_by_transfer": 60,
                },
            }
        ],
    }
    for loader in loaders:
        loader.assert_called_once_with()
    pd.testing.assert_frame_equal(tx, tx_before)
    pd.testing.assert_frame_equal(inv, inv_before)


@pytest.mark.parametrize(
    ("donor_stock", "recipient_stock", "deficits", "transfers", "quantity"),
    [
        (200, 0, 1, 1, None),
        (100, 100, 0, 0, None),
        (100, 0, 1, 0, 100),
        (162.4, 0, 1, 1, 38),
    ],
)
def test_coverage_and_ceiling(sources, donor_stock, recipient_stock, deficits, transfers, quantity):
    _, inv, _ = sources
    inv["current_stock"] = [recipient_stock, donor_stock]
    result = invoke()
    assert result["summary"]["shortages_found"] == deficits
    assert result["summary"]["transfer_count"] == transfers
    assert result["summary"]["need_purchase"] == int(quantity is not None)
    assert [
        (order["branch"], order["product"], order["sku"], order["quantity"])
        for order in result["purchase_orders"]
    ] == ([] if quantity is None else [("Riyadh", None, "X", quantity)])


@pytest.mark.parametrize("filters", [{"product_id": "missing"}, {"target_branch_id": "missing"}])
def test_missing_scope(sources, filters):
    result = invoke(**filters)
    assert result["summary"]["shortages_found"] == 0
    assert result["summary"]["need_purchase"] == 0
    assert result["transfers"] == []
    assert result["purchase_orders"] == []


def test_stages_match_composite_domain_result(sources, monkeypatch):
    tx, inv, _ = sources
    expected = purchasing.purchasing.propose_purchase_request(
        purchasing.stock_balance.recommend_redistribution(
            tx, inv, 1, target_branch_id="Riyadh", product_id="X",
            start_date="2026-09-01", end_date="2026-09-01",
            period_unit="months", month="February",
        )
    )
    forecast = Mock(wraps=purchasing.expected_demand_for_pairs)
    imbalance = Mock(wraps=purchasing.stock_balance.calculate_stock_imbalances)
    allocation = Mock(wraps=purchasing.stock_balance.allocate_redistribution)
    monkeypatch.setattr(purchasing, "expected_demand_for_pairs", forecast)
    monkeypatch.setattr(purchasing.stock_balance, "calculate_stock_imbalances", imbalance)
    monkeypatch.setattr(purchasing.stock_balance, "allocate_redistribution", allocation)
    result = invoke(
        target_branch_id="Riyadh",
        product_id="X",
        start_date="2026-09-01",
        end_date="2026-09-01",
        period_unit="months",
        month="February",
    )
    assert result["horizon_days"] == 28
    assert result["summary"]["shortages_found"] == expected["deficit_pairs"]
    assert result["summary"]["transfer_count"] == expected["redistribution_transfers"]
    assert [(o["branch"], o["sku"], o["quantity"]) for o in result["purchase_orders"]] == [
        (r["branch"], r["sku"], r["purchase_quantity"]) for r in expected["purchase_requests"]
    ]
    assert forecast.call_count == imbalance.call_count == allocation.call_count == 1
    assert forecast.call_args.args[2:] == (28, "2026-09-01", "2026-09-01")
    assert imbalance.call_args.kwargs["product_id"] == "X"
    assert allocation.call_args.kwargs["target_branch_id"] == "Riyadh"


def test_duplicates_are_tool_errors(sources):
    _, inv, loaders = sources
    loaders[1].return_value = pd.concat([inv, inv])
    with pytest.raises(ToolException, match="Duplicate"):
        invoke()


@pytest.mark.parametrize("recipient_demand,remaining", [(500, 0), (1000, 173)])
def test_slow_moving_priority_preserves_capacity_and_purchase_totals(
    monkeypatch, recipient_demand, remaining
):
    # Z has no sales history; B covers 100 days; A covers 90; C covers 50.
    # Higher cover outranks larger capacity: B offers 99, A offers 178.
    tx = pd.DataFrame(
        [("B", "X", 1), ("A", "X", 2), ("C", "X", 10), ("R", "X", recipient_demand)],
        columns=["branch", "sku", "quantity"],
    )
    tx["datetime"] = pd.Timestamp("2026-09-01", tz="UTC")
    inv = pd.DataFrame(
        [("Z", "X", 20, 0, 200), ("B", "X", 120, 20, 100),
         ("A", "X", 180, 0, 0), ("C", "X", 500, 0, 0),
         ("R", "X", 0, 0, 40), ("Z", "Y", 10000, 0, 0)],
        columns=["branch", "sku", "current_stock", "reserved_qty", "incoming_qty"],
    )
    original_tx, original_inv = tx.copy(deep=True), inv.copy(deep=True)
    history, stock = Mock(return_value=tx), Mock(return_value=inv)
    monkeypatch.setattr(purchasing, "load_transactions", history)
    monkeypatch.setattr(purchasing, "load_inventory", stock)
    baseline = purchasing.purchasing.propose_purchase_request(
        purchasing.stock_balance.recommend_redistribution(tx, inv, 1, target_branch_id="R")
    )
    result = invoke(target_branch_id="R")
    moves = result["transfers"]
    assert [row["from_branch"] for row in moves] == ["Z", "B", "A", "C"]
    assert [row["donor_status"] for row in moves] == [
        "non_moving", "slow_moving", "slow_moving", "normal"
    ]
    assert [row["quantity"] for row in moves] == [20, 99, 178, 490 if remaining else 163]
    assert all(row["sku"] == "X" and row["to_branch"] == "R" for row in moves)
    assert sum(row["quantity"] for row in moves) + remaining == recipient_demand - 40
    assert [(o["branch"], o["sku"], o["quantity"]) for o in result["purchase_orders"]] == [
        (r["branch"], r["sku"], r["purchase_quantity"]) for r in baseline["purchase_requests"]
    ]
    assert bool(result["purchase_orders"]) == bool(remaining)
    history.assert_called_once_with()
    stock.assert_called_once_with()
    pd.testing.assert_frame_equal(tx, original_tx)
    pd.testing.assert_frame_equal(inv, original_inv)
    history.return_value, stock.return_value = tx.iloc[::-1], inv.iloc[::-1]
    assert invoke(target_branch_id="R") == result


def test_ranked_donors_reorder_remaining_capacity_and_break_ties(monkeypatch):
    tx = pd.DataFrame({"branch": ["R", "S"], "sku": ["X", "X"], "quantity": [40, 40]})
    tx["datetime"] = pd.Timestamp("2026-09-01", tz="UTC")
    inv = pd.DataFrame(
        [("B", "X", 60, 0, 0), ("A", "X", 60, 0, 0),
         ("R", "X", 0, 0, 0), ("S", "X", 0, 0, 0)],
        columns=["branch", "sku", "current_stock", "reserved_qty", "incoming_qty"],
    )
    monkeypatch.setattr(purchasing, "load_transactions", lambda: tx)
    monkeypatch.setattr(purchasing, "load_inventory", lambda: inv)
    moves = invoke()["transfers"]
    assert [(m["from_branch"], m["to_branch"], m["quantity"]) for m in moves] == [
        ("A", "R", 40), ("B", "S", 40)
    ]


def test_slow_moving_status_does_not_make_incoming_transferable(sources):
    tx, inv, _ = sources
    tx["quantity"] = [1, 1]
    inv["current_stock"] = [0, 80]
    inv["incoming_qty"] = [0, 100]
    # Qassim covers 80 days, but its current stock cannot cover the 100-day horizon.
    result = invoke(forecast_period=100, target_branch_id="Riyadh")
    assert result["transfers"] == []
    assert result["purchase_orders"][0]["quantity"] == 100


@pytest.mark.parametrize("args", [{}, {"forecast_period": 0}, {"forecast_period": 1.5}])
def test_required_positive_integer_horizon(args):
    with pytest.raises(ValidationError):
        purchasing.propose_purchase_request.invoke(args)
