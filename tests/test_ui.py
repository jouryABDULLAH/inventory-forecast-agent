from workflow_helpers import planning, analysis_flow
"""API behavior without provider calls or trace export."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from ui import app as ui


def test_editable_email_approval_api(client, monkeypatch):
    from langchain_core.messages import AIMessage
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.graph import END, START, MessagesState, StateGraph
    from src.tools.email import send_email

    deliveries = []

    def send(**fields):
        deliveries.append(fields)
        return {"status": "sent", "recipient_email": fields["recipient_email"], "message_id": "m1"}

    monkeypatch.setattr("src.tools.email.gmail.send_email", send)

    def email_node(state):
        output = send_email.invoke({"recipient_email": "old@example.com", "subject": "Old", "content": "Old"})
        return {"messages": [AIMessage(content=output)]}

    builder = StateGraph(MessagesState)
    builder.add_node("email", email_node)
    builder.add_edge(START, "email")
    builder.add_edge("email", END)
    monkeypatch.setattr(ui, "get_agent", lambda: builder.compile(checkpointer=saver))
    saver = InMemorySaver()
    review = client.post("/api/chat", json={"prompt": "Email results"}).json()
    assert review["interrupt"]["kind"] == "email"
    assert deliveries == []
    args = {"session_id": review["session_id"], "interrupt_id": review["interrupt_id"], "decision": "approved"}
    assert client.post("/api/chat", json=args).status_code == 422
    args["email"] = {"recipient_email": "new@example.com", "subject": "New", "content": "New body"}
    response = client.post("/api/chat", json=args)
    assert response.status_code == 200
    assert deliveries == [args["email"]]
    assert client.post("/api/chat", json=args).status_code == 409


@pytest.mark.parametrize("tag", ["<br>", "<br/>", "<br />", "<BR>"])
def test_break_tags_render_inside_markdown_tables(tag):
    html = ui.MARKDOWN.render(f"| Details |\n|---|\n| First{tag}Second |")
    assert "<table>" in html
    assert "First<br" in html and "Second" in html
    assert "&lt;br" not in html.lower()


def test_break_support_keeps_other_html_and_code_safe():
    html = ui.MARKDOWN.render('`<br>`\n\n<script>alert(1)</script> <br onclick="alert(1)">')
    assert "<code>&lt;br&gt;</code>" in html
    assert "<script>" not in html
    assert '<br onclick=' not in html
    assert '&lt;script&gt;' in html


@pytest.fixture
def client(monkeypatch, tmp_path):
    import pandas as pd

    monkeypatch.setattr(ui.db, "DB_PATH", tmp_path / "demo.sqlite3")
    monkeypatch.setattr(
        ui,
        "load_inventory",
        lambda: pd.DataFrame(
            [["Riyadh", "X", 100.0, 20.0, 40.0]],
            columns=["branch", "sku", "current_stock", "reserved_qty", "incoming_qty"],
        ),
    )

    class Agent:
        history = {}

        def invoke(self, state, config):
            thread = config["configurable"]["thread_id"]
            self.history.setdefault(thread, []).extend(
                [*state["messages"], SimpleNamespace(type="ai", text="**Ready**\n\n- Stock")]
            )
            return {"messages": self.history[thread]}

    agent = Agent()

    monkeypatch.setattr(ui, "get_agent", lambda: agent)
    monkeypatch.setattr(ui, "TRACER_PROVIDER", None)
    ui.SESSIONS.clear()
    with TestClient(ui.app) as client:
        yield client
    ui.SESSIONS.clear()


def test_chat_history_markdown_and_reset(client):
    assert client.get("/").status_code == 200
    first = client.post("/api/chat", json={"prompt": "hello"}).json()
    assert "<strong>Ready</strong>" in first["reply_html"]
    assert "<li>Stock</li>" in first["reply_html"]
    session_id = first["session_id"]
    assert (
        client.post("/api/chat", json={"prompt": "next", "session_id": session_id}).status_code
        == 200
    )
    assert len(ui.get_agent().history[session_id]) == 4
    assert (
        client.post("/api/chat", json={"reset": True, "session_id": session_id}).status_code == 200
    )
    assert session_id not in ui.SESSIONS


def test_dashboard_reads_seeded_state_without_fake_records(client):
    data = client.get("/api/dashboard").json()
    assert data["total_branches"] == data["total_inventory_records"] == 1
    assert data["total_orders"] == data["transfers_count"] == 0
    assert data["orders"] == data["transfers"] == []
    assert data["inventory"][0]["current_stock"] == 100


def test_proposals_view_returns_saved_details_newest_first(client):
    assert client.get('/api/proposals').json() == []
    payload = dict(branch_scope='Riyadh', horizon_days=14, period_start='2026-09-01',
                   period_end='2026-09-10', transfers=[], purchase_orders=[])
    first = ui.db.save_proposal(payload)
    second = ui.db.save_proposal(payload)
    rows = client.get('/api/proposals').json()
    assert [row['id'] for row in rows] == [second['proposal_id'], first['proposal_id']]
    assert rows[0]['payload'] == second
    assert rows[0]['version'] == 1 and rows[0]['status'] == 'draft'
    assert client.get('/api/orders').json() == []


def test_transfers_endpoint_returns_saved_rows(client, monkeypatch):
    assert client.get('/api/transfers').json() == []
    rows = [dict(id=1, proposal_id='P-0001', product_name='Rice', sku='X',
                 from_branch='Riyadh', to_branch='Qassim', quantity=10, status='pending')]
    monkeypatch.setattr(ui.db, 'get_transfers', lambda: rows)
    assert client.get('/api/transfers').json() == rows


@pytest.mark.parametrize('decision', ['approved', 'transfers_only', 'rejected'])
def test_proposal_approval_api_round_trip(client, monkeypatch, decision):
    import sqlite3

    from workflow_helpers import ScriptedModel, answer
    from langchain_core.messages import AIMessage
    from langgraph.checkpoint.memory import InMemorySaver

    from src.config import Settings
    from src.graph import build_graph
    from src.tools.execution import execute_proposal

    with sqlite3.connect(ui.db.DB_PATH) as connection:
        connection.execute("INSERT INTO inventory_state VALUES ('Qassim','X',0,0,0,'now')")
    saved = ui.db.save_proposal(dict(
        branch_scope='Qassim', horizon_days=14, period_start='2026-09-01',
        period_end='2026-09-10',
        transfers=[dict(sku='X', product='Rice', from_branch='Riyadh',
                        to_branch='Qassim', quantity=10)],
        purchase_orders=[dict(branch='Qassim', sku='X', product='Rice', quantity=20)],
    ))

    class Model(ScriptedModel):
        def bind_tools(self, tools, **kwargs):
            return self

    graph = build_graph(model=Model(responses=[*analysis_flow(
        AIMessage(content='', tool_calls=[dict(name='execute_proposal',
            args={'proposal_id': saved['proposal_id']}, id='execute')]),
        text='Decision processed.', proposal_id=saved['proposal_id'],
    ), answer('The proposal was rejected.')]), tools=[execute_proposal], settings=Settings(_env_file=None),
        checkpointer=InMemorySaver())
    monkeypatch.setattr(ui, 'get_agent', lambda: graph)
    response = client.post('/api/chat', json={'prompt': 'Execute', 'stream': True})
    review = json.loads(response.text.splitlines()[-1])['data']
    assert review['interrupt']['transfers'] == saved['transfers']
    assert review['interrupt']['orders'] == saved['purchase_orders']
    assert ui.db.get_transfers() == ui.db.get_orders() == []
    args = dict(session_id=review['session_id'], interrupt_id=review['interrupt_id'],
                decision=decision)
    resumed = client.post('/api/chat', json=args)
    assert resumed.status_code == 200
    assert 'interrupt' not in resumed.json()
    assert ui.db.get_proposal(saved['proposal_id'])['status'] == {
        'approved': 'executed', 'transfers_only': 'transfers_executed', 'rejected': 'rejected',
    }[decision]
    assert client.post('/api/chat', json=args).status_code == 409
    page = client.get("/").text
    assert 'id="dashboard-tab"' in page
    assert "Example row - not saved." in page


def test_restart_warns_when_sheet_unavailable_and_preserves_inventory(client, monkeypatch, caplog):
    def no_sheet():
        raise RuntimeError("Sheet unavailable")

    monkeypatch.setattr(ui, "load_inventory", no_sheet)
    with TestClient(ui.app) as restarted:
        assert restarted.get("/api/dashboard").json()["inventory"][0]["current_stock"] == 100
    assert "comparison with Sheets failed" in caplog.text


def test_restart_compares_sheet_without_overwriting_inventory(client, monkeypatch, caplog):
    sheet = ui.db.get_inventory_state().assign(current_stock=999)
    monkeypatch.setattr(ui, "load_inventory", lambda: sheet)
    with TestClient(ui.app) as restarted:
        assert restarted.get("/api/dashboard").json()["inventory"][0]["current_stock"] == 100
    assert "Inventory differs from Sheets" in caplog.text
    assert "Riyadh" in caplog.text


@pytest.mark.parametrize("prompt", ["", "  ", "x" * 4001, None])
def test_invalid_prompt(client, prompt):
    assert client.post("/api/chat", json={"prompt": prompt}).status_code == 422


def test_markdown_disables_active_html():
    html = ui.MARKDOWN.render("<script>alert(1)</script>\n\n[x](javascript:alert(1))")
    assert "<script>" not in html
    assert 'href="javascript:' not in html
    assert "<table>" in ui.MARKDOWN.render("| A | B |\n|---|---|\n| 1 | 2 |")


def test_error_is_logged_and_session_unlocked(client, monkeypatch, caplog):
    def fail():
        raise RuntimeError("Internal provider detail")

    monkeypatch.setattr(ui, "get_agent", fail)
    response = client.post("/api/chat", json={"prompt": "hello"})
    assert response.status_code == 500
    assert "Internal provider detail" not in response.text
    assert "Chat request failed" in caplog.text
    assert all(not session["busy"] for session in ui.SESSIONS.values())


def test_separate_chats_do_not_wait_for_each_other(client, monkeypatch):
    entered, release = Event(), Event()

    class Agent:
        def invoke(self, state, config):
            if state["messages"][-1][1] == "slow":
                entered.set()
                assert release.wait(5)
            return {"messages": [SimpleNamespace(text="Done")]}

    monkeypatch.setattr(ui, "get_agent", lambda: Agent())
    with ThreadPoolExecutor() as pool:
        slow = pool.submit(client.post, "/api/chat", json={"prompt": "slow"})
        try:
            assert entered.wait(3)
            fast = pool.submit(client.post, "/api/chat", json={"prompt": "fast"})
            assert fast.result(timeout=3).status_code == 200
        finally:
            release.set()
        assert slow.result(timeout=3).status_code == 200


@pytest.mark.parametrize("stream", [False, True])
def test_approval_sequence_and_retry(client, monkeypatch, stream):
    from langchain_core.messages import AIMessage
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.graph import END, START, MessagesState, StateGraph
    from langgraph.types import interrupt

    calls = []

    def transfer_review(state):
        calls.append(interrupt({"message": "Review transfers", "transfers": []}))

    def flaky_execution(state):
        if len(calls) == 1:
            calls.append("failed")
            raise ValueError("Temporary execution error")

    def order_review(state):
        interrupt({"message": "Review orders", "orders": []})
        return {"messages": [AIMessage(content="Completed.")]}

    builder = StateGraph(MessagesState)
    for name, node in [
        ("transfers", transfer_review),
        ("execute", flaky_execution),
        ("orders", order_review),
    ]:
        builder.add_node(name, node)
    for source, target in [
        (START, "transfers"),
        ("transfers", "execute"),
        ("execute", "orders"),
        ("orders", END),
    ]:
        builder.add_edge(source, target)
    graph = builder.compile(checkpointer=InMemorySaver())
    monkeypatch.setattr(ui, "get_agent", lambda: graph)

    def unpack(response):
        if not stream:
            return response.json()
        events = [json.loads(line) for line in response.text.splitlines()]
        return events[-1]["data"]

    first = unpack(client.post("/api/chat", json={"prompt": "Run operations", "stream": stream}))
    decision = {
        "session_id": first["session_id"],
        "interrupt_id": first["interrupt_id"],
        "decision": "approved",
        "stream": stream,
    }
    assert (
        client.post(
            "/api/chat", json={"prompt": "Another", "session_id": first["session_id"]}
        ).status_code
        == 409
    )
    failed = client.post("/api/chat", json=decision)
    if stream:
        assert json.loads(failed.text.splitlines()[-1])["type"] == "error"
    else:
        assert failed.status_code == 500
    second = unpack(client.post("/api/chat", json=decision))
    assert second["interrupt"]["message"] == "Review orders"
    assert second["interrupt_id"] != first["interrupt_id"]
    assert client.post("/api/chat", json=decision).status_code == 409
    decision.update(interrupt_id=second["interrupt_id"], decision="rejected")
    assert unpack(client.post("/api/chat", json=decision))["reply"] == "Completed."
    assert client.post("/api/chat", json=decision).status_code == 409
    assert calls == ["approved", "failed"]


def test_invalid_approval_and_orders_endpoint(client):
    assert client.post("/api/chat", json={"decision": "approved"}).status_code == 422
    assert client.post("/api/chat", json={"reset": True, "prompt": "hi"}).status_code == 422
    assert client.get("/api/orders").json() == []
    ui.db.save_order_batch([{"branch": "Riyadh", "sku": "X", "quantity": 3}])
    assert client.get("/api/orders").json()[0]["quantity"] == 3


@pytest.mark.parametrize("tool_name", ["propose_purchase_request", "query_inventory"])
def test_tool_progress_streams_through_nested_agent(client, monkeypatch, tool_name):
    import pandas as pd
    from workflow_helpers import ScriptedModel
    from langchain_core.messages import AIMessage
    from langgraph.checkpoint.memory import InMemorySaver

    from src.config import Settings
    from src.graph import build_graph
    from src.tools import inventory, purchasing

    class Model(ScriptedModel):
        def bind_tools(self, tools, **kwargs):
            return self

    tx = pd.DataFrame(
        {
            "branch": ["Riyadh"],
            "sku": ["X"],
            "quantity": [100.0],
            "datetime": pd.to_datetime(["2026-09-01"], utc=True),
        }
    )
    monkeypatch.setattr(purchasing, "load_transactions", lambda: tx)
    tool = (
        purchasing.propose_purchase_request
        if tool_name == "propose_purchase_request"
        else inventory.query_inventory
    )
    args = (
        {"forecast_period": 1}
        if tool_name == "propose_purchase_request"
        else {"branch_id": "Riyadh"}
    )
    graph = build_graph(
        model=Model(
            responses=analysis_flow(
                AIMessage(content="", tool_calls=[{"name": tool_name, "args": args, "id": "p1"}]),
                text="**Proposal ready**",
            )
        ),
        tools=[tool],
        settings=Settings(_env_file=None),
        checkpointer=InMemorySaver(),
    )
    monkeypatch.setattr(ui, "get_agent", lambda: graph)
    response = client.post("/api/chat", json={"prompt": "Propose purchases", "stream": True})
    assert response.headers["content-type"].startswith("application/x-ndjson")
    events = [json.loads(line) for line in response.text.splitlines()]
    count = 8 if tool_name == "propose_purchase_request" else 1
    workflow = [event["data"] for event in events if event["type"] == "workflow"]
    assert [event["node"] for event in workflow if event["status"] == "running"] == [
        "chatting", "decompose", "compare", "route", "analysis", "route"]
    # Requirement change: finished node events also carry a trace headline, facts and the
    # state the node wrote; running events stay minimal.
    assert all(set(event) == {"id", "node", "status"}
               for event in workflow if event["status"] == "running")
    finished = [event for event in workflow if event["status"] != "running"]
    assert all(set(event) == {"id", "node", "status", "headline", "facts", "changes"}
               for event in finished)
    decompose = next(event for event in finished if event["node"] == "decompose")
    assert decompose["headline"] == "1 step"
    assert decompose["changes"]["instructions"] == ["s1 · Perform analysis work"]
    analysis = next(event for event in finished if event["node"] == "analysis")
    assert analysis["changes"]["step_results"] == ["s1 · completed"]
    assert analysis["headline"] == "completed"
    events = [event for event in events if event["type"] != "workflow"]
    assert [event["type"] for event in events] == ["session", *(["progress"] * count), "result"]
    if count == 8:
        assert [event["data"][0] for event in events[1:8]] == list("1234567")
        assert events[8]["data"] == "جار حفظ المقترح ..."
    else:
        assert events[1]["data"] == "جارٍ جلب بيانات المخزون…"
    assert events[-1]["data"]["reply_html"] == "<p><strong>Proposal ready</strong></p>\n"
    # The turn's state snapshot is compact and never carries email content or tool outputs.
    state = events[-1]["data"]["trace_state"]
    assert state["step_results"] == ["s1 · completed"] and state["pending_email"] == "none"
    assert "result_history" not in state and "messages" not in state
    assert not ui.SESSIONS[events[0]["data"]["session_id"]]["busy"]

def test_dashboard_analysis_api(client, monkeypatch):
    import pandas as pd
    from src.service import data
    calls = []
    def transactions():
        calls.append(True)
        return pd.DataFrame({'datetime':pd.to_datetime(['2026-09-01'],utc=True),
                             'branch':['Riyadh'],'sku':['X'],'quantity':[10.]})
    monkeypatch.setattr(data,'load_transactions',transactions)
    response=client.get('/api/dashboard/analysis')
    assert response.status_code==200
    assert len(calls)==1
    assert response.json()['kpis']['deficits']==1
    assert client.get('/api/dashboard/analysis?end_date=2026-09-20').status_code==422
    assert client.get('/dashboard.js').status_code==200


@pytest.mark.parametrize("stream", [False, True])
def test_turn_messages_are_one_bubble_shown_once(client, monkeypatch, stream):
    from langchain_core.messages import AIMessage
    from langchain_core.tools import tool
    from langgraph.checkpoint.memory import InMemorySaver
    from workflow_helpers import ScriptedModel, answer, call, intake, reply, report, route

    from src.config import Settings
    from src.graph import build_graph

    @tool
    def send_email(recipient_email: str) -> str:
        """Send a controlled test email."""
        return json.dumps({"status": "sent", "recipient_email": recipient_email,
                           "message_id": "m1"})

    summary = "## مقترح تزويد\n\n| الصنف | الكمية |\n|---|---|\n| X | 110 |"
    graph = build_graph(
        model=ScriptedModel(responses=[
            intake(True, "user@example.com"), *planning('analysis', 'email'), AIMessage(content=summary),
            report(),  call("send_email", recipient_email="user@example.com"),
             answer("Sent."), reply("Hello"),
        ]),
        tools=[send_email],
        settings=Settings(_env_file=None),
        checkpointer=InMemorySaver(),
    )
    monkeypatch.setattr(ui, "get_agent", lambda: graph)

    def unpack(response):
        if not stream:
            return response.json()
        return [json.loads(line) for line in response.text.splitlines()][-1]["data"]

    first = unpack(client.post("/api/chat", json={"prompt": "Propose", "stream": stream}))
    assert first["reply"] == summary + "\n\nSent."
    assert first["reply_html"] == ui.MARKDOWN.render(summary + "\n\nSent.")
    assert first["reply_html"].count("<table>") == 1
    assert "analysis_result" not in first and "analysis_html" not in first
    followup = unpack(client.post(
        "/api/chat",
        json={"prompt": "Hi", "session_id": first["session_id"], "stream": stream},
    ))
    assert followup["reply"] == "Hello"
    assert "<table>" not in followup["reply_html"]


def test_clarification_is_shown_once_as_chattings_reply(client, monkeypatch):
    from langchain_core.messages import AIMessage
    from langgraph.checkpoint.memory import InMemorySaver
    from workflow_helpers import ScriptedModel, answer, intake, report, route

    from src.config import Settings
    from src.graph import build_graph

    graph = build_graph(
        model=ScriptedModel(responses=[
            intake(), *planning('analysis'), AIMessage(content="How many days?"),
            report(status="needs_input", question="How many days?"),
            answer("How many days should it cover?"),
        ]),
        tools=[],
        settings=Settings(_env_file=None),
        checkpointer=InMemorySaver(),
    )
    monkeypatch.setattr(ui, "get_agent", lambda: graph)
    data = client.post("/api/chat", json={"prompt": "Propose"}).json()
    assert data["reply"] == "How many days should it cover?"


@pytest.mark.parametrize("stream", [False, True])
def test_saved_email_preview_send_and_stale_actions(client, monkeypatch, stream):
    from langgraph.checkpoint.memory import InMemorySaver
    from src.config import Settings
    from src.graph import build_graph
    from src.tools.email import draft_email, send_saved_email
    from workflow_helpers import ScriptedModel, answer, call, intake, steps

    sent = []
    def deliver(**fields):
        sent.append(fields)
        return {"status": "sent", "recipient_email": fields["recipient_email"], "message_id": "m1"}
    monkeypatch.setattr("src.tools.email.gmail.send_email", deliver)
    model = ScriptedModel(responses=[
        intake(True, "user@example.com"),
        call("Instructions", instructions=steps("Email the result", depends={1: ["R1"]})),
        call("InstructionReview", issues=[]), call("InstructionRoutes", next_steps=["email"]),
        call("draft_email", recipient_email="user@example.com", subject="Summary", content="**52 units**"),
        answer("Draft ready"), answer("Email sent"),
    ])
    graph = build_graph(model=model, tools=[draft_email, send_saved_email],
                        settings=Settings(_env_file=None), checkpointer=InMemorySaver())
    monkeypatch.setattr(ui, "get_agent", lambda: graph)
    session = "email-draft-api"
    ui.SESSIONS[session] = {"busy": False}
    graph.update_state({"configurable": {"thread_id": session}}, {"result_history": [{
        "agent": "analysis", "status": "completed", "summary": "52 units",
        "question": None, "tool_results": []}]})

    def request(body):
        response = client.post("/api/chat", json={"session_id": session, "stream": stream, **body})
        assert response.status_code == 200, response.text
        if stream:
            events = [json.loads(line) for line in response.text.splitlines()]
            assert not any(e['type'] == 'error' for e in events), events
            return next(e['data'] for e in events if e['type'] == 'result')
        return response.json()

    preview = request({"prompt": "Email the result to user@example.com"})
    draft = preview['pending_email']
    assert '<strong>52 units</strong>' in preview['email_content_html']
    assert 'interrupt' not in preview and sent == []
    action = {"action": "send", "draft_id": draft['id'], "version": draft['version']}
    assert client.post('/api/chat', json={"session_id": session,
        "email_action": {**action, "version": 999}}).status_code == 409
    review = request({"email_action": action})
    assert review['interrupt']['read_only'] is True and sent == []
    approval = {"decision": "approved", "interrupt_id": review['interrupt_id'],
                "email": review['interrupt']['email']}
    assert client.post('/api/chat', json={"session_id": session, **approval,
        "email": {**approval['email'], "content": "Changed after preview"}}).status_code == 409
    result = request(approval)
    assert result['pending_email'] is None
    assert sent == [approval['email']]
    assert client.post('/api/chat', json={"session_id": session, "email_action": action}).status_code == 409


def test_draft_action_requires_existing_session(client):
    action = {"action": "send", "draft_id": "E-x", "version": 1}
    assert client.post('/api/chat', json={"email_action": action}).status_code == 422
    session = client.post('/api/chat', json={"prompt": "Hello"}).json()['session_id']
    assert client.post('/api/chat', json={"session_id": session, "email_action": action}).status_code == 409
