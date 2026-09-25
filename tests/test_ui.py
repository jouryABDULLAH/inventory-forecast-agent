"""API behavior without provider calls or trace export."""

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


def test_restart_preserves_inventory_without_reading_sheet(client, monkeypatch):
    def no_sheet():
        raise AssertionError("Seeded startup must not read inventory Sheets")

    monkeypatch.setattr(ui, "load_inventory", no_sheet)
    with TestClient(ui.app) as restarted:
        assert restarted.get("/api/dashboard").json()["inventory"][0]["current_stock"] == 100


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


def test_approval_sequence_and_retry(client, monkeypatch):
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
    first = client.post("/api/chat", json={"prompt": "Run operations"}).json()
    decision = {
        "session_id": first["session_id"],
        "interrupt_id": first["interrupt_id"],
        "decision": "approved",
    }
    assert (
        client.post(
            "/api/chat", json={"prompt": "Another", "session_id": first["session_id"]}
        ).status_code
        == 409
    )
    assert client.post("/api/chat", json=decision).status_code == 500
    second = client.post("/api/chat", json=decision).json()
    assert second["interrupt"]["message"] == "Review orders"
    assert second["interrupt_id"] != first["interrupt_id"]
    assert client.post("/api/chat", json=decision).status_code == 409
    decision.update(interrupt_id=second["interrupt_id"], decision="rejected")
    assert client.post("/api/chat", json=decision).json()["reply"] == "Completed."
    assert client.post("/api/chat", json=decision).status_code == 409
    assert calls == ["approved", "failed"]


def test_invalid_approval_and_orders_endpoint(client):
    assert client.post("/api/chat", json={"decision": "approved"}).status_code == 422
    assert client.post("/api/chat", json={"reset": True, "prompt": "hi"}).status_code == 422
    assert client.get("/api/orders").json() == []
    ui.db.save_order_batch([{"branch": "Riyadh", "sku": "X", "quantity": 3}])
    assert client.get("/api/orders").json()[0]["quantity"] == 3
