"""Run history: saved turns, tool calls, signals and labels (temporary database per test)."""

import json
import sqlite3

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from workflow_helpers import ScriptedModel, analysis_flow, call, intake, steps

import ui.app as ui
from src.config import Settings
from src.graph import build_graph
from src.tools.email import draft_email, send_saved_email
from test_graph import query_sales
from ui.runs import record_turn


def rows(db, sql, *args):
    with sqlite3.connect(db) as connection:
        connection.row_factory = sqlite3.Row
        return [dict(row) for row in connection.execute(sql, args)]


@pytest.fixture
def client(monkeypatch):
    graph = build_graph(model=ScriptedModel(responses=analysis_flow(
        call("query_sales"), text="Sold 52 units.")), tools=[query_sales],
        settings=Settings(_env_file=None), checkpointer=InMemorySaver())
    monkeypatch.setattr(ui, "get_agent", lambda: graph)
    ui.SESSIONS.clear()
    return TestClient(ui.app)


def test_ui_turn_is_saved_with_nodes_tools_and_state(client, isolated_runs_db):
    response = client.post("/api/chat", json={"prompt": "Sales", "stream": True})
    result = [json.loads(line) for line in response.text.splitlines()][-1]["data"]
    [turn] = rows(isolated_runs_db, "SELECT * FROM turns")
    assert result["turn_id"] == turn["id"]
    assert (turn["kind"], turn["user_text"], turn["reply_text"], turn["status"]) == (
        "message", "Sales", "Sold 52 units.", "finished")
    assert turn["nodes_visited"] == "chatting → decompose → compare → route → analysis → route"
    assert turn["tools_called"] == "query_sales"
    assert turn["verdict"] is None and turn["golden"] == 0
    trace = json.loads(turn["trace"])
    assert [event["node"] for event in trace["events"]][-2:] == ["analysis", "route"]
    assert trace["texts"] == [{"node": "analysis", "status": "completed", "text": "Sold 52 units."}]
    assert json.loads(turn["state_after"])["step_results"] == ["s1 · completed"]
    [conversation] = rows(isolated_runs_db, "SELECT * FROM conversations")
    assert conversation["source"] == "ui" and len(conversation["prompt_hash"]) == 12
    [tool] = rows(isolated_runs_db, "SELECT * FROM tool_calls")
    assert (tool["node"], tool["tool"], tool["status"]) == ("analysis", "query_sales", "success")
    assert tool["step_instruction"] == "Perform analysis work"


def test_labels_update_only_given_fields(client, isolated_runs_db):
    response = client.post("/api/chat", json={"prompt": "Sales", "stream": True})
    turn_id = [json.loads(line) for line in response.text.splitlines()][-1]["data"]["turn_id"]
    assert client.post(f"/api/runs/turns/{turn_id}/label",
                       json={"verdict": "bad", "note": "Wrong branch"}).status_code == 200
    assert client.post(f"/api/runs/turns/{turn_id}/label", json={"golden": True}).status_code == 200
    [turn] = rows(isolated_runs_db, "SELECT verdict, note, golden FROM turns")
    assert turn == {"verdict": "bad", "note": "Wrong branch", "golden": 1}
    assert client.post(f"/api/runs/turns/{turn_id}/label", json={"verdict": None}).status_code == 200
    assert rows(isolated_runs_db, "SELECT verdict FROM turns") == [{"verdict": None}]
    assert client.post("/api/runs/turns/999/label", json={"golden": True}).status_code == 404
    assert client.post(f"/api/runs/turns/{turn_id}/label", json={"verdict": "ok"}).status_code == 422


def test_script_turns_record_signals_and_repeats(isolated_runs_db):
    draft = {"id": "E-test", "version": 1, "status": "draft", "recipient_email": "user@example.com",
             "subject": "Sales", "content": "Dear team,\nRiyadh sold 52 units this month.\n"
                                            "Revenue reached 124 SAR in total.\nBest regards"}
    model = ScriptedModel(responses=[
        # A reply repeating the draft is turned into an edit by the guard.
        call("ChatDecision", needs_work=False, task=None, resume_plan_id=None,
             replace_blocked_plan=False, saved_email_action=None,
             reply="Updated:\nPeace,\nRiyadh sold 52 units this month.\n"
                   "Revenue reached 124 SAR in total.\nBest regards"),
        call("Instructions", instructions=steps("Change the greeting to Peace.")),
        call("InstructionReview", issues=[]),
        call("InstructionRoutes", next_steps=["email"]),
        call("draft_email", recipient_email="user@example.com", subject="Sales",
             content=draft["content"].replace("Dear team", "Peace"), draft_id="E-test"),
    ])
    graph = build_graph(model=model, tools=[draft_email, send_saved_email],
                        settings=Settings(_env_file=None), checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "script-1"}}
    result = record_turn(graph, {"messages": [HumanMessage(content="Change the greeting to Peace")],
                                 "pending_email": draft}, config, user_text="Change the greeting to Peace")
    [turn] = rows(isolated_runs_db, "SELECT * FROM turns")
    assert result["turn_id"] == turn["id"] and turn["tools_called"] == "draft_email"
    assert rows(isolated_runs_db, "SELECT source FROM conversations") == [{"source": "script"}]
    assert ("guard_triggered",) in [(s["kind"],) for s in rows(isolated_runs_db, "SELECT kind FROM signals")]
    # The full email body is kept for reference.
    assert json.loads(turn["trace"])["email"]["content"].startswith("Peace,")
    [tool] = rows(isolated_runs_db, "SELECT * FROM tool_calls")
    assert json.loads(tool["args"])["draft_id"] == "E-test"

    model.i = len(model.responses)  # The scripted model would otherwise wrap to its first reply.
    model.responses += [call("ChatDecision", needs_work=False, reply="Hello again.", task=None,
                             resume_plan_id=None, replace_blocked_plan=False, saved_email_action=None)]
    record_turn(graph, {"messages": [HumanMessage(content="Change the greeting to peace!")]}, config,
                user_text="Change the greeting to peace!")
    kinds = [s["kind"] for s in rows(isolated_runs_db, "SELECT kind FROM signals WHERE turn_id = 2")]
    assert kinds == ["user_repeated"]


def test_failed_turn_is_saved_with_an_error_signal(client, monkeypatch, isolated_runs_db):
    class Broken:
        def stream(self, *args, **kwargs):
            raise RuntimeError("boom")

    monkeypatch.setattr(ui, "get_agent", lambda: Broken())
    client.post("/api/chat", json={"prompt": "Sales", "stream": True})
    [turn] = rows(isolated_runs_db, "SELECT status FROM turns")
    assert turn["status"] == "error"
    assert rows(isolated_runs_db, "SELECT kind, detail FROM signals") == [
        {"kind": "error", "detail": "RuntimeError: boom"}]
