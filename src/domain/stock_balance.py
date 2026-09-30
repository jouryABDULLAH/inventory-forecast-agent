"""Projected inventory balances for a specified forecast period."""

import heapq
from math import ceil, floor
from typing import Literal

import pandas as pd

from src.domain.forecasting import coverage_days, expected_demand_for_pairs
from src.domain.inventory import filter_inventory

EPS = 1e-6


def largest_surplus(rows: list[dict], branch_id=None, product_id=None) -> dict | None:
    """Select the maximum projected surplus among already-filtered pairs, retaining ties."""
    surplus = [row for row in rows if row["status"] == "surplus"]
    if not surplus:
        return None
    maximum = max(row["projected_balance"] for row in surplus)
    winners = sorted(
        (row for row in surplus if row["projected_balance"] == maximum),
        key=lambda row: (row["branch"], row["sku"]),
    )
    return {
        "scope": {"branch_id": branch_id, "product_id": product_id,
                  "forecast_horizon_days": winners[0]["forecast_horizon_days"]},
        "units": maximum,
        "pairs": [{key: row.get(key) for key in ("branch", "sku", "product_name")}
                  for row in winners],
    }


def validate_inventory_pairs(inventory: pd.DataFrame) -> None:
    """Reject repeated (branch, sku) stock rows naming the offending pairs."""
    duplicates = inventory.loc[inventory.duplicated(["branch", "sku"], keep=False)]
    if not duplicates.empty:
        pairs = duplicates[["branch", "sku"]].drop_duplicates().to_dict(orient="records")
        raise ValueError(f"Duplicate (branch, sku) inventory rows: {pairs}")


def calculate_stock_imbalances(
    inventory: pd.DataFrame,
    demand: pd.DataFrame,
    forecast_horizon_days: int,
    branch_id: str | None = None,
    product_id: str | None = None,
) -> dict[str, int | list[dict]]:
    """Calculate surplus/deficit from inventory and precomputed expected demand."""
    if type(forecast_horizon_days) is not int or forecast_horizon_days <= 0:
        raise ValueError("forecast_horizon_days must be a positive integer.")

    validate_inventory_pairs(inventory)

    stock = filter_inventory(inventory, branch_id, product_id)

    if stock.empty:
        return {
            "matched_pairs": 0,
            "imbalances": [],
        }

    if demand.duplicated(["branch", "sku"]).any():
        raise ValueError("Demand must contain unique (branch, sku) pairs.")

    joined = stock.merge(
        demand,
        on=["branch", "sku"],
        how="left",
        validate="one_to_one",
        indicator=True,
    )

    if joined["_merge"].ne("both").any():
        missing = joined.loc[
            joined["_merge"].ne("both"),
            ["branch", "sku"],
        ].to_dict(orient="records")
        raise ValueError(f"Missing demand for inventory pairs: {missing}")

    joined = joined.drop(columns="_merge")

    results = []

    for row in joined.itertuples(index=False):
        available = float(row.current_stock - row.reserved_qty)
        incoming = float(row.incoming_qty)
        expected = float(row.expected_demand_units)
        safety_stock = 0.0

        balance = available + incoming - expected - safety_stock

        if abs(balance) < EPS:
            continue

        status = "surplus" if balance > 0 else "deficit"

        results.append(
            {
                "branch": row.branch,
                "sku": row.sku,
                "product_name": row.product_name,
                "forecast_horizon_days": forecast_horizon_days,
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
        "imbalances": sorted(
            results,
            key=lambda row: (row["branch"], row["sku"]),
        ),
    }


def allocate_redistribution(
    assessment: dict,
    inventory: pd.DataFrame,
    target_branch_id: str | None = None,
    product_id: str | None = None,
    *,
    slow_moving_items: list[dict] | None = None,
) -> dict:
    """Allocate surpluses, optionally prioritizing historical slow-moving status.

    Non-moving first, then slow-moving by highest days of cover, then normal
    donors. Within each priority, use largest remaining surplus and branch name.
    Classification affects ordering only; physical donor limits still apply.
    Transfer whole units: ceil the shortage, capped by floor of donor capacity.
    """
    recipient_pairs = len(filter_inventory(inventory, target_branch_id, product_id))
    classifications = {
        (row["branch"], row["sku"]): row for row in slow_moving_items or []
    }

    donors = {}
    deficits = []
    # Incoming reduces recipients' need; donors retain their own demand from current stock.
    available_now = {
        (row.branch, row.sku): max(0.0, float(row.current_stock - row.reserved_qty))
        for row in inventory.itertuples(index=False)
    }

    for row in assessment["imbalances"]:
        if row["status"] == "surplus":
            physical_surplus = (
                available_now.get((row["branch"], row["sku"]), 0.0)
                - row["expected_demand_units"]
            )
            transferable = min(row["imbalance_units"], max(0.0, physical_surplus))
            if transferable <= 0:
                continue
            classification = classifications.get((row["branch"], row["sku"]), {})
            status = classification.get("status")
            priority = {"non_moving": 0, "slow_moving": 1}.get(status, 2)
            cover_rank = -classification["days_of_cover"] if status == "slow_moving" else 0
            heapq.heappush(
                donors.setdefault(row["sku"], []),
                (priority, cover_rank, -transferable, row["branch"]),
            )

        elif row["status"] == "deficit" and (
            target_branch_id is None or row["branch"] == target_branch_id
        ):
            deficits.append(row)

    deficits.sort(
        key=lambda row: (
            row["sku"],
            -row["imbalance_units"],
            row["branch"],
        )
    )

    transfers = []
    remaining_deficits = []

    for recipient in deficits:
        remaining = recipient["imbalance_units"]
        available = donors.get(recipient["sku"], [])

        while remaining > 0 and available:
            priority, cover_rank, negative_surplus, donor_branch = heapq.heappop(available)

            surplus = -negative_surplus
            quantity = ceil(remaining)
            if quantity > surplus:
                quantity = floor(surplus)
            if quantity == 0:
                continue

            transfers.append(
                {
                    "sku": recipient["sku"],
                    "product_name": recipient["product_name"],
                    "from_branch": donor_branch,
                    "to_branch": recipient["branch"],
                    "quantity": quantity,
                }
            )
            if slow_moving_items is not None:
                classification = classifications.get((donor_branch, recipient["sku"]), {})
                transfers[-1].update(
                    donor_status=classification.get("status", "normal"),
                    donor_days_of_cover=classification.get("days_of_cover"),
                )
                status = transfers[-1]["donor_status"]
                reason = f"فائض متاح: {floor(surplus)} وحدة"
                if status == "slow_moving":
                    days = floor(transfers[-1]["donor_days_of_cover"])
                    reason = f"بطيء الحركة؛ تغطية المخزون قبل التحويلات: نحو {days} يوم — {reason}"
                elif status == "non_moving":
                    reason = f"راكد؛ صافي المبيعات صفر خلال فترة التحليل — {reason}"
                transfers[-1]["source_reason"] = reason

            surplus -= quantity
            remaining = max(0.0, remaining - quantity)

            if surplus >= 1:
                heapq.heappush(
                    available,
                    (priority, cover_rank, -surplus, donor_branch),
                )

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

    return allocate_redistribution(
        assessment=assessment,
        inventory=inventory,
        target_branch_id=target_branch_id,
        product_id=product_id,
    )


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

    validate_inventory_pairs(inventory)

    days = coverage_days(
        forecast_period,
        period_unit,
        month,
    )

    # Build exactly the pairs whose imbalance is being requested.
    stock = filter_inventory(
        inventory,
        branch_id,
        product_id,
    )

    if stock.empty:
        return {
            "matched_pairs": 0,
            "imbalances": [],
        }

    demand = expected_demand_for_pairs(
        transactions,
        stock[["branch", "sku"]],
        days,
        start_date,
        end_date,
    )

    return calculate_stock_imbalances(
        inventory=inventory,
        demand=demand,
        forecast_horizon_days=days,
        branch_id=branch_id,
        product_id=product_id,
    )
