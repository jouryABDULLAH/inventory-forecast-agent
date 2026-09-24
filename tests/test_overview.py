"""Overview counts and tool integration without network access."""

import json

import pandas as pd
import pytest
from langchain_core.tools import ToolException

from src.domain.overview import summarize_inventory, summarize_transactions
from src.service.data import DataValidationError, normalize_frame
from src.service.schema import TRANSACTIONS_SCHEMA
from src.tools import get_tools, overview


@pytest.fixture
def transactions():
    return pd.DataFrame(
        {
            "transaction_id": ["001", "001", "002"],
            "datetime": pd.to_datetime(["2026-09-03", "2026-09-01", "2026-09-02"], utc=True),
            "branch": ["Riyadh", "Riyadh", "Dammam"],
            "sku": ["01", "02", "01"],
            "product_name": ["Product A", "Product B", "Product A"],
            "notes": ["private row content"] * 3,
        }
    )


def test_overview_counts_distinct_ids_and_preserves_input(transactions):
    original = transactions.copy(deep=True)
    result = summarize_transactions(transactions)
    assert result == {
        "date_range": ["2026-09-01", "2026-09-03"],
        "branches": ["Dammam", "Riyadh"],
        "product_count": 2,
        "products": [
            {"sku": "01", "product_name": "Product A"},
            {"sku": "02", "product_name": "Product B"},
        ],
        "transaction_count": 2,
        "available_fields": list(transactions.columns),
    }
    assert "private row content" not in json.dumps(result)
    pd.testing.assert_frame_equal(transactions, original)


def test_empty_overview(transactions):
    result = summarize_transactions(transactions.iloc[:0])
    assert result["date_range"] is None
    assert result["branches"] == []
    assert result["product_count"] == result["transaction_count"] == 0
    assert result["available_fields"] == list(transactions.columns)


def test_registered_tool_loads_and_summarizes(monkeypatch, transactions, inventory):
    monkeypatch.setattr(overview, "load_transactions", lambda: transactions)
    registered = {tool.name: tool for tool in get_tools()}
    monkeypatch.setattr(overview, "load_inventory", lambda: inventory)
    assert json.loads(registered["get_data_overview"].invoke({})) == {
        "transactions": summarize_transactions(transactions),
        "inventory": summarize_inventory(inventory),
    }


def test_tool_reports_validation_failure(monkeypatch):
    def fail():
        raise DataValidationError("transactions: missing required fields: sku")

    monkeypatch.setattr(overview, "load_transactions", fail)
    with pytest.raises(ToolException, match="missing required fields: sku"):
        json.loads(overview.get_data_overview.invoke({}))


@pytest.mark.parametrize("empty", [False, True])
def test_overview_reports_original_sheet_headers(monkeypatch, empty, inventory):
    raw = pd.DataFrame(
        {
            "transaction_id": ["001"],
            "date": ["2026-09-01"],
            "time": ["09:30:00"],
            "branch": ["Riyadh"],
            "SKU": ["01"],
            "product_name": ["Widget"],
            "quantity": ["2"],
            "unit_price_sar": ["24.50"],
            "notes": ["extra"],
        }
    )
    if empty:
        raw = raw.iloc[:0]
    normalized = normalize_frame(raw, TRANSACTIONS_SCHEMA, source="transactions")
    monkeypatch.setattr(overview, "load_transactions", lambda: normalized)
    monkeypatch.setattr(overview, "load_inventory", lambda: inventory)
    result = json.loads(overview.get_data_overview.invoke({}))["transactions"]
    assert result["available_fields"] == raw.columns.tolist()
    assert "datetime" in normalized.columns
    assert "datetime" not in result["available_fields"]
    assert "source_columns" not in raw.attrs


@pytest.fixture
def inventory():
    frame = pd.DataFrame({"branch": ["Riyadh", "Dammam", "Riyadh"], "sku": ["01", "01", "02"]})
    frame.attrs["source_columns"] = ["branch", "SKU"]
    return frame


@pytest.mark.parametrize("empty", [False, True])
def test_inventory_overview(inventory, empty):
    frame = inventory.iloc[:0] if empty else inventory
    result = summarize_inventory(frame)
    assert result == {
        "branches": [] if empty else ["Dammam", "Riyadh"],
        "product_count": 0 if empty else 2,
        "record_count": 0 if empty else 3,
        "available_fields": ["branch", "SKU"],
    }
    json.dumps(result, allow_nan=False)


def test_inventory_failure_is_reported(monkeypatch, transactions):
    monkeypatch.setattr(overview, "load_transactions", lambda: transactions)

    def fail():
        raise DataValidationError("inventory: missing required fields: sku")

    monkeypatch.setattr(overview, "load_inventory", fail)
    with pytest.raises(ToolException, match="inventory: missing required fields: sku"):
        json.loads(overview.get_data_overview.invoke({}))
