"""Run one dataset case through the real agent; platform-agnostic.

Import after tracing is set up: this imports LangChain and src.graph.
Each run is saved to data/runs.sqlite3 (source="eval") like a UI turn.
"""
 
import json
import os
from contextlib import closing
from functools import cache
from uuid import uuid4

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from openinference.instrumentation import using_attributes

from regression.regress import outcome
from src.agents.analysis import analysis_agent
from src.config import Settings
from src.graph import build_graph
from src.model import create_model
from src.prompts.registry import prompt_versions
from ui.runs import connect, record_turn


@cache
def _graph():
    return build_graph(checkpointer=InMemorySaver())


def run_task(input: dict, case_id: str = "case", thread_id: str | None = None) -> dict:
    """input: {
        "message": user message,
        "history": optional earlier [
            {"role", "content"}
        ]
    }.

    Returns the reply, the full message list, and what ran. The specialists' tool calls are not
    in the message list (only their final reply is), so "tools" lists them from the recorder.
    A pending approval is left unanswered: nothing is ever sent or executed.
    Pass the thread_id of an earlier turn to continue that conversation.
    """
    history = [HumanMessage(m["content"]) if m["role"] == "user" else AIMessage(m["content"])
               for m in input.get("history") or []]
    thread_id = thread_id or f"eval-{case_id}-{uuid4().hex[:8]}"
    config = {"configurable": {"thread_id": thread_id}}
    # The same session and case tags for every tracing backend.
    with using_attributes(session_id=thread_id, metadata={"case_id": case_id, **prompt_versions()},
                          tags=["eval"]):
        result = record_turn(_graph(), {"messages": [*history, HumanMessage(input["message"])]},
                             config, user_text=input["message"], source="eval")
    with closing(connect()) as connection:
        tools = [tool for (tool,) in connection.execute(
            "SELECT tool FROM tool_calls WHERE turn_id = ? ORDER BY id", (result["turn_id"],))]
        nodes = connection.execute("SELECT nodes_visited FROM turns WHERE id = ?",
                                   (result["turn_id"],)).fetchone()
    turn = outcome(result)
    
    return {"answer": turn["reply"], "messages": result["messages"], "tools": tools,
            "route": nodes[0].split(" → ") if nodes and nodes[0] else [],
            "draft": turn["draft"], "paused": turn["paused"], "turn_id": result["turn_id"]}


def run_in_context(input: dict, case_id: str = "case") -> dict:
    """input: {
        "message": user message,
        "history": the thread's earlier [{"role", "content"}],
        "state": the thread's other graph state fields
    }.

    Loads history and state into a fresh thread as if the earlier turns had just run there, then
    runs the message like run_task. Also returns "state": the thread's fields after the turn,
    besides messages.
    """
    graph, thread_id = _graph(), f"eval-{case_id}-{uuid4().hex[:8]}"
    config: RunnableConfig = {"configurable": {"thread_id": thread_id}}
    if input["history"]:
        graph.update_state(config, {"messages": [
            HumanMessage(m["content"]) if m["role"] == "user" else AIMessage(m["content"])
            for m in input["history"]], **input["state"]}, as_node="chatting")
    output = run_task({"message": input["message"]}, case_id, thread_id)
    state = graph.get_state(config).values
    return {**output, "state": {key: value for key, value in state.items() if key != "messages"}}


def run_conversation(turns: list[str], case_id: str = "case") -> list[dict]:
    """Every user message in order on one thread; one run_task output per turn, without messages.

    Stops at a pending approval: the thread cannot take another message until it is answered.
    """
    thread_id = f"eval-{case_id}-{uuid4().hex[:8]}"
    outputs = []
    for text in turns:
        output = run_task({"message": text}, case_id, thread_id)
        outputs.append({key: value for key, value in output.items() if key != "messages"})
        if output["paused"]:
            break
    return outputs


@cache
def _analysis():
    return analysis_agent(create_model(Settings()))


def run_analysis(input: dict, case_id: str = "case") -> dict:
    """input: {"message": the step instruction, "response_language": "Arabic" or "English"}.

    Calls the analysis agent alone, as the graph's first step with no earlier results.
    Not saved to data/runs.sqlite3 (that file records whole turns); Phoenix still traces it.
    """
    instruction, language = input["message"], input["response_language"]
    # Same two messages as src.graph._specialist_messages builds for analysis; keep in sync.
    context = {
        "task": {"request": instruction, "context": "", "email_requested": False,
                 "recipient_email": None, "proposal_id": None},
        "specialist_instruction": instruction,
        "source_results": {},
        "response_language": language,
        "email_language": language,
        "phase": "working",
        "analysis_result": None,
        "email_result": None,
        "result_history": [],
    }
    thread_id = f"eval-analysis-{case_id}-{uuid4().hex[:8]}"
    config = {"configurable": {"thread_id": thread_id}}
    with using_attributes(session_id=thread_id, metadata={"case_id": case_id, **prompt_versions()},
                          tags=["eval"]):
        result = _analysis().invoke({"messages": [
            HumanMessage(instruction), HumanMessage(json.dumps(context, ensure_ascii=False))]},
            config)
    report = result["structured_response"]
    return {"answer": report.summary, "status": report.status, "question": report.question,
            "messages": result["messages"],
            "tools": [m.name for m in result["messages"] if m.type == "tool"]}


def setup(settings):
    """evalkit setup for every suite ([tool.evalkit] setup): the agent runs on its prompt files."""
    if settings:
        raise ValueError(f"no --set options in this project: {settings}")
    os.environ["PROMPT_SOURCE"] = "file"
    return {"prompt_source": "file"}


def task(input, metadata):
    return run_task(input, case_id=metadata["id"])


def analysis_task(input, metadata):
    return run_analysis(input, case_id=metadata["id"])


def context_task(input, metadata):
    output = run_in_context(input, case_id=metadata["id"])
    return {key: value for key, value in output.items() if key not in ("messages", "state")}


def conversation_task(input, metadata):
    return {"turns": run_conversation(input["turns"], case_id=metadata["id"])}
