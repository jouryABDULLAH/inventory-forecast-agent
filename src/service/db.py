"""Local demo state with sheet seeding, comparison, and explicit atomic resets."""

import hashlib
import json
import logging
import math
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

DB_PATH = Path(__file__).resolve().parents[2] / "demo.sqlite3"
INVENTORY_FIELDS = ["branch", "sku", "current_stock", "reserved_qty", "incoming_qty"]
logger = logging.getLogger(__name__)


def _inventory_rows(frame: pd.DataFrame) -> list[tuple]:
    """Canonical ordering and numeric representation for checksums and reset inserts."""
    selected = frame[INVENTORY_FIELDS].copy()
    if selected.isna().any().any() or selected.duplicated(["branch", "sku"]).any():
        raise ValueError("Inventory must have non-null fields and unique branch/SKU pairs.")
    for field in INVENTORY_FIELDS[2:]:
        selected[field] = selected[field].astype(float)
        if not selected[field].map(math.isfinite).all():
            raise ValueError(f"Inventory {field} must contain finite numbers.")
        selected.loc[selected[field].eq(0), field] = 0.0
    return list(selected.sort_values(["branch", "sku"]).itertuples(index=False, name=None))


def compare_inventory(inventory_df: pd.DataFrame) -> dict:
    """Compare sheet stock with runtime stock without modifying either source."""
    stored, sheet = _inventory_rows(get_inventory_state()), _inventory_rows(inventory_df)

    def checksum(rows):
        return hashlib.sha256(json.dumps(rows, ensure_ascii=False).encode("utf-8")).hexdigest()

    db_checksum, sheet_checksum = checksum(stored), checksum(sheet)
    db_rows, sheet_rows = {row[:2]: row[2:] for row in stored}, {row[:2]: row[2:] for row in sheet}
    mismatched = sorted(
        pair
        for pair in db_rows.keys() | sheet_rows.keys()
        if db_rows.get(pair) != sheet_rows.get(pair)
    )
    matches = len(stored) == len(sheet) and db_checksum == sheet_checksum
    if not matches:
        logger.warning(
            "Inventory differs from Sheets: DB rows=%d, sheet rows=%d; "
            "mismatched (branch, sku)=%s. Existing demo state preserved. "
            "Executed transfers may explain differences. To reset: python -m scripts.reset_demo",
            len(stored),
            len(sheet),
            mismatched,
        )
    return {
        "matches": matches,
        "db_rows": len(stored),
        "sheet_rows": len(sheet),
        "db_checksum": db_checksum,
        "sheet_checksum": sheet_checksum,
        "mismatched_pairs": mismatched,
    }


def reset_demo() -> dict:
    """Fetch fresh sheet inventory and atomically replace all mutable demo state.

    Caller owns confirmation. Does not write to Sheets. Existing proposal tables
    and tables referencing the cleared tables are deleted child-first.
    """
    from src.service.data import load_inventory

    rows = _inventory_rows(load_inventory())  # Fetch/validate before any deletion.
    now = datetime.now(UTC).isoformat()
    with closing(sqlite3.connect(DB_PATH)) as connection, connection:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("BEGIN IMMEDIATE")
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }

        def quoted(name):
            return '"' + name.replace('"', '""') + '"'

        parents = {
            table: {
                row[2] for row in connection.execute(f"PRAGMA foreign_key_list({quoted(table)})")
            }
            for table in tables
        }
        targets = tables & {"proposals", "orders", "transfers", "completed_batches"}
        while children := {table for table in tables - targets if parents[table] & targets}:
            targets |= children
        targets.add("inventory_state")
        deleted = {
            table: connection.execute(f"SELECT COUNT(*) FROM {quoted(table)}").fetchone()[0]
            for table in sorted(targets)
        }
        while targets:
            leaves = sorted(
                table
                for table in targets
                if not any(table in parents[other] for other in targets - {table})
            )
            if not leaves:
                raise ValueError("Cannot reset demo tables with cyclic foreign keys.")
            for table in leaves:
                connection.execute(f"DELETE FROM {quoted(table)}")
                targets.remove(table)
        connection.executemany(
            "INSERT INTO inventory_state "
            "(branch, sku, current_stock, reserved_qty, incoming_qty, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [(*row, now) for row in rows],
        )
    return {"rows_deleted": deleted, "inventory_rows_loaded": len(rows)}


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
