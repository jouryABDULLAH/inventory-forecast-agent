"""Read-only purchase proposals after redistribution."""

import json
from typing import Annotated, Literal

from langchain_core.tools import ToolException, tool
from pydantic import Field

from src.domain import purchasing, stock_balance
from src.service.data import load_transactions
from src.service.db import get_inventory_state as load_inventory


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

    Returns JSON: matched_pairs counts all evaluated inventory pairs; recipient_pairs
    counts target-scope pairs. Zero in either means no data in that scope, not
    sufficient stock. 
    
    With recipient_pairs>0, deficit_pairs=0 means no deficits.
    Positive deficit_pairs with remaining_deficit_pairs=0 means proposed transfers
    cover all deficits; otherwise purchase_required=true and purchase_requests
    lists remaining purchases. 
    redistribution_transfers counts proposed transfers.
    External execution requires human approval.
    """
    try:
        redistribution = stock_balance.recommend_redistribution(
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
        # Remaining deficit units are rounded up with math.ceil: 37.6 -> 38.
        result = purchasing.propose_purchase_request(redistribution)
        return json.dumps(result, ensure_ascii=False)
    except ValueError as exc:
        raise ToolException(str(exc)) from exc
