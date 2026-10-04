import json

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from typing_extensions import TypedDict

from ui.workflow import task_event


def test_actual_task_events_pause_and_resume_without_exposing_state():
    class State(TypedDict):
        private_text: str

    def email(state):
        interrupt({"kind": "email"})
        return state

    builder = StateGraph(State)
    builder.add_node("email", email)
    builder.add_edge(START, "email")
    builder.add_edge("email", END)
    graph = builder.compile(checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "diagram"}}
    events = [task_event(chunk) for chunk in graph.stream(
        {"private_text": "Do not expose email body"}, config, stream_mode="tasks")]
    assert [e["status"] for e in events] == ["running", "paused"]
    # Requirement change: finished and paused events carry trace fields (headline, facts,
    # changes), but only whitelisted state keys, so private values never appear.
    assert set(events[0]) == {"id", "node", "status"}
    assert events[1]["headline"] == "Waiting for approval" and events[1]["changes"] == {}
    resumed = [task_event(chunk) for chunk in graph.stream(
        Command(resume="approved"), config, stream_mode="tasks")]
    assert [e["status"] for e in resumed] == ["running", "finished"]
    assert resumed[1]["changes"] == {}
    assert "Do not expose" not in json.dumps(events + resumed)


def test_business_failure_and_clarification_are_not_success():
    for status in ("failed", "needs_input"):
        event = task_event({"id": "1", "name": "analysis", "error": None,
                            "result": {"analysis_result": {"status": status}}, "interrupts": []})
        assert event["status"] == status
    assert task_event({"id": "1", "name": "route", "error": "private error", "interrupts": []}) == {
        "id": "1", "node": "route", "status": "failed",
        "headline": "Failed", "facts": [], "changes": {}}
