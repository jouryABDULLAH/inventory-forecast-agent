import json
from unittest.mock import Mock

import pandas as pd
import pytest
from langchain_core.tools import ToolException
from pydantic import ValidationError

from src.domain.inventory import filter_inventory
from src.service.data import DataValidationError
from src.tools import get_tools, inventory


@pytest.fixture
def stock():
    return pd.DataFrame(
        {
            "branch": ["B", "A", "A"],
            "sku": ["001", "002", "001"],
            "current_stock": [10.0, 20.0, 30.0],
            "reserved_qty": [1.0, 2.0, 3.0],
            "incoming_qty": [0.0, 5.0, 10.0],
            "extra": ["omit"] * 3,
        }
    )


@pytest.mark.parametrize(
    "branch, sku, pairs",
    [
        (None, None, [("A", "001"), ("A", "002"), ("B", "001")]),
        ("A", None, [("A", "001"), ("A", "002")]),
        (None, "001", [("A", "001"), ("B", "001")]),
        ("B", "001", [("B", "001")]),
        (None, "1", []),
    ],
)
def test_filters_and_projection(stock, branch, sku, pairs):
    original = stock.copy(deep=True)
    result = filter_inventory(stock, branch, sku)
    assert list(zip(result["branch"], result["sku"], strict=True)) == pairs
    assert list(result.columns) == [
        "branch",
        "sku",
        "current_stock",
        "reserved_qty",
        "incoming_qty",
    ]
    pd.testing.assert_frame_equal(stock, original)


def test_registered_tool_loads_once(monkeypatch, stock):
    loader = Mock(return_value=stock)
    monkeypatch.setattr(inventory, "load_inventory", loader)
    tool = next(t for t in get_tools() if t.name == "query_inventory")
    result = tool.invoke({"branch_id": "B", "product_id": "001"})
    assert isinstance(result, str)
    assert json.loads(result) == [
        {
            "branch": "B",
            "sku": "001",
            "current_stock": 10.0,
            "reserved_qty": 1.0,
            "incoming_qty": 0.0,
        }
    ]
    loader.assert_called_once_with()
    json.dumps(result, allow_nan=False)


def test_empty_and_validation_error(monkeypatch, stock):
    monkeypatch.setattr(inventory, "load_inventory", lambda: stock.iloc[:0])
    # Requirement change: an unknown branch is an error listing valid values, not "[]".
    with pytest.raises(ToolException, match="Unknown branch: 'A'"):
        inventory.query_inventory.invoke({"branch_id": "A"})
    with pytest.raises(ValidationError):
        inventory.query_inventory.invoke({})
    monkeypatch.setattr(
        inventory, "load_inventory", Mock(side_effect=DataValidationError("bad stock"))
    )
    with pytest.raises(ToolException, match="bad stock"):
        inventory.query_inventory.invoke({"branch_id": "A"})
