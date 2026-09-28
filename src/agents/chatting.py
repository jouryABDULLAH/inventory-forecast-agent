"""Chatting agent set up"""


from langchain.agents import AgentState, create_agent
from langchain_core.language_models import BaseChatModel
from langgraph.graph.state import CompiledStateGraph


from src.schemas.chatting import ChatDecision, ChatReply

from src.middlewares.tool_errors import ToolErrorMiddleware
from src.prompts.chatting_prompt import CHATTING_PROMPT


def chat_agent(
    model: BaseChatModel, response_format: type[ChatDecision | ChatReply] = ChatDecision
) -> CompiledStateGraph:
    """Return a runnable create_agent; ChatReply is used for the respond phase."""
    return create_agent(
        model=model,
        tools=[],
        system_prompt=CHATTING_PROMPT,
        state_schema=AgentState,
        response_format=response_format,
        name="chatting",
    )
