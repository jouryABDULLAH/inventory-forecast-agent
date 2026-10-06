"""Run each scenario in test_scenarios/scenarios/ through the real agent and print the chat.

Each scenario is a JSON list of user turns in one conversation.
Traces go to Phoenix, one session per scenario run. The chat is saved to
test_scenarios/runs/<run time>.md, and the script asks before each next scenario.
Usage: python test_scenarios/run_scenarios.py
"""

import json
import os
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)  # OAuth file paths are relative to the project root.

from src.logs import configure_logging  # noqa: E402
from src.tracing import setup_tracing  # noqa: E402

configure_logging()
tracer_provider = setup_tracing()  # Must run before LangChain, LangGraph, or src.graph imports.

from langchain_core.messages import AIMessage  # noqa: E402
from langgraph.checkpoint.memory import InMemorySaver  # noqa: E402

from src.agents.analysis import ANALYSIS_TOOLS  # noqa: E402
from src.agents.email import EMAIL_TOOLS  # noqa: E402
from src.graph import build_graph  # noqa: E402
from ui.runs import TurnRecorder, turn_reply  # noqa: E402

SCENARIOS = Path(__file__).parent / "scenarios"
RUNS = Path(__file__).parent / "runs"
# Structured-output calls are also tool calls; only show real business tools.
TOOL_NAMES = {tool.name for tool in (*ANALYSIS_TOOLS, *EMAIL_TOOLS)}


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    graph = build_graph(checkpointer=InMemorySaver())
    run_time = datetime.now().strftime("%Y-%m-%dT%H-%M")  # No ":" in Windows file names.
    RUNS.mkdir(exist_ok=True)
    output = RUNS / f"{run_time}.md"
    lines = [f"# Scenario run {run_time}"]

    def show(text, markdown):
        print(text)
        lines.append(markdown)

    paths = sorted(SCENARIOS.glob("*.json"))
    for index, path in enumerate(paths):
        session = f"{path.stem}-{run_time}"
        show(f"\n===== {path.stem} =====", f"## {path.stem}\n\nPhoenix session: `{session}`")
        # Phoenix groups traces into sessions by thread_id.
        config = {"configurable": {"thread_id": session}}
        for prompt in json.loads(path.read_text(encoding="utf-8")):
            show(f"\nUser: {prompt}", f"**User:** {prompt}")
            shown = set()  # Nested graphs repeat their messages in the parent's update.
            recorder, state, paused = TurnRecorder(session, "message", prompt, source="script"), {}, False
            try:
                for namespace, mode, update in graph.stream(
                    {"messages": [("user", prompt)]}, config,
                    stream_mode=["updates", "values", "tasks"], subgraphs=True,
                ):
                    recorder.observe(namespace, mode, update)
                    if not namespace and mode == "values":
                        state = update
                    if mode != "updates":
                        continue
                    for node, values in update.items():
                        if node == "__interrupt__":
                            paused = True
                            value = json.dumps(values[0].value, ensure_ascii=False)
                            show(f"  [interrupt] {value}", f"- [interrupt] `{value}`")
                            continue
                        for message in (values or {}).get("messages", []):
                            if not isinstance(message, AIMessage):
                                continue
                            if namespace:
                                for call in message.tool_calls:
                                    if call["name"] in TOOL_NAMES and call["id"] not in shown:
                                        shown.add(call["id"])
                                        args = json.dumps(call["args"], ensure_ascii=False)
                                        show(f"  [tool] {call['name']} {args}",
                                             f"- [tool] `{call['name']}` `{args}`")
                            else:
                                show(f"\nAgent: {message.text}", f"**Agent:**\n\n{message.text}")
            except Exception as exc:  # Report and move on to the next scenario.
                error = f"{type(exc).__name__}: {exc}"
                show(f"\nError: {error}", f"**Error:** `{error}`")
                recorder.save(state, status="error", error=error)
                break
            recorder.save(state, reply_text=None if paused else turn_reply(state),
                          status="paused" if paused else "finished")
        output.write_text("\n\n".join(lines) + "\n", encoding="utf-8")
        print(f"\nSaved {output}")
        if index + 1 < len(paths):
            answer = ""
            while answer not in ("y", "n"):
                answer = input(f"Continue to {paths[index + 1].stem}? [y/n] ").strip().lower()
            if answer == "n":
                break


if __name__ == "__main__":
    try:
        main()
    finally:
        if tracer_provider is not None:
            tracer_provider.force_flush()
