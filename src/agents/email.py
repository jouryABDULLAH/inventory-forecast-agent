"""Build the email specialist with its own tool set."""

from collections.abc import Sequence

from langchain.agents import create_agent
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool
from langgraph.graph.state import CompiledStateGraph

from src.middlewares.email_language import EmailLanguageMiddleware
from src.middlewares.tool_errors import ToolErrorMiddleware
from src.prompts.email_prompt import EMAILING_PROMPT
from src.state import AgentState
from src.tools.email import draft_email, send_saved_email

EMAIL_TOOLS = (draft_email, send_saved_email)


def email_agent(
    model: BaseChatModel, *, tools: Sequence[BaseTool] | None = None, translator=None
) -> CompiledStateGraph:
    """Return a runnable create_agent that owns tool binding, execution, and routing."""
    return create_agent(
        model=model,
        # Finish immediately after delivery; no fallible model formatting after sending.
        tools=[
            t.model_copy(update={"return_direct": True})
            for t in (EMAIL_TOOLS if tools is None else tools)
        ],
        system_prompt=EMAILING_PROMPT,
        state_schema=AgentState,
        name="email",
        middleware=[
            ToolErrorMiddleware(),
            *([EmailLanguageMiddleware(translator)] if translator is not None else []),
        ],
    )
