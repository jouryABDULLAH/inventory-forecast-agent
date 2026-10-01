"""Exercise the actual planning nodes without network or persistence."""

import pytest
from langchain_core.messages import AIMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command, interrupt
from workflow_helpers import ScriptedModel, answer, call, intake, reply, report, steps

from src.config import Settings
from src.graph import _planning_messages, build_graph


def run(responses):
    return build_graph(model=ScriptedModel(responses=responses), tools=[],
                       settings=Settings(_env_file=None)).invoke(
        {"messages": [("user", "Analyse Jeddah inventory")]})


def test_planning_context_distinguishes_latest_answer_from_resolved_request():
    messages = _planning_messages({
        "messages": [],
        "latest_user_message": "أسبوعين",
        "task": {"request": "حدد أعلى فائض أرز خلال أسبوعين"},
        "instructions": [],
        "comparison_issues": [],
    })
    payload = __import__("json").loads(messages[-1].content)
    assert payload["latest_user_message"] == "أسبوعين"
    assert payload["resolved_request"] == "حدد أعلى فائض أرز خلال أسبوعين"


def test_checked_analysis_is_delivered_without_chatting_rewrite():
    result = run([
        intake(), call("Instructions", instructions=steps("Analyse Jeddah inventory")),
        call("InstructionReview", issues=[]),
        call("InstructionRoutes", next_steps=["analysis"]),
        AIMessage(content="Inventory findings."), report(),
    ])
    assert result["messages"][-1].text == "Inventory findings."
    assert result["instruction_idx"] == 1
    assert result["next_step"] == "end"


def issue(category, quote, detail="Fix the plan."):
    return {"category": category, "evidence_quote": quote, "detail": detail}


def test_comparison_reconstructs_before_specialists_run():
    result = run([
        intake(), call("Instructions", instructions=steps("Forecast 14 days")),
        call("InstructionReview", issues=[issue("missing_part", "Jeddah", "Jeddah omitted")]),
        call("Instructions", instructions=steps("Analyse Jeddah inventory")),
        call("InstructionReview", issues=[]),
        call("InstructionRoutes", next_steps=["analysis"]),
        AIMessage(content="Findings."), report(),
    ])
    assert result["decomposition_attempts"] == 2
    assert len(result["result_history"]) == 1


def test_remaining_blocking_errors_never_execute_specialists():
    # Requirement change: only blocking code checks (e.g. addresses) stop the plan now.
    result = run([
        intake(), call("Instructions", instructions=steps("Email x@invented.com")),
        call("InstructionReview", issues=[]),
        call("Instructions", instructions=steps("Email y@invented.com")),
        call("InstructionReview", issues=[]),
        answer("Unable to prepare the request accurately."),
    ])
    assert result["analysis_result"] is None
    assert result["email_result"] is None
    assert result["decomposition_attempts"] == 2
    assert "y@invented.com" in result["comparison_issues"][0]


def test_remaining_advisory_issues_are_logged_and_the_plan_runs():
    result = run([
        intake(), call("Instructions", instructions=steps("Analyse inventory")),
        call("InstructionReview", issues=[issue("missing_part", "Jeddah")]),
        call("Instructions", instructions=steps("Analyse inventory")),
        call("InstructionReview", issues=[issue("missing_part", "Jeddah")]),
        call("InstructionRoutes", next_steps=["analysis"]),
        AIMessage(content="Findings."), report(),
    ])
    assert result["decomposition_attempts"] == 2
    assert result["messages"][-1].text == "Findings."


def test_issues_without_verbatim_evidence_are_dropped():
    result = run([
        intake(), call("Instructions", instructions=steps("Analyse Jeddah inventory")),
        call("InstructionReview", issues=[issue("changed_value", "Riyadh stock")]),
        call("InstructionRoutes", next_steps=["analysis"]),
        AIMessage(content="Findings."), report(),
    ])
    assert result["decomposition_attempts"] == 1
    assert result["messages"][-1].text == "Findings."


@pytest.mark.parametrize("instruction,errors", [
    ("Email the summary to jours-222@outlook", 0),      # malformed but exactly as typed
    ("Email the summary to jours-222@outlook.com", 1),  # "repaired" address is rejected
    ("Email the summary to someone@else.com", 1),
    ("Summarize Jeddah sales.", 0),
])
def test_addresses_must_match_what_the_user_wrote(instruction, errors):
    from src.graph import _address_errors

    found = _address_errors([{"id": "s1", "instruction": instruction, "depends_on": []}],
                            ["أرسل مبيعات جدة لـ jours-222@outlook"])
    assert len(found) == errors


def test_invalid_route_order_stops_before_email():
    result = run([
        intake(True, "user@example.com"),
        call("Instructions", instructions=steps("Analyse", "Email", depends={2: ["s1"]})),
        call("InstructionReview", issues=[]),
        call("InstructionRoutes", next_steps=["email", "analysis"]),
        answer("Unable to route the request."),
    ])
    assert result["analysis_result"] is None
    assert result["email_result"] is None


@pytest.mark.parametrize("asynchronous", [False, True])
async def test_analysis_then_email_runs_each_once(asynchronous):
    sends = []

    @tool
    def send_email(recipient_email: str) -> str:
        """Record a fake delivery."""
        sends.append(recipient_email)
        return '{"status":"sent","message_id":"m1","recipient_email":"user@example.com"}'

    g = build_graph(model=ScriptedModel(responses=[
        intake(True, "user@example.com"),
        call("Instructions", instructions=steps("Analyse inventory", "Email findings",
                                         depends={2: ["s1"]})),
        call("InstructionReview", issues=[]),
        call("InstructionRoutes", next_steps=["analysis", "email"]),
        AIMessage(content="Findings."), report(),
        call("send_email", recipient_email="user@example.com"), answer("Email sent."),
    ]), tools=[send_email], settings=Settings(_env_file=None))
    inputs = {"messages": [("user", "Analyse inventory and email user@example.com")]}
    result = await g.ainvoke(inputs) if asynchronous else g.invoke(inputs)
    assert sends == ["user@example.com"]
    assert [m.text for m in result["messages"] if m.type == "ai"] == ["Findings.", "Email sent."]


def test_needs_input_stops_before_pending_email():
    result = run([
        intake(True, "user@example.com"),
        call("Instructions", instructions=steps("Analyse inventory", "Email findings",
                                         depends={2: ["s1"]})),
        call("InstructionReview", issues=[]),
        call("InstructionRoutes", next_steps=["analysis", "email"]),
        AIMessage(content="Which horizon?"),
        report(status="needs_input", question="Which horizon?"), answer("Which horizon?"),
    ])
    assert result["email_result"] is None
    assert len([m for m in result["messages"] if m.type == "ai"]) == 1


def test_approval_resume_does_not_repeat_planning_or_action():
    writes = []

    @tool
    def approve_action() -> str:
        """Simulate approval before a write."""
        approved = interrupt({"question": "Approve?"})
        if approved:
            writes.append(1)
        return '{"approved":true}'

    g = build_graph(model=ScriptedModel(responses=[
        intake(), call("Instructions", instructions=steps("Execute requested action")),
        call("InstructionReview", issues=[]),
        call("InstructionRoutes", next_steps=["analysis"]), call("approve_action"),
        AIMessage(content="Action completed."), report(),
    ]), tools=[approve_action], settings=Settings(_env_file=None), checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "instruction-approval"}}
    paused = g.invoke({"messages": [("user", "Execute requested action")]}, config)
    assert paused["__interrupt__"] and writes == []
    result = g.invoke(Command(resume=True), config)
    assert writes == [1]
    assert result["decomposition_attempts"] == 1
    assert result["instruction_idx"] == 1


def test_email_between_two_analyses_keeps_the_user_order():
    sends = []

    @tool
    def send_email(recipient_email: str) -> str:
        """Record a fake delivery."""
        sends.append(recipient_email)
        return '{"status":"sent","message_id":"m1","recipient_email":"user@example.com"}'

    result = build_graph(model=ScriptedModel(responses=[
        intake(True, "user@example.com"),
        call("Instructions", instructions=steps(
            "Summarize Riyadh sales.", "Email only the Riyadh summary.", "Average Jeddah milk.",
            depends={2: ["s1"]},
        )),
        call("InstructionReview", issues=[]),
        call("InstructionRoutes", next_steps=["analysis", "email", "analysis"]),
        AIMessage(content="Riyadh summary."), report(),
        call("send_email", recipient_email="user@example.com"),
        AIMessage(content="Jeddah milk average."), report(),
        answer("Email sent."),
    ]), tools=[send_email], settings=Settings(_env_file=None)).invoke(
        {"messages": [("user", "Email the Riyadh summary, then average Jeddah milk")]})
    assert sends == ["user@example.com"]
    assert [m.text for m in result["messages"] if m.type == "ai"] == [
        "Riyadh summary.", "Jeddah milk average.", "Email sent."
    ]


def fake_send_email(sends):
    @tool
    def send_email(recipient_email: str, subject: str = "") -> str:
        """Record a fake delivery."""
        sends.append((recipient_email, subject))
        return (f'{{"status":"sent","message_id":"m{len(sends)}",'
                f'"recipient_email":"{recipient_email}"}}')
    return send_email


def capture_agent(monkeypatch, factory_name):
    import json

    import src.graph as module

    payloads = []
    factory = getattr(module, factory_name)

    def build(model, *args, **kwargs):
        agent = factory(model, *args, **kwargs)

        class Capture:
            def invoke(self, payload, config):
                payloads.append(json.loads(payload["messages"][-1].content))
                return agent.invoke(payload, config)

        return Capture()

    monkeypatch.setattr(module, factory_name, build)
    return payloads


def test_email_receives_only_its_dependencies_and_every_email_is_confirmed(monkeypatch):
    emails = capture_agent(monkeypatch, "email_agent")
    chats = capture_agent(monkeypatch, "chat_agent")
    sends = []
    build_graph(model=ScriptedModel(responses=[
        intake(True, "user@example.com"),
        call("Instructions", instructions=steps(
            "Summarize Riyadh sales.", "Email the Riyadh summary.",
            "Forecast Jeddah milk.", "Email both results.",
            depends={2: ["s1"], 4: ["s1", "s3"]},
        )),
        call("InstructionReview", issues=[]),
        call("InstructionRoutes", next_steps=["analysis", "email", "analysis", "email"]),
        AIMessage(content="Riyadh summary."), report(),
        call("send_email", recipient_email="user@example.com", subject="Riyadh"),
        AIMessage(content="Jeddah forecast."), report(),
        call("send_email", recipient_email="user@example.com", subject="Both"),
        answer("Both emails sent."),
    ]), tools=[fake_send_email(sends)], settings=Settings(_env_file=None)).invoke(
        {"messages": [("user", "Riyadh summary, email it, forecast Jeddah, email both")]})
    assert [set(payload["source_results"]) for payload in emails] == [{"s1"}, {"s1", "s3"}]
    outcomes = next(p["email_outcomes"] for p in chats if "email_outcomes" in p)
    assert [(o["step_id"], o["subject"], o["status"], o["message_id"]) for o in outcomes] == [
        ("s2", "Riyadh", "sent", "m1"), ("s4", "Both", "sent", "m2")
    ]


def blocked_conversation(monkeypatch, second_turn):
    """Turn 1 sends an email, then blocks on the last analysis step; turn 2 is scripted."""
    from types import SimpleNamespace

    import src.graph as module

    monkeypatch.setattr(module, "uuid4", lambda: SimpleNamespace(hex="abcdef1234"))
    sends = []
    g = build_graph(model=ScriptedModel(responses=[
        intake(True, "user@example.com"),
        call("Instructions", instructions=steps(
            "Summarize Riyadh sales.", "Email the Riyadh summary.", "Forecast Jeddah milk.",
            depends={2: ["s1"]},
        )),
        call("InstructionReview", issues=[]),
        call("InstructionRoutes", next_steps=["analysis", "email", "analysis"]),
        AIMessage(content="Riyadh summary."), report(),
        call("send_email", recipient_email="user@example.com", subject="Riyadh"),
        AIMessage(content="Which horizon?"),
        report(status="needs_input", question="Which horizon?"),
        answer("Email sent. Which horizon?"),
        *second_turn,
    ]), tools=[fake_send_email(sends)], settings=Settings(_env_file=None),
        checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "blocked"}}
    first = g.invoke({"messages": [("user", "Riyadh summary, email it, forecast Jeddah")]},
                     config)
    return g, config, first, sends


def test_blocked_plan_resumes_at_its_step_without_rerunning_earlier_steps(monkeypatch):
    g, config, first, sends = blocked_conversation(monkeypatch, [
        intake(True, "user@example.com", resume_plan_id="plan-abcdef12"),
        AIMessage(content="Jeddah forecast."), report(),
        answer("Email to user@example.com was sent."),
    ])
    assert first["blocked_plan"]["step_id"] == "s3"
    result = g.invoke({"messages": [("user", "Two weeks")]}, config)
    assert sends == [("user@example.com", "Riyadh")]
    assert result["blocked_plan"] is None
    assert result["instructions"][2]["instruction"].endswith("User's answer: Two weeks")
    assert result["step_results"]["s3"]["status"] == "completed"
    assert result["messages"][-2].text == "Jeddah forecast."


def test_side_conversation_keeps_the_blocked_plan(monkeypatch):
    g, config, first, _ = blocked_conversation(monkeypatch, [reply("Hello!")])
    result = g.invoke({"messages": [("user", "Hi")]}, config)
    assert result["blocked_plan"] == first["blocked_plan"]


def test_replacement_abandons_the_blocked_plan(monkeypatch):
    g, config, first, _ = blocked_conversation(monkeypatch, [
        intake(replace_blocked_plan=True),
        call("Instructions", instructions=steps("Analyse Dammam stock")),
        call("InstructionReview", issues=[]),
        call("InstructionRoutes", next_steps=["analysis"]),
        AIMessage(content="Dammam stock."), report(),
    ])
    result = g.invoke({"messages": [("user", "Forget that, analyse Dammam stock")]}, config)
    assert result["blocked_plan"] is None
    assert len(result["result_history"]) == len(first["result_history"]) + 1


def test_resume_with_an_unknown_plan_id_is_ignored(monkeypatch):
    g, config, first, _ = blocked_conversation(monkeypatch, [
        intake(resume_plan_id="plan-unknown"),
        call("Instructions", instructions=steps("Analyse Dammam stock")),
        call("InstructionReview", issues=[]),
        call("InstructionRoutes", next_steps=["analysis"]),
        AIMessage(content="Dammam stock."), report(),
    ])
    result = g.invoke({"messages": [("user", "Dammam stock?")]}, config)
    assert result["blocked_plan"] == first["blocked_plan"]
    assert result["messages"][-1].text == "Dammam stock."
