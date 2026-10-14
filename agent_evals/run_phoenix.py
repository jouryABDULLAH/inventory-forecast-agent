"""Upload an eval dataset to Phoenix and run the agent on it as an experiment.

    python -m agent_evals.run_phoenix regression --repeat 3 --name baseline
    PROMPT_SOURCE=phoenix python -m agent_evals.run_phoenix regression --name baseline
    PROMPT_SOURCE=phoenix python -m agent_evals.run_phoenix regression --name route-v2 --prompt route=staging

The dataset is named inventory-<suite>-<content hash>: an edited JSON file becomes a new
Phoenix dataset, an unchanged one is reused. Each regression and capability run is also saved
to data/runs.sqlite3; the analysis suite calls the analysis agent alone. The multi_turn_regression
suite replays each conversation on one thread and grades every turn: each per-turn grader reports
"<grader>" (the mean over turns) and "<grader>_pass" (every turn passed; "conversation_pass" for
answer_correct), plus two scores for the whole conversation: knowledge_retained and
requests_completed. Every experiment uses the same evaluator names. The multi_turn_context suite runs one of
those turns after loading the earlier turns' messages and graph state into a fresh thread.
With PROMPT_SOURCE=phoenix every prompt is pulled at its "production" version; --prompt
<name>=<tag> pulls one at another tag for this run only. The experiment's metadata records the
prompt source, tags and Phoenix version IDs (src/prompts/registry.py;
agent_evals/phoenix_prompts.py manages the versions).
"""

import argparse
import hashlib
import json
import os
from pathlib import Path

from dotenv import load_dotenv

from src.tracing import setup_tracing

# Before the graders import: the judge reads JUDGE_MODEL and the gateway settings from the environment.
load_dotenv()
# Before the graph is built: the experiment nests the agent's LangChain spans under each task span.
tracer_provider = setup_tracing()

from phoenix.client import Client  # noqa: E402

from agent_evals.graders import (  # noqa: E402
    EvaluationResult, answer_correct, knowledge_retained, requests_completed, route_followed,
    state_matches, tools_called)
from agent_evals.task import run_analysis, run_conversation, run_in_context, run_task  # noqa: E402
from src.prompts.registry import PROMPTS, TAGS, prompt_tag, prompt_versions  # noqa: E402

DATASETS = Path(__file__).parent / "datasets"
TASK_TIMEOUT_SECONDS = 600  # A turn with analysis and an email draft can take minutes.
CONVERSATION_TIMEOUT_SECONDS = 3600  # Several such turns.


def phoenix_dataset(client: Client, suite: str):
    """The Phoenix dataset for this suite's current JSON, uploaded on first use."""
    text = (DATASETS / f"{suite}_dataset.json").read_text(encoding="utf-8")
    name = f"inventory-{suite}-{hashlib.sha256(text.encode()).hexdigest()[:8]}"
    try:
        return client.datasets.get_dataset(dataset=name)
    except ValueError:  # Not uploaded yet.
        cases = json.loads(text)["cases"]
        if suite == "multi_turn_regression":
            inputs = [{"turns": [turn["input"] for turn in c["turns"]]} for c in cases]
            outputs = [{"turns": [turn["expected"] for turn in c["turns"]]} for c in cases]
        else:
            inputs = [{"input": c["input"], **{key: c[key] for key in
                                               ("history", "response_language", "state")
                                               if key in c}}
                      for c in cases]
            outputs = [c["expected"] for c in cases]
        return client.datasets.create_dataset(
            name=name,
            inputs=inputs,
            outputs=outputs,
            metadata=[{key: c.get(key) for key in ("id", "source", "origin", "suite", "category",
                                                   "grader")} for c in cases],
            dataset_description=f"{suite} cases from agent_evals/datasets/{suite}_dataset.json",
        )


def task(input, metadata):
    return run_task(input, case_id=metadata["id"])


def analysis_task(input, metadata):
    return run_analysis(input, case_id=metadata["id"])


def context_task(input, metadata):
    output = run_in_context(input, case_id=metadata["id"])
    return {key: value for key, value in output.items() if key not in ("messages", "state")}


def conversation_task(input, metadata):
    return {"turns": run_conversation(input["turns"], case_id=metadata["id"])}


def per_turn(grader):
    """Grade every turn of a conversation and report two results under fixed names:
    "<grader>", the mean of the turn scores (0 to 1), and "<grader>_pass" ("conversation_pass" for
    answer_correct), 1 only when every turn scored 1.

    Each turn's grader gets the conversation so far as history. A turn after a pending approval
    is never reached and scores 0; "not checked" turns are left out of both. Both explanations list
    the turn scores and the first failure with its reason; their metadata holds per_turn and
    first_failed_turn.
    """
    name = grader.__name__
    pass_name = "conversation_pass" if name == "answer_correct" else f"{name}_pass"

    def evaluate(input, output, expected):
        results, history = [], []
        for number, (text, want) in enumerate(zip(input["turns"], expected["turns"]), start=1):
            if number > len(output["turns"]):
                results.append(EvaluationResult(score=0.0, explanation="not reached"))
                continue
            turn = output["turns"][number - 1]
            results.append(grader({"input": text, "history": [*history]}, turn, want))
            history += [{"role": "user", "content": text},
                        {"role": "assistant", "content": turn["answer"]}]
        scores = [result.get("score") for result in results]
        graded = [score for score in scores if score is not None]
        if not graded:
            return [EvaluationResult(name=name, label="not checked"),
                    EvaluationResult(name=pass_name, label="not checked")]
        failed = next((number for number, score in enumerate(scores, start=1)
                       if score is not None and score < 1), None)
        per_turn_scores = [None if score is None else int(score) for score in scores]
        explanation = f"turns: {per_turn_scores}; " + (
            f"first failure: turn {failed} ({results[failed - 1].get('explanation')})" if failed
            else "no failures")
        metadata = {"per_turn": per_turn_scores, "first_failed_turn": failed}
        return [EvaluationResult(name=name, score=sum(graded) / len(graded),
                                 explanation=explanation, metadata=metadata),
                EvaluationResult(name=pass_name, score=float(failed is None),
                                 explanation=explanation, metadata=metadata)]
    return evaluate


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("suite", choices=["regression", "capability", "analysis",
                                          "multi_turn_regression", "multi_turn_context"])
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--name", required=True, help="Experiment name, e.g. baseline")
    parser.add_argument("--dry-run", type=int, default=0,
                        help="Run N random cases without recording the experiment in Phoenix")
    parser.add_argument("--prompt", action="append", default=[], metavar="NAME=TAG",
                        help="Pull one prompt at another tag than production, e.g. analysis=staging")
    args = parser.parse_args(argv)
    for choice in args.prompt:
        name, _, tag = choice.partition("=")
        if name not in PROMPTS or not tag:
            parser.error(f"--prompt {choice}: expected <name>=<tag>, name one of {list(PROMPTS)}")
        TAGS[name] = tag
    if TAGS and os.getenv("PROMPT_SOURCE") != "phoenix":
        parser.error("--prompt needs PROMPT_SOURCE=phoenix")
    unresolved = [name for name in TAGS if prompt_versions()[f"{name}_prompt_version_id"] is None]
    if unresolved:
        parser.error(f"--prompt: no {[f'inventory-{n}@{TAGS[n]}' for n in unresolved]} in Phoenix")
    graders = [tools_called, answer_correct]
    # The analysis suite calls the analysis agent alone, so there is no route to grade.
    if args.suite != "analysis":
        graders += [route_followed, state_matches]
    if args.suite == "multi_turn_regression":
        suite_task, timeout = conversation_task, CONVERSATION_TIMEOUT_SECONDS
        evaluators = {**{g.__name__: per_turn(g) for g in graders},
                      **{g.__name__: g for g in (knowledge_retained, requests_completed)}}
    else:
        suite_task = {"analysis": analysis_task,
                      "multi_turn_context": context_task}.get(args.suite, task)
        timeout, evaluators = TASK_TIMEOUT_SECONDS, {g.__name__: g for g in graders}
    client = Client()
    dataset = phoenix_dataset(client, args.suite)
    try:
        experiment = client.experiments.run_experiment(
            dataset=dataset,
            task=suite_task,
            evaluators=evaluators,
            experiment_name=args.name,
            experiment_metadata={
                "prompt_source": os.getenv("PROMPT_SOURCE", "file"),
                **{f"{name}_prompt_tag": prompt_tag(name) for name in PROMPTS},
                **prompt_versions(),
            },
            repetitions=args.repeat,
            timeout=timeout,
            dry_run=args.dry_run,
        )
    finally:
        tracer_provider.force_flush()
    print_scores(dataset, experiment)


def print_scores(dataset, experiment):
    """One line per case and repetition: each grader's score, or its error."""
    case_ids = {example["id"]: example["metadata"]["id"] for example in dataset.examples}
    runs = {run["id"]: run for run in experiment["task_runs"]}
    scores = {}
    for evaluation in experiment["evaluation_runs"]:
        result = evaluation.result or {}
        scores.setdefault(evaluation.experiment_run_id, {})[evaluation.name] = (
            f"error: {evaluation.error}" if evaluation.error else result.get("score"))
    for run_id, run in runs.items():
        case = f"{case_ids[run['dataset_example_id']]} #{run['repetition_number']}"
        if run.get("error"):
            print(f"{case}: task error: {run['error']}")
        else:
            print(f"{case}: " + ", ".join(f"{name}={score}"
                                          for name, score in scores.get(run_id, {}).items()))


if __name__ == "__main__":
    main()
