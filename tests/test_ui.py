"""API behavior without provider calls or trace export."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from ui import app as ui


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
                [*state["messages"], SimpleNamespace(text="**Ready**\n\n- Stock")]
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
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from langchain_core.messages import AIMessage
    from langgraph.checkpoint.memory import InMemorySaver

    from src.config import Settings
    from src.graph import build_graph
    from src.tools import inventory, purchasing

    class Model(FakeMessagesListChatModel):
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
            responses=[
                AIMessage(content="", tool_calls=[{"name": tool_name, "args": args, "id": "p1"}]),
                AIMessage(content="**Proposal ready**"),
            ]
        ),
        tools=[tool],
        settings=Settings(_env_file=None),
        checkpointer=InMemorySaver(),
    )
    monkeypatch.setattr(ui, "get_agent", lambda: graph)
    response = client.post("/api/chat", json={"prompt": "Propose purchases", "stream": True})
    assert response.headers["content-type"].startswith("application/x-ndjson")
    events = [json.loads(line) for line in response.text.splitlines()]
    count = 7 if tool_name == "propose_purchase_request" else 1
    assert [event["type"] for event in events] == ["session", *(["progress"] * count), "result"]
    if count == 7:
        assert [event["data"][0] for event in events[1:-1]] == list("1234567")
    else:
        assert events[1]["data"] == "جارٍ جلب بيانات المخزون…"
    assert events[-1]["data"]["reply_html"] == "<p><strong>Proposal ready</strong></p>\n"
    assert not ui.SESSIONS[events[0]["data"]["session_id"]]["busy"]
