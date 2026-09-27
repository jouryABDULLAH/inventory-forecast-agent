"""Email agent set up"""




from langchain.agents import create_agent
from langchain_core.language_models import BaseChatModel
from langgraph.graph.state import CompiledStateGraph


from langchain.agents.structured_output import ToolStrategy
from src.schemas.specialist import SpecialistReport

from src.middlewares.tool_errors import ToolErrorMiddleware
from src.state import AgentState
from src.prompts.email_prompt import EMAILING_PROMPT
from src.tools.email import send_email


EMAIL_TOOLS = (
    send_email,
)

def email_agent(model: BaseChatModel) -> CompiledStateGraph:
    """Return a runnable create_agent that owns tool binding, execution, and routing."""
    return create_agent(
        model=model,
        tools=list(EMAIL_TOOLS),
        system_prompt=EMAILING_PROMPT,
        state_schema=AgentState,
        response_format=ToolStrategy(SpecialistReport),
        name="email",
        middleware=[ToolErrorMiddleware()],
    )
