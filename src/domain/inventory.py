"""Stock calculations over validated inventory and transaction frames."""

from math import isfinite

import pandas as pd

from src.domain.products import product_names_by_sku
from src.domain.sales import historical_daily_units_average


def find_slow_moving_items(
    transactions: pd.DataFrame,
    inventory: pd.DataFrame,
    threshold_days: float = 60,
    branch_id: str | None = None,
    product_id: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
) -> dict:
    """Assess stocked inventory pairs using historical daily net sales."""
    if not isfinite(threshold_days) or threshold_days <= 0:
        raise ValueError("threshold_days must be a positive finite number.")
    
    duplicates = inventory.loc[inventory.duplicated(["branch", "sku"], keep=False)]

    if not duplicates.empty:
        pairs = duplicates[["branch", "sku"]].drop_duplicates().to_dict(orient="records")
        raise ValueError(f"Duplicate (branch, sku) inventory rows: {pairs}")
   
    stock = filter_inventory(inventory, branch_id, product_id)
    
    product_names = product_names_by_sku(transactions)
    
    items = []
    for row in stock.to_dict(orient="records"):
        # Available stock =  current stock - reserved stock
        available = float(row["current_stock"] - row["reserved_qty"])
        if available <= 0:
            continue

        # Calculate: average_daily_units_sold
        average = historical_daily_units_average(
            transactions, row["branch"], row["sku"], start_date, end_date
        )

        if average == 0:
            status, days_of_cover = "non_moving", None
        else:
            # Days of cover = available_stock / average_daily_units_sold (how many days does the current stock covers, assuming sales rate unchanged)
            days_of_cover = available / average
            
            if days_of_cover <= threshold_days:
                continue

            status = "slow_moving"
        items.append(
            {
                "branch": row["branch"],
                "sku": row["sku"],
                "product_name": product_names.get(row["sku"]),
                "available_stock": available,
                "average_daily_units_sold": average,
                "days_of_cover": days_of_cover,
                "threshold_days": threshold_days,
                "status": status,
            }
        )
    items.sort(
        key=lambda row: (
            row["status"] != "non_moving",
            -(row["days_of_cover"] or 0),
            row["branch"],
            row["sku"],
        )
    )
    return {"matched_pairs": len(stock), "slow_moving_count": len(items), "items": items}


def filter_inventory(
    inventory: pd.DataFrame,
    branch_id: str | None = None,
    product_id: str | None = None,
) -> pd.DataFrame:
    """Select stock records by exact branch/SKU, preserving identifier strings."""
    selected = inventory
    if branch_id is not None:
        selected = selected.loc[selected["branch"].eq(branch_id)]
    if product_id is not None:
        selected = selected.loc[selected["sku"].eq(product_id)]
    return (
        selected.loc[:, ["branch", "sku", "current_stock", "reserved_qty", "incoming_qty"]]
        .sort_values(["branch", "sku"], kind="stable")
        .copy()
    )


def calculate_stock_coverage(
    transactions: pd.DataFrame,
    inventory: pd.DataFrame,
    branch_id: str,
    product_id: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
) -> dict[str, str | float | None] | list[dict[str, str | float | None]]:
    """
    Calculate available-stock coverage (days of cover), with and without incoming stock.
    Days of cover = available stock ÷ average daily sales
    available = current - reserved
    """
    if product_id is None:
        branch_stock = inventory.loc[inventory["branch"].eq(branch_id)]
        return [
            calculate_stock_coverage(
                transactions, branch_stock, branch_id, sku, start_date, end_date
            )
            for sku in sorted(branch_stock["sku"].unique())
        ]  # type: ignore
    matches = inventory.loc[inventory["branch"].eq(branch_id) & inventory["sku"].eq(product_id)]
    if len(matches) != 1:
        raise ValueError(
            f"Expected one inventory record for branch {branch_id!r}, SKU {product_id!r}; "
            f"found {len(matches)}."
        )
    average = historical_daily_units_average(
        transactions, branch_id, product_id, start_date, end_date
    )
    row = matches.iloc[0]
    current, reserved, incoming = (
        float(row[field]) for field in ("current_stock", "reserved_qty", "incoming_qty")
    )

    available = current - reserved
    current_coverage = None if average == 0 else round(available / average, 2)
    future_coverage = None if average == 0 else round((available + incoming) / average, 2)
    return {
        "branch": branch_id,
        "sku": product_id,
        "product_name": product_names_by_sku(transactions).get(product_id),
        "average_daily_units_sold": average,
        "current_stock": current,
        "reserved_qty": reserved,
        "available_stock": available,
        "incoming_qty": incoming,
        "current_coverage_days": current_coverage,
        "future_coverage_days": future_coverage,
    }
