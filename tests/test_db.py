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
