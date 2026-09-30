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

    ## plam
