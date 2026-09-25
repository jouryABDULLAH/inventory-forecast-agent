"""Agent's State"""

from langchain.agents import AgentState as BaseAgentState
from pydantic import BaseModel, ConfigDict, Field

from typing import Literal

from langchain.agents import AgentState


class AppState(AgentState, total=False):

    model_config = ConfigDict(extra="forbid") # type: ignore
    route: Literal["chat", "inventory_operations"]

    # Inputs needed by inventory_operations
    forecast_period: int
    target_branch_id: str | None
    product_id: str | None
    start_date: str | None
    end_date: str | None
    period_unit: Literal["days", "weeks", "months"]
    month: str | None

    # Returned by inventory_operations
    result: dict