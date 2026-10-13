"""Aggregate a Phoenix experiment's scores into a Markdown report.

    python -m agent_evals.report_phoenix multi_turn_regression --name baseline

Writes agent_evals/reports/<suite>-<name>.md (gitignored): the overall pass rate and mean score,
each grader's results, results per category, where conversations first fail (multi-turn suites),
every failing run with its reason, and cases whose result changes between repetitions. The
report's "How the numbers are calculated" section defines each figure. The experiment is looked up
by name in this suite's Phoenix datasets; the most recent one wins.
"""

import argparse
import ast
import re
from pathlib import Path

import pandas as pd
from dotenv import load_dotenv
from phoenix.client import Client

load_dotenv()

REPORTS = Path(__file__).parent / "reports"
GRADERS = ["tools_called", "route_followed", "state_matches", "answer_correct"]
PASS_NAMES = {"tools_called": "tools_called_pass", "route_followed": "route_followed_pass",
              "state_matches": "state_matches_pass", "answer_correct": "conversation_pass"}
CONVERSATION_GRADERS = ["knowledge_retained", "requests_completed"]


def scores(client: Client, suite: str, name: str) -> tuple[dict, pd.DataFrame, int]:
    """The experiment, one row per score (case, category, repetition, grader, score,
    explanation), and the number of task runs that failed with an error."""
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
        rows.append({
            "case": metadata["id"],
            "category": metadata["category"],
            "repetition": run["repetition_number"],
            "grader": evaluation.name,
            "score": evaluation.result["score"],
            "explanation": evaluation.result.get("explanation") or "",
        })
    if not rows:
        raise SystemExit(f"Experiment {name!r} has no scores yet")
    return experiment, pd.DataFrame(rows), sum(1 for run in ran["task_runs"] if run.get("error"))


def turn_scores(explanation: str) -> list:
    """The per-turn list a multi-turn explanation starts with: "turns: [1, 0, None]; ..."."""
    match = re.match(r"turns: (\[[^\]]*\])", explanation)
    return ast.literal_eval(match[1]) if match else []


def short(text: str, length: int = 160) -> str:
    text = " ".join(text.split()).replace("|", "/")
    return text if len(text) <= length else text[:length - 1] + "…"


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("suite", choices=["regression", "capability", "analysis",
                                          "multi_turn_regression", "multi_turn_context"])
    parser.add_argument("--name", required=True, help="Experiment name, e.g. baseline")
    args = parser.parse_args(argv)
    experiment, df, task_errors = scores(Client(), args.suite, args.name)

    def table(frame: pd.DataFrame) -> str:
        return frame.to_markdown(index=False, floatfmt=".2f", missingval="")

    multi_turn = "conversation_pass" in set(df["grader"])
    graders = [g for g in GRADERS if g in set(df["grader"])]
    pass_names = {g: PASS_NAMES[g] if multi_turn else g for g in graders}
    wide = df.pivot_table(index=["case", "category", "repetition"], columns="grader",
                          values="score", aggfunc="first")
    notes = df.set_index(["case", "category", "repetition", "grader"])["explanation"]
    passed = wide[list(pass_names.values())].eq(1) | wide[list(pass_names.values())].isna()
    wide["run_pass"] = passed.all(axis=1)
    wide["run_mean"] = wide[graders].mean(axis=1)
    unit = "conversation" if multi_turn else "case"

    lines = [f"# {args.suite}: {args.name}", "",
             f"Experiment `{experiment['id']}`, {experiment['repetitions']} repetition(s), "
             f"{df['case'].nunique()} {unit}s, {len(wide)} graded runs, {task_errors} task "
             f"errors, created {experiment['created_at'][:16]}.", "",
             "## Overall", "",
             f"- **Overall pass rate: {wide['run_pass'].mean():.0%}** "
             f"({int(wide['run_pass'].sum())} of {len(wide)} runs passed every grader).",
             f"- **Overall mean score: {wide[graders].mean().mean():.2f}** "
             f"(the average of the {len(graders)} graders' mean scores)."]

    turns = pd.DataFrame()
    if multi_turn:
        records = []
        for (case, category, repetition), _ in wide.iterrows():
            lists = {g: turn_scores(notes.get((case, category, repetition, g), ""))
                     for g in graders}
            for number in range(max(map(len, lists.values()), default=0)):
                values = {g: lists[g][number] for g in graders if number < len(lists[g])}
                records.append({"case": case, "repetition": repetition, "turn": number + 1,
                                **values, "turn_pass": all(v in (1, None)
                                                           for v in values.values())})
        turns = pd.DataFrame(records)
        lines.append(f"- **Turn pass rate: {turns['turn_pass'].mean():.0%}** "
                     f"({int(turns['turn_pass'].sum())} of {len(turns)} turns passed every "
                     f"grader that checked them).")
    lines.append("")

    per_grader = []
    for g in graders:
        row = {"grader": g, "mean score": wide[g].mean(),
               f"{unit}s passing": wide[pass_names[g]].dropna().eq(1).mean(),
               "runs scored": int(wide[g].notna().sum())}
        if multi_turn:
            checked = turns[g].dropna() if g in turns else pd.Series(dtype=float)
            row["turns passing"] = checked.eq(1).mean() if len(checked) else None
        per_grader.append(row)
    lines += ["## Per grader", "", table(pd.DataFrame(per_grader)), ""]

    by_category = wide.reset_index().groupby("category").agg(
        runs=("run_pass", "size"), pass_rate=("run_pass", "mean"),
        mean_score=("run_mean", "mean")).reset_index().sort_values("pass_rate")
    lines += ["## Per category", "", table(by_category.rename(columns={
        "pass_rate": "pass rate", "mean_score": "mean score"})), ""]

    if multi_turn:
        first = (turns[~turns["turn_pass"]].groupby(["case", "repetition"])["turn"].min()
                 .value_counts().sort_index().rename_axis("first failing turn")
                 .reset_index(name="conversations"))
        lines += ["## Where conversations first fail", "",
                  table(first) if not first.empty else "No turn failed.", ""]
        present = [g for g in CONVERSATION_GRADERS if g in wide]
        if present:
            lines += ["## Whole-conversation graders", "",
                      table(pd.DataFrame([{"grader": g, "mean score": wide[g].mean()}
                                          for g in present])),
                      "", "Not part of the overall figures: these judges are not given the "
                      "agent's rules (see docs/regression_baseline_known_issues_13_oct.md).", ""]

    failures = []
    for (case, category, repetition), row in wide[~wide["run_pass"]].iterrows():
        failed = [g for g in graders if row.get(pass_names[g]) == 0]
        reason = notes.get((case, category, repetition, pass_names[failed[0]]), "")
        failures.append({"case": case, "rep": repetition, "category": category,
                         "failed graders": ", ".join(failed), "first failure": short(reason)})
    lines += [f"## Failing runs ({len(failures)})", "",
              table(pd.DataFrame(failures).sort_values(["category", "case"]))
              if failures else "None.", ""]

    if experiment["repetitions"] > 1:
        flaky = wide.reset_index().groupby("case")["run_pass"].agg(["min", "max", "mean"])
        flaky = flaky[flaky["min"] != flaky["max"]].reset_index()
        lines += ["## Inconsistent across repetitions", "",
                  table(flaky[["case", "mean"]].rename(columns={"mean": "pass rate"}))
                  if not flaky.empty else "Every case had the same result in each repetition.",
                  ""]

    method = [
        "## How the numbers are calculated", "",
        f"- A **run** is one {unit} in one repetition.",
        f"- A run **passes** when every grader that checked it scored 1"
        + (": tools_called_pass, route_followed_pass, state_matches_pass and conversation_pass "
           "(each 1 only if every turn passed)." if multi_turn else
           f": {', '.join(graders)}.")
        + " A grader that did not check a run (state_matches with no expected draft) is skipped.",
        "- **Overall pass rate** = passing runs / graded runs.",
        f"- **Overall mean score** = the average of each grader's mean score over its runs ("
        + ", ".join(graders) + ("; for a conversation, a grader's score is the mean over its "
                                "turns)." if multi_turn else ")."),
    ]
    if multi_turn:
        method += [
            "- **Turn pass rate** = turns where every grader that checked the turn scored 1 / "
            "all turns, read from the per-turn lists in each grader's explanation. A turn the "
            "conversation never reached counts as failed.",
            "- **Where conversations first fail** counts failing runs by their first turn that "
            "failed any grader.",
        ]
    method.append("- **Failing runs** lists the graders that failed and the first failed "
                  "grader's explanation.")
    lines += method + [""]

    path = REPORTS / f"{args.suite}-{args.name}.md"
    path.parent.mkdir(exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")
    print(path)


if __name__ == "__main__":
    main()
