"""Stock imbalances and redistribution recommendations."""

import json
from typing import Annotated, Literal

from langchain_core.tools import ToolException, tool
from pydantic import Field

from src.domain import stock_balance
from src.service.data import load_transactions
from src.service.db import get_inventory_state as load_inventory
from src.tools._progress import report_progress
from src.tools._scope import validate_scope


@tool()
def find_stock_imbalances(
    forecast_period: Annotated[int, Field(strict=True, gt=0)],
    branch_id: str | None = None,
    product_id: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    period_unit: Literal["days", "weeks", "months"] = "days",
    month: str | None = None,
) -> str:
    """Find projected shortages and excess stock across branches over the coverage period.
    Use for analysis questions only.

    forecast_period is required; ask for the future period if missing.
    period_unit accepts days/weeks/months, with months
    defaulting to 30 days or a named month's fixed length (February is 28).

    Optional branch/SKU filters select inventory pairs. Historical dates are inclusive
    UTC YYYY-MM-DD; omitted bounds use the full transaction history's date bounds.

    All incoming stock is assumed to arrive within the horizon.

    Safety stock is zero.

    Returns a JSON object with matched_pairs and an imbalances list.
    matched_pairs=0 means no inventory records matched the requested scope;
    do not interpret this as sufficient stock. An empty imbalances list with
    matched_pairs>0 means matching pairs were evaluated and no surplus or deficit
    was detected. Balanced rows (absolute projected_balance
    below 1e-6) are excluded. imbalance_units is the absolute projected_balance.
    has_sales_history=false means no transactions exist for that pair in the
    selected historical period, so expected demand is assumed zero. Explain this
    data limitation when relevant; it does not establish that future demand is zero.
    Duplicate inventory pairs are rejected.
    largest_surplus gives the maximum projected surplus within the requested scope,
    with all exactly tied pairs sorted by branch/SKU; null means no surplus.
    With no product filter this ranks individual branch/SKU pairs, not branch totals.
    To compare one product across all branches, supply product_id and omit branch_id.
    This includes incoming stock and is not the stock physically transferable now.
    """
    # finds shortage/excess across branches
    # Assumption: all incoming_qty arrives within the forecast horizon.
    try:
        report_progress("جارٍ تحديد العجز والفائض…")
        inventory_state = load_inventory()
        validate_scope(inventory_state, branch_id, product_id)
        result = stock_balance.find_stock_imbalances(
            load_transactions(),
            inventory_state,
            forecast_period,
            branch_id,
            product_id,
            start_date,
            end_date,
            period_unit,
            month,
        )
        result["largest_surplus"] = stock_balance.largest_surplus(
            result["imbalances"], branch_id, product_id
        )
        return json.dumps(result, ensure_ascii=False)
    except ValueError as exc:
        raise ToolException(str(exc)) from exc


@tool()
def recommend_redistribution(
    forecast_period: Annotated[int, Field(strict=True, gt=0)],
    target_branch_id: str | None = None,
    product_id: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    period_unit: Literal["days", "weeks", "months"] = "days",
    month: str | None = None,
) -> str:
    """Recommend stock transfers across branches without executing them.
    Use for analysis questions only.

    forecast_period is required. Days/weeks/months use the same conversions as
    imbalance analysis: 7 days/week, 30 days/month unless month is named (Feb=28).
    Historical dates are inclusive UTC YYYY-MM-DD; omitted bounds use full history.
    Omit product_id for all SKUs. target_branch_id restricts recipients only;
    donors are considered across all branches. Omit it for all deficit branches.
    Largest deficits are served first per SKU, using largest remaining surpluses
    first, with alphabetical branch tie-breaks. Transfers use whole units: round
    shortage up, or donor capacity down if it cannot supply that whole quantity.
    Each donor retains its own forecast demand: transferable stock is current stock
    minus reserved stock minus demand, floored at zero and capped by projected surplus.
    Incoming stock reduces recipient deficits but never increases donor capacity.
    All incoming stock is assumed to arrive within the horizon; safety stock is zero.
    Demand for pairs without selected historical sales is assumed zero.
    Returns JSON with matched_pairs (all evaluated inventory pairs), recipient_pairs
    (inventory pairs in the requested recipient scope), deficit_pairs (initial
    recipient deficits), transfers, and remaining_deficits. matched_pairs=0 means
    no matching inventory; recipient_pairs=0 means no inventory for the target scope.
    With recipient_pairs>0, deficit_pairs=0 means no deficits. Positive deficit_pairs
    with no transfers means no same-SKU surplus is transferable now. Empty remaining_deficits
    with positive deficit_pairs means redistribution covers those deficits within
    the 1e-6 balance tolerance. This is only a proposal, not an executed transfer.
    """
    # Assumption: all incoming_qty arrives within the forecast horizon.
    try:
        report_progress("جارٍ اقتراح التحويلات بين الفروع…")
        result = stock_balance.recommend_redistribution(
            load_transactions(),
            load_inventory(),
            forecast_period,
            target_branch_id=target_branch_id,
            product_id=product_id,
            start_date=start_date,
            end_date=end_date,
            period_unit=period_unit,
            month=month,
        )
        return json.dumps(result, ensure_ascii=False)
    except ValueError as exc:
        raise ToolException(str(exc)) from exc
