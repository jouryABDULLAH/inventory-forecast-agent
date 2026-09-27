"""Draft persistence is atomic and does not execute inventory operations."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import pytest

from src.service import db


@pytest.fixture
def payload(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "demo.sqlite3")
    db.init_db()
    return {
        "branch_scope": "Riyadh", "horizon_days": 14,
        "period_start": "2026-09-01", "period_end": "2026-09-10",
        "transfers": [{"sku": "X", "from_branch": "Qassim", "to_branch": "Riyadh",
                       "product": "أرز", "quantity": 60}],
        "purchase_orders": [{"sku": "X", "branch": "Riyadh", "quantity": 40}],
    }


def test_draft_metadata_and_exact_payload(payload):
    before = datetime.now(UTC)
    result = db.save_proposal(payload)
    with sqlite3.connect(db.DB_PATH) as connection:
        connection.row_factory = sqlite3.Row
        row = dict(connection.execute("SELECT * FROM proposals").fetchone())
    assert result == {**payload, "proposal_id": "P-0001", "version": 1}
    assert "proposal_id" not in payload
    assert row["id"] == result["proposal_id"]
    assert row["version"] == 1 and row["status"] == "draft"
    assert row["executed_at"] is None
    assert before <= datetime.fromisoformat(row["created_at"]) <= datetime.now(UTC)
    assert json.loads(row["payload"]) == result
    for field in ("branch_scope", "horizon_days", "period_start", "period_end"):
        assert row[field] == payload[field]
    assert db.get_inventory_state().empty
    assert db.get_orders() == db.get_transfers() == []


def test_concurrent_drafts_get_distinct_ids(payload):
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(db.save_proposal, [payload] * 8))
    assert {r["proposal_id"] for r in results} == {f"P-{n:04d}" for n in range(1, 9)}
    assert all(r["version"] == 1 for r in results)


def test_failed_serialization_rolls_back_draft(payload):
    with pytest.raises(ValueError):
        db.save_proposal({**payload, "bad_value": float("nan")})
    with sqlite3.connect(db.DB_PATH) as connection:
        assert connection.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 0


def test_payload_write_failure_rolls_back_draft(payload):
    with sqlite3.connect(db.DB_PATH) as connection:
        connection.execute("CREATE TRIGGER fail BEFORE UPDATE ON proposals "
                           "BEGIN SELECT RAISE(ABORT, 'test failure'); END")
    with pytest.raises(sqlite3.IntegrityError):
        db.save_proposal(payload)
    with sqlite3.connect(db.DB_PATH) as connection:
        assert connection.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 0
