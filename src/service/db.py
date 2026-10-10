"""Local demo state with sheet seeding, comparison, and explicit atomic resets."""

import hashlib
import json
import logging
import math
import os
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
# DEMO_DB gives a task its own inventory database; a relative path is under the project root.
DB_PATH = ROOT / os.getenv("DEMO_DB", "demo.sqlite3")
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
            CREATE TABLE IF NOT EXISTS proposals (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                id TEXT GENERATED ALWAYS AS ('P-' || printf('%04d', sequence)) STORED UNIQUE,
                version INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'draft'
                    CHECK(status IN ('draft', 'executed', 'transfers_executed', 'rejected')),
                branch_scope TEXT NOT NULL, horizon_days INTEGER NOT NULL,
                period_start TEXT NOT NULL, period_end TEXT NOT NULL,
                payload TEXT NOT NULL, executed_at TEXT
            );
        """)
        for table in ("orders", "transfers"):
            columns = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
            for name in ("proposal_id", "product_name"):
                if name not in columns:
                    connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} TEXT")
            keys = "sku, branch" if table == "orders" else "sku, from_branch, to_branch"
            connection.execute(
                f"CREATE UNIQUE INDEX IF NOT EXISTS {table}_proposal_lines "
                f"ON {table} (proposal_id, {keys})"
            )


def save_proposal(payload: dict) -> dict:
    """Save a new draft and return the same payload with its readable ID and version."""
    with closing(sqlite3.connect(DB_PATH)) as connection, connection:
        cursor = connection.execute(
            "INSERT INTO proposals "
            "(created_at, branch_scope, horizon_days, period_start, period_end, payload) "
            "VALUES (?, ?, ?, ?, ?, '{}')",
            (datetime.now(UTC).isoformat(), payload["branch_scope"], payload["horizon_days"],
             payload["period_start"], payload["period_end"]),
        )
        proposal_id, version = connection.execute(
            "SELECT id, version FROM proposals WHERE sequence=?", (cursor.lastrowid,)
        ).fetchone()
        result = {**payload, "proposal_id": proposal_id, "version": version}
        connection.execute(
            "UPDATE proposals SET payload=? WHERE id=?",
            (json.dumps(result, ensure_ascii=False, allow_nan=False), proposal_id),
        )
    return result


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


def get_proposals() -> list[dict]:
    rows = _read("SELECT * FROM proposals ORDER BY sequence DESC")
    for row in rows:
        row["payload"] = json.loads(row["payload"])
    return rows


def get_proposal(proposal_id: str) -> dict:
    with closing(sqlite3.connect(DB_PATH)) as connection:
        connection.row_factory = sqlite3.Row
        row = connection.execute("SELECT * FROM proposals WHERE id=?", (proposal_id,)).fetchone()
    if row is None:
        raise ValueError(f"Proposal {proposal_id} was not found.")
    return {**dict(row), "payload": json.loads(row["payload"])}


def apply_proposal_decision(proposal_id: str, decision: str, *, approved_payload: dict) -> dict:
    """Apply a resumed human decision once, using saved lines in one transaction."""
    with closing(sqlite3.connect(DB_PATH)) as connection, connection: 
        connection.row_factory = sqlite3.Row
        connection.execute("BEGIN IMMEDIATE")
        proposal = connection.execute(
            "SELECT * FROM proposals WHERE id=?", (proposal_id,)
        ).fetchone()

        if proposal is None:
            raise ValueError(f"Proposal {proposal_id} was not found.")
        
        result = dict(proposal_id=proposal_id, transfers_created=0, orders_created=0,
                      status=proposal["status"])
        
        if proposal["status"] != "draft":
            return {**result, "message": "Proposal already executed/rejected; no changes made."}
        
        payload = json.loads(proposal["payload"])

        if payload != approved_payload:
            raise ValueError("Proposal changed after review. Review it again before execution.")
        if decision not in ("approved", "transfers_only", "rejected"):
            raise ValueError("Invalid approval decision.")
        if decision == "rejected":
            connection.execute("UPDATE proposals SET status='rejected' WHERE id=?", (proposal_id,))
            return {**result, "status": "rejected"}
        
        transfers = payload["transfers"]
        orders = [] if decision == "transfers_only" else payload["purchase_orders"]

        if decision == "transfers_only" and not transfers:
            raise ValueError("Proposal has no transfers to approve.")
        
        now = datetime.now(UTC).isoformat()

        def quantity(row):
            value = row["quantity"]
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) or value <= 0 or not float(value).is_integer()):
                raise ValueError("Quantity must be a positive whole number.")
            return value

        def add_incoming(branch, sku, amount):
            updated = connection.execute(
                "UPDATE inventory_state SET incoming_qty=incoming_qty+?, updated_at=? "
                "WHERE branch=? AND sku=?", (amount, now, branch, sku),
            )
            if updated.rowcount != 1:
                raise ValueError(f"Inventory record missing: {branch}, {sku}.")

        for row in transfers:
            amount = quantity(row)
            if row["from_branch"] == row["to_branch"]:
                raise ValueError("Transfer source and destination must differ.")
            reserved = connection.execute(
                "UPDATE inventory_state SET reserved_qty=reserved_qty+?, updated_at=? "
                "WHERE branch=? AND sku=? AND current_stock-reserved_qty>=?",
                (amount, now, row["from_branch"], row["sku"], amount),
            )
            if reserved.rowcount != 1:
                raise ValueError(
                    "Donor missing or insufficient available stock; prepare a new proposal."
                )
            add_incoming(row["to_branch"], row["sku"], amount)
            connection.execute(
                "INSERT INTO transfers "
                "(proposal_id, sku, product_name, from_branch, to_branch, "
                "quantity, status, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)",
                (proposal_id, row["sku"], row.get("product"), row["from_branch"],
                 row["to_branch"], amount, now),
            )
        for row in orders:
            amount = quantity(row)
            add_incoming(row["branch"], row["sku"], amount)
            connection.execute(
                "INSERT INTO orders "
                "(proposal_id, branch, sku, product_name, quantity, "
                "status, created_at, approved_at) "
                "VALUES (?, ?, ?, ?, ?, 'in_transit', ?, ?)",
                (proposal_id, row["branch"], row["sku"], row.get("product"), amount, now, now),
            )
        status = "transfers_executed" if decision == "transfers_only" else "executed"
        connection.execute(
            "UPDATE proposals SET status=?, executed_at=? WHERE id=?", (status, now, proposal_id)
        )
        return {**result, "status": status, "transfers_created": len(transfers),
                "orders_created": len(orders)}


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
