"""Keep a run folder's failing runs and fetch their traces' spans into failures.json.

A run (one case in one repetition) fails when its task errored, an evaluator errored, or any
evaluator scored below 1. A score of None ("not checked") is not a failure. A failing case is
"consistent" when every repetition failed and "flaky" when only some did.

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


def failures(folder: Path) -> Path:
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    rows = json.loads((folder / "results.json").read_text(encoding="utf-8"))
    failing = [{**row, "reasons": found} for row in rows if (found := reasons(row))]
    runs_per_case = Counter(row["example_id"] for row in rows)
    failed_per_case = Counter(row["example_id"] for row in failing)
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
        },
        "references": references,
        "failures": failing,
    }
    path = folder / "failures.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str),
                    encoding="utf-8")
    return path
