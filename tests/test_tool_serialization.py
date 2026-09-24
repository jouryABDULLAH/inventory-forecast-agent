"""Empty business results stay JSON text without a middleware workaround."""

import json

import pandas as pd
import pytest
from langchain_groq.chat_models import _convert_message_to_dict

from src.tools import forecasting, inventory, sales


@pytest.mark.parametrize(
    "tool, arguments",
    [
        (sales.query_sales, {"start_date": "2026-09-01", "end_date": "2026-09-07"}),
        (sales.get_sales_breakdown, {"group_by": "branch", "metric": "units"}),
        (forecasting.forecast_demand, {"target_coverage_period": 7}),
        (inventory.query_inventory, {"branch_id": "missing"}),
        (inventory.calculate_stock_coverage, {"branch_id": "missing"}),
    ],
)
def test_empty_result_serializes_directly_and_in_tool_message(monkeypatch, tool, arguments):
    transactions = pd.DataFrame(
        {
            "datetime": pd.Series([], dtype="datetime64[ns, UTC]"),
            "branch": pd.Series([], dtype="string"),
            "sku": pd.Series([], dtype="string"),
            "quantity": pd.Series([], dtype="Float64"),
        }
    )
    stock = pd.DataFrame(columns=["branch", "sku", "current_stock", "reserved_qty", "incoming_qty"])
    for module in (sales, forecasting, inventory):
        monkeypatch.setattr(module, "load_transactions", lambda: transactions)
    monkeypatch.setattr(inventory, "load_inventory", lambda: stock)
    assert tool.invoke(arguments) == "[]"
    message = tool.invoke(
        {"name": tool.name, "args": arguments, "id": "empty-test", "type": "tool_call"}
    )
    assert _convert_message_to_dict(message)["content"] == "[]"
    assert json.loads(message.content) == []
