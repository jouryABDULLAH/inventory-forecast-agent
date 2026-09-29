"""Demand forecasting tools."""

import json
from typing import Annotated, Literal

from langchain_core.tools import ToolException, tool
from pydantic import Field

from src.domain import forecasting
from src.service.data import load_transactions
from src.tools._progress import report_progress
from src.tools._scope import validate_scope


@tool()
def forecast_demand(
    target_coverage_period: Annotated[int, Field(strict=True, gt=0)],
    branch_id: str | None = None,
    product_id: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    period_unit: Literal["days", "weeks", "months"] = "days",
    month: Annotated[str | None, Field(
        description="Set when the user names a calendar month (e.g. 'أكتوبر', 'October'). "
                    "For a single named future month, explicitly set target_coverage_period=1 "
                    "and period_unit='months'. Never use this for historical sales dates."
    )] = None,
) -> str:
    """Estimate unit demand from historical daily net sales and a required future horizon.
    Use for analysis questions only.
    
    Omit both identifiers for all recorded branch/SKU pairs; branch only returns
    all recorded products there, product only returns its recorded branches, and
    both identifiers select one pair. Pairs come from the full transaction history
    before date filtering. Pairs with no sales in the selected period return zero.
    Returns a JSON-encoded list sorted by branch/SKU; no matching pairs returns "[]".

    Ask for a future period if missing; never invent a target coverage period.
    Pass the user's count as target_coverage_period and unit as period_unit.
    Days are unchanged; weeks multiply by 7; months default to 30 days each.
    Optional month accepts English names/abbreviations (case-insensitive) or Arabic
    names with an optional 'شهر' prefix, only with period_unit='months'. For one named
    future month, explicitly pass target_coverage_period=1 and period_unit='months'.
    February/Feb uses 28 days, April 30, January 31, etc. February always
    uses 28; multiple months repeat that length, not successive calendar months.
    All forecasts use average DAILY units multiplied by the converted day count.
    start_date and end_date select the HISTORICAL period used to calculate average daily units sold.
    Dates are inclusive YYYY-MM-DD UTC.
    If both dates are omitted, use the earliest through latest transaction date in
    the full available dataset, before branch/SKU filtering. If only one is omitted,
    use the corresponding dataset bound.

    Every calendar day in that range counts, including zero-sales days; returns subtract.
    Assumes the source covers the selected historical period.
    """
    # expected need for a product/branch over the coverage period
    try:
        report_progress("جارٍ تقدير الطلب المتوقع…")
        transactions = load_transactions()
        validate_scope(transactions, branch_id, product_id)
        result = forecasting.forecast_demand(
            transactions=transactions,
            target_coverage_period=target_coverage_period,
            branch_id=branch_id,
            product_id=product_id,
            start_date=start_date,
            end_date=end_date,
            period_unit=period_unit,
            month=month,
        )
        return json.dumps(result, ensure_ascii=False)
    except ValueError as exc:
        raise ToolException(str(exc)) from exc
