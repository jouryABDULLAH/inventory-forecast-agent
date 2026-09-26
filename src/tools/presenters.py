"""Shape tool results for the LLM."""


def replenishment_payload(
    redistribution: dict,
    result: dict,
    imbalances: list[dict],
    horizon_days: int,
    branch: str | None,
) -> dict:
    """Present transfers and purchase orders with the basis behind each order."""
    rows = {(row["branch"], row["sku"]): row for row in imbalances}
    purchase_orders = []
    for request in result["purchase_requests"]:
        row = rows[(request["branch"], request["sku"])]
        received = sum(
            t["quantity"]
            for t in redistribution["transfers"]
            if t["to_branch"] == request["branch"] and t["sku"] == request["sku"]
        )
        purchase_orders.append(
            {
                "product": request["product_name"],
                "sku": request["sku"],
                "branch": request["branch"],
                "quantity": request["purchase_quantity"],
                "basis": {
                    "expected_demand": row["expected_demand_units"],
                    "available": row["available_stock"],
                    "incoming": row["incoming_qty"],
                    "received_by_transfer": received,
                },
            }
        )

    return {
        "horizon_days": horizon_days,
        "branch_scope": branch or "all branches",
        "summary": {
            "shortages_found": result["deficit_pairs"],
            "covered_by_transfer": result["deficit_pairs"] - result["remaining_deficit_pairs"],
            "partially_covered": sum(
                1 for order in purchase_orders if order["basis"]["received_by_transfer"] > 0
            ),
            "need_purchase": len(result["purchase_requests"]),
            "transfer_count": len(redistribution["transfers"]),
        },
        "transfers": [
            {
                "product": t["product_name"],
                "sku": t["sku"],
                "from_branch": t["from_branch"],
                "to_branch": t["to_branch"],
                "quantity": t["quantity"],
                "donor_status": t["donor_status"],
                **({"source_reason": t["source_reason"]} if "source_reason" in t else {}),
            }
            for t in redistribution["transfers"]
        ],
        "purchase_orders": purchase_orders,
    }
