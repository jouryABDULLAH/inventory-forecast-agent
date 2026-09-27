"""States"""

from langchain.agents import AgentState as AgentState
from typing import Literal, TypedDict

from src.schemas.specialist import SpecialistResult

class TaskContext(TypedDict):
    request: str
    context: str # for email summary 
    email_requested: bool
    recipient_email: str | None
    proposal_id: str | None




class WorkflowState(AgentState):
    phase: Literal[
     "intake", # intepret request / new user messages
     "working", # orchestrator and specialist are handling the task
     "respond" # present results / final response
     ]
    
    task: TaskContext | None
    next_step: Literal["analysis", "email", "chatting"]
    specialist_instruction: str | None  # Orchestrator instruction for the selected specialist. orchestrator write it, selected specialist reads it.

    analysis_result: SpecialistResult | None  # Findings, saved proposal information, execution outcomes
    email_result: SpecialistResult | None # send outcome or missing recipient information
