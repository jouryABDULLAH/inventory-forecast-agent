"""Local demo state. Google Sheets is only used to seed empty inventory."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

DB_PATH = Path(__file__).resolve().parents[2] / "demo.sqlite3"


def init_db() -> None:
    with closing(sqlite3.connect(DB_PATH)) as connection, connection:
        connection.executescript("""
            CREATE TABLE IF NOT EXISTS inventory_state (
                branch TEXT, sku TEXT, current_stock REAL, reserved_qty REAL,
                incoming_qty REAL, updated_at TEXT, UNIQUE(branch, sku)
            );
            CREATE TABLE IF NOT EXISTS transfers (
                id INTEGER PRIMARY KEY AUTOINCREMENT, sku TEXT,
                from_branch TEXT, to_branch TEXT, quantity REAL, status TEXT,
                created_at TEXT, executed_at TEXT NULL
            );
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT, branch TEXT, sku TEXT,
                quantity REAL, status TEXT, created_at TEXT, approved_at TEXT NULL
            );
        """)


def seed_inventory_if_empty(inventory_df: pd.DataFrame) -> None:
    """Atomically seed once; never replace existing demo inventory."""
    with closing(sqlite3.connect(DB_PATH)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        if connection.execute("SELECT 1 FROM inventory_state LIMIT 1").fetchone():
            return
        now = datetime.now(UTC).isoformat()
        fields = ["branch", "sku", "current_stock", "reserved_qty", "incoming_qty"]
        connection.executemany(
            "INSERT INTO inventory_state VALUES (?, ?, ?, ?, ?, ?)",
            [(*row, now) for row in inventory_df[fields].itertuples(index=False, name=None)],
        )


def _read(query: str) -> list[dict]:
    with closing(sqlite3.connect(DB_PATH)) as connection:
        connection.row_factory = sqlite3.Row
        return [dict(row) for row in connection.execute(query)]


def get_inventory_state() -> pd.DataFrame:
    """Return inventory in branch/SKU order, retaining columns when empty."""
    with closing(sqlite3.connect(DB_PATH)) as connection:
        return pd.read_sql_query(
            "SELECT branch, sku, current_stock, reserved_qty, incoming_qty "
            "FROM inventory_state ORDER BY branch, sku",
            connection,
        )


def get_transfers() -> list[dict]:
    return _read("SELECT * FROM transfers ORDER BY id DESC")


def get_orders() -> list[dict]:
    return _read("SELECT * FROM orders ORDER BY id DESC")
