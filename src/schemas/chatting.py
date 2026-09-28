from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.state import TaskContext


class ChatDecision(BaseModel):
    
    model_config = ConfigDict(extra="forbid")


    # needs_work=False: a reply is required; end the turn. 
    # needs_work=True: a task is required; route to the orchestrator.
    needs_work: bool = Field(description=(
        "Delegate business requests and follow-up answers, even with missing inputs. "
        "If false, provide a reply; if true, provide a task."
    ))
    reply: str | None = Field(description=(
        "Direct greeting during intake, or supplied results during respond. "
        "Relay only clarification requested by the orchestrator or specialist; never invent it. "
        "Use null when delegating a task."
    ))
    task: TaskContext | None = Field(description=(
        "Request and relevant established context for the orchestrator, including "
        "explicit email intent, recipient, and proposal ID when known. "
        "Use null for a direct reply."
    ))

    @model_validator(mode="after")
    def validate_decision(self):
        if self.needs_work:
            if self.task is None or not self.task["request"].strip():
                raise ValueError("A delegated decision requires a non-empty task request.")
            if self.reply is not None:
                raise ValueError("A delegated decision must not include a direct reply.")
        elif not self.reply or not self.reply.strip() or self.task is not None:
            raise ValueError("A direct decision requires a non-empty reply and no task.")
        return self
