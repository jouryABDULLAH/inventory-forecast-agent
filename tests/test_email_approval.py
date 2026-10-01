import json
from unittest.mock import Mock

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode
from langgraph.types import Command

from src.tools.email import send_email


def approval_graph():
    builder = StateGraph(MessagesState)
    builder.add_node("email", ToolNode([send_email]))
    builder.add_edge(START, "email")
    builder.add_edge("email", END)
    return builder.compile(checkpointer=InMemorySaver())


def draft_input():
    return {"messages": [AIMessage(content="", tool_calls=[{
        "name": "send_email", "id": "send-1", "type": "tool_call", "args": {
            "recipient_email": "original@example.com", "subject": "Original",
            "content": "Original body",
        },
    }])]}


@pytest.mark.parametrize("asynchronous", [False, True])
def test_pause_edit_and_send(monkeypatch, asynchronous):
    import asyncio

    send = Mock(return_value={"status": "sent", "recipient_email": "edited@example.com", "message_id": "m1"})
    monkeypatch.setattr("src.tools.email.gmail.send_email", send)
    graph = approval_graph()
    config = {"configurable": {"thread_id": "email-test"}}
    invoke = (lambda value: asyncio.run(graph.ainvoke(value, config))) if asynchronous else (lambda value: graph.invoke(value, config))
    paused = invoke(draft_input())
    assert paused["__interrupt__"][0].value["kind"] == "email"
    send.assert_not_called()
    edited = {"recipient_email": "edited@example.com", "subject": "Edited subject", "content": "Edited\n\n**body**"}
    result = invoke(Command(resume={"decision": "approved", "email": edited}))
    send.assert_called_once_with(**edited)
    output = json.loads(result["messages"][-1].content)
    assert output["subject"] == edited["subject"]
    assert output["recipient_email"] == edited["recipient_email"]
    invoke(None)
    send.assert_called_once()


def test_reject_never_sends(monkeypatch):
    send = Mock()
    monkeypatch.setattr("src.tools.email.gmail.send_email", send)
    graph = approval_graph()
    config = {"configurable": {"thread_id": "reject"}}
    graph.invoke(draft_input(), config)
    result = graph.invoke(Command(resume={"decision": "rejected"}), config)
    assert json.loads(result["messages"][-1].content)["status"] == "rejected"
    send.assert_not_called()


def test_api_rejects_invalid_edited_email():
    from pydantic import ValidationError
    from ui.app import ChatRequest

    with pytest.raises(ValidationError):
        ChatRequest(session_id="s", interrupt_id="i", decision="approved", email={
            "recipient_email": "a@example.com\nBcc: bad@example.com",
            "subject": "Summary", "content": "Body"})


def test_confirmation_uses_approved_subject():
    from src.graph import _email_outcome

    record = {"tool_results": [{"tool_name": "send_email", "status": "success", "output": {
        "status": "sent", "recipient_email": "edited@example.com", "subject": "Edited",
        "message_id": "m1",
    }}]}
    outcome = _email_outcome("s1", record, draft_input())
    assert outcome["subject"] == "Edited"
    assert outcome["recipient_email"] == "edited@example.com"
