from pydantic import BaseModel, ConfigDict, Field

from src.state import TaskContext


class ChatDecision(BaseModel):
    
    model_config = ConfigDict(extra="forbid")


    # needs_work=False: a reply is required; end the turn. 
    # needs_work=True: a task is required; route to the orchestrator.
    needs_work: bool = Field(description=(
        "Whether the request requires orchestration or specialist work. "
        "If false, provide a reply; if true, provide a task."
    ))
    reply: str | None = Field(default=None, description=(
        "User-facing answer or clarification when no specialist work is needed. "
        "Use null when delegating a task."
    ))
    task: TaskContext | None = Field(default=None, description=(
        "Request and relevant established context for the orchestrator, including "
        "explicit email intent, recipient, and proposal ID when known. "
        "Use null for a direct reply."
    ))
