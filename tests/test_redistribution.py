"""Deterministic allocation using real demand and imbalance calculations."""

import json
from unittest.mock import Mock

import pandas as pd
import pytest
from langchain_core.tools import ToolException
from pydantic import ValidationError

from src.domain import stock_balance as domain
from src.tools import get_tools
from src.tools import stock_balance as tools


def frames(balances):
    """One historical day with 100 units demand per pair; stock sets each balance."""
    pairs = [(branch, sku) for branch, sku, _ in balances]
    transactions = pd.DataFrame(pairs, columns=["branch", "sku"])
    transactions["datetime"] = pd.Timestamp("2026-09-01", tz="UTC")
    transactions["quantity"] = 100.0
    inventory = pd.DataFrame(pairs, columns=["branch", "sku"])
    inventory["current_stock"] = [100 + balance for _, _, balance in balances]
    inventory["reserved_qty"] = 0.0
    inventory["incoming_qty"] = 0.0
    return transactions, inventory


@pytest.mark.parametrize(
    "balances, moves, remaining",
    [
        ([("A", "X", 40), ("B", "X", -40)], [("A", "B", 40)], []),
        (
            [("Riyadh", "X", -100), ("Qassim", "X", 60), ("Jeddah", "X", 20)],
            [("Qassim", "Riyadh", 60), ("Jeddah", "Riyadh", 20)],
            [("Riyadh", 20)],
        ),
        ([("A", "X", 100), ("B", "X", -60), ("C", "X", -20)], [("A", "B", 60), ("A", "C", 20)], []),
        (
            [("A", "X", 70), ("B", "X", -60), ("C", "X", -20)],
            [("A", "B", 60), ("A", "C", 10)],
            [("C", 10)],
        ),
        ([("B", "X", -40)], [], [("B", 40)]),
        ([("A", "X", 40), ("B", "X", 0)], [], []),
        ([("A", "X", 0)], [], []),
    ],
)
def test_allocation_cases(balances, moves, remaining):
    tx, inv = frames(balances)
    original_tx, original_inv = tx.copy(deep=True), inv.copy(deep=True)
    result = domain.recommend_redistribution(tx, inv, 1)
    assert result["matched_pairs"] == result["recipient_pairs"] == len(balances)
    assert result["deficit_pairs"] == sum(balance < 0 for _, _, balance in balances)
    assert result["transfers"] == [
        {
            "product_name": None,
            "sku": "X",
            "from_branch": source,
            "to_branch": target,
            "quantity": quantity,
        }
        for source, target, quantity in moves
    ]
    assert result["remaining_deficits"] == [
        {"branch": branch, "product_name": None, "sku": "X", "remaining_deficit_units": quantity}
        for branch, quantity in remaining
    ]
    pd.testing.assert_frame_equal(tx, original_tx)
    pd.testing.assert_frame_equal(inv, original_inv)


def test_partial_redistribution_riyadh_preserves_inventory_and_donor_limits():
    tx, inv = frames(
        [
            ("Riyadh", "SKU-1001", -100),
            ("Jeddah", "SKU-1001", 20),
            ("Qassim", "SKU-1001", 60),
        ]
    )
    original_inventory = inv.copy(deep=True)
    # Each pair sold 100 units on the only historical day. A one-day forecast
    # against stocks 0, 120, and 160 produces precisely these balances.
    assessment = domain.find_stock_imbalances(tx, inv, 1)
    assert {row["branch"]: row["projected_balance"] for row in assessment["imbalances"]} == {
        "Riyadh": -100,
        "Qassim": 60,
        "Jeddah": 20,
    }

    result = domain.recommend_redistribution(tx, inv, 1, product_id="SKU-1001")
    assert result["transfers"] == [
        {
            "product_name": None,
            "sku": "SKU-1001",
            "from_branch": "Qassim",
            "to_branch": "Riyadh",
            "quantity": 60,
        },
        {
            "product_name": None,
            "sku": "SKU-1001",
            "from_branch": "Jeddah",
            "to_branch": "Riyadh",
            "quantity": 20,
        },
    ]
    assert result["remaining_deficits"] == [
        {"branch": "Riyadh", "product_name": None, "sku": "SKU-1001", "remaining_deficit_units": 20}
    ]
    assert sum(transfer["quantity"] for transfer in result["transfers"]) == 80
    for donor, surplus in {"Qassim": 60, "Jeddah": 20}.items():
        donated = sum(
            transfer["quantity"]
            for transfer in result["transfers"]
            if transfer["from_branch"] == donor
        )
        assert donated <= surplus
    assert (
        domain.recommend_redistribution(tx.iloc[::-1], inv.iloc[::-1], 1, product_id="SKU-1001")
        == result
    )
    pd.testing.assert_frame_equal(inv, original_inventory)


@pytest.mark.parametrize("donor_incoming", [0, 50, 200])
def test_incoming_reduces_recipient_need_but_not_donor_retained_demand(donor_incoming):
    tx, inv = frames([("A", "X", 50), ("B", "X", -100)])
    inv.loc[inv["branch"] == "A", "reserved_qty"] = 20
    inv["incoming_qty"] = [donor_incoming, 40]
    before = inv.copy(deep=True)

    # A has 130 available and needs 100 itself; B needs 100 minus 40 incoming.
    result = domain.recommend_redistribution(tx, inv, 1)
    assert result["transfers"] == [
        {"product_name": None, "sku": "X", "from_branch": "A", "to_branch": "B", "quantity": 30}
    ]
    assert result["remaining_deficits"] == [
        {"branch": "B", "product_name": None, "sku": "X", "remaining_deficit_units": 30}
    ]
    pd.testing.assert_frame_equal(inv, before)


def test_same_sku_target_scope_and_no_data():
    tx, inv = frames(
        [("A", "X", 40), ("B", "X", -30), ("C", "X", -70), ("A", "Y", 100), ("B", "Z", -20)]
    )
    result = domain.recommend_redistribution(tx, inv, 1, target_branch_id="B")
    assert result["matched_pairs"] == 5
    assert result["recipient_pairs"] == result["deficit_pairs"] == 2
    assert result["transfers"] == [
        {"product_name": None, "sku": "X", "from_branch": "A", "to_branch": "B", "quantity": 30}
    ]
    assert result["remaining_deficits"] == [
        {"branch": "B", "product_name": None, "sku": "Z", "remaining_deficit_units": 20}
    ]
    missing = domain.recommend_redistribution(tx, inv, 1, product_id="unknown")
    assert missing == {
        "matched_pairs": 0,
        "recipient_pairs": 0,
        "deficit_pairs": 0,
        "transfers": [],
        "remaining_deficits": [],
    }
    missing_target = domain.recommend_redistribution(tx, inv, 1, target_branch_id="unknown")
    assert missing_target["matched_pairs"] == 5
    assert missing_target["recipient_pairs"] == 0
    assert missing_target["transfers"] == []
    filtered = domain.recommend_redistribution(tx, inv, 1, product_id="X")
    assert filtered["matched_pairs"] == 3
    assert all(row["sku"] == "X" for row in filtered["transfers"])


def test_ties_and_largest_remaining_donor_are_deterministic():
    tx, inv = frames([("B", "X", 60), ("A", "X", 60), ("D", "X", -40), ("C", "X", -40)])
    result = domain.recommend_redistribution(tx, inv, 1)
    assert result["transfers"] == [
        {"product_name": None, "sku": "X", "from_branch": "A", "to_branch": "C", "quantity": 40},
        {"product_name": None, "sku": "X", "from_branch": "B", "to_branch": "D", "quantity": 40},
    ]
    assert domain.recommend_redistribution(tx.iloc[::-1], inv.iloc[::-1], 1) == result


def test_fractional_quantities_and_capacity_conservation():
    tx, inv = frames([("A", "X", 10.25), ("B", "X", 5.5), ("C", "X", -20.5)])
    result = domain.recommend_redistribution(tx, inv, 1)
    assert [t["quantity"] for t in result["transfers"]] == [10.25, 5.5]
    assert result["remaining_deficits"][0]["remaining_deficit_units"] == 4.75


def test_domain_reuses_imbalance_once_with_all_donors(monkeypatch):
    tx, inv = frames([("A", "X", 50), ("B", "X", -20)])
    assessment = Mock(wraps=domain.find_stock_imbalances)
    monkeypatch.setattr(domain, "find_stock_imbalances", assessment)
    domain.recommend_redistribution(
        tx,
        inv,
        2,
        target_branch_id="B",
        product_id="X",
        start_date="2026-09-01",
        end_date="2026-09-01",
        period_unit="weeks",
    )
    assessment.assert_called_once_with(
        tx,
        inv,
        2,
        branch_id=None,
        product_id="X",
        start_date="2026-09-01",
        end_date="2026-09-01",
        period_unit="weeks",
        month=None,
    )


def test_tool_loads_once_and_propagates_errors(monkeypatch):
    tx, inv = frames([("A", "X", 50), ("B", "X", -20)])
    history, stock = Mock(return_value=tx), Mock(return_value=inv)
    monkeypatch.setattr(tools, "load_transactions", history)
    monkeypatch.setattr(tools, "load_inventory", stock)
    registered = {tool.name: tool for tool in get_tools()}
    tool = registered["recommend_redistribution"]
    result = json.loads(tool.invoke({"forecast_period": 1, "target_branch_id": "B"}))
    assert result["transfers"][0]["quantity"] == 20
    history.assert_called_once_with()
    stock.assert_called_once_with()
    with pytest.raises(ValidationError):
        tool.invoke({})
    stock.return_value = pd.concat([inv, inv.iloc[[0]]])
    with pytest.raises(ToolException, match="Duplicate"):
        tool.invoke({"forecast_period": 1})
