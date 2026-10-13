"""Aggregate a Phoenix experiment's scores into a Markdown report.

    python -m agent_evals.report_phoenix multi_turn_regression --name baseline

Writes agent_evals/reports/<suite>-<name>.md (gitignored) with the mean score per category, each
turn's pass rate across repetitions, how often the answer_correct judges agree, and the
conversations that fail a grader in every repetition (score below 1 in each). The experiment is looked up by name in this suite's Phoenix datasets;
the most recent one wins.
"""

import argparse
import re
from pathlib import Path

import pandas as pd
from dotenv import load_dotenv
from phoenix.client import Client

load_dotenv()

REPORTS = Path(__file__).parent / "reports"


def scores(client: Client, suite: str, name: str) -> tuple[dict, pd.DataFrame]:
    """The experiment, and one row per score: case, category, repetition, grader, and turn (None
    for a whole-case score)."""
    experiments = [experiment
                   for dataset in client.datasets.list()
                   if dataset["name"].startswith(f"inventory-{suite}-")
                   for experiment in client.experiments.list(dataset_id=dataset["id"])
                   if experiment["name"] == name]
    if not experiments:
        raise SystemExit(f"No experiment named {name!r} for the {suite} suite")
    experiment = max(experiments, key=lambda e: e["created_at"])
    examples = {example["id"]: example["metadata"] for example in
                client.datasets.get_dataset(dataset=experiment["dataset_id"],
                                            version_id=experiment["dataset_version_id"]).examples}
    ran = client.experiments.get_experiment(experiment_id=experiment["id"])
    runs = {run["id"]: run for run in ran["task_runs"]}
    rows = []
    for evaluation in ran["evaluation_runs"]:
        if not evaluation.result or evaluation.result.get("score") is None:
            continue
        run = runs[evaluation.experiment_run_id]
        metadata = examples[run["dataset_example_id"]]
        match = re.fullmatch(r"(.*) t(\d+)", evaluation.name)
        rows.append({
            "case": metadata["id"],
            "category": metadata["category"],
            "repetition": run["repetition_number"],
            "grader": match[1] if match else evaluation.name,
            "turn": int(match[2]) if match else None,
            "score": evaluation.result["score"],
        })
    if not rows:
        raise SystemExit(f"Experiment {name!r} has no scores yet")
    return experiment, pd.DataFrame(rows)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("suite", choices=["regression", "capability", "analysis",
                                          "multi_turn_regression"])
    parser.add_argument("--name", required=True, help="Experiment name, e.g. baseline")
    args = parser.parse_args(argv)
    experiment, df = scores(Client(), args.suite, args.name)
    whole = df[df["turn"].isna()]
    turns = df[df["turn"].notna()].astype({"turn": int})

    def table(frame: pd.DataFrame) -> str:
        return frame.to_markdown(index=False, floatfmt=".2f", missingval="")

    lines = [f"# {args.suite}: {args.name}", "",
             f"Experiment `{experiment['id']}`, {experiment['repetitions']} repetition(s), "
             f"{df['case'].nunique()} cases, created {experiment['created_at'][:16]}.", ""]

    lines += ["## Mean score per category", "",
              table(whole.pivot_table(index="category", columns="grader", values="score",
                                      aggfunc="mean").reset_index()), ""]

    if not turns.empty:
        lines += ["## Pass rate per turn across repetitions", "",
                  table(turns.pivot_table(index=["case", "turn"], columns="grader",
                                          values="score", aggfunc="mean").reset_index()), ""]

    judges = (turns if not turns.empty else whole)
    judges = judges[judges["grader"].str.startswith("answer_correct")]
    votes = judges.pivot_table(index=["case", "repetition", "turn"] if not turns.empty
                               else ["case", "repetition"],
                               columns="grader", values="score", aggfunc="first")
    models = [column for column in votes.columns if column != "answer_correct"]
    if len(models) > 1:
        agreement = pd.DataFrame(
            [{"judge": "all judges agree", "rate": votes[models].nunique(axis=1).eq(1).mean()},
             *({"judge": f"{model} agrees with the vote",
                "rate": votes[model].eq(votes["answer_correct"]).mean()} for model in models)])
        lines += [f"## Judge agreement over {len(votes)} graded answers", "",
                  table(agreement), ""]

    failing = (whole.groupby(["grader", "case"])["score"].max().loc[lambda s: s < 1]
               .rename("best score").reset_index())
    lines += ["## Conversations failing a grader in every repetition", "",
              table(failing) if not failing.empty else "None.", ""]

    path = REPORTS / f"{args.suite}-{args.name}.md"
    path.parent.mkdir(exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")
    print(path)

if __name__ == "__main__":
    main()
