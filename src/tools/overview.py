"""Agent interface for discovering available sales data."""

import json

from langchain_core.tools import ToolException, tool

from src.domain.overview import summarize_inventory, summarize_transactions
from src.service.data import load_transactions
from src.service.db import get_inventory_state as load_inventory
from src.tools._progress import report_progress


@tool()
def get_data_overview() -> str:
    """Provides dataset metadata: available dates, branches, products/SKUs, fields, counts.
    Describes transactions and inventory without returning individual rows.
    Use for analysis questions only.

    Use to explore the data and to answer questions about what data is available. 
    Returns UTC date bounds, branches,
    distinct SKU and transaction counts, inventory record count, and original
    spreadsheet headers for transactions and runtime database fields for inventory.
    Transaction date bounds do not guarantee sales on every day.
    Returns a JSON-encoded object.
    """
    try:
        report_progress("جارٍ استعراض البيانات المتاحة…")
        result = {
            "transactions": summarize_transactions(load_transactions()),
            "inventory": summarize_inventory(load_inventory()),
        }
        return json.dumps(result, ensure_ascii=False)
    except ValueError as exc:
        raise ToolException(str(exc)) from exc
