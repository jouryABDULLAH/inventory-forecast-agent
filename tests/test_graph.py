"""Reviewed instruction routing, isolated outputs, and thread state without providers."""

from workflow_helpers import planning
import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import ToolException, tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.errors import GraphRecursionError

from src.config import Settings
from src.graph import build_graph
from workflow_helpers import (
    ScriptedModel, analysis_flow, answer, call, intake, reply, report, route,
)


def graph(responses, tools=(), checkpointer=None, limit=25):
    return build_graph(
        model=ScriptedModel(responses=responses),
        tools=tools,
        settings=Settings(_env_file=None, recursion_limit=limit),
        checkpointer=checkpointer,
    )


@tool
def query_sales(branch: str = "Riyadh") -> str:
    """Return controlled sales totals."""
    return json.dumps({"branch": branch, "units_sold": 37})


@pytest.mark.parametrize("asynchronous", [False, True])
async def test_analysis_only_preserves_outputs_and_outer_history(asynchronous):
    g = graph(
        analysis_flow(
            call("query_sales", branch="Riyadh"),
            call("query_sales", branch="Jeddah"),
            text="Sold 37 per branch.",
        ),
        [query_sales],
    )
    original = {"messages": [HumanMessage(content="Compare sales")]}
    result = await g.ainvoke(original) if asynchronous else g.invoke(original)
    assert len(original["messages"]) == 1
    assert [type(m) for m in result["messages"]] == [HumanMessage, AIMessage]
    assert result["messages"][-1].content == "Sold 37 per branch."
    outputs = result["analysis_result"]["tool_results"]
    assert [r["output"]["branch"] for r in outputs] == ["Riyadh", "Jeddah"]
    assert all(r["status"] == "success" for r in outputs)
    assert result["email_result"] is None
    assert len(result["result_history"]) == 1


def test_direct_reply_exits_without_orchestration():
    result = graph([reply("Hello")]).invoke({"messages": [("user", "Hi")]})
    assert result["messages"][-1].content == "Hello"
    assert result["phase"] == "intake"
    assert result.get("analysis_result") is None


def test_graph_has_reviewed_planning_nodes():
    g = graph([reply()])
    assert set(g.get_graph().nodes) == {
        "__start__",
        "__end__",
        "chatting",
        "decompose", "compare", "route",
        "analysis",
        "email",
    }
    edges = {(e.source, e.target) for e in g.get_graph().edges}
    assert ("analysis", "route") in edges
    assert ("email", "route") in edges
    assert ("chatting", "__end__") in edges
    assert ("route", "email") in edges


def test_analysis_then_email_passes_results(monkeypatch):
    import src.graph as module

    seen = []
    real_email = module.email_agent

    def capture_email(model, **kwargs):
        agent = real_email(model, **kwargs)

        class Capture:
            def invoke(self, payload, config):
                seen.append(json.loads(payload["messages"][-1].content))
                return agent.invoke(payload, config)

        return Capture()

    monkeypatch.setattr(module, "email_agent", capture_email)
    sends = []

    @tool
    def send_email(recipient_email: str) -> str:
        """Send a controlled test email."""
        sends.append(recipient_email)
        return json.dumps({"status": "sent", "message_id": "m1"})

    responses = [
        intake(True, "user@example.com"),
        *planning('analysis', 'email'),
        call("query_sales"),
        AIMessage(content="Done"),
        report(),
        
        call("send_email", recipient_email="user@example.com"),
        
        answer("Analysis emailed."),
    ]
    result = graph(responses, [query_sales, send_email]).invoke(
        {"messages": [("user", "Analyze and email")]}
    )
    assert sends == ["user@example.com"]
    # Requirement change: email receives only the results its step depends on.
    assert seen[0]["source_results"]["s1"]["summary"] == "Done"
    assert "tool_results" not in seen[0]["source_results"]["s1"]
    assert "analysis_result" not in seen[0] and "result_history" not in seen[0]
    assert result["email_result"]["tool_results"][0]["output"]["message_id"] == "m1"
    assert result["email_result"]["status"] == "completed"
    assert result["email_result"]["question"] is None


@pytest.mark.parametrize("requested,recipient", [(True, None), (True, "user@example.com")])
def test_email_requires_intent_recipient_and_established_results(requested, recipient):
    result = graph(
        [intake(requested, recipient), *planning('email'), answer("Need clarification")]
    ).invoke({"messages": [("user", "Help")]})
    assert result["messages"][-1].content == "Need clarification"
    assert result.get("email_result") is None


def test_unrequested_email_is_blocked():
    # A bad email assignment cannot bypass the existing authorization guard.
    result = graph(
        [intake(), *planning('email'), answer("Email was not authorized.")]
    ).invoke({"messages": [("user", "Help")]})
    assert result["messages"][-1].content == "Email was not authorized."
    assert result["analysis_result"] is None
    assert result.get("email_result") is None


def test_analysis_receives_checked_instruction_as_task_scope(monkeypatch):
    import src.graph as module

    contexts = []
    specialist_messages = []
    factory = module.analysis_agent

    def capture(model, **kwargs):
        agent = factory(model, **kwargs)

        class Capture:
            def invoke(self, payload, config):
                specialist_messages.append(payload["messages"])
                contexts.append(json.loads(payload["messages"][-1].content))
                return agent.invoke(payload, config)

        return Capture()

    monkeypatch.setattr(module, "analysis_agent", capture)
    graph([intake(), *planning('analysis'), AIMessage(content="Done"), report()]).invoke(
        {"messages": [("user", "Forecast milk")]}
    )
    assert contexts[0]["specialist_instruction"] == "Perform analysis work"
    assert contexts[0]["task"]["request"] == "Perform analysis work"
    assert len(specialist_messages[0]) == 2
    assert specialist_messages[0][0].content == "Perform analysis work"
    assert all("Forecast milk" not in message.content for message in specialist_messages[0])
    assert all("tool_results" not in result for result in contexts[0]["result_history"])


def test_needs_input_returns_to_chatting_without_extra_orchestrator_call():
    result = graph(
        [
            intake(),
            *planning('analysis'),
            AIMessage(content="How many days?"),
            report(status="needs_input", question="How many days?"),
            answer("How many days?"),
        ]
    ).invoke({"messages": [("user", "Forecast")]})
    assert result["analysis_result"]["status"] == "needs_input"
    assert result["messages"][-1].content == "How many days?"


def test_repeated_specialist_dispatch_does_not_repeat_tools():
    # The dispatcher advances in code rather than asking a model to select again.
    result = graph(
        [intake(True, "user@example.com"), *planning('analysis'), call("query_sales"),
         AIMessage(content="Done"), report(),  answer("Done")],
        [query_sales],
    ).invoke({"messages": [("user", "Sales")]})
    assert len(result["result_history"]) == 1
    assert len(result["analysis_result"]["tool_results"]) == 1


@pytest.mark.parametrize("text", ["", "Sent successfully", "Which recipient?", "An error occurred"])
def test_email_summary_cannot_claim_send_without_successful_tool(text):
    result = graph(
        [
            intake(True, "user@example.com"),
            *planning('analysis', 'email'),
            call("query_sales"),
            AIMessage(content="Done"),
            report(),
            
            AIMessage(content=text),
            answer("Sending was not confirmed"),
        ],
        [query_sales],
    ).invoke({"messages": [("user", "Analyze and email")]})
    assert result["email_result"]["status"] == "failed"
    assert result["email_result"]["tool_results"] == []
    assert result["email_result"]["question"] is None


@pytest.mark.parametrize("unexpected", [False, True])
def test_email_errors_are_not_classified_as_missing_input(unexpected):
    @tool
    def send_email() -> str:
        """Simulate a delivery failure without sending email."""
        if unexpected:
            raise RuntimeError("Unexpected delivery failure")
        raise ToolException("Delivery service unavailable")

    g = graph([
        intake(True, "user@example.com"), *planning('analysis', 'email'), call("query_sales"),
        AIMessage(content="Done"), report(),  call("send_email"),
        answer("Sending was not confirmed"),
    ], [query_sales, send_email])
    inputs = {"messages": [("user", "Analyze and email")]}
    if unexpected:
        with pytest.raises(RuntimeError, match="Unexpected delivery failure"):
            g.invoke(inputs)
    else:
        result = g.invoke(inputs)["email_result"]
        assert result["status"] == "failed"
        assert result["question"] is None
        assert result["tool_results"][0]["status"] == "error"
        assert result["tool_results"][0]["output"] == "Delivery service unavailable"


def test_declared_tool_error_collected():
    @tool
    def unavailable() -> str:
        """Return a declared business error."""
        raise ToolException("No data")

    result = graph(
        [
            intake(),
            *planning('analysis'),
            call("unavailable"),
            AIMessage(content="No data"),
            report("No data", "failed"),
            answer("No data"),
        ],
        [unavailable],
    ).invoke({"messages": [("user", "Analyze")]})
    assert result["analysis_result"]["tool_results"][0]["status"] == "error"
    assert result["analysis_result"]["tool_results"][0]["output"] == "No data"


def test_unexpected_tool_error_propagates():
    @tool
    def broken() -> str:
        """Raise a programming error."""
        raise RuntimeError("Unexpected failure")

    with pytest.raises(RuntimeError, match="Unexpected failure"):
        graph([intake(), *planning('analysis'), call("broken")], [broken]).invoke(
            {"messages": [("user", "Run")]}
        )


def test_invalid_tool_arguments_return_feedback():
    query_sales.handle_validation_error = "Invalid inputs"
    try:
        result = graph(analysis_flow(call("query_sales", branch=[])), [query_sales]).invoke(
            {"messages": [("user", "Sales")]}
        )
        assert result["analysis_result"]["tool_results"][0]["status"] == "error"
    finally:
        query_sales.handle_validation_error = False


@pytest.mark.parametrize("asynchronous", [False, True])
async def test_unknown_inventory_branch_error_retained(monkeypatch, asynchronous):
    import pandas as pd
    from src.tools import inventory

    monkeypatch.setattr(
        inventory,
        "load_inventory",
        lambda: pd.DataFrame(
            columns=["branch", "sku", "current_stock", "reserved_qty", "incoming_qty"]
        ),
    )
    g = graph(
        analysis_flow(call("query_inventory", branch_id="missing")), [inventory.query_inventory]
    )
    inputs = {"messages": [("user", "Inventory")]}
    result = await g.ainvoke(inputs) if asynchronous else g.invoke(inputs)
    # Requirement change: unknown IDs return an error instead of an empty result.
    outcome = result["analysis_result"]["tool_results"][0]
    assert outcome["status"] == "error"
    assert "Unknown branch: 'missing'" in outcome["output"]


def test_endless_specialist_tool_loop_is_bounded():
    # More tool requests than allowed before any structured report.
    with pytest.raises(GraphRecursionError):
        graph(
            [intake(), *planning('analysis'), *[call("query_sales") for _ in range(20)]],
            [query_sales],
            limit=8,
        ).invoke({"messages": [("user", "Sales")]})


def test_thread_isolation_and_followup_uses_prior_results():
    g = graph(
        [*analysis_flow(call("query_sales"), text="Sold 37 units."),
         reply("It was 37 units."), reply("Hello")],
        [query_sales],
        checkpointer=InMemorySaver(),
    )
    config = {"configurable": {"thread_id": "first"}}
    g.invoke({"messages": [("user", "Sales")]}, config)
    continued = g.invoke({"messages": [("user", "What was that number?")]}, config)
    separate = g.invoke({"messages": [("user", "Hi")]}, {"configurable": {"thread_id": "second"}})
    assert len(continued["messages"]) == 4
    assert continued["result_history"][0]["tool_results"][0]["output"]["units_sold"] == 37
    assert len(separate["messages"]) == 2
    assert not separate.get("result_history")


def test_direct_followup_with_values_absent_from_prior_results_is_delegated():
    g = graph(
        [*analysis_flow(call("query_sales"), text="Done"), reply("It was 37 units."),
         *planning('analysis'), AIMessage(content="Sold 37 units."), report()],
        [query_sales],
        checkpointer=InMemorySaver(),
    )
    config = {"configurable": {"thread_id": "ungrounded"}}
    g.invoke({"messages": [("user", "Sales")]}, config)
    result = g.invoke({"messages": [("user", "What was that number?")]}, config)
    assert [m.content for m in result["messages"]][-2:] == [
        "What was that number?", "Sold 37 units."
    ]
    assert len(result["result_history"]) == 2


def test_new_task_clears_current_results_but_keeps_history():
    g = graph(
        [*analysis_flow(call("query_sales")), *analysis_flow(call("query_sales", branch="Jeddah"))],
        [query_sales],
        checkpointer=InMemorySaver(),
    )
    config = {"configurable": {"thread_id": "new-task"}}
    g.invoke({"messages": [("user", "Riyadh sales")]}, config)
    result = g.invoke({"messages": [("user", "Jeddah sales")]}, config)
    assert len(result["result_history"]) == 2
    assert result["analysis_result"]["tool_results"][0]["output"]["branch"] == "Jeddah"


def test_report_failure_resumes_without_repeating_business_tools(monkeypatch):
    from langchain_core.runnables import RunnableLambda
    from src.schemas.specialist import SpecialistClassification

    attempts, calls = [], []

    def format_report(payload):
        attempts.append(payload)
        if len(attempts) == 1:
            raise RuntimeError("Formatter unavailable")
        return SpecialistClassification(status="completed", question=None)

    def structured_output(self, schema, *, method):
        assert schema is SpecialistClassification
        assert method == "json_schema"
        return RunnableLambda(format_report)

    monkeypatch.setattr(ScriptedModel, "with_structured_output", structured_output)

    @tool
    def save() -> str:
        """Record a controlled action."""
        calls.append(1)
        return '{"saved": true}'

    g = graph([intake(), *planning('analysis'), call("save"), AIMessage(content="Saved"),
                answer("Saved")], [save], checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "formatter-failure"}}
    with pytest.raises(RuntimeError, match="Formatter unavailable"):
        g.invoke({"messages": [("user", "Save")]}, config)
    result = g.invoke(None, config)
    assert calls == [1]
    assert len(attempts) == 2
    # Requirement change: final_response is sent as plain text after the JSON evidence.
    assert len(attempts[0]) == 3
    assert attempts[0][0][0] == "system"
    assert attempts[0][1] == ("user", json.dumps({
        "task_request": "Perform analysis work",
        # The reporter evaluates the checked specialist scope.
        "specialist_instruction": "Perform analysis work",
        "tool_evidence": [{"tool": "save", "status": "success"}],
    }))
    assert attempts[0][2] == ("user", "Saved")
    assert result["analysis_result"]["tool_results"][0]["output"] == {"saved": True}


ANALYSIS_MD = "## مقترح تزويد\n\n| الصنف | الكمية |\n|---|---|\n| X | 110 |"


def test_completed_analysis_is_the_final_message_without_chatting():
    responses = analysis_flow(call("query_sales"), text=ANALYSIS_MD)
    result = graph(responses, [query_sales]).invoke({"messages": [("user", "Propose")]})
    assert [(m.type, m.content) for m in result["messages"]] == [
        ("human", "Propose"), ("ai", ANALYSIS_MD)
    ]
    assert result["analysis_result"]["summary"] == ANALYSIS_MD
    assert result["analysis_result"]["tool_results"][0]["output"]["units_sold"] == 37
    history = dict(result["result_history"][-1])
    assert history.pop("agent") == "analysis"
    assert result["analysis_result"] == history
    assert result["phase"] == "intake" and result["task"] is None


def test_analysis_plus_email_appends_analysis_then_confirmation():
    @tool
    def send_email(recipient_email: str) -> str:
        """Send a controlled test email."""
        return json.dumps({"status": "sent", "message_id": "m1"})

    result = graph(
        [
            intake(True, "user@example.com"),
            *planning('analysis', 'email'),
            call("query_sales"),
            AIMessage(content=ANALYSIS_MD),
            report(ANALYSIS_MD),
            
            call("send_email", recipient_email="user@example.com"),
            
            answer("Sent to `user@example.com`."),
        ],
        [query_sales, send_email],
    ).invoke({"messages": [("user", "Propose and email")]})
    assert [m.content for m in result["messages"]] == [
        "Propose and email", ANALYSIS_MD, "Sent to `user@example.com`."
    ]


def test_clarification_appends_only_chattings_response():
    result = graph(
        [
            intake(),
            *planning('analysis'),
            AIMessage(content="How many days?"),
            report("Horizon missing", status="needs_input", question="How many days?"),
            answer("How many days should the forecast cover?"),
        ]
    ).invoke({"messages": [("user", "Forecast")]})
    assert result["analysis_result"]["question"] == "How many days?"
    assert [m.content for m in result["messages"]] == [
        "Forecast", "How many days should the forecast cover?"
    ]


def test_clarification_passes_full_analysis_text_to_chatting(monkeypatch):
    import src.graph as module

    contexts = []
    factory = module.chat_agent

    def capture(model, *args):
        agent = factory(model, *args)

        class Capture:
            def invoke(self, payload, config):
                contexts.append(json.loads(payload["messages"][-1].content))
                return agent.invoke(payload, config)

        return Capture()

    monkeypatch.setattr(module, "chat_agent", capture)
    text = "I need the milk SKU and the Jeddah branch ID.\n\nCan you provide these identifiers?"
    graph([
        intake(),
        *planning('analysis'),
        AIMessage(content=text),
        report(status="needs_input", question="Can you provide these identifiers?"),
        answer(text),
    ]).invoke({"messages": [("user", "Forecast milk in Jeddah")]})
    assert contexts[-1]["phase"] == "respond"
    assert contexts[-1]["specialist_instruction"] == text


def test_failed_analysis_is_explained_by_chatting_with_a_non_empty_reply():
    responses = [
        intake(),
        *planning('analysis'),
        AIMessage(content="Failed"),
        report("Failed", status="failed"),
    ]
    result = graph([*responses, answer("Could not load sales.")]).invoke(
        {"messages": [("user", "Sales")]}
    )
    assert [m.content for m in result["messages"]] == ["Sales", "Could not load sales."]
    with pytest.raises(ValueError, match="non-empty reply"):
        graph([*responses, answer("")]).invoke({"messages": [("user", "Sales")]})


def test_empty_standalone_reply_is_invalid():
    with pytest.raises(ValueError, match="non-empty reply"):
        graph([reply(" ")]).invoke({"messages": [("user", "Hi")]})


def test_followup_receives_full_history_including_analysis(monkeypatch):
    import src.graph as module

    seen = []
    factory = module.chat_agent

    def capture(model, *args):
        agent = factory(model, *args)

        class Capture:
            def invoke(self, payload, config):
                seen.append(payload["messages"])
                return agent.invoke(payload, config)

        return Capture()

    monkeypatch.setattr(module, "chat_agent", capture)
    g = graph([*analysis_flow(call("query_sales"), text=ANALYSIS_MD), reply("It was 110 units.")],
              [query_sales], checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "followup"}}
    first = g.invoke({"messages": [("user", "Propose")]}, config)
    result = g.invoke({"messages": [("user", "How many units?")]}, config)
    assert [m.content for m in seen[-1][:-1]] == ["Propose", ANALYSIS_MD, "How many units?"]
    context = json.loads(seen[-1][-1].content)
    assert "tool_results" not in seen[-1][-1].content
    assert [h["summary"] for h in context["result_history"]] == [ANALYSIS_MD]
    assert [m.content for m in result["messages"]] == [
        "Propose", ANALYSIS_MD, "How many units?", "It was 110 units."
    ]
    assert len(first["messages"]) == 2


def test_report_summary_is_exact_business_text():
    text = ANALYSIS_MD + "\n\n  109.2 → 110\n"
    result = graph([
        intake(), *planning('analysis'), AIMessage(content=text), report(),
    ]).invoke({"messages": [("user", "Analyze")]})
    assert result["analysis_result"]["summary"] == text


TASK_CONTEXT = dict(request="Email the report", context="", email_requested=True,
                    recipient_email="a@example.com", proposal_id="P-1")


def _tool(name, output, status="success"):
    return dict(tool_call_id=name + "-id", tool_name=name, status=status, output=output)


def test_non_analysis_contexts_get_verified_metadata_instead_of_tool_results():
    import copy

    from src.graph import _context

    proposal = _tool("propose_purchase_request", {"proposal_id": "P-2", "version": 1, "orders": []})
    failed = _tool("execute_proposal", "Donor missing or insufficient available stock", "error")
    rejected = _tool("execute_proposal", {"proposal_id": "P-1", "status": "rejected",
                                          "transfers_created": 0, "orders_created": 0})
    sent = _tool("send_email", {"status": "sent", "recipient_email": "a@example.com",
                                "message_id": "m1"})
    analysis = dict(status="failed", question=None, summary="Report", tool_results=[failed])
    email = dict(status="completed", question=None, summary="Sent", tool_results=[sent])
    state = {
        "messages": [], "phase": "respond", "task": TASK_CONTEXT,
        "specialist_instruction": "Explain", "analysis_result": analysis, "email_result": email,
        "analysis_generated_this_turn": False,
        "result_history": [
            {"agent": "analysis", "status": "completed", "question": None,
             "summary": "Proposal table", "tool_results": [proposal, rejected]},
            {"agent": "analysis", **analysis}, {"agent": "email", **email},
        ],
    }
    original = copy.deepcopy(state)

    for agent in ("chatting", "orchestrator", "email"):
        message = _context(state, "respond", agent).content
        context = json.loads(message)
        assert "tool_results" not in message
        assert context["task"] == TASK_CONTEXT
        assert context["specialist_instruction"] == "Explain"
        assert context["phase"] == "respond"
        assert context["analysis_result"] == {
            "status": "failed", "question": None, "summary": "Report",
            "verified": {"executions": [
                {"status": "error", "error": "Donor missing or insufficient available stock"}
            ]},
        }
        assert context["email_result"]["verified"] == {
            "email": {"status": "sent", "recipient_email": "a@example.com", "message_id": "m1"}
        }
        assert context["result_history"][0] == {
            "agent": "analysis", "status": "completed", "question": None,
            "summary": "Proposal table",
            "verified": {"saved_proposal_ids": ["P-2"], "executions": [
                {"proposal_id": "P-1", "status": "rejected",
                 "transfers_created": 0, "orders_created": 0}
            ]},
        }

    full = json.loads(_context(state, "working", "analysis").content)
    assert full["analysis_result"] == analysis
    assert full["result_history"] == state["result_history"]
    assert state == original


def test_failed_email_is_not_verified_as_sent():
    from src.graph import _compact

    result = _compact(dict(status="failed", question=None, summary="",
                           tool_results=[_tool("send_email", "Delivery service unavailable",
                                               "error")]))
    assert result["verified"] == {
        "email": {"status": "failed", "error": "Delivery service unavailable"}
    }


def test_proposal_followup_keeps_verified_id_without_tool_results(monkeypatch):
    import src.graph as module

    @tool
    def propose_purchase_request(forecast_period: int) -> str:
        """Save a controlled draft proposal."""
        return json.dumps({"proposal_id": "P-9", "version": 1, "purchase_orders": []})

    contexts = []
    factory = module.chat_agent

    def capture(model, *args):
        agent = factory(model, *args)

        class Capture:
            def invoke(self, payload, config):
                contexts.append(payload["messages"][-1].content)
                return agent.invoke(payload, config)

        return Capture()

    monkeypatch.setattr(module, "chat_agent", capture)
    g = graph(
        [*analysis_flow(call("propose_purchase_request", forecast_period=14), text="Draft P-9"),
         reply("It is P-9.")],
        [propose_purchase_request],
        checkpointer=InMemorySaver(),
    )
    config = {"configurable": {"thread_id": "proposal-followup"}}
    first = g.invoke({"messages": [("user", "Propose")]}, config)
    g.invoke({"messages": [("user", "Which proposal was that?")]}, config)
    followup = json.loads(contexts[-1])
    assert all("tool_results" not in c for c in contexts)
    assert followup["result_history"][0]["verified"] == {"saved_proposal_ids": ["P-9"]}
    assert followup["result_history"][0]["summary"] == "Draft P-9"
    assert first["result_history"][0]["tool_results"][0]["output"]["proposal_id"] == "P-9"
