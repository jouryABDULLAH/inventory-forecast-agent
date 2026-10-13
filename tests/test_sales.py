"""Sales calculations and tool wiring without Google or model requests."""

import json

import pandas as pd
import pytest
from langchain_core.tools import ToolException

from src.domain import sales
from src.service.data import DataValidationError
from src.tools import get_tools
from src.tools import sales as sales_tools


@pytest.fixture
def transactions():
    frame = pd.DataFrame(
        [
            ["0001", "2026-09-01T00:00:00Z", "01", "001", "Widget", 14.0, 3.0],
            ["0002", "2026-09-03T12:00:00Z", "01", "001", "Widget", -2.0, 3.0],
            ["0003", "2026-09-04T23:59:59Z", "01", "001", "Widget", 8.0, 3.0],
            ["0004", "2026-09-05T00:00:00Z", "01", "001", "Widget", 99.0, 3.0],
            ["0005", "2026-09-02T12:00:00Z", "02", "001", "Widget", 50.0, 3.0],
            ["0006", "2026-09-02T12:00:00Z", "01", "002", "Other", 60.0, 3.0],
            ["0007", "2026-09-08T12:00:00Z", "01", "001", "Widget", 21.0, 3.0],
            ["0008", "2026-09-15T12:00:00Z", "01", "001", "Widget", 7.0, 3.0],
            ["0009", "2026-08-30T12:00:00Z", "01", "001", "Widget", 700.0, 3.0],
            ["0010", "2026-09-21T12:00:00Z", "01", "001", "Widget", 700.0, 3.0],
        ],
        columns=[
            "transaction_id",
            "datetime",
            "branch",
            "sku",
            "product_name",
            "quantity",
            "unit_price",
        ],
    )
    frame["datetime"] = pd.to_datetime(frame["datetime"], utc=True)
    return frame


def test_filter_includes_end_day_and_exact_identifiers_without_mutation(transactions):
    original = transactions.copy(deep=True)
    result = sales.filter_sales(transactions, "2026-09-01", "2026-09-04", "01", "001")
    assert result["transaction_id"].tolist() == ["0001", "0002", "0003"]
    result.loc[0, "quantity"] = 0
    pd.testing.assert_frame_equal(original, transactions)
    assert sales.filter_sales(transactions, "2026-09-01", "2026-09-04", "01", "1").empty


def test_daily_average_includes_zero_sales_days_and_returns(transactions):
    assert (
        sales.calculate_daily_units_average(transactions, "2026-09-01", "2026-09-04", "01", "001")
        == 5
    )
    # No filters means combined units, not the mean of product/branch averages.
    assert sales.calculate_daily_units_average(transactions, "2026-09-01", "2026-09-04") == 32.5


def test_single_day_and_empty_selection(transactions):
    assert (
        sales.calculate_daily_units_average(transactions, "2026-09-01", "2026-09-01", "01", "001")
        == 14
    )
    assert sales.calculate_daily_units_average(transactions, "2026-09-06", "2026-09-07") == 0
    assert (
        sales.calculate_weekly_units_average(transactions, "2026-08-30", "2026-09-05", "missing")
        == 0
    )


def test_weekly_average_uses_complete_sunday_saturday_buckets(transactions):
    # Aug 30 is included; the partial week containing Sep 21 is excluded.
    # Complete Sunday-Saturday totals are 819, 21, and 7 net units.
    result = sales.calculate_weekly_units_average(
        transactions, "2026-08-30", "2026-09-21", "01", "001"
    )
    assert result == pytest.approx(847 / 3)


def test_weekly_average_counts_complete_zero_sales_weeks(transactions):
    # SKU 002 has 60 units in the first week and zero in the next two.
    result = sales.calculate_weekly_units_average(
        transactions, "2026-08-30", "2026-09-19", "01", "002"
    )
    assert result == 20
    assert sales.summarize_sales(
        transactions, "2026-08-30", "2026-09-19", "01", "002"
    )["average_weekly_units_sold"] == 20


def test_weekly_average_rejects_range_without_complete_week(transactions):
    with pytest.raises(ValueError, match="complete Sunday-Saturday week"):
        sales.calculate_weekly_units_average(transactions, "2026-09-01", "2026-09-04")


@pytest.mark.parametrize(
    ("start", "end"),
    [("2026-09-04", "2026-09-01"), ("09/01/2026", "2026-09-04"), ("2026-02-30", "2026-09-04")],
)
@pytest.mark.parametrize(
    "function",
    [sales.filter_sales, sales.calculate_daily_units_average, sales.calculate_weekly_units_average],
)
def test_invalid_dates_are_rejected(transactions, start, end, function):
    with pytest.raises(ValueError):
        function(transactions, start, end)


@pytest.mark.parametrize(("limit", "returns_rows"), [(3, True), (2, False)])
def test_query_sales_returns_only_a_count_above_the_row_limit(
    monkeypatch, transactions, limit, returns_rows
):
    monkeypatch.setattr(sales_tools, "load_transactions", lambda: transactions)
    monkeypatch.setattr(sales_tools, "QUERY_SALES_ROW_LIMIT", limit)
    result = sales_tools.query_sales.invoke({
        "start_date": "2026-09-01", "end_date": "2026-09-04",
        "branch_id": "01", "product_id": "001",
    })
    if returns_rows:
        assert len(json.loads(result)) == 3
    else:
        assert result.startswith("3 transactions match; too many to return (limit 2).")
        assert "get_sales_summary" in result


def test_tools_load_canonical_data_and_return_serializable_results(monkeypatch, transactions):
    monkeypatch.setattr(sales_tools, "load_transactions", lambda: transactions)
    arguments = {
        "start_date": "2026-09-01",
        "end_date": "2026-09-04",
        "branch_id": "01",
        "product_id": "001",
    }
    rows = json.loads(sales_tools.query_sales.invoke(arguments))
    assert len(rows) == 3
    assert rows[0]["sku"] == "001"
    assert rows[0]["datetime"].startswith("2026-09-01T00:00:00")
    daily = json.loads(sales_tools.calculate_daily_units_average.invoke(arguments))
    weekly = json.loads(
        sales_tools.calculate_weekly_units_average.invoke(
            {**arguments, "start_date": "2026-08-30", "end_date": "2026-09-21"}
        )
    )
    assert daily["average_daily_units_sold"] == 5
    assert weekly["average_weekly_units_sold"] == pytest.approx(847 / 3)
    json.dumps([rows, daily, weekly], allow_nan=False)
    names = {tool.name for tool in get_tools()}
    assert {
        "query_sales",
        "calculate_daily_units_average",
        "calculate_weekly_units_average",
    } <= names


def test_data_error_becomes_recoverable_tool_error(monkeypatch):
    def fail():
        raise DataValidationError("transactions: missing required fields: quantity.")

    monkeypatch.setattr(sales_tools, "load_transactions", fail)
    with pytest.raises(ToolException, match="missing required fields: quantity"):
        json.loads(
            sales_tools.calculate_daily_units_average.invoke(
                {"start_date": "2026-09-01", "end_date": "2026-09-04"}
            )
        )


def test_summary_filtered_totals_and_no_full_week(transactions):
    result = sales.summarize_sales(transactions, "2026-09-01", "2026-09-04", "01", "001")
    assert result == {
        "start_date": "2026-09-01",
        "end_date": "2026-09-04",
        "total_transactions": 3,
        "total_units_sold": 20,
        "total_revenue_sar": 60,
        "average_daily_units_sold": 5,
        "average_weekly_units_sold": None,
        "average_daily_revenue_sar": 15,
        "branches_count": 1,
        "products_count": 1,
    }


def test_summary_distinct_transactions_and_revenue_rounding(transactions):
    transactions.loc[5, "transaction_id"] = "0001"
    transactions.loc[0, "unit_price"] = 3.125
    result = sales.summarize_sales(transactions, "2026-09-01", "2026-09-04")
    assert result["total_transactions"] == 4
    assert result["total_units_sold"] == 130
    assert result["total_revenue_sar"] == 391.75
    assert result["average_daily_revenue_sar"] == 97.94
    assert result["branches_count"] == result["products_count"] == 2


def test_summary_weekly_partial_edges_and_zero_matches(transactions):
    result = sales.summarize_sales(transactions, "2026-08-31", "2026-09-21", "01", "001")
    assert result["average_weekly_units_sold"] == 14  # Sep 6-12 and Sep 13-19
    empty = sales.summarize_sales(transactions, "2026-08-30", "2026-09-19", "missing")
    assert all(value == 0 for key, value in empty.items() if key not in ("start_date", "end_date"))


def test_summary_tool_loads_once_and_is_registered(monkeypatch, transactions):
    from unittest.mock import Mock

    loader = Mock(return_value=transactions)
    monkeypatch.setattr(sales_tools, "load_transactions", loader)
    tool = next(tool for tool in get_tools() if tool.name == "get_sales_summary")
    result = json.loads(tool.invoke({"start_date": "2026-08-30", "end_date": "2026-09-19"}))
    loader.assert_called_once_with()
    assert result["average_weekly_units_sold"] == 957 / 3
    json.dumps(result, allow_nan=False)


def test_week_boundaries_include_sunday_and_saturday(transactions):
    assert (
        sales.calculate_weekly_units_average(transactions, "2026-08-30", "2026-09-05", "01", "001")
        == 819
    )
    with pytest.raises(ValueError, match="complete Sunday-Saturday"):
        sales.calculate_weekly_units_average(transactions, "2026-08-31", "2026-09-06")


@pytest.mark.parametrize("start,end", [
    ("2026-08-29", None), (None, "2026-09-22"),
    ("2026-08-01", "2026-08-07"), ("2026-10-01", "2026-10-07"),
])
def test_resolve_dates_rejects_outside_history(transactions, start, end):
    with pytest.raises(ValueError, match="2026-08-30 to 2026-09-21 only"):
        sales.resolve_dates(transactions, start, end)


def test_resolved_dates_and_empty_history(transactions):
    assert sales.resolve_dates(transactions, None, None) == ("2026-08-30", "2026-09-21")
    assert sales.resolve_dates(transactions, "2026-09-01", None) == ("2026-09-01", "2026-09-21")
    assert sales.resolve_dates(transactions, None, "2026-09-01") == ("2026-08-30", "2026-09-01")
    with pytest.raises(ValueError, match="No sales history"):
        sales.resolve_dates(transactions.iloc[:0], "2026-09-01", "2026-09-02")


@pytest.mark.parametrize("function", [
    sales.filter_sales, sales.calculate_daily_units_average,
    sales.calculate_weekly_units_average, sales.summarize_sales,
])
def test_direct_calculations_reject_outside_dates(transactions, function):
    with pytest.raises(ValueError, match="Sales data is available"):
        function(transactions, "2026-08-30", "2026-09-22")


def test_unknown_branch_is_not_reported_as_zero_sales(monkeypatch, transactions):
    monkeypatch.setattr(sales_tools, "load_transactions", lambda: transactions)
    with pytest.raises(ToolException, match="Unknown branch.*01, 02"):
        sales_tools.get_sales_summary.invoke({"branch_id": "الرياض"})
