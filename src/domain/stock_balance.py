"""Projected inventory balances for a specified forecast period."""

import heapq
from typing import Literal

import pandas as pd

from src.domain.forecasting import coverage_days, expected_demand_for_pairs
from src.domain.inventory import filter_inventory

EPS = 1e-6


def recommend_redistribution(
    transactions: pd.DataFrame,
    inventory: pd.DataFrame,
    forecast_period: int,
    target_branch_id: str | None = None,
    product_id: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    period_unit: Literal["days", "weeks", "months"] = "days",
    month: str | None = None,
) -> dict:
    """Allocate same-SKU surpluses to deficits without mutating source data."""
    assessment = find_stock_imbalances(
        transactions,
        inventory,
        forecast_period,
        branch_id=None,
        product_id=product_id,
        start_date=start_date,
        end_date=end_date,
        period_unit=period_unit,
        month=month,
    )
    recipient_pairs = len(filter_inventory(inventory, target_branch_id, product_id))
    donors = {}
    deficits = []
    for row in assessment["imbalances"]:  # type: ignore
        if row["status"] == "surplus":
            heapq.heappush(
                donors.setdefault(row["sku"], []), (-row["imbalance_units"], row["branch"])
            )
        elif row["status"] == "deficit" and (
            target_branch_id is None or row["branch"] == target_branch_id
        ):
            deficits.append(row)
    deficits.sort(key=lambda row: (row["sku"], -row["imbalance_units"], row["branch"]))
    transfers, remaining_deficits = [], []
    for recipient in deficits:
        remaining = recipient["imbalance_units"]
        available = donors.get(recipient["sku"], [])
        while remaining > 0 and available:
            negative_surplus, donor_branch = heapq.heappop(available)
            surplus = -negative_surplus
            quantity = min(surplus, remaining)
            transfers.append(
                {
                    "sku": recipient["sku"],
                    "product_name": recipient["product_name"],
                    "from_branch": donor_branch,
                    "to_branch": recipient["branch"],
                    "quantity": quantity,
                }
            )
            surplus -= quantity
            remaining -= quantity
            if surplus > 0:
                heapq.heappush(available, (-surplus, donor_branch))
        # Use the imbalance tolerance for residual floating-point noise.
        if remaining >= EPS:
            remaining_deficits.append(
                {
                    "branch": recipient["branch"],
                    "sku": recipient["sku"],
                    "product_name": recipient["product_name"],
                    "remaining_deficit_units": remaining,
                }
            )
    return {
        "matched_pairs": assessment["matched_pairs"],
        "recipient_pairs": recipient_pairs,
        "deficit_pairs": len(deficits),
        "transfers": transfers,
        "remaining_deficits": remaining_deficits,
    }


def find_stock_imbalances(
    transactions: pd.DataFrame,
    inventory: pd.DataFrame,
    forecast_period: int,
    branch_id: str | None = None,
    product_id: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    period_unit: Literal["days", "weeks", "months"] = "days",
    month: str | None = None,
) -> dict[str, int | list[dict]]:
    """Return evaluated pair count and surplus/deficit rows; incoming arrives in time."""
    if type(forecast_period) is not int or forecast_period <= 0:
        raise ValueError("forecast_period must be a positive integer.")

    days = coverage_days(forecast_period, period_unit, month)
    duplicates = inventory.loc[inventory.duplicated(["branch", "sku"], keep=False)]

    if not duplicates.empty:
        pairs = duplicates[["branch", "sku"]].drop_duplicates().to_dict(orient="records")
        raise ValueError(f"Duplicate (branch, sku) inventory rows: {pairs}")

    stock = filter_inventory(inventory, branch_id, product_id)
    if stock.empty:
        return {"matched_pairs": 0, "imbalances": []}

    demand = expected_demand_for_pairs(
        transactions, stock[["branch", "sku"]], days, start_date, end_date
    )
    joined = stock.merge(demand, on=["branch", "sku"], validate="one_to_one")
    results = []

    for row in joined.itertuples(index=False):
        available = float(row.current_stock - row.reserved_qty)
        incoming = float(row.incoming_qty)
        expected = float(row.expected_demand_units)
        safety_stock = 0

        balance = available + incoming - expected - safety_stock

        if abs(balance) < EPS:
            status = "balanced"
        elif balance > 0:
            status = "surplus"
        else:
            status = "deficit"

        if status == "balanced":
            continue

        results.append(
            {
                "branch": row.branch,
                "sku": row.sku,
                "product_name": row.product_name,
                "forecast_horizon_days": days,
                "available_stock": available,
                "incoming_qty": incoming,
                "expected_demand_units": expected,
                "safety_stock": safety_stock,
                "projected_balance": balance,
                "status": status,
                "imbalance_units": abs(balance),
                "has_sales_history": bool(row.has_sales_history),
            }
        )
    return {
        "matched_pairs": len(stock),
        "imbalances": sorted(results, key=lambda row: (row["branch"], row["sku"])),
    }
