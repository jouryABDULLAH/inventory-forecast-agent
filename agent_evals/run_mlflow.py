"""Run an eval dataset through the agent with MLflow's evaluate() and the shared graders.

    python -m agent_evals.run_mlflow regression --repeat 3 --name baseline

The dataset is saved in MLflow as inventory-<suite>-<content hash>, like run_phoenix.py: an edited
JSON file becomes a new dataset, an unchanged one is reused.
Needs an MLflow server with a SQL backend (datasets need one) at MLFLOW_TRACKING_URI, e.g.
mlflow server --backend-store-uri sqlite:///mlflow.db. Each --name is a parent run with one nested run
per repetition; MLflow traces the agent itself (LangChain autolog), so setup_tracing() is not used.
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
# evaluate() would run the first case once more just to check that it emits a trace.
os.environ.setdefault("MLFLOW_GENAI_EVAL_SKIP_TRACE_VALIDATION", "true")
# One case at a time, like the Phoenix runs; parallel cases hit the gateway's rate limits.
os.environ.setdefault("MLFLOW_GENAI_EVAL_MAX_WORKERS", "1")

import mlflow  # noqa: E402
from mlflow.entities import Feedback  # noqa: E402
from mlflow.genai import scorer  # noqa: E402
from mlflow.genai.datasets import create_dataset, search_datasets  # noqa: E402

from agent_evals.graders import (  # noqa: E402
    answer_correct, route_followed, state_matches, tools_called)
from agent_evals.task import run_analysis, run_task  # noqa: E402

DATASETS = Path(__file__).parent / "datasets"


def rows(cases: list[dict]) -> list[dict]:
    """MLflow records: inputs are passed to predict_fn as keyword arguments."""
    return [{
        "inputs": {"input": c["input"], "case_id": c["id"],
                   **{key: c[key] for key in ("history", "response_language") if key in c}},
        # MLflow rejects an expectation whose value is None (state: null = not checked).
        "expectations": {key: value for key, value in c["expected"].items() if value is not None},
        "tags": {"category": c["category"], "suite": c["suite"]},
    } for c in cases]


def mlflow_dataset(suite: str, experiment_id: str):
    """The MLflow dataset for this suite's current JSON, saved on first use."""
    text = (DATASETS / f"{suite}_dataset.json").read_text(encoding="utf-8")
    name = f"inventory-{suite}-{hashlib.sha256(text.encode()).hexdigest()[:8]}"
    # create_dataset does not reuse a name; it would add a duplicate on every run.
    found = search_datasets(experiment_ids=experiment_id, filter_string=f"name = '{name}'",
                            max_results=1)
    if found:
        return found[0]
    dataset = create_dataset(name=name, experiment_id=experiment_id)
    dataset.merge_records(rows(json.loads(text)["cases"]))
    return dataset


@mlflow.trace
def predict_fn(input: str, case_id: str, history: list | None = None,
               response_language: str | None = None) -> dict:
    if response_language:  # Only analysis cases carry it.
        output = run_analysis({"input": input, "response_language": response_language}, case_id)
    else:
        output = run_task({"input": input, "history": history}, case_id)
    # LangChain message objects are not needed by the graders; keep the logged output plain.
    return {key: value for key, value in output.items() if key != "messages"}


def as_scorer(grader):
    """Adapt a shared grader; a "not checked" result (no score) records nothing."""
    @scorer(name=grader.__name__)
    def wrapped(inputs, outputs, expectations):
        result = grader(inputs, outputs, {"state": None, **expectations})
        feedbacks = [Feedback(name=r.get("name", grader.__name__), value=r["score"],
                              rationale=r.get("explanation"))
                     for r in (result if isinstance(result, list) else [result]) if "score" in r]
        return feedbacks or None
    return wrapped


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("suite", choices=["regression", "capability", "analysis"])
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--name", required=True, help="Run name, e.g. baseline")
    args = parser.parse_args(argv)

    graders = [tools_called, answer_correct]
    if args.suite != "analysis":  # The analysis agent alone has no route or draft.
        graders += [route_followed, state_matches]
    mlflow.set_tracking_uri(os.environ["MLFLOW_TRACKING_URI"])
    experiment = mlflow.set_experiment(f"inventory-{args.suite}")
    mlflow.langchain.autolog()
    
    data = mlflow_dataset(args.suite, experiment.experiment_id)
    with mlflow.start_run(run_name=args.name):
        for repetition in range(1, args.repeat + 1):
            with mlflow.start_run(run_name=f"{args.name}-{repetition}", nested=True):
                mlflow.genai.evaluate(
                    data=data, predict_fn=predict_fn, scorers=[as_scorer(g) for g in graders])


if __name__ == "__main__":
    main()
