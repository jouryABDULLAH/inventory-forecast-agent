"""Pure purchase proposals from residual redistribution deficits."""

from math import ceil


def propose_purchase_request(redistribution_result: dict) -> dict:
    """Round residual deficits up to whole units and preserve assessment context."""
    requests = [
        {
            "branch": row["branch"],
            "sku": row["sku"],
            "product_name": row.get("product_name"),
            "purchase_quantity": ceil(row["remaining_deficit_units"]),
        }
        for row in redistribution_result["remaining_deficits"]
    ]
    return {
        "matched_pairs": redistribution_result["matched_pairs"],
        "recipient_pairs": redistribution_result["recipient_pairs"],
        "deficit_pairs": redistribution_result["deficit_pairs"],
        "redistribution_transfers": len(redistribution_result["transfers"]),
        "remaining_deficit_pairs": len(requests),
        "purchase_required": bool(requests),
        "purchase_requests": requests,
    }
