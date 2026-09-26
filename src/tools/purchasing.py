"""Read-only purchase proposals after redistribution."""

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
from src.tools import presenters
from src.tools._progress import report_progress


@tool()
def propose_purchase_request(
    forecast_period: Annotated[int, Field(strict=True, gt=0)],
    target_branch_id: str | None = None,
    product_id: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    period_unit: Literal["days", "weeks", "months"] = "days",
    month: str | None = None,
) -> str:
    """Propose purchases for deficits remaining after proposed redistribution.
    Always use this for any purchase or order proposal.

    Read-only: does not create external orders, execute transfers, modify inventory,
    or write to Sheets. 
    
    Purchases assume the recommended transfers occur.
    Residual quantities round up to whole units (37.6 becomes 38).
    forecast_period is required; ask for a future horizon if missing.

    Weeks use 7 days; months use 30 days unless named (February uses 28).
    Historical dates are inclusive UTC YYYY-MM-DD; omitted bounds use full history.
    target_branch_id restricts recipients, never donors. 
    
    Omitted filters include all branches/SKUs.
    Incoming stock is assumed to arrive within the horizon.
    Safety stock is zero; no historical sales means zero estimated demand.
    Eligible donors are ranked non-moving first, then slow-moving (over 60 days
    of current available stock) by highest days of cover, then other donors.
    Classification uses the same historical dates. Within each priority, use
    largest remaining transferable surplus, then alphabetical branch name.
    Transfer quantities round shortages up, capped by donor capacity rounded down.
    Purchase quantities use the shortage remaining after these whole-unit transfers.

    Returns JSON with horizon_days, branch_scope, summary, transfers and
    purchase_orders. summary counts shortages_found, covered_by_transfer (fully
    covered), partially_covered, need_purchase and transfer_count.
    Each transfer lists product, sku, from_branch, to_branch, quantity and
    donor_status (non_moving, slow_moving or other).
    Normal donors' source_reason shows whole transferable units before that transfer.
    Each purchase order lists product, sku, branch, quantity and basis:
    expected_demand, available (current minus reserved, may be negative),
    incoming and received_by_transfer. Quantity is expected_demand minus the
    other three, rounded up. Empty purchase_orders means no purchase is needed.
    Transfers remain proposals. External execution requires human approval.
    """
    try:
        # 1. Load each source once.
        report_progress("1. جارٍ تحميل بيانات المبيعات والمخزون…")
        transactions, inventory = load_transactions(), load_inventory()

        # 2. Prepare all branches for the requested SKU; donors remain in scope.
        report_progress("2. جارٍ تحديد المنتجات والفروع وفترة التحليل…")
        stock_balance.validate_inventory_pairs(inventory)
        horizon_days = coverage_days(forecast_period, period_unit, month)
        stock = filter_inventory(inventory, product_id=product_id)
        if not stock.empty:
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
            imbalances=assessment["imbalances"],
            horizon_days=horizon_days,
            branch=target_branch_id,
        )
        return json.dumps(payload, ensure_ascii=False)
    except ValueError as exc:
        raise ToolException(str(exc)) from exc
