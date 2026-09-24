"""API behavior without provider calls or trace export."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from ui import app as ui


@pytest.fixture
def client(monkeypatch):
    class Agent:
        def invoke(self, state):
            return {"messages": [*state["messages"], SimpleNamespace(text="**Ready**\n\n- Stock")]}

    monkeypatch.setattr(ui, "get_agent", lambda: Agent())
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
    assert len(ui.SESSIONS[session_id]["state"]["messages"]) == 4
    assert (
        client.post("/api/chat", json={"reset": True, "session_id": session_id}).status_code == 200
    )
    assert session_id not in ui.SESSIONS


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
        def invoke(self, state):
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
