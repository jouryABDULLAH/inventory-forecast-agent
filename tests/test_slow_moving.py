"""Slow-moving classification uses real historical averages and inventory."""

import json
from unittest.mock import Mock

import pandas as pd
import pytest
from langchain_core.tools import ToolException

from src.domain.inventory import find_slow_moving_items
from src.tools import sales


@pytest.fixture
def frames():
    transactions = pd.DataFrame(
        {
            "branch": ["Riyadh", "Other"],
            "sku": ["A", "Z"],
            "datetime": pd.to_datetime(["2026-09-01", "2026-09-10"], utc=True),
            "quantity": [20, 10],
        }
    )
    inventory = pd.DataFrame(
        [
            ["Riyadh", "A", 200.0, 0.0, 0.0],
            ["Jeddah", "B", 75.0, 0.0, 0.0],
        ],
        columns=["branch", "sku", "current_stock", "reserved_qty", "incoming_qty"],
    )
    return transactions, inventory


@pytest.mark.parametrize(
    ("stock", "reserved", "threshold", "expected"),
    [
        (122, 0, 60, 61),
        (120, 0, 60, None),
        (118, 0, 60, None),
        (140, 20, 60, None),
        (142, 20, 60, 61),
        (180, 0, 90, None),
        (182, 0, 90, 91),
    ],
)
def test_threshold_and_reserved(frames, stock, reserved, threshold, expected):
    tx, inv = frames
    inv.loc[0, ["current_stock", "reserved_qty"]] = [stock, reserved]
    result = find_slow_moving_items(tx, inv, threshold, product_id="A")
    assert result["matched_pairs"] == 1
    assert result["slow_moving_count"] == (expected is not None)
    if expected is None:
        assert result["items"] == []
    else:
        assert result["items"] == [
            {
                "branch": "Riyadh",
                "product_name": None,
                "sku": "A",
                "available_stock": stock - reserved,
                "average_daily_units_sold": 2,
                "days_of_cover": expected,
                "threshold_days": threshold,
                "status": "slow_moving",
            }
        ]


@pytest.mark.parametrize("stock", [75, 0, -1])
def test_no_sales(frames, stock):
    tx, inv = frames
    inv.loc[1, "current_stock"] = stock
    result = find_slow_moving_items(tx, inv, product_id="B")
    assert result["matched_pairs"] == 1
    assert result["slow_moving_count"] == int(stock > 0)
    if stock > 0:
        assert result["items"][0]["status"] == "non_moving"
        assert result["items"][0]["days_of_cover"] is None
        assert result["items"][0]["average_daily_units_sold"] == 0
    else:
        assert result["items"] == []


def test_incoming_ignored_and_source_unchanged(frames):
    tx, inv = frames
    expected = find_slow_moving_items(tx, inv)
    inv["incoming_qty"] = 100000
    before = inv.copy(deep=True)
    assert find_slow_moving_items(tx, inv) == expected
    pd.testing.assert_frame_equal(inv, before)


@pytest.mark.parametrize(
    ("filters", "count"),
    [
        ({"branch_id": "Riyadh"}, 1),
        ({"product_id": "B"}, 1),
        ({"branch_id": "missing"}, 0),
        ({"product_id": "missing"}, 0),
        ({"branch_id": "Riyadh", "product_id": "B"}, 0),
    ],
)
def test_filters(frames, filters, count):
    result = find_slow_moving_items(*frames, **filters)
    assert result["matched_pairs"] == count
    assert len(result["items"]) == count
    for item in result["items"]:
        if "branch_id" in filters:
            assert item["branch"] == filters["branch_id"]
        if "product_id" in filters:
            assert item["sku"] == filters["product_id"]


def test_duplicates_rejected_before_filtering(frames):
    tx, inv = frames
    inv = pd.concat([inv, inv.iloc[[1]]])
    with pytest.raises(ValueError, match="Duplicate.*inventory"):
        find_slow_moving_items(tx, inv, branch_id="Riyadh")


def test_history_bounds_and_selected_period(frames):
    tx, inv = frames
    full = find_slow_moving_items(tx, inv, product_id="A")
    assert full["items"][0]["average_daily_units_sold"] == 2
    assert full == find_slow_moving_items(
        tx, inv, product_id="A", start_date="2026-09-01", end_date="2026-09-10"
    )
    assert find_slow_moving_items(tx, inv, product_id="A", end_date="2026-09-01")["items"] == []
    assert (
        find_slow_moving_items(tx, inv, product_id="A", start_date="2026-09-02")["items"][0][
            "status"
        ]
        == "non_moving"
    )


def test_stable_business_order(frames):
    tx, inv = frames
    extra = pd.DataFrame(
        [
            ["Alpha", "C", 10, 0, 0],
            ["Alpha", "B", 10, 0, 0],
            ["Other", "Z", 150, 0, 0],
        ],
        columns=inv.columns,
    )
    inv = pd.concat([inv, extra], ignore_index=True)
    result = find_slow_moving_items(tx, inv)
    assert [(r["branch"], r["sku"]) for r in result["items"]] == [
        ("Alpha", "B"),
        ("Alpha", "C"),
        ("Jeddah", "B"),
        ("Other", "Z"),
        ("Riyadh", "A"),
    ]
    assert find_slow_moving_items(tx, inv.iloc[::-1]) == result


def test_wrapper_loads_once_returns_json_and_translates_errors(frames, monkeypatch):
    tx, inv = frames
    load_tx, load_inv = Mock(return_value=tx), Mock(return_value=inv)
    monkeypatch.setattr(sales, "load_transactions", load_tx)
    monkeypatch.setattr(sales, "load_inventory", load_inv)
    assert json.loads(sales.find_slow_moving_items.invoke({})) == find_slow_moving_items(tx, inv)
    load_tx.assert_called_once_with()
    load_inv.assert_called_once_with()
    load_inv.return_value = pd.concat([inv, inv])
    with pytest.raises(ToolException, match="Duplicate"):
        sales.find_slow_moving_items.invoke({})


@pytest.mark.parametrize("threshold", [0, -1, float("nan"), float("inf")])
def test_invalid_threshold(frames, threshold):
    with pytest.raises(ValueError, match="threshold_days"):
        find_slow_moving_items(*frames, threshold_days=threshold)
