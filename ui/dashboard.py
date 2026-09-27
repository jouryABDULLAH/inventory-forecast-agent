"""Read-only dashboard assembled from the same domain functions as agent tools."""
from datetime import datetime, timezone

from src.domain.forecasting import coverage_days, expected_demand_for_pairs
from src.domain.inventory import calculate_stock_coverage, filter_inventory, find_slow_moving_items
from src.domain.products import product_names_by_sku
from src.domain.sales import resolve_dates
from src.domain.stock_balance import calculate_stock_imbalances, validate_inventory_pairs


def build_dashboard(transactions, inventory, proposals, orders, transfers,
                    branch_id=None, product_id=None, forecast_period=14,
                    start_date=None, end_date=None):
    validate_inventory_pairs(inventory)
    for column, value in (("branch", branch_id), ("sku", product_id)):
        if value is not None and value not in inventory[column].values:
            raise ValueError(f"Unknown {column}: {value}")
    start, end = resolve_dates(transactions, start_date, end_date)
    horizon = coverage_days(forecast_period, "days")
    stock = filter_inventory(inventory, branch_id, product_id)
    demand = expected_demand_for_pairs(transactions, stock[["branch", "sku"]], horizon, start, end)
    assessment = calculate_stock_imbalances(inventory, demand, horizon, branch_id, product_id)
    slow = find_slow_moving_items(transactions, inventory, branch_id=branch_id,
                                  product_id=product_id, start_date=start, end_date=end)
    balances = {(r["branch"], r["sku"]): r for r in assessment["imbalances"]}
    classifications = {(r["branch"], r["sku"]): r["status"] for r in slow["items"]}
    rows = []
    for forecast in demand.to_dict("records"):
        branch, sku = forecast["branch"], forecast["sku"]
        coverage = calculate_stock_coverage(transactions, inventory, branch, sku, start, end)
        balance = balances.get((branch, sku))
        rows.append({**forecast, **coverage,
                     "status": balance["status"] if balance else "balanced",
                     "projected_balance": balance["projected_balance"] if balance else None,
                     "movement_status": classifications.get((branch, sku))})
    # Proposals are historical records: filter by branch only, never recalculate them.
    proposals = [p for p in proposals if branch_id is None or p["branch_scope"] == branch_id
                 or any(r.get("branch", r.get("to_branch")) == branch_id
                        for r in p["payload"].get("purchase_orders", []) + p["payload"].get("transfers", []))]
    shipments = [{**r, "kind": kind, "destination": r.get("branch", r.get("to_branch"))}
                 for kind, records in (("order", orders), ("transfer", transfers)) for r in records
                 if r["status"] in ("in_transit", "pending", "received")
                 and (branch_id is None or r.get("branch", r.get("to_branch")) == branch_id)
                 and (product_id is None or r["sku"] == product_id)]
    names = product_names_by_sku(transactions)
    return {
        "data_range": list(resolve_dates(transactions, None, None)),
        "refreshed_at": datetime.now(timezone.utc).isoformat(),
        "filters_used": {"branch_id": branch_id, "product_id": product_id,
                         "start_date": start, "end_date": end, "forecast_period": horizon},
        "branches": sorted(inventory["branch"].unique().tolist()),
        "products": [{"sku": sku, "name": names.get(sku) or sku} for sku in sorted(inventory["sku"].unique())],
        "kpis": {"deficits": sum(r["status"] == "deficit" for r in rows),
                 "drafts": sum(p["status"] == "draft" for p in proposals),
                 "incoming": sum(r["quantity"] for r in shipments if r["status"] != "received"),
                 "slow_moving": slow["slow_moving_count"]},
        "rows": rows, "proposals": proposals[:10], "shipments": shipments,
    }
