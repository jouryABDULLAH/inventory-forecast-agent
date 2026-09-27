from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ToolResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool_call_id: str = Field(
        description="ID of the tool call that produced this result."
    )
    tool_name: str = Field(
        description="Name of the tool that was called."
    )
    output: Any = Field(
        description="Actual tool output collected by code, not recreated by the model."
    )


class SpecialistResult(BaseModel):
    
    model_config = ConfigDict(extra="forbid")
    
    status: Literal["completed", "needs_input", "failed"] = Field(
        description="Whether the assigned task finished, needs user input, or failed."
    )
    summary: str = Field(
        description="Brief explanation grounded in the actual tool results."
    )
    data: dict[str, Any] = Field( # structured results like proposal info
        description="Exact structured tool results, preserving IDs, quantities, and outcomes."
    )
    tool_results: list[ToolResult] = Field(
        default_factory=list,
        description="Tool results collected during the current specialist invocation, "
        "in message order. Repeated calls to the same tool remain separate entries."
    )
    question: str | None = Field(
        default=None,
        description="Question for the user when status is needs_input; otherwise null."
    )
