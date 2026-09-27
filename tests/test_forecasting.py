import json
from unittest.mock import Mock

import pandas as pd
import pytest
from pydantic import ValidationError

from src.domain.forecasting import coverage_days, forecast_demand
from src.domain.inventory import calculate_stock_coverage
from src.tools import forecasting, get_tools, inventory


@pytest.mark.parametrize(
    "period, unit, month, days",
    [
        (14, "days", None, 14),
        (2, "weeks", None, 14),
        (2, "months", None, 60),
        (1, "months", "Feb", 28),
        (2, "months", " FEBRUARY ", 56),
        (1, "months", "April", 30),
        (1, "months", "Jan", 31),
        (1, "months", "أكتوبر", 31),
        (1, "months", " شهر أكتوبر ", 31),
        (1, "months", "فبراير", 28),
        (2, "months", "أبريل", 60),
    ],
)
def test_period_conversion(period, unit, month, days):
    assert coverage_days(period, unit, month) == days


@pytest.mark.parametrize(
    "unit, month",
    [
        ("years", None),
        ("years", "October"),
        ("weeks", "Feb"),
        ("days", "Jan"),
        ("days", "أكتوبر"),
        ("months", "unknown"),
    ],
)
def test_invalid_period_conversion(unit, month):
    with pytest.raises(ValueError):
        coverage_days(1, unit, month)


def test_converted_forecasts_use_daily_average(monkeypatch, frames):
    monkeypatch.setattr(forecasting, "load_transactions", lambda: frames[0])
    for unit, period, month, days in [("weeks", 2, None, 14), ("months", 1, "Feb", 28)]:
        result = json.loads(
            forecasting.forecast_demand.invoke(
                {
                    "branch_id": "Riyadh",
                    "product_id": "003",
                    "target_coverage_period": period,
                    "period_unit": unit,
                    "month": month,
                }
            )
        )
        assert result[0]["forecast_horizon_days"] == days
        assert result[0]["expected_demand_units"] == pytest.approx(8.4 * days)


@pytest.fixture
def frames():
    transactions = pd.DataFrame(
        {
            "datetime": pd.to_datetime(["2026-09-01", "2026-09-05", "2026-09-10"], utc=True),
            "branch": ["Other", "Riyadh", "Other"],
            "sku": ["X", "003", "X"],
            "quantity": [1.0, 84.0, 1.0],
        }
    )
    stock = pd.DataFrame(
        {
            "branch": ["Riyadh"],
            "sku": ["003"],
            "current_stock": [100.0],
            "reserved_qty": [20.0],
            "incoming_qty": [40.0],
        }
    )
    return transactions, stock


def test_formulas_and_full_dataset_date_defaults(frames):
    transactions, stock = frames
    assert forecast_demand(transactions, 14, "Riyadh", "003")[0] == {
        "branch": "Riyadh",
        "product_name": None,
        "sku": "003",
        "average_daily_units_sold": 8.4,
        "target_coverage_period": 14,
        "period_unit": "days",
        "month": None,
        "forecast_horizon_days": 14,
        "expected_demand_units": pytest.approx(117.6),
    }
    assert calculate_stock_coverage(transactions, stock, "Riyadh", "003") == {
        "branch": "Riyadh",
        "product_name": None,
        "sku": "003",
        "average_daily_units_sold": 8.4,
        "current_stock": 100.0,
        "reserved_qty": 20.0,
        "available_stock": 80.0,
        "incoming_qty": 40.0,
        "current_coverage_days": 9.52,
        "future_coverage_days": 14.29,
    }


def test_dates_zero_sales_and_empty_history(frames):
    transactions, stock = frames
    assert (
        forecast_demand(transactions, 2, "Riyadh", "003", start_date="2026-09-05")[0][
            "average_daily_units_sold"
        ]
        == 14
    )
    assert (
        forecast_demand(transactions, 2, "Riyadh", "003", end_date="2026-09-05")[0][
            "average_daily_units_sold"
        ]
        == 16.8
    )
    coverage = calculate_stock_coverage(
        transactions, stock, "Riyadh", "003", "2026-09-01", "2026-09-04"
    )
    assert coverage["current_coverage_days"] is coverage["future_coverage_days"] is None
    assert forecast_demand(transactions.iloc[:0], 14) == []
    with pytest.raises(ValueError, match="end_date"):
        forecast_demand(transactions, 14, "Riyadh", "003", "2026-09-10", "2026-09-01")
    json.dumps(coverage, allow_nan=False)


@pytest.mark.parametrize("horizon", [0, -1, 1.5, True])
def test_invalid_horizon(frames, horizon):
    with pytest.raises(ValueError, match="positive integer"):
        forecast_demand(frames[0], horizon, "Riyadh", "003")


def test_branch_coverage_includes_unsold_inventory_and_excludes_other_branches(frames):
    transactions, stock = frames
    extra = pd.DataFrame(
        {
            "branch": ["Riyadh", "Other"],
            "sku": ["004", "005"],
            "current_stock": [10.0, 20.0],
            "reserved_qty": [0.0, 0.0],
            "incoming_qty": [5.0, 0.0],
        }
    )
    result = calculate_stock_coverage(transactions, pd.concat([stock, extra]), "Riyadh")
    assert [row["sku"] for row in result] == ["003", "004"]
    assert result[0] == calculate_stock_coverage(transactions, stock, "Riyadh", "003")
    assert result[1]["average_daily_units_sold"] == 0
    assert result[1]["current_coverage_days"] is None
    assert calculate_stock_coverage(transactions, stock, "missing") == []
    with pytest.raises(ValueError, match="Expected one inventory record"):
        calculate_stock_coverage(transactions, pd.concat([stock, stock]), "Riyadh")


def test_branch_coverage_tool_loads_once(monkeypatch, frames):
    transactions, stock = frames
    history_loader, stock_loader = Mock(return_value=transactions), Mock(return_value=stock)
    monkeypatch.setattr(inventory, "load_transactions", history_loader)
    monkeypatch.setattr(inventory, "load_inventory", stock_loader)
    result = json.loads(inventory.calculate_stock_coverage.invoke({"branch_id": "Riyadh"}))
    assert len(result) == 1
    assert result[0]["sku"] == "003"
    history_loader.assert_called_once_with()
    stock_loader.assert_called_once_with()


@pytest.mark.parametrize("count", [0, 2])
def test_inventory_must_match_exactly_once(frames, count):
    transactions, stock = frames
    stock = stock.iloc[:0] if count == 0 else pd.concat([stock, stock])
    with pytest.raises(ValueError, match="Expected one inventory record"):
        calculate_stock_coverage(transactions, stock, "Riyadh", "003")


def test_tools_load_once_and_require_horizon(monkeypatch, frames):
    transactions, stock = frames
    history_loader, stock_loader = Mock(return_value=transactions), Mock(return_value=stock)
    monkeypatch.setattr(inventory, "load_transactions", history_loader)
    monkeypatch.setattr(inventory, "load_inventory", stock_loader)
    monkeypatch.setattr(forecasting, "load_transactions", history_loader)
    registered = {tool.name: tool for tool in get_tools()}
    args = {"branch_id": "Riyadh", "product_id": "003"}
    result = json.loads(registered["calculate_stock_coverage"].invoke(args))
    history_loader.assert_called_once_with()
    stock_loader.assert_called_once_with()
    with pytest.raises(ValidationError):
        json.loads(registered["forecast_demand"].invoke(args))
    history_loader.reset_mock()
    demand = json.loads(
        registered["forecast_demand"].invoke({**args, "target_coverage_period": 14})
    )
    history_loader.assert_called_once_with()
    json.dumps([result, demand], allow_nan=False)


@pytest.mark.parametrize(
    "branch, sku, expected",
    [
        (None, None, [("Other", "X"), ("Riyadh", "003")]),
        ("Riyadh", None, [("Riyadh", "003")]),
        (None, "003", [("Riyadh", "003")]),
        ("Riyadh", "X", []),
    ],
)
def test_forecast_scopes(frames, branch, sku, expected):
    result = forecast_demand(frames[0], 14, branch, sku)
    assert [(r["branch"], r["sku"]) for r in result] == expected


def test_pairs_survive_date_filter_and_shared_denominator(frames):
    frame = frames[0]
    original = frame.copy(deep=True)
    result = forecast_demand(frame, 14, start_date="2026-09-01", end_date="2026-09-04")
    assert result[0]["average_daily_units_sold"] == 0.25
    assert result[1]["average_daily_units_sold"] == 0
    assert result[1]["expected_demand_units"] == 0
    pd.testing.assert_frame_equal(frame, original)


def test_unfiltered_forecast_tool_loads_once(monkeypatch, frames):
    loader = Mock(return_value=frames[0])
    monkeypatch.setattr(forecasting, "load_transactions", loader)
    result = json.loads(
        forecasting.forecast_demand.invoke({"target_coverage_period": 2, "period_unit": "weeks"})
    )
    loader.assert_called_once_with()
    assert len(result) == 2
    json.dumps(result, allow_nan=False)
