"""States"""

from typing import Any, Literal

from langchain.agents import AgentState as AgentState
from pydantic import ConfigDict, with_config
from typing_extensions import TypedDict


@with_config(ConfigDict(extra="forbid"))
class TaskContext(TypedDict):
    request: str
    context: str  # for email summary
    email_requested: bool
    recipient_email: str | None
    proposal_id: str | None


class WorkflowState(AgentState):
    response_language: str
    email_language: str
    phase: Literal[
        "intake",  # intepret request / new user messages
        "working",  # orchestrator and specialist are handling the task
        "respond",  # present results / final response
    ]

    task: TaskContext | None
    
    # plan-then-execute state here. default none
    # plan
    # step_idx

    next_step: Literal["analysis", "email", "chatting"]
    specialist_instruction: str | None  # Written by orchestrator, read by the selected node.

    # JSON-serializable SpecialistResult records, validated by the node wrappers.
    analysis_result: dict[str, Any] | None
    email_result: dict[str, Any] | None
    # analysis_generated_this_turn: bool  # The UI displays this turn's analysis_result.

    result_history: list[dict[str, Any]]  # Code-collected prior results for follow-up questions.
