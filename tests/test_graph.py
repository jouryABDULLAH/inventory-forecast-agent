"""Exercise real graph routing with a deterministic model and no API calls."""

import json
from typing import Literal

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.errors import GraphRecursionError

from src.config import Settings
from src.graph import build_graph


class ScriptedModel(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, *args, **kwargs):
        # BaseChatModel assigns IDs in place; never reuse the stored response.
        return super()._generate(*args, **kwargs).model_copy(deep=True)


def tool_call(**overrides) -> AIMessage:
    args = {"start_date": "2026-09-01", "end_date": "2026-09-21", "period": "daily"}
    args.update(overrides)
    return AIMessage(
        content="",
        tool_calls=[{"name": "query_sales", "args": args, "id": "call-1"}],
    )


@pytest.fixture
def sales_tool():
    # A deterministic test double without data-source calls.
    @tool
    def query_sales(
        start_date: str, end_date: str, period: Literal["daily", "weekly"] = "daily"
    ) -> dict[str, int]:
        """Return a fixed sales result for graph tests."""
        return {"units_sold": 37}

    query_sales.handle_validation_error = "Invalid inputs"
    return query_sales


@pytest.fixture
def settings():
    return Settings(_env_file=None, recursion_limit=10)


async def test_tool_round_trip_preserves_history(settings, sales_tool):
    model = ScriptedModel(responses=[tool_call(), AIMessage(content="Sold 37 units.")])
    graph = build_graph(model=model, tools=[sales_tool], settings=settings)
    original = {"messages": [HumanMessage(content="Summarize sales.")]}
    result = await graph.ainvoke(original)

    assert len(original["messages"]) == 1
    messages = result["messages"]
    assert [type(message) for message in messages] == [
        HumanMessage,
        AIMessage,
        ToolMessage,
        AIMessage,
    ]
    assert messages[2].tool_call_id == "call-1"
    assert json.loads(messages[2].content) == {"units_sold": 37}
    assert messages[-1].content == "Sold 37 units."
    assert not any(isinstance(message, SystemMessage) for message in messages)


@pytest.mark.parametrize("asynchronous", [False, True])
async def test_empty_inventory_result_is_json_text(settings, monkeypatch, asynchronous):
    import pandas as pd
    from langchain_groq.chat_models import _convert_message_to_dict

    from src.tools import inventory

    monkeypatch.setattr(
        inventory,
        "load_inventory",
        lambda: pd.DataFrame(
            columns=["branch", "sku", "current_stock", "reserved_qty", "incoming_qty"]
        ),
    )
    response = AIMessage(
        content="",
        tool_calls=[
            {
                "name": "query_inventory",
                "args": {"branch_id": "missing"},
                "id": "empty-inventory",
            }
        ],
    )
    graph = build_graph(
        model=ScriptedModel(responses=[response, AIMessage(content="No matches.")]),
        tools=[inventory.query_inventory],
        settings=settings,
    )
    inputs = {"messages": [("user", "Check inventory.")]}
    result = await graph.ainvoke(inputs) if asynchronous else graph.invoke(inputs)
    message = result["messages"][2]
    assert message.content == "[]"
    assert message.status == "success"
    assert message.tool_call_id == "empty-inventory"
    assert _convert_message_to_dict(message)["content"] == "[]"
    assert result["messages"][-1].content == "No matches."


async def test_answer_without_tools_exits(settings):
    graph = build_graph(
        model=ScriptedModel(responses=[AIMessage(content="What is your lead time?")]),
        tools=[],
        settings=settings,
    )
    result = await graph.ainvoke({"messages": [("user", "Help me plan.")]})
    assert len(result["messages"]) == 2
    assert result["messages"][-1].content == "What is your lead time?"


def test_graph_has_only_the_agent_node(settings):
    graph = build_graph(
        model=ScriptedModel(responses=[AIMessage(content="OK")]), tools=[], settings=settings
    )
    assert set(graph.get_graph().nodes) == {"__start__", "agent", "__end__"}
    assert {(edge.source, edge.target) for edge in graph.get_graph().edges} == {
        ("__start__", "agent"),
        ("agent", "__end__"),
    }


async def test_declared_tool_error_returns_to_model(settings):
    from langchain_core.tools import ToolException

    @tool
    def unavailable_inventory() -> str:
        """Simulate a recoverable data failure."""
        raise ToolException("Inventory is unavailable.")

    response = AIMessage(
        content="",
        tool_calls=[
            {
                "name": "unavailable_inventory",
                "args": {},
                "id": "inventory-1",
            }
        ],
    )
    graph = build_graph(
        model=ScriptedModel(responses=[response, AIMessage(content="Inventory is unavailable.")]),
        tools=[unavailable_inventory],
        settings=settings,
    )
    result = await graph.ainvoke({"messages": [("user", "Check inventory.")]})
    tool_result = result["messages"][2]
    assert tool_result.status == "error"
    assert tool_result.tool_call_id == "inventory-1"
    assert "Inventory is unavailable" in tool_result.content
    assert result["messages"][-1].content == "Inventory is unavailable."


async def test_unexpected_tool_error_propagates(settings):
    @tool
    def broken_tool() -> str:
        """Demonstrate an unexpected implementation error."""
        raise RuntimeError("Unexpected failure")

    response = AIMessage(
        content="", tool_calls=[{"name": "broken_tool", "args": {}, "id": "broken-1"}]
    )
    graph = build_graph(
        model=ScriptedModel(responses=[response]), tools=[broken_tool], settings=settings
    )
    with pytest.raises(RuntimeError, match="Unexpected failure"):
        await graph.ainvoke({"messages": [("user", "Run the tool.")]})


async def test_invalid_tool_arguments_return_feedback(settings, sales_tool):
    graph = build_graph(
        model=ScriptedModel(responses=[tool_call(period="invalid"), AIMessage(content="Retry.")]),
        tools=[sales_tool],
        settings=settings,
    )
    result = await graph.ainvoke({"messages": [("user", "Calculate.")]})
    tool_result = result["messages"][2]
    assert isinstance(tool_result, ToolMessage)
    assert tool_result.status == "error"
    assert "Invalid inputs" in tool_result.content


async def test_endless_tool_loop_is_bounded(settings, sales_tool):
    settings.recursion_limit = 4
    graph = build_graph(
        model=ScriptedModel(responses=[tool_call()]), tools=[sales_tool], settings=settings
    )
    with pytest.raises(GraphRecursionError):
        await graph.ainvoke({"messages": [("user", "Calculate.")]})


async def test_checkpoint_history_is_isolated_by_thread(settings):
    graph = build_graph(
        model=ScriptedModel(responses=[AIMessage(content="OK")]),
        settings=settings,
        checkpointer=InMemorySaver(),
    )
    first_thread = {"configurable": {"thread_id": "first"}}
    await graph.ainvoke({"messages": [("user", "First turn.")]}, first_thread)
    continued = await graph.ainvoke({"messages": [("user", "Second turn.")]}, first_thread)
    separate = await graph.ainvoke(
        {"messages": [("user", "Another conversation.")]},
        {"configurable": {"thread_id": "second"}},
    )
    assert len(continued["messages"]) == 4
    assert len(separate["messages"]) == 2
