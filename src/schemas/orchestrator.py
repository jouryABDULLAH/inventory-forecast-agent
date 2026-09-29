from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

class OrchestratorDecision(BaseModel):
    
    model_config = ConfigDict(extra="forbid")
    
    next_step: Literal["analysis", "email", "chatting"] = Field(
        description=(
            "Next graph node: analysis for business/inventory analysis, proposals, or execution; "
            "email for explicitly requested emailing of established results; "
            "chatting when work is complete, or to relay a specialist's needs_input question."
        )
    )
    
    instruction: str = Field(description=(
        "Focused instructions for the selected node/specialist, referencing the request, "
        "relevant scope, and established results. For chatting, specify the outcome "
        "to explain or pass the specialist's needs_input question unchanged. "
        "Do not invent facts or approval."
    ))
