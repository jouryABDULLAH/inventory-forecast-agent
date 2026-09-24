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
        "matched_pairs": 2,
        "recipient_pairs": 1,
        "deficit_pairs": 1,
        "redistribution_transfers": 1,
        "remaining_deficit_pairs": 1,
        "purchase_required": True,
        "purchase_requests": [
            {"branch": "Riyadh", "product_name": None, "sku": "X", "purchase_quantity": 40}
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
    assert result["deficit_pairs"] == deficits
    assert result["redistribution_transfers"] == transfers
    assert result["purchase_required"] == (quantity is not None)
    assert result["remaining_deficit_pairs"] == int(quantity is not None)
    assert result["purchase_requests"] == (
        []
        if quantity is None
        else [{"branch": "Riyadh", "product_name": None, "sku": "X", "purchase_quantity": quantity}]
    )


@pytest.mark.parametrize("filters", [{"product_id": "missing"}, {"target_branch_id": "missing"}])
def test_missing_scope(sources, filters):
    result = invoke(**filters)
    assert result["recipient_pairs"] == 0
    assert result["deficit_pairs"] == 0
    assert not result["purchase_required"]
    assert result["purchase_requests"] == []
    assert result["matched_pairs"] == (0 if "product_id" in filters else 2)


def test_forwards_period_and_filters_once(sources, monkeypatch):
    spy = Mock(wraps=purchasing.stock_balance.recommend_redistribution)
    monkeypatch.setattr(purchasing.stock_balance, "recommend_redistribution", spy)
    invoke(
        target_branch_id="Riyadh",
        product_id="X",
        start_date="2026-09-01",
        end_date="2026-09-01",
        period_unit="months",
        month="February",
    )
    assert spy.call_count == 1
    assert spy.call_args.kwargs == {
        "target_branch_id": "Riyadh",
        "product_id": "X",
        "start_date": "2026-09-01",
        "end_date": "2026-09-01",
        "period_unit": "months",
        "month": "February",
    }


def test_duplicates_are_tool_errors(sources):
    _, inv, loaders = sources
    loaders[1].return_value = pd.concat([inv, inv])
    with pytest.raises(ToolException, match="Duplicate"):
        invoke()


@pytest.mark.parametrize("args", [{}, {"forecast_period": 0}, {"forecast_period": 1.5}])
def test_required_positive_integer_horizon(args):
    with pytest.raises(ValidationError):
        purchasing.propose_purchase_request.invoke(args)
