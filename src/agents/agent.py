"""Create the agent subgraph with LangChain's built-in model/tool loop."""

from collections.abc import Sequence

from langchain.agents import create_agent
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool
from langgraph.graph.state import CompiledStateGraph

from src.middlewares.tool_errors import ToolErrorMiddleware
from src.prompts.system_prompt import SYSTEM_PROMPT
from src.state import AgentState


def inventory_agent(model: BaseChatModel, tools: Sequence[BaseTool]) -> CompiledStateGraph:
    """Return a runnable create_agent that owns tool binding, execution, and routing."""
    return create_agent(
        model=model,
        tools=list(tools),
        system_prompt=SYSTEM_PROMPT,
        state_schema=AgentState,
        middleware=[ToolErrorMiddleware()],
    )
