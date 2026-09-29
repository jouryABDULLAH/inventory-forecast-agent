"""Saved proposals require approval and commit inventory and rows atomically."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
import pytest
from workflow_helpers import ScriptedModel
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from src.config import Settings
from src.graph import build_graph
from src.service import db
from src.tools import purchasing
from src.tools.execution import execute_proposal


@pytest.fixture
def draft(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "demo.sqlite3")
    db.init_db()
    inventory = pd.DataFrame([
        ['Riyadh', 'X', 0., 0., 0.], ['Qassim', 'X', 160., 0., 0.],
    ], columns=db.INVENTORY_FIELDS)
    db.seed_inventory_if_empty(inventory)
    transactions = pd.DataFrame(dict(branch=['Riyadh', 'Qassim'], sku=['X', 'X'],
                                     quantity=[100., 100.],
                                     datetime=pd.to_datetime(['2026-09-01'] * 2, utc=True)))
    monkeypatch.setattr(purchasing, 'load_transactions', lambda: transactions)
    return json.loads(purchasing.propose_purchase_request.invoke({'forecast_period': 1}))


def apply(draft, decision='approved'):
    return db.apply_proposal_decision(draft['proposal_id'], decision, approved_payload=draft)


@pytest.mark.parametrize('decision,status,orders,incoming,reserved', [
    ('approved', 'executed', 1, 100, 60),
    ('transfers_only', 'transfers_executed', 0, 60, 60),
    ('rejected', 'rejected', 0, 0, 0),
])
def test_decision_and_repeat(draft, decision, status, orders, incoming, reserved):
    original = db.get_inventory_state().set_index('branch')
    result = apply(draft, decision)
    assert result['status'] == status
    assert result['orders_created'] == orders
    assert len(db.get_orders()) == orders
    stock = db.get_inventory_state().set_index('branch')
    assert stock.loc['Riyadh', 'incoming_qty'] == incoming
    assert stock.loc['Qassim', 'reserved_qty'] == reserved
    pd.testing.assert_series_equal(stock.current_stock, original.current_stock)
    if decision != 'rejected':
        assert db.get_transfers()[0]['status'] == 'pending'
        assert db.get_transfers()[0]['proposal_id'] == draft['proposal_id']
    if orders:
        assert db.get_orders()[0]['status'] == 'in_transit'
    assert apply(draft)['transfers_created'] == 0
    repeat = json.loads(execute_proposal.invoke({'proposal_id': draft['proposal_id']}))
    assert repeat['transfers_created'] == repeat['orders_created'] == 0
    pd.testing.assert_frame_equal(db.get_inventory_state().set_index('branch'), stock)


def test_reproposal_accounts_for_committed_incoming(draft):
    apply(draft)
    next_proposal = json.loads(purchasing.propose_purchase_request.invoke({'forecast_period': 1}))
    assert next_proposal['summary']['shortages_found'] == 0
    assert next_proposal['transfers'] == next_proposal['purchase_orders'] == []


def test_failure_rolls_back_reservations_incoming_and_rows(draft):
    before = db.get_inventory_state()
    with sqlite3.connect(db.DB_PATH) as connection:
        connection.execute("CREATE TRIGGER fail BEFORE INSERT ON orders "
                           "BEGIN SELECT RAISE(ABORT, 'test failure'); END")
    with pytest.raises(sqlite3.IntegrityError):
        apply(draft)
    pd.testing.assert_frame_equal(db.get_inventory_state(), before)
    assert db.get_orders() == db.get_transfers() == []
    assert db.get_proposal(draft['proposal_id'])['status'] == 'draft'


def test_insufficient_donor_and_changed_payload_rejected(draft):
    with pytest.raises(ValueError, match='changed'):
        db.apply_proposal_decision(draft['proposal_id'], 'approved', approved_payload={})
    with sqlite3.connect(db.DB_PATH) as connection:
        connection.execute("UPDATE inventory_state SET reserved_qty=150 WHERE branch='Qassim'")
    with pytest.raises(ValueError, match='Insufficient|insufficient'):
        apply(draft)
    assert db.get_transfers() == []
    assert db.get_proposal(draft['proposal_id'])['status'] == 'draft'


def test_concurrent_execution_applies_once(draft):
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: apply(draft), range(2)))
    assert sum(r['transfers_created'] for r in results) == 1
    assert len(db.get_orders()) == len(db.get_transfers()) == 1


@pytest.mark.parametrize('bad_quantity', [0, -1, 1.5, True, float('inf')])
def test_invalid_saved_quantity_rolls_back(draft, bad_quantity):
    draft['transfers'][0]['quantity'] = bad_quantity
    with sqlite3.connect(db.DB_PATH) as connection:
        connection.execute('UPDATE proposals SET payload=? WHERE id=?',
                           (json.dumps(draft), draft['proposal_id']))
    before = db.get_inventory_state()
    with pytest.raises(ValueError, match='Quantity'):
        apply(draft)
    pd.testing.assert_frame_equal(db.get_inventory_state(), before)
    assert db.get_transfers() == []


@pytest.mark.parametrize('decision', ['approved', 'transfers_only', 'rejected'])
@pytest.mark.parametrize('asynchronous', [False, True])
async def test_real_agent_interrupt_and_resume(draft, decision, asynchronous):
    class Model(ScriptedModel):
        def bind_tools(self, tools, **kwargs):
            return self

    from workflow_helpers import analysis_flow, answer

    model = Model(responses=[*analysis_flow(
        AIMessage(content='', tool_calls=[dict(name='execute_proposal',
            args={'proposal_id': draft['proposal_id']}, id='execute-1')]),
        text='Decision processed.', proposal_id=draft['proposal_id'],
    ), answer('The proposal was rejected.')])  # Used only when execution is not confirmed.
    graph = build_graph(model=model, tools=[execute_proposal],
                        settings=Settings(_env_file=None), checkpointer=InMemorySaver())
    config = {'configurable': {'thread_id': 'approval-test'}}
    inputs = {'messages': [('user', 'Execute proposal')]}
    result = await graph.ainvoke(inputs, config) if asynchronous else graph.invoke(inputs, config)
    review = result['__interrupt__'][0].value
    assert review['transfers'] == draft['transfers']
    assert review['orders'] == draft['purchase_orders']
    assert db.get_orders() == db.get_transfers() == []
    if asynchronous:
        await graph.ainvoke(Command(resume=decision), config)
    else:
        graph.invoke(Command(resume=decision), config)
    expected = {'approved': 'executed', 'transfers_only': 'transfers_executed',
                'rejected': 'rejected'}[decision]
    assert db.get_proposal(draft['proposal_id'])['status'] == expected

def test_dashboard_tracks_approved_proposal(draft):
    from ui.dashboard import build_dashboard

    def dashboard():
        return build_dashboard(purchasing.load_transactions(), db.get_inventory_state(),
                               db.get_proposals(), db.get_orders(), db.get_transfers(),
                               forecast_period=1, branch_id='Riyadh')

    before = dashboard()
    assert before['kpis']['deficits'] == draft['summary']['shortages_found'] == 1
    assert before['kpis']['drafts'] == 1
    apply(draft)
    after = dashboard()
    assert after['kpis']['deficits'] == 0
    assert after['kpis']['drafts'] == 0
    assert after['kpis']['incoming'] == 100
    assert after['rows'][0]['incoming_qty'] == 100
