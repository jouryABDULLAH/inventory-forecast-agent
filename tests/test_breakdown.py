import json
from unittest.mock import Mock

import pandas as pd
import pytest

from src.domain.sales import sales_breakdown
from src.tools import get_tools
from src.tools import sales as tools


@pytest.fixture
def frame():
    return pd.DataFrame(
        {
            "datetime": pd.to_datetime(
                ["2026-09-01", "2026-09-02", "2026-09-03", "2026-09-04"], utc=True
            ),
            "transaction_id": ["1", "1", "2", "3"],
            "branch": ["B", "B", "A", "A"],
            "sku": ["01", "02", "01", "01"],
            "product_name": ["Widget", "Other", "Widget", "Widget"],
            "quantity": [5.0, 2.0, 4.0, -1.0],
            "unit_price": [2.0, 10.0, 2.0, 2.0],
        }
    )


def test_rankings_and_distinct_ids(frame):
    assert sales_breakdown(frame, "branch", "transactions") == [
        {"branch": "A", "total_transactions": 2},
        {"branch": "B", "total_transactions": 1},
    ]
    assert sales_breakdown(frame, "product", "revenue", top_n=1) == [
        {"sku": "02", "product_name": "Other", "total_revenue_sar": 20.0}
    ]
    assert sales_breakdown(frame, "product", "units")[0]["total_units_sold"] == 8
    assert (
        sum(r["total_transactions"] for r in sales_breakdown(frame, "product", "transactions")) == 4
    )


def test_filters_dates_and_no_mutation(frame):
    original = frame.copy(deep=True)
    result = sales_breakdown(
        frame, "branch", "units", start_date="2026-09-03", branch_id="A", product_id="01"
    )
    assert result == [{"branch": "A", "total_units_sold": 3.0}]
    assert sales_breakdown(frame, "branch", "units", end_date="2026-09-01") == [
        {"branch": "B", "total_units_sold": 5.0}
    ]
    assert sales_breakdown(frame, "branch", "units", branch_id="missing") == []
    assert sales_breakdown(frame.iloc[:0], "branch", "units") == []
    pd.testing.assert_frame_equal(frame, original)


def test_ties_sorted_by_identifier(frame):
    frame["quantity"] = 1
    assert [r["branch"] for r in sales_breakdown(frame, "branch", "units")] == ["A", "B"]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"top_n": 0},
        {"top_n": -1},
        {"top_n": 1.5},
        {"start_date": "bad"},
        {"start_date": "2026-09-04", "end_date": "2026-09-01"},
    ],
)
def test_invalid_inputs(frame, kwargs):
    with pytest.raises(ValueError):
        sales_breakdown(frame, "branch", "units", **kwargs)


def test_tool_registered_loads_once_and_serializes(monkeypatch, frame):
    loader = Mock(return_value=frame)
    monkeypatch.setattr(tools, "load_transactions", loader)
    tool = next(t for t in get_tools() if t.name == "get_sales_breakdown")
    result = json.loads(tool.invoke({"group_by": "product", "metric": "revenue", "top_n": 1}))
    loader.assert_called_once_with()
    json.dumps(result, allow_nan=False)
    assert len(result) == 1
