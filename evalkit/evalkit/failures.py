"""Keep a run folder's failing runs and fetch their traces' spans into failures.json.

A run (one case in one repetition) fails when its task errored, an evaluator errored, or any
evaluator scored below 1. A score of None ("not checked") is not a failure. A failing case is
"consistent" when every repetition failed and "flaky" when only some did. "metrics" holds the
experiment's accuracy: the share of runs and of cases that passed, and per evaluator the mean
score and the share of graded runs that scored 1. Only the suite's current graders count: scores
an experiment still holds from graders the suite no longer has (renamed or removed) are left out
and listed under summary.not_in_suite.

Values repeated across LLM calls (input messages, tool schemas and invocation parameters) are
stored once under "references" and replaced in each span by "<ref:R1>", "<ref:R2>", ... An LLM
span's input.value holds the same messages, tools and parameters again, so it is replaced by a
marker and not stored.
"""

import hashlib
import json
from collections import Counter
from pathlib import Path

from phoenix.client import Client

from evalkit.run import config, load_suites

REPEATED_KEYS = ("llm.input_messages.", "llm.tools.", "llm.invocation_parameters")
MIN_REFERENCE_LENGTH = 200
LLM_INPUT_MARKER = "<duplicate of llm.input_messages, llm.tools, llm.invocation_parameters>"


def reasons(row: dict) -> list[dict]:
    found = [{"type": "task_error", "error": row["error"]}] if row["error"] else []
    for evaluation in row["evaluations"]:
        if evaluation["error"]:
            found.append({"type": "evaluator_error", "evaluator": evaluation["name"],
                          "error": evaluation["error"]})
        elif evaluation["score"] is not None and evaluation["score"] < 1:
            found.append({"type": "low_score", "evaluator": evaluation["name"],
                          "score": evaluation["score"], "explanation": evaluation["explanation"]})
    return found


def spans_by_trace(client: Client, project: str, trace_ids: list[str]) -> dict[str, list]:
    spans = {}
    for start in range(0, len(trace_ids), 20):
        for span in client.spans.get_spans(project_identifier=project,
                                           trace_ids=trace_ids[start:start + 20], limit=100_000):
            spans.setdefault(span["context"]["trace_id"], []).append(span)
    return spans


def replayed_spans(failing: list[dict]) -> dict[str, list]:
    """For a replay run: each failing row's spans are its original traces' (the case's trace_id,
    or trace_ids for a session), keyed by the row's own trace id."""
    from evalkit.cases import project_name
    client, spans = Client(), {}
    for row in failing:
        metadata = row["metadata"] or {}
        trace_ids = metadata.get("trace_ids") or (
            [metadata["trace_id"]] if metadata.get("trace_id") else [])
        found = spans_by_trace(client, project_name(metadata.get("project")), trace_ids)
        spans[row["trace_id"]] = [span for trace_id in trace_ids for span in found.get(trace_id, [])]
    return spans


def replace_repeated(spans: list[dict], references: dict, ids: dict):
    for span in spans:
        attributes = span.get("attributes") or {}
        for key, value in attributes.items():
            if span["span_kind"] == "LLM" and key == "input.value":
                attributes[key] = LLM_INPUT_MARKER
                continue
            text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
            if not key.startswith(REPEATED_KEYS) or len(text) < MIN_REFERENCE_LENGTH:
                continue
            digest = hashlib.sha256(text.encode()).hexdigest()
            if digest not in ids:
                ids[digest] = f"R{len(ids) + 1}"
                references[ids[digest]] = value
            attributes[key] = f"<ref:{ids[digest]}>"


def metrics(rows: list[dict], failed_per_case: Counter) -> dict:
    cases = {row["example_id"] for row in rows}
    passed_runs = sum(1 for row in rows if not reasons(row))
    evaluators = {}
    for row in rows:
        for evaluation in row["evaluations"]:
            evaluators.setdefault(evaluation["name"], []).append(evaluation)
    return {
        "run_pass_rate": round(passed_runs / len(rows), 3) if rows else None,
        "runs_passed": passed_runs,
        "case_pass_rate": round(1 - len(failed_per_case) / len(cases), 3) if cases else None,
        "cases_passed": len(cases) - len(failed_per_case),
        "evaluators": {name: {
            "mean_score": round(sum(scores) / len(scores), 3) if scores else None,
            "pass_rate": round(sum(1 for score in scores if score >= 1) / len(scores), 3)
            if scores else None,
            "graded": len(scores),
            "errors": sum(1 for evaluation in evaluations if evaluation["error"]),
        } for name, evaluations in evaluators.items()
            for scores in [[evaluation["score"] for evaluation in evaluations
                            if evaluation["score"] is not None and not evaluation["error"]]]},
    }


def grader_names(suite: dict | None) -> frozenset | None:
    """The score names the suite's current graders write (None when the suite is gone)."""
    if not suite:
        return None
    return frozenset(name for evaluator in suite["evaluators"]
                     for name in getattr(evaluator, "names", [evaluator.__name__]))


def graded_rows(rows: list[dict], names: frozenset | None) -> list[dict]:
    """The rows with only these graders' scores (all of them when names is None)."""
    if names is None:
        return rows
    return [{**row, "evaluations": [evaluation for evaluation in row["evaluations"]
                                    if evaluation["name"] in names]} for row in rows]


def failures(folder: Path) -> Path:
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    rows = json.loads((folder / "results.json").read_text(encoding="utf-8"))
    stored = {evaluation["name"] for row in rows for evaluation in row["evaluations"]}
    rows = graded_rows(rows, grader_names(load_suites(config()).get(manifest["suite"])))
    not_in_suite = sorted(stored - {evaluation["name"] for row in rows
                                    for evaluation in row["evaluations"]})
    failing = [{**row, "reasons": found} for row in rows if (found := reasons(row))]
    runs_per_case = Counter(row["example_id"] for row in rows)
    failed_per_case = Counter(row["example_id"] for row in failing)
    if manifest.get("replay"):
        spans = replayed_spans(failing)
    else:
        trace_ids = sorted({row["trace_id"] for row in failing if row["trace_id"]})
        spans = (spans_by_trace(Client(), manifest["project"], trace_ids)
                 if manifest.get("project") and trace_ids else {})
    references, ids = {}, {}
    for row in failing:
        row["consistency"] = ("consistent" if failed_per_case[row["example_id"]]
                              == runs_per_case[row["example_id"]] else "flaky")
        row["spans"] = spans.get(row["trace_id"], [])
        replace_repeated(row["spans"], references, ids)
    types = Counter(reason["type"] for row in failing for reason in row["reasons"])
    report = {
        "experiment_id": manifest["experiment_id"],
        "suite": manifest["suite"],
        "metrics": metrics(rows, failed_per_case),
        "summary": {
            "runs": len(rows),
            "failed_runs": len(failing),
            "failed_cases": len(failed_per_case),
            "consistent_cases": sum(1 for case, count in failed_per_case.items()
                                    if count == runs_per_case[case]),
            "flaky_cases": sum(1 for case, count in failed_per_case.items()
                               if count < runs_per_case[case]),
            "task_errors": types["task_error"],
            "evaluator_errors": types["evaluator_error"],
            "low_scores": Counter(reason["evaluator"] for row in failing
                                  for reason in row["reasons"] if reason["type"] == "low_score"),
            "spans_fetched": bool(spans),
            "not_in_suite": not_in_suite,
        },
        "references": references,
        "failures": failing,
    }
    path = folder / "failures.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str),
                    encoding="utf-8")
    return path
