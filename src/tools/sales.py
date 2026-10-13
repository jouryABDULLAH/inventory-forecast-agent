"""Sales queries and slow-moving item analysis."""

import json
from typing import Annotated, Literal

from langchain_core.tools import ToolException, tool
from pydantic import Field

from src.domain import inventory, sales
from src.domain.products import product_names_by_sku
from src.service.data import load_transactions
from src.service.db import get_inventory_state as load_inventory
from src.tools._progress import report_progress
from src.tools._scope import validate_scope

QUERY_SALES_ROW_LIMIT = 200


@tool()
def get_sales_breakdown(
    group_by: Literal["branch", "product"],
    metric: Literal["units", "revenue", "transactions"],
    start_date: str | None = None,
    end_date: str | None = None,
    branch_id: str | None = None,
    product_id: str | None = None,
    top_n: Annotated[int, Field(strict=True, gt=0)] | None = None,
) -> str:
    """Compare or rank sales by branch or product (SKU), highest metric first.
    Use for analysis questions only.
    
    Missing dates use full dataset bounds before filters; dates are inclusive UTC
    YYYY-MM-DD. Units and SAR revenue include negative returns.
    Transactions are distinct IDs per group and are not additive across products.
    Omit top_n for all groups; ties sort by branch/SKU.
    Returns JSON text; empty selections return "[]".
    Product names use the alphabetically first label per SKU. Only compact aggregated rows return.
    """
    try:
        report_progress("جارٍ مقارنة المبيعات وترتيبها…")
        transactions = load_transactions()
        validate_scope(transactions, branch_id, product_id)
        result = sales.sales_breakdown(
            transactions,
            group_by,
            metric,
            start_date,
            end_date,
            branch_id,
            product_id,
            top_n,
        )
        return json.dumps(result, ensure_ascii=False)
    except ValueError as exc:
        raise ToolException(str(exc)) from exc


def _calculate(function, start_date, end_date, branch_id, product_id):
    """Keep data access, date inference and recoverable error handling at the tool boundary."""
    try:
        transactions = load_transactions()
        validate_scope(transactions, branch_id, product_id)
        start_date, end_date = sales.resolve_dates(transactions, start_date, end_date)
        result = function(transactions, start_date, end_date, branch_id, product_id)
        return result, start_date, end_date, product_names_by_sku(transactions).get(product_id)
    except ValueError as exc:
        raise ToolException(str(exc)) from exc


@tool()
def get_sales_summary(
    start_date: str | None = None,
    end_date: str | None = None,
    branch_id: str | None = None,
    product_id: str | None = None,
) -> str:
    """Summarize sales over inclusive YYYY-MM-DD UTC dates, optionally by branch/SKU.
    Use for analysis questions only.
    
    Missing dates use full dataset bounds before filters; the returned start_date and
    end_date report the window used.
    Returns JSON text with distinct transaction, branch and product counts, net units, SAR revenue,
    and daily unit/revenue averages including zero-sales days. Weekly units average
    includes only complete Sunday-Saturday weeks (null if none). Negative quantities
    count as returns. Assumes source coverage of the requested period and SAR prices.
    """
    report_progress("جارٍ تلخيص المبيعات…")
    result, _, _, _ = _calculate(sales.summarize_sales, start_date, end_date, branch_id, product_id)
    return json.dumps(result, ensure_ascii=False)


@tool()
def query_sales(
    start_date: str | None = None,
    end_date: str | None = None,
    branch_id: str | None = None,
    product_id: str | None = None,
) -> str:
    """
    Provides raw transaction-level lookup.
    Returns matching transaction rows for inclusive YYYY-MM-DD dates in UTC.

    Missing dates use full dataset bounds before filters.
    Optionally filter by branch and product (SKU).
    Use calculate_daily_units_average or calculate_weekly_units_average for average units sold.
    Returns a JSON-encoded list; empty selections return "[]".
    Returns at most 200 rows: a larger selection returns only its row count, so narrow the
    filters or use get_sales_summary or get_sales_breakdown for totals.
    """
    # sales by branch/product/date
    report_progress("جارٍ البحث في سجلات المبيعات…")
    result, _, _, _ = _calculate(sales.filter_sales, start_date, end_date, branch_id, product_id)
    if len(result) > QUERY_SALES_ROW_LIMIT:
        return (f"{len(result)} transactions match; too many to return (limit "
                f"{QUERY_SALES_ROW_LIMIT}). Narrow the dates, branch or product, or use "
                "get_sales_summary or get_sales_breakdown for totals.")
    return result.to_json(
        orient="records", date_format="iso", double_precision=15, force_ascii=False
    )


@tool()
def calculate_daily_units_average(
    start_date: str | None = None,
    end_date: str | None = None,
    branch_id: str | None = None,
    product_id: str | None = None,
) -> str:
    """Calculate average net units sold per UTC day over inclusive YYYY-MM-DD dates.
    Use for analysis questions only.
    
    Missing dates use full dataset bounds before filters; the returned start_date and
    end_date report the window used.
    Includes zero-sales days and returns zero for no matches. Omitted filters
    combine all branches/products. Assumes the source covers the requested period.
    Returns a JSON-encoded object.
    """
    # average daily sales
    report_progress("جارٍ حساب متوسط المبيعات اليومي…")
    average, start_date, end_date, product_name = _calculate(
        sales.calculate_daily_units_average, start_date, end_date, branch_id, product_id
    )
    result = {
        "average_daily_units_sold": average,
        "start_date": start_date,
        "end_date": end_date,
        "branch": branch_id,
        "sku": product_id,
        "product_name": product_name,
    }
    return json.dumps(result, ensure_ascii=False)


@tool()
def calculate_weekly_units_average(
    start_date: str | None = None,
    end_date: str | None = None,
    branch_id: str | None = None,
    product_id: str | None = None,
) -> str:
    """
    Calculate average net units sold across complete weeks in a UTC date range.
    Use for analysis questions only.
    
    Missing dates use full dataset bounds before filters; the returned start_date and
    end_date report the window used.
    Excludes partial edge weeks and includes complete zero-sales weeks. The range
    must contain a full week. Omitted filters combine branches/products.
    Returns a JSON-encoded object.
    """
    # average weekly sales
    report_progress("جارٍ حساب متوسط المبيعات للأسابيع الكاملة…")
    average, start_date, end_date, product_name = _calculate(
        sales.calculate_weekly_units_average, start_date, end_date, branch_id, product_id
    )
    result = {
        "average_weekly_units_sold": average,
        "start_date": start_date,
        "end_date": end_date,
        "branch": branch_id,
        "sku": product_id,
        "product_name": product_name,
    }
    return json.dumps(result, ensure_ascii=False)


@tool()
def find_slow_moving_items(
    threshold_days: float | None = None,
    branch_id: str | None = None,
    product_id: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
) -> str:
    """Find slow-moving inventory based on historical sales; default threshold is 60 days.
    Use for analysis questions only.
    
    Available stock is current minus reserved; incoming_qty is excluded from days
    of cover. Positive stock with zero average sales is included as non_moving
    with null days_of_cover. Otherwise coverage must strictly exceed threshold_days.
    Historical dates control the sales rate: inclusive YYYY-MM-DD UTC, with omitted
    bounds using the full dataset's first/last transaction dates before filtering.
    Zero-sales days count. Branch/SKU filters select inventory pairs, including
    stocked items with no sales history. Duplicate inventory pairs are rejected.
    Returns JSON text: matched_pairs counts assessed inventory pairs;
    slow_moving_count counts all qualifying items, including non_moving.
    Zero matched_pairs means no matching inventory; positive matched_pairs with
    empty items means none qualify. Non-moving items sort first, then slow-moving
    by descending days of cover, with branch/SKU tie-breakers.
    """

    # if no specific threshold was provided then set it to 60 days
    if threshold_days == None:
        threshold_days = 60

    try:
        report_progress("جارٍ تحديد الأصناف الراكدة وبطيئة الحركة…")
        result = inventory.find_slow_moving_items(
            load_transactions(),
            load_inventory(),
            threshold_days,
            branch_id,
            product_id,
            start_date,
            end_date,
        )
        return json.dumps(result, ensure_ascii=False)
    except ValueError as exc:
        raise ToolException(str(exc)) from exc
