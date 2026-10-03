"""Small contracts for decomposition, review, and specialist assignment."""

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Specialists = Literal["analysis", "email"]

class PlanStep(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^s\d+$", description="Step ID in order: s1, s2, ...")
    instruction: str = Field(min_length=1, description=(
        "What the user wants from this step, in the user's terms; not how to compute it."
    ))
    depends_on: list[str] = Field(description=(
        "Earlier step IDs (s1...) or earlier result IDs (R1...) whose results this step "
        "needs. An email step lists exactly the results it sends."
    ))


class Instructions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Loose safety net against injected or runaway plans; the prompt sets no step count.
    instructions: list[PlanStep] = Field(min_length=1, max_length=6, description=(
        "Specialist steps in the user's order; business analysis is grouped unless an "
        "email step separates it."
    ))

    @model_validator(mode="after")
    def validate_dependencies(self):
        seen = set()
        for step in self.instructions:
            if step.id in seen:
                raise ValueError(f"Duplicate step ID {step.id}.")
            for dependency in step.depends_on:
                if not re.fullmatch(r"[sR]\d+", dependency):
                    raise ValueError(f"{step.id} has an invalid dependency {dependency!r}.")
                if dependency.startswith("s") and dependency not in seen:
                    raise ValueError(f"{step.id} depends on {dependency}, not an earlier step.")
            seen.add(step.id)
        return self


class ReviewIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category: Literal[
        "missing_part", "extra_part", "wrong_order", "wrong_dependency", "changed_value"
    ] = Field(description="Kind of mismatch between the plan and the user's request.")
    evidence_quote: str = Field(description=(
        "Exact words copied from the user's messages that the issue relies on; for "
        "extra_part, exact words copied from the instruction that adds it."
    ))
    detail: str = Field(description="What is wrong and how the plan should change.")


class InstructionReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    issues: list[ReviewIssue] = Field(description=(
        "Empty only if faithful; otherwise each mismatch with its exact evidence quote."
    ))


class InstructionRoutes(BaseModel):
    model_config = ConfigDict(extra="forbid")
    next_steps: list[Specialists] = Field(
        min_length=1, max_length=6,
        description="One specialist per instruction, in the same order. Never rewrite instructions.",
    )
