"""Chatting agent set up"""


from langchain.agents import AgentState, create_agent
from langchain_core.language_models import BaseChatModel
from langgraph.graph.state import CompiledStateGraph


from langchain.agents.structured_output import ToolStrategy
from src.schemas.chatting import ChatDecision

from src.middlewares.tool_errors import ToolErrorMiddleware
from src.prompts.chatting_prompt import CHATTING_PROMPT


def chat_agent(model: BaseChatModel) -> CompiledStateGraph:
    """Return a runnable create_agent that owns tool binding, execution, and routing."""
    return create_agent(
        model=model,
        tools=[],
        system_prompt=CHATTING_PROMPT,
        state_schema=AgentState,
        response_format=ToolStrategy(ChatDecision),
        name="chatting",
        middleware=[ToolErrorMiddleware()],
    )
