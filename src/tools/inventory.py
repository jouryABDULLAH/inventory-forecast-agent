"""Inventory status and stock coverage."""

import json

from langchain_core.tools import ToolException, tool

from src.domain import inventory
from src.service.data import load_transactions
from src.service.db import get_inventory_state as load_inventory
from src.tools._progress import report_progress


@tool()
def calculate_stock_coverage(
    branch_id: str,
    product_id: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
) -> str:
    """Calculate coverage days for current stock; answering "How many days will this stock last?".
    Use for analysis questions only.
    
    Omit product_id to return a list for all inventory SKUs in the branch, sorted
    by SKU (empty list if no inventory matches). A specified SKU returns one object.
    The result is returned as JSON text.
    Historical dates are inclusive YYYY-MM-DD UTC; omitted bounds use full history
    before branch/SKU filtering. Zero-sales days count. Zero average returns null
    coverage. Assumes historical data coverage; incoming arrival dates are not modeled.
    """
    try:
        report_progress("جارٍ حساب مدة تغطية المخزون…")
        result = inventory.calculate_stock_coverage(
            load_transactions(), load_inventory(), branch_id, product_id, start_date, end_date
        )
        return json.dumps(result, ensure_ascii=False)
    except ValueError as exc:
        raise ToolException(str(exc)) from exc


@tool()
def query_inventory(
    branch_id: str,
    product_id: str | None = None,
) -> str:
    """Return row-level inventory records for one branch as JSON text.

    branch_id is required. Omit product_id for every inventory SKU in that branch,
    or provide it for one SKU. Identifiers match exactly. Returns a JSON-encoded
    list sorted by branch/SKU, or the JSON string "[]" if none match.
    Use for direct stock questions; use calculate_stock_coverage for coverage days.
    """

    try:
        report_progress("جارٍ جلب بيانات المخزون…")
        result = inventory.filter_inventory(load_inventory(), branch_id, product_id).to_dict(
            orient="records"
        )
        return json.dumps(result, ensure_ascii=False)
    except ValueError as exc:
        raise ToolException(str(exc)) from exc
