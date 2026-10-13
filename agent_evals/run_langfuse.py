"""Upload an eval dataset to Langfuse and run the agent on it as an experiment with the shared graders.

    python -m agent_evals.run_langfuse regression --repeat 3 --name baseline

The dataset is named inventory-<suite>-<content hash>, like run_phoenix.py: an edited JSON file
becomes a new dataset, an unchanged one is reused. Langfuse reads LANGFUSE_BASE_URL,
LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY from the environment. Each --name is one experiment
with one dataset run per repetition (<name>-1, <name>-2, ...). Langfuse traces the agent itself
(its LangChain callback on the graph), so setup_tracing() is not used.
Each regression and capability run is also saved to data/runs.sqlite3.
"""

import argparse
import hashlib
import json
from pathlib import Path

from dotenv import load_dotenv

# Before the graders import: the judges read JUDGE_MODELS and the gateway settings.
load_dotenv()

from langfuse import Evaluation, Langfuse, get_client  # noqa: E402
from langfuse.api import NotFoundError  # noqa: E402
from langfuse.langchain import CallbackHandler  # noqa: E402

from agent_evals import task as eval_task  # noqa: E402
from agent_evals.graders import (  # noqa: E402
    answer_correct, route_followed, state_matches, tools_called)

DATASETS = Path(__file__).parent / "datasets"


def langfuse_dataset(client: Langfuse, suite: str):
    """The Langfuse dataset for this suite's current JSON, uploaded on first use."""
    text = (DATASETS / f"{suite}_dataset.json").read_text(encoding="utf-8")
    name = f"inventory-{suite}-{hashlib.sha256(text.encode()).hexdigest()[:8]}"
    try:
        return client.get_dataset(name)
    except NotFoundError:  # Not uploaded yet.
        client.create_dataset(
            name=name, description=f"{suite} cases from agent_evals/datasets/{suite}_dataset.json")
        for c in json.loads(text)["cases"]:
            client.create_dataset_item(
                dataset_name=name,
                input={"input": c["input"],
                       **{key: c[key] for key in ("history", "response_language") if key in c}},
                expected_output=c["expected"],
                metadata={"case_id": c["id"], "category": c["category"], "suite": c["suite"]},
            )
        return client.get_dataset(name)


def task(*, item, **kwargs) -> dict:
    case_id = item.metadata["case_id"]
    if "response_language" in item.input:  # Only analysis cases carry it.
        output = eval_task.run_analysis(item.input, case_id=case_id)
    else:
        output = eval_task.run_task(item.input, case_id=case_id)
    # LangChain message objects are not needed by the graders; keep the logged output plain.
    return {key: value for key, value in output.items() if key != "messages"}


def as_evaluator(grader):
    """Adapt a shared grader; a "not checked" result (no score) records nothing."""
    def evaluator(*, input, output, expected_output, **kwargs):
        result = grader(input, output, expected_output)
        return [Evaluation(name=r.get("name", grader.__name__), value=r["score"],
                           comment=r.get("explanation"))
                for r in (result if isinstance(result, list) else [result]) if "score" in r]
    evaluator.__name__ = grader.__name__  # Langfuse names a failing evaluator in its log.
    return evaluator


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("suite", choices=["regression", "capability", "analysis"])
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--name", required=True, help="Experiment name, e.g. baseline")
    args = parser.parse_args(argv)

    graders = [tools_called, answer_correct]
    if args.suite != "analysis":  # The analysis agent alone has no route or draft.
        graders += [route_followed, state_matches]
    # Langfuse's LangChain callback in the graph's default config; LangGraph merges it into every
    # run, and its spans nest under each experiment item's trace.
    graph = eval_task._analysis() if args.suite == "analysis" else eval_task._graph()
    graph.config = {**(graph.config or {}), "callbacks": [CallbackHandler()]}
    client = get_client()
    dataset = langfuse_dataset(client, args.suite)
    try:
        for repetition in range(1, args.repeat + 1):
            result = dataset.run_experiment(
                name=args.name,
                run_name=f"{args.name}-{repetition}",
                task=task,
                evaluators=[as_evaluator(g) for g in graders],
                # One case at a time, like the other runners: parallel cases hit the gateway's
                # rate limits.
                max_concurrency=1,
            )
            print(result.format())
    finally:
        client.flush()


if __name__ == "__main__":
    main()
