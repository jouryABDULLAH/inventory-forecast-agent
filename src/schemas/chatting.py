from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.state import TaskContext


class ChatDecision(BaseModel):
    
    model_config = ConfigDict(extra="forbid")


    # needs_work=False: a reply is required; end the turn. 
    # needs_work=True: a task is required; route to the orchestrator.
    needs_work: bool = Field(description=(
        "Delegate business requests, follow-up answers, and follow-up questions about "
        "earlier results, even with missing inputs. "
        "If false, provide a reply; if true, provide a task."
    ))
    reply: str | None = Field(description=(
        "Direct greeting during intake, or supplied results during respond. "
        "Relay only clarification requested by the orchestrator or specialist; never invent it. "
        "Use null when delegating a task."
    ))
    task: TaskContext | None = Field(description=(
        "Request and relevant established context for the orchestrator, including "
        "email intent (an email request, or a change to pending_email), recipient, and "
        "proposal ID when known. "
        "Use null for a direct reply."
    ))
    resume_plan_id: str | None = Field(description=(
        "The blocked plan's ID when the latest message answers its pending question; "
        "otherwise null."
    ))
    replace_blocked_plan: bool = Field(description=(
        "True only when the user clearly cancels the blocked plan or starts a replacement task."
    ))
    saved_email_action: Literal["send", "discard"] | None = Field(description=(
        "Set when pending_email is open and the latest message asks to send it as it stands "
        "(\"ارسله\", \"send it\") or to discard it. Null for an edit or anything else."
    ))

    @model_validator(mode="after")
    def validate_decision(self):
        if self.saved_email_action and (self.needs_work or self.resume_plan_id):
            raise ValueError("A saved-email action is handled by code, not by a delegated task.")
        if self.resume_plan_id and self.replace_blocked_plan:
            raise ValueError("A decision cannot both resume and replace the blocked plan.")
        if self.resume_plan_id and not self.needs_work:
            raise ValueError("Resuming a blocked plan requires a delegated task.")
        if self.needs_work:
            if self.task is None or not self.task["request"].strip():
                raise ValueError("A delegated decision requires a non-empty task request.")
            if self.reply is not None:
                raise ValueError("A delegated decision must not include a direct reply.")
        # An empty final reply is allowed only when the graph displays this turn's analysis.
        elif self.task is not None:
            raise ValueError("A direct decision must not include a task.")
        return self


class ChatReply(BaseModel):
    """Respond-phase output: a reply only, so the final response cannot delegate."""

    model_config = ConfigDict(extra="forbid")

    reply: str | None = Field(description=(
        "Supplied results or the supplied clarification question for the user. "
        "Empty only when this turn's displayed analysis is the whole answer."
    ))
