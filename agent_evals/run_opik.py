"""Upload an eval dataset to Opik and run the agent on it as an experiment with the shared graders.

    python -m agent_evals.run_opik regression --repeat 3 --name baseline

The dataset is named inventory-<suite>-<content hash>, like run_phoenix.py: an edited JSON file
becomes a new dataset, an unchanged one is reused. Opik reads OPIK_URL_OVERRIDE (local:
http://localhost:5173/api), OPIK_API_KEY and OPIK_WORKSPACE from the environment. Opik traces the
agent itself (OpikTracer on the graph), so setup_tracing() is not used.
Each regression and capability run is also saved to data/runs.sqlite3.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path

from dotenv import load_dotenv

# Before the graders import: the judges read JUDGE_MODELS and the gateway settings.
load_dotenv()

from opik import Opik  # noqa: E402
from opik.evaluation import evaluate  # noqa: E402
from opik.evaluation.metrics.score_result import ScoreResult  # noqa: E402
from opik.integrations.langchain import OpikTracer, track_langgraph  # noqa: E402

from agent_evals import task as eval_task  # noqa: E402
from agent_evals.graders import (  # noqa: E402
    answer_correct, route_followed, state_matches, tools_called)

DATASETS = Path(__file__).parent / "datasets"
PROJECT = os.getenv("OPIK_PROJECT_NAME", "inventory-agent")


def opik_dataset(client: Opik, suite: str):
    """The Opik dataset for this suite's current JSON, uploaded on first use."""
    text = (DATASETS / f"{suite}_dataset.json").read_text(encoding="utf-8")
    name = f"inventory-{suite}-{hashlib.sha256(text.encode()).hexdigest()[:8]}"
    dataset = client.get_or_create_dataset(name=name, project_name=PROJECT)
    if dataset.get_items(nb_samples=1):  # The name carries the content hash: already uploaded.
        return dataset
    dataset.insert([{
        "input": c["input"], "case_id": c["id"], "expected": c["expected"],
        "category": c["category"], "suite": c["suite"],
        **{key: c[key] for key in ("history", "response_language") if key in c},
    } for c in json.loads(text)["cases"]])
    return dataset


def task(item: dict) -> dict:
    if "response_language" in item:  # Only analysis cases carry it.
        output = eval_task.run_analysis(item, case_id=item["case_id"])
    else:
        output = eval_task.run_task(item, case_id=item["case_id"])
    # LangChain message objects are not needed by the graders; keep the logged output plain.
    return {key: value for key, value in output.items() if key != "messages"}


def as_scorer(grader):
    """Adapt a shared grader; a "not checked" result (no score) records nothing."""
    # No task_span parameter: Opik would then treat every grader as a span metric over the trace.
    def scorer(dataset_item, task_outputs):
        result = grader(dataset_item, task_outputs, dataset_item["expected"])
        return [ScoreResult(name=r.get("name", grader.__name__), value=r["score"],
                            reason=r.get("explanation"))
                for r in (result if isinstance(result, list) else [result]) if "score" in r]
    scorer.__name__ = grader.__name__  # Opik names the metric after the function.
    return scorer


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
    # Attach Opik's LangChain tracer to the graph; its spans nest under each task's trace.
    graph = eval_task._analysis() if args.suite == "analysis" else eval_task._graph()
    track_langgraph(graph, OpikTracer(project_name=PROJECT))
    client = Opik()
    evaluate(
        dataset=opik_dataset(client, args.suite),
        task=task,
        scoring_functions=[as_scorer(g) for g in graders],
        experiment_name=args.name,
        project_name=PROJECT,
        trial_count=args.repeat,
        # One case at a time, in the main thread: parallel cases hit the gateway's rate limits,
        # and the tracer finds each task's trace in the current context.
        task_threads=1,
    )
    client.flush()


if __name__ == "__main__":
    main()
