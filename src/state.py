"""States"""

from typing import Any, Literal

from langchain.agents import AgentState as AgentState
from pydantic import ConfigDict, with_config
from typing_extensions import TypedDict

Specialist = Literal["analysis", "email"]

@with_config(ConfigDict(extra="forbid"))
class TaskContext(TypedDict):
    request: str
    context: str  # for email summary
    email_requested: bool
    recipient_email: str | None
    proposal_id: str | None

@with_config(ConfigDict(extra="forbid"))
class PlanStep(TypedDict):
    id: str
    specialist: Specialist 
    goal: str
    # depends_on: list[str] 

class WorkflowState(AgentState):
    response_language: str
    email_language: str
    phase: Literal[
        "intake",  # intepret request / new user messages
        "working",  # orchestrator and specialist are handling the task
        "resume",  # continue a blocked plan at its blocked step, without re-planning
        "respond",  # present results / final response
    ]

    task: TaskContext | None
    
    # plan-then-execute state here. default none
    plan: list[PlanStep] | None
    latest_user_message: str
    plan_id: str | None
    instructions: list[dict[str, Any]]  # PlanStep records: id, instruction, depends_on.
    step_results: dict[str, dict[str, Any]]  # SpecialistResult records keyed by step ID.

    # Snapshot of a plan waiting for user input: plan_id, step_id, step_index, question,
    # instructions, instruction_routes, step_results, task.
    blocked_plan: dict[str, Any] | None
    comparison_issues: list[str]
    decomposition_attempts: int
    instruction_routes: list[Specialist]
    instruction_idx: int


    next_step: Literal["analysis", "email", "chatting", "end"]
    specialist_instruction: str | None  # Checked instruction selected by route, or a code-generated reply instruction.

    # JSON-serializable SpecialistResult records, validated by the node wrappers.
    analysis_result: dict[str, Any] | None
    email_result: dict[str, Any] | None
    pending_email: dict[str, Any] | None  # Saved email fields, ID/version and status.
    email_action: dict[str, Any] | None  # UI Send/Discard for an exact draft version.
    email_continuation: dict[str, Any] | None  # Remaining ordered plan, waiting for draft send.

    result_history: list[dict[str, Any]]  # Code-collected prior results for follow-up questions.
