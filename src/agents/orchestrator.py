"""Choose the next outer graph node; business tools belong to specialists."""

from langchain.agents import create_agent
from langchain.agents.structured_output import ToolStrategy
from langchain_core.language_models import BaseChatModel
from langgraph.graph.state import CompiledStateGraph

from src.prompts.orchestrator_prompt import ORCHESTRATOR_PROMPT
from src.schemas.orchestrator import OrchestratorDecision


def orchestrator_agent(model: BaseChatModel) -> CompiledStateGraph:
    return create_agent(
        model=model,
        tools=[],
        system_prompt=ORCHESTRATOR_PROMPT,
        response_format=ToolStrategy(OrchestratorDecision),
        name="orchestrator",
    )
