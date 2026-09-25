"""Local demo state. Google Sheets is only used to seed empty inventory."""

import json
import math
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
            CREATE TABLE IF NOT EXISTS completed_batches (
                kind TEXT NOT NULL, batch_id TEXT NOT NULL,
                payload TEXT NOT NULL, result TEXT NOT NULL,
                PRIMARY KEY(kind, batch_id)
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


def _previous_batch(connection, kind, batch_id, payload):
    if batch_id is None:
        return None
    row = connection.execute(
        "SELECT payload, result FROM completed_batches WHERE kind=? AND batch_id=?",
        (kind, batch_id),
    ).fetchone()
    if row is not None:
        if row["payload"] != payload:
            raise ValueError("Batch ID already used with a different proposal.")
        return json.loads(row["result"])
    return None


def _complete_batch(connection, kind, batch_id, payload, result):
    if batch_id is not None:
        connection.execute(
            "INSERT INTO completed_batches VALUES (?, ?, ?, ?)",
            (kind, batch_id, payload, json.dumps(result, ensure_ascii=False)),
        )


def save_order_batch(orders: list[dict], *, batch_id: str | None = None) -> list[dict]:
    """Persist approved proposals atomically without changing inventory."""
    with closing(sqlite3.connect(DB_PATH)) as connection, connection:
        connection.row_factory = sqlite3.Row
        connection.execute("BEGIN IMMEDIATE")
        payload = json.dumps(orders, sort_keys=True, ensure_ascii=False)
        previous = _previous_batch(connection, "orders", batch_id, payload)
        if previous is not None:
            return previous
        now = datetime.now(UTC).isoformat()
        saved = []
        for order in orders:
            quantity = order["quantity"]
            if (
                isinstance(quantity, bool)
                or not isinstance(quantity, (int, float))
                or (not math.isfinite(quantity) or quantity <= 0)
            ):
                raise ValueError("Order quantity must be a positive finite number.")
            cursor = connection.execute(
                "INSERT INTO orders (branch, sku, quantity, status, created_at, approved_at) "
                "VALUES (?, ?, ?, 'approved', ?, ?)",
                (order["branch"], order["sku"], quantity, now, now),
            )
            row = dict(
                connection.execute(
                    "SELECT * FROM orders WHERE id=?", (cursor.lastrowid,)
                ).fetchone()
            )
            row["product_name"] = order.get("product_name")
            saved.append(row)
        _complete_batch(connection, "orders", batch_id, payload, saved)
        return saved


def execute_transfer_batch(transfers: list[dict], *, batch_id: str | None = None) -> list[dict]:
    """Validate and execute a batch atomically against currently available stock."""
    if not transfers:
        return []
    with closing(sqlite3.connect(DB_PATH)) as connection, connection:
        connection.row_factory = sqlite3.Row
        connection.execute("BEGIN IMMEDIATE")
        payload = json.dumps(transfers, sort_keys=True, ensure_ascii=False)
        previous = _previous_batch(connection, "transfers", batch_id, payload)
        if previous is not None:
            return previous
        stock = {
            (row["branch"], row["sku"]): dict(row)
            for row in connection.execute("SELECT * FROM inventory_state")
        }
        # Validate the entire batch, including cumulative donor usage, before writes.
        for transfer in transfers:
            quantity = transfer["quantity"]
            if (
                isinstance(quantity, bool)
                or not isinstance(quantity, (int, float))
                or (not math.isfinite(quantity) or quantity <= 0)
            ):
                raise ValueError("Transfer quantity must be a positive finite number.")
            source = (transfer["from_branch"], transfer["sku"])
            destination = (transfer["to_branch"], transfer["sku"])
            if source == destination:
                raise ValueError("Transfer source and destination must differ.")
            if source not in stock or destination not in stock:
                raise ValueError("Transfer source and destination inventory rows must exist.")
            if stock[source]["current_stock"] - stock[source]["reserved_qty"] < quantity:
                raise ValueError(f"Insufficient available inventory for {source}.")
            stock[source]["current_stock"] -= quantity
            stock[destination]["current_stock"] += quantity
        now = datetime.now(UTC).isoformat()
        executed = []
        for transfer in transfers:
            for branch, delta in (
                (transfer["from_branch"], -transfer["quantity"]),
                (transfer["to_branch"], transfer["quantity"]),
            ):
                connection.execute(
                    "UPDATE inventory_state SET current_stock=current_stock+?, updated_at=? "
                    "WHERE branch=? AND sku=?",
                    (delta, now, branch, transfer["sku"]),
                )
            cursor = connection.execute(
                "INSERT INTO transfers (sku, from_branch, to_branch, quantity, status, "
                "created_at, executed_at) VALUES (?, ?, ?, ?, 'executed', ?, ?)",
                (
                    transfer["sku"],
                    transfer["from_branch"],
                    transfer["to_branch"],
                    transfer["quantity"],
                    now,
                    now,
                ),
            )
            row = dict(
                connection.execute(
                    "SELECT * FROM transfers WHERE id=?", (cursor.lastrowid,)
                ).fetchone()
            )
            row["product_name"] = transfer.get("product_name")
            executed.append(row)
        _complete_batch(connection, "transfers", batch_id, payload, executed)
        return executed
