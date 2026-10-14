"""Saved drafts and approval, with scripted models and no real delivery."""

import json
from unittest.mock import Mock

import pytest
from langchain_core.messages import HumanMessage
from langchain_core.tools import ToolException
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from workflow_helpers import ScriptedModel, answer, call, intake, reply, steps, report

from src.config import Settings
from src.graph import build_graph
from src.tools.email import draft_email, send_saved_email


def draft():
    return {
        "id": "E-test",
        "version": 1,
        "status": "draft",
        "recipient_email": "user@example.com",
        "subject": "Sales",
        "content": "52 units.",
    }


def source():
    return {
        "agent": "analysis",
        "status": "completed",
        "summary": "52 units.",
        "question": None,
        "tool_results": [],
    }


def email_plan(instruction, depends=None):
    return [
        intake(True, "user@example.com"),
        call("Instructions", instructions=steps(instruction, depends={1: depends or []})),
        call("InstructionReview", issues=[]),
        call("InstructionRoutes", next_steps=["email"]),
    ]


def test_draft_validation_revision_and_no_overwrite():
    fields = {k: draft()[k] for k in ("recipient_email", "subject", "content")}
    created = json.loads(draft_email.invoke(fields))["draft"]
    assert created["status"] == "draft" and created["version"] == 1
    config = {"configurable": {"pending_email": created}}
    revised = json.loads(
        draft_email.invoke(
            {**fields, "draft_id": created["id"], "content": "Hello! 52 units."}, config
        )
    )["draft"]
    assert revised["id"] == created["id"] and revised["version"] == 2
    assert created["content"] == "52 units."
    with pytest.raises(ToolException, match="already open"):
        draft_email.invoke(fields, config)
    with pytest.raises(ToolException, match="no longer active"):
        draft_email.invoke({**fields, "draft_id": created["id"]})
    with pytest.raises(ToolException):
        draft_email.invoke({**fields, "recipient_email": "bad address"})


def test_graph_drafts_revises_and_button_sends_exact_version(monkeypatch):
    send = Mock(
        return_value={
            "status": "sent",
            "recipient_email": "user@example.com",
            "message_id": "mail-1",
        }
    )
    monkeypatch.setattr("src.tools.email.gmail.send_email", send)
    model = ScriptedModel(
        responses=[
            *email_plan("Email the sales summary.", ["R1"]),
            call(
                "draft_email",
                recipient_email="user@example.com",
                subject="Sales",
                content="52 units.",
            ),
        ]
    )
    graph = build_graph(
        model=model,
        tools=[draft_email, send_saved_email],
        settings=Settings(_env_file=None),
        checkpointer=InMemorySaver(),
    )
    config = {"configurable": {"thread_id": "draft-chat"}}
    state = graph.invoke(
        {
            "messages": [HumanMessage(content="Email my sales summary to user@example.com")],
            "result_history": [source()],
        },
        config,
    )
    saved = state["pending_email"]
    assert saved["version"] == 1 and "__interrupt__" not in state
    assert state["email_result"]["status"] == "completed"
    assert state["email_result"]["email_outcome"]["status"] == "draft"
    # The draft confirmation is written by code, not the model.
    assert state["messages"][-1].text == (
        "The email draft to user@example.com is ready. Nothing has been sent. "
        "Review it in the preview, ask here for more changes, or press Send.\n\n- Subject: Sales")
    send.assert_not_called()
    model.i = len(model.responses)
    model.responses += [reply("Hello!")]
    state = graph.invoke({"messages": [HumanMessage(content="Hi")]}, config)
    assert state["pending_email"] == saved
    model.i = len(model.responses)
    model.responses += [
        *email_plan("Change the greeting to Peace."),
        call(
            "draft_email",
            recipient_email="user@example.com",
            subject="Sales",
            content="Peace! 52 units.",
            draft_id=saved["id"],
        ),
    ]
    state = graph.invoke(
        {"messages": [HumanMessage(content="Change the greeting to Peace.")]}, config
    )
    revised = state["pending_email"]
    assert revised["version"] == 2 and revised["content"] == "Peace! 52 units."
    # A revision is confirmed as applied, never suggested.
    assert state["messages"][-1].text.startswith(
        "The email draft to user@example.com was updated (version 2). Nothing has been sent.")
    assert "__interrupt__" not in state
    send.assert_not_called()
    model.i = len(model.responses)
    model.responses += [answer("Email sent.")]
    state = graph.invoke(
        {
            "messages": [HumanMessage(content="Send saved draft")],
            "email_action": {"action": "send", "draft_id": saved["id"], "version": 2},
        },
        config,
    )
    approval = state["__interrupt__"][0]
    assert approval.value["read_only"] is True
    assert approval.value["email"]["content"] == "Peace! 52 units."
    send.assert_not_called()
    state = graph.invoke(
        Command(resume={"decision": "approved", "draft_id": saved["id"], "version": 2}), config
    )
    send.assert_called_once_with(
        recipient_email="user@example.com", subject="Sales", content="Peace! 52 units."
    )
    assert state["pending_email"]["status"] == "sent"
    assert state["email_action"] is None


def test_typed_send_uses_saved_content_and_rejection_keeps_draft(monkeypatch):
    send = Mock()
    monkeypatch.setattr("src.tools.email.gmail.send_email", send)
    model = ScriptedModel(
        responses=[
            *email_plan("Send the current email draft."),
            call("send_email", draft_id="E-test", version=1),
            answer("Not sent. You can revise the draft."),
        ]
    )
    graph = build_graph(
        model=model,
        tools=[draft_email, send_saved_email],
        settings=Settings(_env_file=None),
        checkpointer=InMemorySaver(),
    )
    config = {"configurable": {"thread_id": "typed-send"}}
    result = graph.invoke(
        {"messages": [HumanMessage(content="Send it")], "pending_email": draft()}, config
    )
    assert result["__interrupt__"][0].value["email"]["content"] == "52 units."
    result = graph.invoke(Command(resume={"decision": "rejected"}), config)
    assert result["pending_email"] == draft()
    send.assert_not_called()


def test_stale_or_sent_draft_never_reaches_approval(monkeypatch):
    pause = Mock()
    monkeypatch.setattr("src.tools.email.interrupt", pause)
    for current, version in ((draft(), 2), ({**draft(), "status": "sent"}, 1), (None, 1)):
        with pytest.raises(ToolException, match="No matching active"):
            send_saved_email.invoke(
                {"draft_id": "E-test", "version": version},
                {"configurable": {"pending_email": current}},
            )
    pause.assert_not_called()


def test_saved_approval_cannot_change_content(monkeypatch):
    send = Mock()
    monkeypatch.setattr("src.tools.email.gmail.send_email", send)
    monkeypatch.setattr(
        "src.tools.email.interrupt",
        lambda payload: {
            "decision": "approved",
            "draft_id": "E-test",
            "version": 1,
            "email": {**payload["email"], "content": "Invented content"},
        },
    )
    with pytest.raises(ToolException, match="Revise"):
        send_saved_email.invoke(
            {"draft_id": "E-test", "version": 1}, {"configurable": {"pending_email": draft()}}
        )
    send.assert_not_called()


def test_discard_preserves_blocked_plan_and_other_results():
    model = ScriptedModel(responses=[reply("unused")])
    graph = build_graph(model=model, tools=[draft_email, send_saved_email],
                        settings=Settings(_env_file=None))
    blocked = {"plan_id": "old-plan", "step_id": "s2", "question": "How many days?"}
    result = graph.invoke({"messages": [HumanMessage(content="Discard draft")],
                           "pending_email": draft(), "blocked_plan": blocked,
                           "result_history": [source()],
                           "email_action": {"action": "discard", "draft_id": "E-test", "version": 1}})
    assert result["pending_email"] is None
    assert result["blocked_plan"] == blocked
    assert result["result_history"] == [source()]
    assert result["phase"] == "intake"


def test_send_without_draft_requests_input_without_sending():
    model = ScriptedModel(responses=[*email_plan("Send it"),
                                    answer("What would you like to email?")])
    graph = build_graph(model=model, tools=[draft_email, send_saved_email],
                        settings=Settings(_env_file=None))
    result = graph.invoke({"messages": [HumanMessage(content="Send it")]})
    assert "__interrupt__" not in result
    assert not result.get("pending_email")
    assert result.get("email_result") is None
    assert "What would you like" in result["messages"][-1].text


def test_composite_keeps_later_analysis_waiting_until_saved_email_sent(monkeypatch):
    from langchain_core.messages import AIMessage
    send = Mock(return_value={"status": "sent", "recipient_email": "user@example.com", "message_id": "m2"})
    monkeypatch.setattr("src.tools.email.gmail.send_email", send)
    model = ScriptedModel(responses=[
        intake(True, "user@example.com"),
        call("Instructions", instructions=steps("Summarize Riyadh", "Email Riyadh", "Analyze Jeddah",
                                                depends={2: ["s1"]})),
        call("InstructionReview", issues=[]),
        call("InstructionRoutes", next_steps=["analysis", "email", "analysis"]),
        AIMessage(content="Riyadh result"), report(),
        call("draft_email", recipient_email="user@example.com", subject="Riyadh", content="Riyadh result"),
        # Only after the user sends and approves should this analysis run.
        AIMessage(content="Jeddah result"), report(), answer("Riyadh email sent."),
    ])
    graph = build_graph(model=model, tools=[draft_email, send_saved_email],
                        settings=Settings(_env_file=None), checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "ordered-draft"}}
    result = graph.invoke({"messages": [HumanMessage(content="Summarize Riyadh, email user@example.com, then analyze Jeddah")]}, config)
    assert result["email_continuation"]["instruction_idx"] == 1
    assert "s3" not in result["step_results"]
    assert not any("Jeddah result" in m.text for m in result["messages"])
    assert result["messages"][-1].text.endswith(
        "The remaining steps of your request will run after it is sent.\n\n- Subject: Riyadh")
    saved = result["pending_email"]
    result = graph.invoke({"messages": [HumanMessage(content="Send saved draft")],
                           "email_action": {"action": "send", "draft_id": saved["id"], "version": 1}}, config)
    assert result["__interrupt__"] and send.call_count == 0
    result = graph.invoke(Command(resume={"decision": "approved", "draft_id": saved["id"], "version": 1}), config)
    assert result["step_results"]["s3"]["summary"] == "Jeddah result"
    assert result["step_results"]["s2"]["email_outcome"]["status"] == "sent"
    assert result["email_continuation"] is None
    assert send.call_count == 1
    assert sum(m.text == "Riyadh result" for m in result["messages"]) == 1


def test_typed_send_bypasses_planning_and_sends_the_saved_version(monkeypatch):
    send = Mock(return_value={"status": "sent", "recipient_email": "user@example.com",
                              "message_id": "m1"})
    monkeypatch.setattr("src.tools.email.gmail.send_email", send)
    monkeypatch.setattr("src.tools.email.interrupt",
                        lambda payload: {"decision": "approved", "draft_id": "E-test",
                                         "version": 1})
    # Only the chatting decision is scripted: no decompose, compare or route call follows.
    model = ScriptedModel(responses=[
        call("ChatDecision", needs_work=False, reply=None, task=None, resume_plan_id=None,
             replace_blocked_plan=False, saved_email_action="send"),
        answer("The email was sent."),
    ])
    result = build_graph(model=model, tools=[draft_email, send_saved_email],
                         settings=Settings(_env_file=None),
                         checkpointer=InMemorySaver()).invoke(
        {"messages": [HumanMessage(content="ارسله")], "pending_email": draft()},
        {"configurable": {"thread_id": "typed-send-code"}})
    assert send.call_args.kwargs["content"] == "52 units."
    assert result["pending_email"]["status"] == "sent"
    assert result["email_result"]["email_outcome"]["status"] == "sent"


def test_typed_discard_without_a_draft_falls_back_to_a_reply():
    model = ScriptedModel(responses=[
        call("ChatDecision", needs_work=False, reply=None, task=None, resume_plan_id=None,
             replace_blocked_plan=False, saved_email_action="discard"),
    ])
    with pytest.raises(ValueError, match="non-empty reply"):
        build_graph(model=model, tools=[draft_email, send_saved_email],
                    settings=Settings(_env_file=None)).invoke(
            {"messages": [HumanMessage(content="discard it")]})


def long_draft():
    return {**draft(), "content": "Dear team,\nRiyadh sold 52 units this month.\n"
                                  "Revenue reached 124 SAR in total.\nBest regards,\nInventory assistant"}


def test_reply_repeating_the_draft_is_delegated_as_an_edit():
    rewritten = ("Greeting changed. Updated draft:\nPeace,\nRiyadh sold 52 units this month.\n"
                 "Revenue reached 124 SAR in total.\nBest regards,\nInventory assistant")
    model = ScriptedModel(responses=[
        reply(rewritten),
        call("Instructions", instructions=steps("Change the greeting to Peace.")),
        call("InstructionReview", issues=[]),
        call("InstructionRoutes", next_steps=["email"]),
        call("draft_email", recipient_email="user@example.com", subject="Sales",
             content=long_draft()["content"].replace("Dear team", "Peace"), draft_id="E-test"),
    ])
    result = build_graph(model=model, tools=[draft_email, send_saved_email],
                         settings=Settings(_env_file=None)).invoke(
        {"messages": [HumanMessage(content="Change the greeting to Peace")],
         "pending_email": long_draft()})
    assert result["pending_email"]["version"] == 2
    assert result["pending_email"]["content"].startswith("Peace,")
    assert result["task"] is None and result["messages"][-1].text != rewritten


def test_short_reply_with_an_open_draft_stays_a_reply():
    model = ScriptedModel(responses=[reply("Hello! Your draft is still open.")])
    result = build_graph(model=model, tools=[draft_email, send_saved_email],
                         settings=Settings(_env_file=None)).invoke(
        {"messages": [HumanMessage(content="Hi")], "pending_email": long_draft()})
    assert result["messages"][-1].text == "Hello! Your draft is still open."
    assert result["pending_email"] == long_draft()


def test_draft_with_several_recipients_and_cc_is_sent_unchanged(monkeypatch):
    send = Mock(return_value={"status": "sent", "recipient_email": "a@example.com, b@example.com",
                              "cc_email": "c@example.com", "message_id": "m3"})
    monkeypatch.setattr("src.tools.email.gmail.send_email", send)
    monkeypatch.setattr("src.tools.email.interrupt",
                        lambda payload: {"decision": "approved", "draft_id": payload["draft_id"],
                                         "version": payload["version"]})
    created = json.loads(draft_email.invoke({
        "recipient_email": "a@example.com;b@example.com", "cc_email": " c@example.com ",
        "subject": "Sales", "content": "52 units."}))["draft"]
    assert (created["recipient_email"], created["cc_email"]) == ("a@example.com, b@example.com",
                                                                 "c@example.com")
    send_saved_email.invoke({"draft_id": created["id"], "version": 1},
                            {"configurable": {"pending_email": created}})
    send.assert_called_once_with(recipient_email="a@example.com, b@example.com",
                                 cc_email="c@example.com", subject="Sales", content="52 units.")
