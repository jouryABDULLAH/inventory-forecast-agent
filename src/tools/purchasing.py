"""Save draft purchase proposals after redistribution without changing inventory."""

import json
from typing import Annotated, Literal

from langchain_core.tools import ToolException, tool
from pydantic import Field

from src.domain import purchasing, stock_balance
from src.domain.forecasting import coverage_days, expected_demand_for_pairs
from src.domain.inventory import filter_inventory, find_slow_moving_items
from src.domain.sales import resolve_dates
from src.service.data import load_transactions
from src.service.db import get_inventory_state as load_inventory
from src.service.db import save_proposal
from src.tools import presenters
from src.tools._progress import report_progress
from src.tools._scope import validate_scope


@tool()
def propose_purchase_request(
    forecast_period: Annotated[int, Field(strict=True, gt=0)],
    target_branch_id: str | None = None,
    product_id: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    period_unit: Literal["days", "weeks", "months"] = "days",
    month: Annotated[str | None, Field(
            description="Set when the user names a calendar month (e.g. 'أكتوبر', 'October'). "
                        "For a single named future month, explicitly set forecast_period=1 "
                        "and period_unit='months'. Never use this for historical sales dates."
    )] = None,
) -> str:
    """Propose stock replenishment for a future horizon.
    Always use this for any purchase, order, or replenishment request.

    Step 1: covers shortages by transferring surplus stock between branches.
    Step 2: proposes purchase orders only for what transfers could not cover.
    Saves a draft with proposal_id and version. No transfers or orders are executed,
    and inventory is unchanged. Saving the draft does not require approval.

    Args:
    - forecast_period: required future horizon. Ask the user if missing.
    - period_unit / month: unit of forecast_period.
      month accepts English names/abbreviations or Arabic names (optional 'شهر' prefix).
      For one named future month, explicitly pass forecast_period=1 and period_unit='months'.
      Named months use fixed non-leap-year lengths; multiples repeat that length.
    - target_branch_id: branch to replenish. Other branches can still send it stock.
    - product_id: limit to one product.
    - start_date / end_date: historical sales period used for demand (YYYY-MM-DD).
      Omitted endpoints use full dataset bounds; dates outside those bounds are rejected.

    Output notes:
    - period_start / period_end are the resolved historical dates; horizon_days is future coverage.
    - Quantities are whole units. basis explains each purchase quantity.
    - summary.total_purchase_units sums the final rounded purchase quantities, excluding transfers.
    - Incoming stock is assumed to arrive within the horizon.
    - Empty purchase_orders means no purchase is needed.
    """
    try:
        # 1. Load each source once.
        report_progress("1. جارٍ تحميل بيانات المبيعات والمخزون…")
        transactions, inventory = load_transactions(), load_inventory()
        validate_scope(inventory, target_branch_id, product_id)

        # 2. Prepare all branches for the requested SKU; donors remain in scope.
        report_progress("2. جارٍ تحديد المنتجات والفروع وفترة التحليل…")
        stock_balance.validate_inventory_pairs(inventory)
        horizon_days = coverage_days(forecast_period, period_unit, month)
        stock = filter_inventory(inventory, product_id=product_id)
        start_date, end_date = resolve_dates(transactions, start_date, end_date)

        # 3. Forecast demand for every eligible inventory pair.
        report_progress("3. جارٍ تقدير الطلب المتوقع بناءً على المبيعات السابقة…")
        demand = expected_demand_for_pairs(
            transactions, stock[["branch", "sku"]], horizon_days, start_date, end_date
        )

        # 4. Assess projected stock / Calculate stock
        report_progress("4. جارٍ حساب العجز والفائض مع مراعاة المخزون المتاح والوارد…")
        assessment = stock_balance.calculate_stock_imbalances(
            inventory, demand, horizon_days, product_id=product_id
        )

        # 5. Classify inventory across all donor branches using the same history.
        report_progress(
            "5. جارٍ تحديد الأصناف الراكدة وبطيئة الحركة لإعطائها أولوية في إعادة التوزيع…"
        )
        slow_moving = find_slow_moving_items(
            transactions, stock, start_date=start_date, end_date=end_date
        )

        # 6. Allocate physical donor stock using slow-moving priority.
        report_progress("6. جارٍ اقتراح تحويل المخزون الفائض بين الفروع لتغطية العجز…")
        redistribution = stock_balance.allocate_redistribution(
            assessment, inventory, target_branch_id=target_branch_id, product_id=product_id,
            slow_moving_items=slow_moving["items"],
        ) # -> Transfer proposal 

        # 7. Round purchase units from the deficit left after whole-unit transfers.
        report_progress(
            "7. جارٍ إعداد مقترح الشراء للعجز المتبقي وتقريب الكميات إلى العدد الصحيح الأعلى…"
        )
        # Remaining deficit units are rounded up with math.ceil: 37.6 -> 38.
        result = purchasing.propose_purchase_request(redistribution)
        payload = presenters.replenishment_payload(
            redistribution=redistribution,
            result=result,
            imbalances=assessment["imbalances"], # type: ignore
            horizon_days=horizon_days,
            branch=target_branch_id,
            period_start=start_date,
            period_end=end_date,
        )
        
        report_progress(
            "جار حفظ المقترح ..."
        )
        return json.dumps(save_proposal(payload), ensure_ascii=False, allow_nan=False)
    except ValueError as exc:
        raise ToolException(str(exc)) from exc
