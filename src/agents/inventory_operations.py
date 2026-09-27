import math
from typing import Literal, TypedDict
from uuid import uuid4

import pandas as pd
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from src.domain.forecasting import coverage_days, expected_demand_for_pairs
from src.domain.inventory import filter_inventory
from src.domain.stock_balance import (
    allocate_redistribution,
    calculate_stock_imbalances,
)
from src.service.data import load_transactions
from src.service.db import execute_transfer_batch, get_inventory_state, save_order_batch


class InventoryOperationsState(TypedDict, total=False):
    # Inputs
    forecast_period: int
    target_branch_id: str | None
    product_id: str | None
    start_date: str | None
    end_date: str | None
    period_unit: Literal["days", "weeks", "months"]
    month: str | None

    # Intermediate results
    forecast_horizon_days: int
    demand: list[dict]

    imbalance: dict
    redistribution: dict
    remaining_deficits: list[dict]
    purchase_proposals: list[dict]
    transfer_approved: bool
    executed_transfers: list[dict]
    post_transfer_imbalance: dict
    order_approved: bool
    saved_orders: list[dict]
    transfer_batch_id: str
    order_batch_id: str

    # Output
    result: dict


def calculate_forecast(state: InventoryOperationsState):
    transactions = load_transactions()
    inventory = get_inventory_state()

    days = coverage_days(
        state["forecast_period"],  # type: ignore
        state.get("period_unit", "days"),
        state.get("month"),
    )

    # Do NOT filter by target_branch_id.
    # We need all branches so they can later act as donors.
    stock = filter_inventory(
        inventory,
        branch_id=None,
        product_id=state.get("product_id"),
    )

    demand = expected_demand_for_pairs(
        transactions=transactions,
        pairs=stock[["branch", "sku"]],
        horizon_days=days,
        start_date=state.get("start_date"),
        end_date=state.get("end_date"),
    )

    return {
        "forecast_horizon_days": days,
        "demand": demand.to_dict(orient="records"),
    }


def calculate_imbalance(state: InventoryOperationsState):
    inventory = get_inventory_state()
    demand = pd.DataFrame(state["demand"])  # type: ignore

    result = calculate_stock_imbalances(
        inventory=inventory,
        demand=demand,
        forecast_horizon_days=state["forecast_horizon_days"],  # type: ignore
        branch_id=None,
        product_id=state.get("product_id"),
    )

    return {"imbalance": result}


def build_redistribution_plan(state: InventoryOperationsState):
    inventory = get_inventory_state()

    result = allocate_redistribution(
        assessment=state["imbalance"],  # type: ignore
        inventory=inventory,
        target_branch_id=state.get("target_branch_id"),
        product_id=state.get("product_id"),
    )

    return {"redistribution": result, "transfer_batch_id": str(uuid4())}


def review_transfers(state: InventoryOperationsState):
    transfers = state["redistribution"]["transfers"]
    if not transfers:
        return {"transfer_approved": False, "executed_transfers": []}
    decision = interrupt(
        {
            "type": "transfer_approval",
            "transfers": transfers,
            "message": "Approve or reject these transfers before execution.",
        }
    )
    if decision not in ("approved", "rejected"):
        raise ValueError("Resume with 'approved' or 'rejected'.")
    return {"transfer_approved": decision == "approved"}


def execute_transfers(state: InventoryOperationsState):
    return {
        "executed_transfers": execute_transfer_batch(
            state["redistribution"]["transfers"], batch_id=state["transfer_batch_id"]
        )
        if state["transfer_approved"]
        else []
    }


def recalculate_imbalance(state: InventoryOperationsState):
    return {
        "post_transfer_imbalance": calculate_stock_imbalances(
            inventory=get_inventory_state(),
            demand=pd.DataFrame(state["demand"]),
            forecast_horizon_days=state["forecast_horizon_days"],
            product_id=state.get("product_id"),
        )
    }


def calculate_remaining_deficit(state: InventoryOperationsState):
    return {
        "remaining_deficits": [
            {
                "branch": row["branch"],
                "sku": row["sku"],
                "product_name": row["product_name"],
                "remaining_deficit_units": row["imbalance_units"],
            }
            for row in state["post_transfer_imbalance"]["imbalances"]
            if row["status"] == "deficit"
            and (
                state.get("target_branch_id") is None or row["branch"] == state["target_branch_id"]
            )
            and (state.get("product_id") is None or row["sku"] == state["product_id"])
        ]
    }


def build_order_proposal(state: InventoryOperationsState):
    proposals = [
        {
            "branch": row["branch"],
            "sku": row["sku"],
            "product_name": row["product_name"],
            # Round only the final purchase quantity, before approval.
            "quantity": math.ceil(row["remaining_deficit_units"]),
        }
        for row in state["remaining_deficits"]
    ]

    return {"purchase_proposals": proposals, "order_batch_id": str(uuid4())}


def review_orders(state: InventoryOperationsState):
    orders = state["purchase_proposals"]
    if not orders:
        return {"order_approved": False, "saved_orders": []}
    decision = interrupt(
        {
            "type": "order_approval",
            "orders": orders,
            "message": "Approve or reject these purchase orders before saving.",
        }
    )
    if decision not in ("approved", "rejected"):
        raise ValueError("Resume with 'approved' or 'rejected'.")
    return {"order_approved": decision == "approved"}


def save_orders(state: InventoryOperationsState):
    return {
        "saved_orders": save_order_batch(
            state["purchase_proposals"], batch_id=state["order_batch_id"]
        )
        if state["order_approved"]
        else []
    }


def finalize(state: InventoryOperationsState):
    """Report proposals separately from persisted actions and post-decision deficits."""
    return {
        "result": {
            "imbalances": state["imbalance"]["imbalances"],  # type: ignore
            "proposed_transfers": state["redistribution"]["transfers"],
            "transfer_approved": state["transfer_approved"],
            "executed_transfers": state["executed_transfers"],
            "post_transfer_imbalance": state["post_transfer_imbalance"],
            "remaining_deficits": state["remaining_deficits"],  # type: ignore
            "purchase_proposals": state["purchase_proposals"],  # type: ignore
            "order_approved": state["order_approved"],
            "saved_orders": state["saved_orders"],
        }
    }


def build_inventory_operations_graph(*, checkpointer=None):
    builder = StateGraph(InventoryOperationsState)

    builder.add_node("calculate_forecast", calculate_forecast)
    builder.add_node("calculate_imbalance", calculate_imbalance)
    builder.add_node("build_redistribution_plan", build_redistribution_plan)
    builder.add_node("review_transfers", review_transfers)
    builder.add_node("execute_transfers", execute_transfers)
    builder.add_node("recalculate_imbalance", recalculate_imbalance)
    builder.add_node("calculate_remaining_deficit", calculate_remaining_deficit)
    builder.add_node("build_order_proposal", build_order_proposal)
    builder.add_node("review_orders", review_orders)
    builder.add_node("save_orders", save_orders)
    builder.add_node("finalize", finalize)

    builder.add_edge(START, "calculate_forecast")
    builder.add_edge("calculate_forecast", "calculate_imbalance")
    builder.add_edge("calculate_imbalance", "build_redistribution_plan")
    builder.add_edge("build_redistribution_plan", "review_transfers")
    builder.add_edge("review_transfers", "execute_transfers")
    builder.add_edge("execute_transfers", "recalculate_imbalance")
    builder.add_edge("recalculate_imbalance", "calculate_remaining_deficit")
    builder.add_edge("calculate_remaining_deficit", "build_order_proposal")
    builder.add_edge("build_order_proposal", "review_orders")
    builder.add_edge("review_orders", "save_orders")
    builder.add_edge("save_orders", "finalize")
    builder.add_edge("finalize", END)

    return builder.compile(checkpointer=checkpointer)


inventory_operations_graph = build_inventory_operations_graph()
