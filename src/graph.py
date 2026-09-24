"""Agent Graph"""

from collections.abc import Sequence

from langchain_core.language_models import BaseChatModel
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from src.config import Settings
from src.model import create_model
from src.nodes.agent import inventory_agent
from src.state import AgentState
from src.tools import get_tools


def build_graph(
    *,
    model: BaseChatModel | None = None,
    tools: Sequence[BaseTool] | None = None,
    settings: Settings | None = None,
    checkpointer: BaseCheckpointSaver | None = None,
) -> CompiledStateGraph:
    """Construct a fresh graph; inject a model for offline testing.

    Pass a checkpointer for standalone persistence and supply thread_id on calls.
    The LangGraph server manages its own persistence, so none is wired by default.
    Nodes are async: use ainvoke / astream.
    """
    settings = settings if settings is not None else Settings()
    model = model if model is not None else create_model(settings)
    registered_tools = list(tools) if tools is not None else get_tools()

    builder = StateGraph(AgentState)

    builder.add_node("agent", inventory_agent(model, registered_tools))

    builder.add_edge(START, "agent")
    builder.add_edge("agent", END)

    graph = builder.compile(checkpointer=checkpointer, name="inventory_agent")

    return graph.with_config({"recursion_limit": settings.recursion_limit})


def make_graph(config: RunnableConfig) -> CompiledStateGraph:
    """LangGraph server factory; importing this module never creates an API client."""
    return build_graph()
