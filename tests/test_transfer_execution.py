"""Approval gates real atomic SQLite transfers and refreshed deficits."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pandas as pd
import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from src.nodes import inventory_operations as workflow
from src.service import db


@pytest.fixture
def seeded(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "state.sqlite3")
    db.init_db()
    inventory = pd.DataFrame(
        [
            ["A", "X", 180.0, 20.0, 0.0],
            ["B", "X", 0.0, 0.0, 0.0],
        ],
        columns=["branch", "sku", "current_stock", "reserved_qty", "incoming_qty"],
    )
    db.seed_inventory_if_empty(inventory)
    tx = pd.DataFrame(
        {
            "branch": ["A", "B"],
            "sku": ["X", "X"],
            "product_name": ["Widget", "Widget"],
            "quantity": [100.0, 100.0],
            "datetime": pd.to_datetime(["2026-09-01"] * 2, utc=True),
        }
    )
    loader = Mock(return_value=tx)
    monkeypatch.setattr(workflow, "load_transactions", loader)
    return loader


def transfer(quantity=60, **kwargs):
    return {
        "sku": "X",
        "product_name": "Widget",
        "from_branch": "A",
        "to_branch": "B",
        "quantity": quantity,
        **kwargs,
    }


@pytest.mark.parametrize("decision,remaining", [("approved", 40), ("rejected", 100)])
def test_interrupt_resume_and_recalculate(seeded, decision, remaining):
    graph = workflow.build_inventory_operations_graph(checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": decision}}
    before = db.get_inventory_state()
    paused = graph.invoke({"forecast_period": 1, "target_branch_id": "B"}, config)
    assert paused["__interrupt__"][0].value["transfers"] == [transfer()]
    assert db.get_transfers() == []
    pd.testing.assert_frame_equal(db.get_inventory_state(), before)
    output = graph.invoke(Command(resume=decision), config)
    assert output["remaining_deficits"][0]["remaining_deficit_units"] == remaining
    assert output["purchase_proposals"][0]["quantity"] == remaining
    assert output["post_transfer_imbalance"]
    assert output["transfer_approved"] == (decision == "approved")
    if decision == "approved":
        executed = output["executed_transfers"][0]
        assert executed["id"] == db.get_transfers()[0]["id"]
        assert executed["status"] == "executed"
        assert executed["product_name"] == "Widget"
        stock = db.get_inventory_state()
        assert stock["current_stock"].tolist() == [120.0, 60.0]
        assert stock["reserved_qty"].tolist() == [20.0, 0.0]
        assert stock["incoming_qty"].tolist() == [0.0, 0.0]
    else:
        assert output["executed_transfers"] == db.get_transfers() == []
        pd.testing.assert_frame_equal(db.get_inventory_state(), before)
    seeded.assert_called_once_with()


@pytest.mark.parametrize(
    "bad",
    [
        transfer(0),
        transfer(-1),
        transfer(float("nan")),
        transfer(float("inf")),
        transfer(True),
        transfer(1, to_branch="A"),
        transfer(1, to_branch="missing"),
        transfer(1, from_branch="missing"),
        transfer(161),
    ],
)
def test_invalid_batch_never_writes(seeded, bad):
    before = db.get_inventory_state()
    with pytest.raises(ValueError):
        db.execute_transfer_batch([transfer(10), bad])
    pd.testing.assert_frame_equal(db.get_inventory_state(), before)
    assert db.get_transfers() == []


def test_cumulative_donor_limit(seeded):
    with pytest.raises(ValueError, match="Insufficient"):
        db.execute_transfer_batch([transfer(100), transfer(61)])
    assert db.get_transfers() == []
    assert db.get_inventory_state().iloc[0]["current_stock"] == 180


def test_sql_error_rolls_back_whole_batch(seeded):
    with sqlite3.connect(db.DB_PATH) as connection:
        connection.execute(
            "CREATE TRIGGER fail_second BEFORE INSERT ON transfers "
            "WHEN NEW.quantity=20 BEGIN SELECT RAISE(ABORT, 'test failure'); END"
        )
    before = db.get_inventory_state()
    with pytest.raises(sqlite3.IntegrityError):
        db.execute_transfer_batch([transfer(10), transfer(20)])
    pd.testing.assert_frame_equal(db.get_inventory_state(), before)
    assert db.get_transfers() == []


def test_no_transfers_skip_interrupt(seeded):
    with sqlite3.connect(db.DB_PATH) as connection:
        connection.execute("UPDATE inventory_state SET current_stock=100 WHERE branch='B'")
    graph = workflow.build_inventory_operations_graph(checkpointer=InMemorySaver())
    output = graph.invoke({"forecast_period": 1}, {"configurable": {"thread_id": "empty"}})
    assert "__interrupt__" not in output
    assert output["executed_transfers"] == []
    assert output["remaining_deficits"] == []
    result = output["result"]
    assert result["proposed_transfers"] == result["executed_transfers"] == []
    assert result["purchase_proposals"] == result["saved_orders"] == []
    assert result["transfer_approved"] is result["order_approved"] is False


def test_stale_approval_uses_current_stock(seeded):
    graph = workflow.build_inventory_operations_graph(checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "stale"}}
    graph.invoke({"forecast_period": 1}, config)
    with sqlite3.connect(db.DB_PATH) as connection:
        connection.execute("UPDATE inventory_state SET current_stock=30 WHERE branch='A'")
    with pytest.raises(ValueError, match="Insufficient"):
        graph.invoke(Command(resume="approved"), config)
    assert db.get_transfers() == []


@pytest.mark.parametrize("transfer_decision,quantity", [("approved", 40), ("rejected", 100)])
@pytest.mark.parametrize("order_decision", ["approved", "rejected"])
def test_order_approval_after_transfers(seeded, transfer_decision, quantity, order_decision):
    graph = workflow.build_inventory_operations_graph(checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "orders"}}
    graph.invoke({"forecast_period": 1, "target_branch_id": "B"}, config)
    paused = graph.invoke(Command(resume=transfer_decision), config)
    review = paused["__interrupt__"][0].value
    assert review["type"] == "order_approval"
    assert review["orders"] == [
        {"branch": "B", "sku": "X", "product_name": "Widget", "quantity": quantity}
    ]
    assert db.get_orders() == []
    before = db.get_inventory_state()
    transfers_before = db.get_transfers()
    output = graph.invoke(Command(resume=order_decision), config)
    assert "__interrupt__" not in output
    result = output["result"]
    assert "transfers" not in result
    assert result["proposed_transfers"] == [transfer()]
    assert result["transfer_approved"] == (transfer_decision == "approved")
    assert result["remaining_deficits"][0]["remaining_deficit_units"] == quantity
    assert result["purchase_proposals"] == review["orders"]
    assert [row["id"] for row in result["executed_transfers"]] == [
        row["id"] for row in db.get_transfers()
    ]
    assert output["result"]["order_approved"] == (order_decision == "approved")
    saved = output["result"]["saved_orders"]
    if order_decision == "approved":
        assert len(saved) == 1
        assert saved[0]["id"] == db.get_orders()[0]["id"]
        assert saved[0]["quantity"] == quantity
        assert saved[0]["product_name"] == "Widget"
        assert saved[0]["status"] == "approved"
        assert saved[0]["created_at"] == saved[0]["approved_at"]
    else:
        assert saved == db.get_orders() == []
    pd.testing.assert_frame_equal(db.get_inventory_state(), before)
    assert db.get_transfers() == transfers_before
    seeded.assert_called_once_with()


def test_order_batch_fractional_quantities_and_rollback(seeded):
    before = db.get_inventory_state()
    order = {"branch": "B", "sku": "X", "product_name": "Widget", "quantity": 37.6}
    proposals = workflow.build_order_proposal(
        {
            "remaining_deficits": [
                {
                    "branch": "B",
                    "sku": "X",
                    "product_name": "Widget",
                    "remaining_deficit_units": 37.6,
                }
            ]
        }
    )
    assert proposals["purchase_proposals"] == [{**order, "quantity": 38}]
    with sqlite3.connect(db.DB_PATH) as connection:
        connection.execute(
            "CREATE TRIGGER fail_order BEFORE INSERT ON orders "
            "WHEN NEW.quantity=20 BEGIN SELECT RAISE(ABORT, 'test failure'); END"
        )
    with pytest.raises(sqlite3.IntegrityError):
        db.save_order_batch([order, {**order, "quantity": 20}])
    assert db.get_orders() == []
    saved = db.save_order_batch([order, {**order, "quantity": 12.5}])
    assert [row["quantity"] for row in saved] == [37.6, 12.5]
    assert len({row["id"] for row in saved}) == 2
    pd.testing.assert_frame_equal(db.get_inventory_state(), before)


def test_empty_order_proposals_skip_review():
    assert workflow.review_orders({"purchase_proposals": []}) == {
        "order_approved": False,
        "saved_orders": [],
    }


def test_fractional_deficit_rounded_only_before_order_approval(seeded):
    with sqlite3.connect(db.DB_PATH) as connection:
        connection.execute("UPDATE inventory_state SET current_stock=136.43 WHERE branch='A'")
    graph = workflow.build_inventory_operations_graph(checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "round-order"}}
    paused = graph.invoke({"forecast_period": 1, "target_branch_id": "B"}, config)
    assert paused["__interrupt__"][0].value["transfers"][0]["quantity"] == pytest.approx(16.43)
    paused = graph.invoke(Command(resume="approved"), config)
    assert paused["remaining_deficits"][0]["remaining_deficit_units"] == pytest.approx(83.57)
    assert paused["__interrupt__"][0].value["orders"][0]["quantity"] == 84
    assert db.get_orders() == []
    result = graph.invoke(Command(resume="approved"), config)["result"]
    assert result["remaining_deficits"][0]["remaining_deficit_units"] == pytest.approx(83.57)
    assert result["saved_orders"][0]["quantity"] == db.get_orders()[0]["quantity"] == 84


def test_invalid_order_decision_cannot_save(seeded):
    graph = workflow.build_inventory_operations_graph(checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "invalid-order"}}
    graph.invoke({"forecast_period": 1}, config)
    graph.invoke(Command(resume="rejected"), config)
    with pytest.raises(ValueError, match="approved.*rejected"):
        graph.invoke(Command(resume=True), config)
    assert db.get_orders() == []


@pytest.mark.parametrize("kind", ["orders", "transfers"])
def test_batch_retries_and_concurrent_calls_are_idempotent(seeded, kind):
    function = db.save_order_batch if kind == "orders" else db.execute_transfer_batch
    proposal = [{"branch": "B", "sku": "X", "quantity": 60}] if kind == "orders" else [transfer()]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: function(proposal, batch_id="batch-1"), range(2)))
    assert results[0] == results[1]
    assert function(proposal, batch_id="batch-1") == results[0]
    records = db.get_orders() if kind == "orders" else db.get_transfers()
    assert len(records) == 1
    assert db.get_inventory_state().iloc[0]["current_stock"] == (180 if kind == "orders" else 120)
    with pytest.raises(ValueError, match="different proposal"):
        function([{**proposal[0], "quantity": 1}], batch_id="batch-1")


@pytest.mark.parametrize("kind", ["orders", "transfers"])
def test_node_retry_after_commit_does_not_repeat_writes(seeded, monkeypatch, kind):
    graph = workflow.build_inventory_operations_graph(checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "commit-gap"}}
    graph.invoke({"forecast_period": 1, "target_branch_id": "B"}, config)
    if kind == "orders":
        graph.invoke(Command(resume="rejected"), config)
    name = "save_order_batch" if kind == "orders" else "execute_transfer_batch"
    original = getattr(workflow, name)

    def fail_after_commit(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("Simulated crash after commit")

    monkeypatch.setattr(workflow, name, fail_after_commit)
    with pytest.raises(RuntimeError, match="after commit"):
        graph.invoke(Command(resume="approved"), config)
    monkeypatch.setattr(workflow, name, original)
    result = graph.invoke(None, config)
    records = db.get_orders() if kind == "orders" else db.get_transfers()
    assert len(records) == 1
    assert (
        result["saved_orders" if kind == "orders" else "executed_transfers"][0]["id"]
        == records[0]["id"]
    )


@pytest.mark.parametrize(
    "current,reserved,expected", [(0, 0, 0), (50, 20, 0), (120, 20, 0), (150, 20, 30)]
)
def test_incoming_surplus_capped_before_review(seeded, current, reserved, expected):
    with sqlite3.connect(db.DB_PATH) as connection:
        connection.execute(
            "UPDATE inventory_state SET current_stock=?, reserved_qty=?, incoming_qty=200 "
            "WHERE branch='A'",
            (current, reserved),
        )
    graph = workflow.build_inventory_operations_graph(checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "incoming"}}
    paused = graph.invoke({"forecast_period": 1, "target_branch_id": "B"}, config)
    if expected:
        assert paused["__interrupt__"][0].value["transfers"][0]["quantity"] == expected
        paused = graph.invoke(Command(resume="approved"), config)
        assert db.get_transfers()[0]["quantity"] == expected
    else:
        assert paused["redistribution"]["transfers"] == []
        assert db.get_transfers() == []
    assert paused["__interrupt__"][0].value["type"] == "order_approval"
    assert paused["remaining_deficits"][0]["remaining_deficit_units"] == 100 - expected
