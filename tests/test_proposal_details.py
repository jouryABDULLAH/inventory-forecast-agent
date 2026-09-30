"""Read saved proposals without recalculation or database changes."""

import json
import sqlite3

import pytest
from langchain_core.tools import ToolException

from src.service import db
from src.tools.purchasing import get_proposal_details


@pytest.fixture(autouse=True)
def database(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "demo.sqlite3")
    db.init_db()


def save(quantities, horizon=14):
    return db.save_proposal({
        "branch_scope": "Dammam", "horizon_days": horizon,
        "period_start": "2026-09-01", "period_end": "2026-09-10",
        "summary": {"need_purchase": len(quantities)},
        "transfers": [{"sku": "rice", "from_branch": "Madinah", "to_branch": "Dammam",
                       "quantity": 4, "source_reason": "فائض متاح: 63 وحدة"}],
        "purchase_orders": [
            {"sku": sku, "product": sku, "branch": "Dammam", "quantity": quantity,
             "basis": {"expected_demand": quantity, "available": 0,
                       "incoming": 0, "received_by_transfer": 0}, "basis_text": "Saved basis"}
            for sku, quantity in quantities.items()
        ],
    })


def read(proposal_id):
    return json.loads(get_proposal_details.invoke({"proposal_id": proposal_id}))


def snapshot():
    with sqlite3.connect(db.DB_PATH) as connection:
        return list(connection.iterdump())


def test_exact_saved_payload_metadata_and_legacy_total_are_read_only():
    saved = save({"milk": 125, "water": 73, "dates": 14})
    before = snapshot()
    record = db.get_proposal(saved["proposal_id"])
    result = read(saved["proposal_id"])
    for key, value in saved.items():
        if key != "summary":
            assert result[key] == value
    assert result["summary"] == {"need_purchase": 3, "total_purchase_units": 212}
    assert result["status"] == "draft"
    assert result["created_at"] == record["created_at"]
    assert result["executed_at"] is None
    assert snapshot() == before


def test_two_proposals_do_not_mix_ids_lines_or_horizons():
    original = save({"milk": 125, "water": 73})
    newer = save({"milk": 396}, horizon=21)
    first, second = read(original["proposal_id"]), read(newer["proposal_id"])
    assert first["proposal_id"] != second["proposal_id"]
    assert [row["sku"] for row in first["purchase_orders"]] == ["milk", "water"]
    assert [row["sku"] for row in second["purchase_orders"]] == ["milk"]
    assert (first["horizon_days"], second["horizon_days"]) == (14, 21)
    assert (first["summary"]["total_purchase_units"],
            second["summary"]["total_purchase_units"]) == (198, 396)


def test_empty_purchases_total_zero_and_current_rejected_status():
    saved = save({})
    db.apply_proposal_decision(saved["proposal_id"], "rejected", approved_payload=saved)
    before = snapshot()
    result = read(saved["proposal_id"])
    assert result["status"] == "rejected"
    assert result["summary"]["total_purchase_units"] == 0
    assert result["transfers"] == saved["transfers"]
    assert snapshot() == before


def test_unknown_id_errors_without_substituting_latest():
    save({"milk": 125})
    before = snapshot()
    with pytest.raises(ToolException, match="was not found"):
        read("P-9999")
    assert snapshot() == before


def test_registered_for_analysis_and_general_registry():
    from src.agents.analysis import ANALYSIS_TOOLS
    from src.tools import get_tools

    assert get_proposal_details in ANALYSIS_TOOLS
    assert get_proposal_details in get_tools()
