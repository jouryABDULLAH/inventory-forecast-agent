"""The inventory agent's eval suites for evalkit (python -m evalkit run <suite>).

Every run pulls the prompts from Phoenix at their "production" version; --set prompt.<name>=<tag>
pulls one at another tag. setup returns the prompt tags and, under "prompts", the Phoenix version
IDs that evalkit's scanner records in the snapshot.
"""

import os

from agent_evals.graders import (
    answer_correct, knowledge_retained, requests_completed, route_followed, state_matches,
    tools_called)
from agent_evals.task import run_analysis, run_conversation, run_in_context, run_task
from evalkit.per_turn import per_turn
from src.prompts.registry import PROMPTS, TAGS, prompt_tag, prompt_versions
from src.tracing import setup_tracing

DATASETS = "agent_evals/datasets"
AGENT_SPEC = "agent_evals/agent_spec.md"
TASK_TIMEOUT_SECONDS = 600  # A turn with analysis and an email draft can take minutes.
CONVERSATION_TIMEOUT_SECONDS = 3600  # Several such turns.
METADATA = ("id", "source", "origin", "suite", "category", "grader")


def setup(settings):
    os.environ["PROMPT_SOURCE"] = "phoenix"
    for key, tag in settings.items():
        name = key.removeprefix("prompt.")
        if not key.startswith("prompt.") or name not in PROMPTS:
            raise ValueError(f"--set {key}: expected prompt.<name>, name one of {list(PROMPTS)}")
        TAGS[name] = tag
    versions = prompt_versions()
    unresolved = [f"inventory-{name}@{prompt_tag(name)}" for name in PROMPTS
                  if versions[f"{name}_prompt_version_id"] is None]
    if unresolved:
        raise ValueError(f"not in Phoenix: {unresolved}")
    setup_tracing()
    return {"prompt_source": "phoenix",
            "prompt_tags": {name: prompt_tag(name) for name in PROMPTS},
            "prompts": {name: versions[f"{name}_prompt_version_id"] for name in PROMPTS}}


def split_turn(case):
    inputs = {key: case[key] for key in ("input", "history", "response_language", "state")
              if key in case}
    return inputs, case["expected"], {key: case.get(key) for key in METADATA}


def split_conversation(case):
    return ({"turns": [turn["input"] for turn in case["turns"]]},
            {"turns": [turn["expected"] for turn in case["turns"]]},
            {key: case.get(key) for key in METADATA})


def task(input, metadata):
    return run_task(input, case_id=metadata["id"])


def analysis_task(input, metadata):
    return run_analysis(input, case_id=metadata["id"])


def context_task(input, metadata):
    output = run_in_context(input, case_id=metadata["id"])
    return {key: value for key, value in output.items() if key not in ("messages", "state")}


def conversation_task(input, metadata):
    return {"turns": run_conversation(input["turns"], case_id=metadata["id"])}


GRADERS = [tools_called, answer_correct, route_followed, state_matches]


def single_turn(name, task=task, evaluators=GRADERS):
    return {"dataset": f"{DATASETS}/{name}_dataset.json", "task": task, "evaluators": evaluators,
            "examples": split_turn, "setup": setup, "timeout": TASK_TIMEOUT_SECONDS,
            "agent_spec": AGENT_SPEC}


SUITES = {
    "regression": single_turn("regression"),
    "capability": single_turn("capability"),
    # The analysis suite calls the analysis agent alone, so there is no route to grade.
    "analysis": single_turn("analysis", analysis_task, [tools_called, answer_correct]),
    "multi_turn_context": single_turn("multi_turn_context", context_task),
    "multi_turn_regression": {
        "dataset": f"{DATASETS}/multi_turn_regression_dataset.json",
        "task": conversation_task,
        "evaluators": [per_turn(tools_called), per_turn(answer_correct, "conversation_pass"),
                       per_turn(route_followed), per_turn(state_matches),
                       knowledge_retained, requests_completed],
        "examples": split_conversation,
        "setup": setup,
        "timeout": CONVERSATION_TIMEOUT_SECONDS,
        "agent_spec": AGENT_SPEC,
    },
}
