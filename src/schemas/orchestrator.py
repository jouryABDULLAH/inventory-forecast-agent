from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

class OrchestratorDecision(BaseModel):
    
    model_config = ConfigDict(extra="forbid")
    
    next_step: Literal["analysis", "email"] = Field(
        description=(
            "Specialist to run next: analysis for business/inventory analysis, proposals, or "
            "execution; email for explicitly requested emailing of established results."
        )
    )

    instruction: str = Field(description=(
        "Assignment for the selected specialist, referencing the request, relevant scope, "
        "and established results. Never include answers, figures, or conclusions; do not "
        "invent facts or approval."
    ))
