"""Shape tool results for the LLM."""


def _number(value: float) -> str:
    """Keep fractions visible near whole units; isolate digits for RTL text."""
    text = f"{value:.1f}"
    for precision in range(2, 18):
        if float(value).is_integer() or not float(text).is_integer():
            break
        text = f"{value:.{precision}f}"
    text = text.rstrip("0").rstrip(".") if "." in text else text
    text = "0" if text == "-0" else text
    return f"\u2066{text}\u2069"


def purchase_basis_text(basis: dict, quantity: int) -> str:
    """Explain existing quantities; display rounding never affects calculations."""
    expected = basis["expected_demand"]
    available = basis["available"]
    incoming = basis["incoming"]
    received = basis["received_by_transfer"]
    raw = expected - available - incoming - received
    text = f"الطلب المتوقع {_number(expected)}"
    if available >= 0:
        text += f" − المتاح {_number(available)}"
    else:
        text += f" + محجوز يتجاوز المخزون {_number(abs(available))}"
    if incoming > 0:
        text += f" − الوارد {_number(incoming)}"
    if received > 0:
        text += f" − المحوَّل للفرع {_number(received)}"
    text += f" = {_number(raw)}"
    if not float(raw).is_integer():
        text += f"، تُقرَّب إلى {_number(quantity)}"
    return text


def replenishment_payload(
    redistribution: dict,
    result: dict,
    imbalances: list[dict],
    horizon_days: int,
    branch: str | None,
    period_start: str,
    period_end: str,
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
        basis = {
            "expected_demand": row["expected_demand_units"],
            "available": row["available_stock"],
            "incoming": row["incoming_qty"],
            "received_by_transfer": received,
        }
        purchase_orders.append(
            {
                "product": request["product_name"],
                "sku": request["sku"],
                "branch": request["branch"],
                "quantity": request["purchase_quantity"],
                "basis": basis,
                "basis_text": purchase_basis_text(basis, request["purchase_quantity"]),
            }
        )

    return {
        "period_start": period_start,
        "period_end": period_end,
        "horizon_days": horizon_days,
        "branch_scope": branch or "all branches",
        "summary": {
            "shortages_found": result["deficit_pairs"],
            "covered_by_transfer": result["deficit_pairs"] - result["remaining_deficit_pairs"],
            "partially_covered": sum(
                1 for order in purchase_orders if order["basis"]["received_by_transfer"] > 0
            ),
            "need_purchase": len(result["purchase_requests"]),
            "total_purchase_units": sum(order["quantity"] for order in purchase_orders),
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
