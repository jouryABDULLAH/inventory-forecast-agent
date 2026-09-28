"""Real four-node routing, isolated outputs, errors, and thread state without providers."""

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


def test_graph_has_exactly_four_outer_nodes():
    g = graph([reply()])
    assert set(g.get_graph().nodes) == {
        "__start__",
        "__end__",
        "chatting",
        "orchestrator",
        "analysis",
        "email",
    }
    edges = {(e.source, e.target) for e in g.get_graph().edges}
    assert ("analysis", "orchestrator") in edges
    assert ("email", "orchestrator") in edges
    assert ("chatting", "__end__") in edges
    assert ("orchestrator", "email") in edges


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
        route("analysis"),
        call("query_sales"),
        AIMessage(content="Done"),
        report(),
        route("email"),
        call("send_email", recipient_email="user@example.com"),
        route("chatting"),
        answer("Analysis emailed."),
    ]
    result = graph(responses, [query_sales, send_email]).invoke(
        {"messages": [("user", "Analyze and email")]}
    )
    assert sends == ["user@example.com"]
    assert seen[0]["analysis_result"]["tool_results"][0]["output"]["units_sold"] == 37
    assert result["email_result"]["tool_results"][0]["output"]["message_id"] == "m1"
    assert result["email_result"]["status"] == "completed"
    assert result["email_result"]["question"] is None


@pytest.mark.parametrize(
    "requested,recipient", [(False, None), (True, None), (True, "user@example.com")]
)
def test_email_requires_intent_recipient_and_established_results(requested, recipient):
    result = graph(
        [intake(requested, recipient), route("email"), answer("Need clarification")]
    ).invoke({"messages": [("user", "Help")]})
    assert result["messages"][-1].content == "Need clarification"
    assert result.get("email_result") is None


def test_needs_input_returns_to_chatting_without_extra_orchestrator_call():
    result = graph(
        [
            intake(),
            route("analysis"),
            AIMessage(content="How many days?"),
            report(status="needs_input", question="How many days?"),
            answer("How many days?"),
        ]
    ).invoke({"messages": [("user", "Forecast")]})
    assert result["analysis_result"]["status"] == "needs_input"
    assert result["messages"][-1].content == "How many days?"


def test_repeated_specialist_dispatch_does_not_repeat_tools():
    result = graph(
        [*analysis_flow(call("query_sales"))[:-2], route("analysis"), answer("Done")], [query_sales]
    ).invoke({"messages": [("user", "Sales")]})
    assert len(result["result_history"]) == 1
    assert len(result["analysis_result"]["tool_results"]) == 1


@pytest.mark.parametrize("text", ["", "Sent successfully", "Which recipient?", "An error occurred"])
def test_email_summary_cannot_claim_send_without_successful_tool(text):
    result = graph(
        [
            intake(True, "user@example.com"),
            route("analysis"),
            call("query_sales"),
            AIMessage(content="Done"),
            report(),
            route("email"),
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
        intake(True, "user@example.com"), route("analysis"), call("query_sales"),
        AIMessage(content="Done"), report(), route("email"), call("send_email"),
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
            route("analysis"),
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
        graph([intake(), route("analysis"), call("broken")], [broken]).invoke(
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
async def test_empty_inventory_output_retained(monkeypatch, asynchronous):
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
    assert result["analysis_result"]["tool_results"][0]["output"] == []


def test_endless_specialist_tool_loop_is_bounded():
    # More tool requests than allowed before any structured report.
    with pytest.raises(GraphRecursionError):
        graph(
            [intake(), route("analysis"), *[call("query_sales") for _ in range(20)]],
            [query_sales],
            limit=8,
        ).invoke({"messages": [("user", "Sales")]})


def test_thread_isolation_and_followup_uses_prior_results():
    g = graph(
        [*analysis_flow(call("query_sales")), reply("It was 37 units."), reply("Hello")],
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

    g = graph([intake(), route("analysis"), call("save"), AIMessage(content="Saved"),
               route("chatting"), answer("Saved")], [save], checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "formatter-failure"}}
    with pytest.raises(RuntimeError, match="Formatter unavailable"):
        g.invoke({"messages": [("user", "Save")]}, config)
    result = g.invoke(None, config)
    assert calls == [1]
    assert len(attempts) == 2
    assert len(attempts[0]) == 2
    assert attempts[0][0][0] == "system"
    assert attempts[0][1] == ("user", "Saved")
    assert result["analysis_result"]["tool_results"][0]["output"] == {"saved": True}


ANALYSIS_MD = "## مقترح تزويد\n\n| الصنف | الكمية |\n|---|---|\n| X | 110 |"


def test_analysis_only_is_displayed_without_repeating_it_in_reply():
    responses = analysis_flow(call("query_sales"), text=ANALYSIS_MD)
    result = graph([*responses[:-1], answer("")], [query_sales]).invoke(
        {"messages": [("user", "Propose")]}
    )
    assert result["analysis_generated_this_turn"] is True
    assert result["analysis_result"]["summary"] == ANALYSIS_MD
    history = dict(result["result_history"][-1])
    assert history.pop("agent") == "analysis"
    assert result["analysis_result"] == history
    assert result["messages"][-1].content == ""


def test_analysis_plus_email_reply_only_accompanies_analysis():
    @tool
    def send_email(recipient_email: str) -> str:
        """Send a controlled test email."""
        return json.dumps({"status": "sent", "message_id": "m1"})

    result = graph(
        [
            intake(True, "user@example.com"),
            route("analysis"),
            call("query_sales"),
            AIMessage(content=ANALYSIS_MD),
            report(ANALYSIS_MD),
            route("email"),
            call("send_email", recipient_email="user@example.com"),
            route("chatting"),
            answer("Sent to `user@example.com`."),
        ],
        [query_sales, send_email],
    ).invoke({"messages": [("user", "Propose and email")]})
    assert result["analysis_generated_this_turn"] is True
    assert result["analysis_result"]["summary"] == ANALYSIS_MD
    assert result["messages"][-1].content == "Sent to `user@example.com`."


def test_clarification_question_is_displayed_as_analysis():
    result = graph(
        [
            intake(),
            route("analysis"),
            AIMessage(content="How many days?"),
            report("Horizon missing", status="needs_input", question="How many days?"),
            answer(""),
        ]
    ).invoke({"messages": [("user", "Forecast")]})
    assert result["analysis_generated_this_turn"] is True
    assert result["analysis_result"]["question"] == "How many days?"
    assert result["messages"][-1].content == ""


def test_failed_analysis_is_not_displayed_and_requires_reply():
    responses = [
        intake(),
        route("analysis"),
        AIMessage(content="Failed"),
        report("Failed", status="failed"),
    ]
    result = graph([*responses, answer("Could not load sales.")]).invoke(
        {"messages": [("user", "Sales")]}
    )
    assert result["analysis_generated_this_turn"] is False
    assert result["messages"][-1].content == "Could not load sales."
    with pytest.raises(ValueError, match="non-empty reply"):
        graph([*responses, answer("")]).invoke({"messages": [("user", "Sales")]})


def test_empty_standalone_reply_is_invalid():
    with pytest.raises(ValueError, match="non-empty reply"):
        graph([reply(" ")]).invoke({"messages": [("user", "Hi")]})


def test_followup_does_not_redisplay_previous_analysis():
    g = graph(
        [*analysis_flow(call("query_sales"), text=ANALYSIS_MD)[:-1], answer(""),
         reply("It was 110 units.")],
        [query_sales],
        checkpointer=InMemorySaver(),
    )
    config = {"configurable": {"thread_id": "followup"}}
    assert g.invoke({"messages": [("user", "Propose")]}, config)["analysis_generated_this_turn"]
    result = g.invoke({"messages": [("user", "How many units?")]}, config)
    assert result["analysis_generated_this_turn"] is False
    assert result["analysis_result"]["summary"] == ANALYSIS_MD
    assert result["messages"][-1].content == "It was 110 units."


def test_intake_context_resets_flag_but_preserves_history(monkeypatch):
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
    g = graph([*analysis_flow(text=ANALYSIS_MD)[:-1], answer(""), reply("Hello")],
              checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "intake-context"}}
    first = g.invoke({"messages": [("user", "Analyze")]}, config)
    second = g.invoke({"messages": [("user", "Hello")]}, config)
    assert [c["analysis_generated_this_turn"] for c in contexts] == [False, True, False]
    assert contexts[-1]["result_history"] == first["result_history"]
    assert second["analysis_generated_this_turn"] is False


def test_report_summary_is_exact_business_text():
    text = ANALYSIS_MD + "\n\n  109.2 → 110\n"
    result = graph([
        intake(), route("analysis"), AIMessage(content=text), report(),
        route("chatting"), answer(""),
    ]).invoke({"messages": [("user", "Analyze")]})
    assert result["analysis_result"]["summary"] == text
