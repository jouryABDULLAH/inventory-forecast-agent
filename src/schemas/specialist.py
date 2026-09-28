from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ToolResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool_call_id: str = Field(
        description="ID of the tool call that produced this result."
    )
    tool_name: str = Field(
        description="Name of the tool that was called."
    )
    status: Literal["success", "error"] = Field(
        description="Status collected from the actual tool message, not inferred by the model."
    )
    output: Any = Field(
        description="Actual tool output collected by code, not recreated by the model."
    )


class SpecialistClassification(BaseModel):
    """Reporter classification; it does not generate or rewrite the analysis text."""
    
    model_config = ConfigDict(extra="forbid")
    
    status: Literal["completed", "needs_input", "failed"] = Field(
        description="Whether the assigned task finished, needs user input, or failed."
    )
    question: str | None = Field(
        description="Question for the user when status is needs_input; otherwise null."
    )

    @model_validator(mode="after")
    def validate_question(self):
        if self.status == "needs_input":
            if not self.question or not self.question.strip():
                raise ValueError("needs_input requires a non-empty question.")
        elif self.question is not None:
            raise ValueError("question must be null unless status is needs_input.")
        return self


class SpecialistReport(SpecialistClassification):
    """Classification plus the original analysis text or a code-built email summary."""

    summary: str = Field(
        description="Original specialist explanation, preserved by code."
    )


class SpecialistResult(SpecialistReport):
    """Graph-facing result with tool messages attached by the node wrapper."""

    tool_results: list[ToolResult] = Field(
        default_factory=list,
        description="Authoritative tool results collected by code during this invocation, "
        "in message order, preserving repeated calls."
    )
