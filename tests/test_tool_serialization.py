"""Empty business results stay JSON text without a middleware workaround."""

import json

import pandas as pd
import pytest
from langchain_groq.chat_models import _convert_message_to_dict

from src.tools import forecasting, inventory, sales


@pytest.mark.parametrize(
    "tool, arguments",
    [
        (sales.query_sales, {
            "start_date": "2026-09-02", "end_date": "2026-09-02", "branch_id": "Riyadh",
        }),
        (sales.get_sales_breakdown, {"group_by": "branch", "metric": "units"}),
        (forecasting.forecast_demand, {"target_coverage_period": 7}),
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
    if tool is sales.query_sales:
        # An empty selection within real history is still a valid JSON [] result.
        transactions = pd.DataFrame({
            "datetime": pd.to_datetime(["2026-09-01", "2026-09-03"], utc=True),
            "branch": ["Riyadh", "Riyadh"], "sku": ["X", "X"], "quantity": [1.0, 1.0],
        })
    for module in (sales, forecasting, inventory):
        monkeypatch.setattr(module, "load_transactions", lambda: transactions)
    monkeypatch.setattr(inventory, "load_inventory", lambda: stock)
    assert tool.invoke(arguments) == "[]"
    message = tool.invoke(
        {"name": tool.name, "args": arguments, "id": "empty-test", "type": "tool_call"}
    )
    assert _convert_message_to_dict(message)["content"] == "[]"
    assert json.loads(message.content) == []


@pytest.mark.parametrize("tool", [inventory.query_inventory, inventory.calculate_stock_coverage])
def test_unknown_inventory_branch_is_an_error(monkeypatch, tool):
    # Requirement change: unknown IDs are rejected with valid values instead of returning "[]".
    from langchain_core.tools import ToolException

    stock = pd.DataFrame(columns=["branch", "sku", "current_stock", "reserved_qty", "incoming_qty"])
    monkeypatch.setattr(inventory, "load_inventory", lambda: stock)
    with pytest.raises(ToolException, match="Unknown branch: 'missing'"):
        tool.invoke({"branch_id": "missing"})
