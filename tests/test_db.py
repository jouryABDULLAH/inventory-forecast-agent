"""Persistent demo state is seeded atomically and never overwritten."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
import pytest

from src.service import db


@pytest.fixture
def inventory(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "demo.sqlite3")
    db.init_db()
    return pd.DataFrame(
        [
            ["Riyadh", "X", 100.0, 20.0, 40.0],
            ["Jeddah", "X", 50.0, 0.0, 10.0],
        ],
        columns=["branch", "sku", "current_stock", "reserved_qty", "incoming_qty"],
    )


def test_seed_persists_and_never_overwrites(inventory):
    original = inventory.copy(deep=True)
    db.seed_inventory_if_empty(inventory)
    rows = db.get_inventory_state()
    assert len(rows) == 2
    assert isinstance(rows, pd.DataFrame)
    assert rows.iloc[0]["branch"] == "Jeddah"
    db.init_db()
    changed = inventory.assign(current_stock=999)
    db.seed_inventory_if_empty(changed)
    pd.testing.assert_frame_equal(db.get_inventory_state(), rows)
    assert db.get_transfers() == db.get_orders() == []
    pd.testing.assert_frame_equal(inventory, original)


def test_duplicate_seed_rolls_back(inventory):
    with pytest.raises(sqlite3.IntegrityError):
        db.seed_inventory_if_empty(pd.concat([inventory, inventory]))
    assert db.get_inventory_state().empty


def test_concurrent_seeding_only_inserts_once(inventory):
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(db.seed_inventory_if_empty, [inventory, inventory]))
    assert len(db.get_inventory_state()) == 2


def test_empty_seed_can_be_seeded_later(inventory):
    db.seed_inventory_if_empty(inventory.iloc[:0])
    empty = db.get_inventory_state()
    assert empty.empty
    assert list(empty.columns) == [
        "branch",
        "sku",
        "current_stock",
        "reserved_qty",
        "incoming_qty",
    ]
    db.seed_inventory_if_empty(inventory)
    assert len(db.get_inventory_state()) == 2


def test_agent_inventory_reads_sqlite(inventory, monkeypatch):
    import json

    from src.service import data
    from src.tools import inventory as inventory_tools
    from src.tools import overview, purchasing, sales, stock_balance

    def no_sheet(*args, **kwargs):
        raise AssertionError("Runtime inventory must not read Sheets")

    monkeypatch.setattr(data, "load_inventory", no_sheet)
    db.seed_inventory_if_empty(inventory)
    for module in (inventory_tools, overview, purchasing, sales, stock_balance):
        assert module.load_inventory is db.get_inventory_state
        pd.testing.assert_frame_equal(module.load_inventory(), db.get_inventory_state())
    rows = json.loads(inventory_tools.query_inventory.invoke({"branch_id": "Riyadh"}))
    assert rows[0]["current_stock"] == 100


def test_comparison_ignores_order_dtype_and_extra_columns(inventory, caplog):
    db.seed_inventory_if_empty(inventory)
    sheet = inventory.iloc[::-1].astype({field: int for field in db.INVENTORY_FIELDS[2:]})
    sheet = sheet.assign(product_name="Example", updated_at="ignored")
    result = db.compare_inventory(sheet)
    assert result["matches"]
    assert result["db_checksum"] == result["sheet_checksum"]
    assert result["mismatched_pairs"] == []
    assert not caplog.records


@pytest.mark.parametrize("field", db.INVENTORY_FIELDS[2:])
def test_comparison_logs_changed_and_missing_pairs_without_writes(inventory, field, caplog):
    db.seed_inventory_if_empty(inventory)
    before = db.get_inventory_state()
    sheet = inventory.copy()
    sheet.loc[0, field] += 1
    sheet.loc[1, "branch"] = "New branch"
    result = db.compare_inventory(sheet)
    assert not result["matches"]
    assert result["mismatched_pairs"] == [("Jeddah", "X"), ("New branch", "X"), ("Riyadh", "X")]
    assert "Existing demo state preserved" in caplog.text
    assert "Riyadh" in caplog.text
    pd.testing.assert_frame_equal(before, db.get_inventory_state())


@pytest.fixture
def reset_state(inventory, monkeypatch):
    from src.service import data

    db.seed_inventory_if_empty(inventory)
    db.save_order_batch([{"branch": "Riyadh", "sku": "X", "quantity": 2}], batch_id="order-1")
    db.execute_transfer_batch(
        [{"sku": "X", "from_branch": "Riyadh", "to_branch": "Jeddah", "quantity": 3}],
        batch_id="transfer-1",
    )
    db.save_proposal({
        "branch_scope": "Riyadh", "horizon_days": 14,
        "period_start": "2026-09-01", "period_end": "2026-09-10",
        "transfers": [], "purchase_orders": [],
    })
    with sqlite3.connect(db.DB_PATH) as conn:
        conn.executescript("""
            CREATE TABLE proposal_lines (
                id INTEGER PRIMARY KEY, proposal_id TEXT REFERENCES proposals(id)
            );
            UPDATE proposals SET status='executed';
            INSERT INTO proposal_lines VALUES (1, 'P-0001');
        """)
    monkeypatch.setattr(data, "load_inventory", lambda: inventory)
    return inventory


def test_reset_clears_history_and_loads_sheet_atomically(reset_state):
    result = db.reset_demo()
    assert result == {
        "rows_deleted": {
            "inventory_state": 2,
            "orders": 1,
            "transfers": 1,
            "completed_batches": 2,
            "proposals": 1,
            "proposal_lines": 1,
        },
        "inventory_rows_loaded": 2,
    }
    assert db.compare_inventory(reset_state)["matches"]
    with sqlite3.connect(db.DB_PATH) as conn:
        for table in result["rows_deleted"]:
            if table != "inventory_state":
                assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


@pytest.mark.parametrize("failure", ["load", "duplicate", "delete", "insert"])
def test_reset_failure_preserves_every_table(reset_state, monkeypatch, failure):
    from src.service import data

    if failure == "load":

        def fail():
            raise RuntimeError("Sheet unavailable")

        monkeypatch.setattr(data, "load_inventory", fail)
    elif failure == "duplicate":
        monkeypatch.setattr(data, "load_inventory", lambda: pd.concat([reset_state, reset_state]))
    with sqlite3.connect(db.DB_PATH) as conn:
        if failure in ("delete", "insert"):
            operation = "DELETE ON orders" if failure == "delete" else "INSERT ON inventory_state"
            conn.execute(
                f"CREATE TRIGGER fail_reset BEFORE {operation} "
                "BEGIN SELECT RAISE(ABORT, 'test failure'); END"
            )
        tables = [
            "inventory_state",
            "orders",
            "transfers",
            "completed_batches",
            "proposals",
            "proposal_lines",
        ]
        before = {table: conn.execute(f"SELECT * FROM {table}").fetchall() for table in tables}
    with pytest.raises((RuntimeError, ValueError, sqlite3.IntegrityError)):
        db.reset_demo()
    with sqlite3.connect(db.DB_PATH) as conn:
        assert {
            table: conn.execute(f"SELECT * FROM {table}").fetchall() for table in tables
        } == before


@pytest.mark.parametrize(
    "answer,flag,called",
    [("", False, False), ("n", False, False), ("y", False, True), (None, True, True)],
)
def test_reset_command_confirmation(monkeypatch, capsys, answer, flag, called):
    from unittest.mock import Mock

    from scripts import reset_demo

    monkeypatch.setattr("sys.argv", ["reset_demo", *(["--yes"] if flag else [])])
    prompt = Mock(return_value=answer)
    monkeypatch.setattr("builtins.input", prompt)
    init = Mock()
    reset = Mock(return_value={"rows_deleted": {"orders": 2}, "inventory_rows_loaded": 50})
    monkeypatch.setattr(db, "init_db", init)
    monkeypatch.setattr(db, "reset_demo", reset)
    assert reset_demo.main() == 0
    assert reset.called == init.called == called
    assert prompt.called != flag
    output = capsys.readouterr().out
    assert ("50 rows loaded" if called else "cancelled") in output
