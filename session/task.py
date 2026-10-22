"""The evalkit task for the inventory agent: a case's input in, what the agent did out.

evalkit calls task(input) for each case. A single-turn case has input["message"]; a multi-turn
case has input["turns"], played in order on one conversation. The output holds what the
graders read: the reply ("answer"), the graph nodes that ran ("route"), the tools the
specialists called ("tools") and the saved email draft ("draft"). Nothing is ever sent: a
pending approval is left unanswered ("paused").
"""

import os
from functools import cache
from uuid import uuid4

from langchain_core.messages import HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from openinference.instrumentation import using_attributes

from src.graph import build_graph

# The agent runs on the prompts in its files (not the versions tagged in Phoenix), so an edit
# to a prompt is what the next run tests.
os.environ["PROMPT_SOURCE"] = "file"


@cache
def graph():
    return build_graph(checkpointer=InMemorySaver())


def turn(message: str, thread_id: str) -> dict:
    """One user message on a conversation thread, and what the agent did with it."""
    route, tools, interrupt, state = [], [], None, {}
    with using_attributes(session_id=thread_id, tags=["eval"]):
        for namespace, mode, chunk in graph().stream(
                {"messages": [HumanMessage(message)]},
                {"configurable": {"thread_id": thread_id}},
                stream_mode=["values", "updates"], subgraphs=True):
            if mode == "values" and not namespace:
                state = chunk                              # the graph state after each node
            elif mode == "updates" and not namespace:
                route += [node for node in chunk if node != "__interrupt__"]
                interrupt = chunk.get("__interrupt__", interrupt)
            elif mode == "updates" and namespace[0].split(":")[0] in ("analysis", "email"):
                # Business tools run inside the two specialists; a ToolMessage is one call's result.
                tools += [message.name for update in chunk.values() if isinstance(update, dict)
                          for message in update.get("messages") or []
                          if isinstance(message, ToolMessage)]
    if interrupt:
        reply = interrupt[0].value.get("message")          # the agent paused for approval
    else:
        replies = []
        for message in reversed(state.get("messages") or []):
            if message.type != "ai":
                break
            replies.append(message.text)
        reply = "\n\n".join(reversed(replies))
    draft = state.get("pending_email")
    return {"answer": reply, "route": route, "tools": tools,
            "draft": draft if draft and draft.get("status") == "draft" else None,
            "paused": bool(interrupt)}


def task(input: dict, metadata: dict) -> dict:
    thread_id = f"eval-{metadata['id']}-{uuid4().hex[:8]}"
    if "turns" not in input:
        return turn(input["message"], thread_id)
    outputs = []
    for message in input["turns"]:
        outputs.append(turn(message, thread_id))
        if outputs[-1]["paused"]:
            break                                        
    return {"turns": outputs}
