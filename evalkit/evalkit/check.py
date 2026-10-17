"""Check suites' case files before anything runs.

    python -m evalkit check [suite ...]

Errors (run stops): the file isn't JSON or has no "cases"; a case isn't an object, has no "id"
or shares it; "input" or "expected" isn't a JSON object; a multi-turn case's input.turns isn't a
list of messages or expected.turns doesn't match it; a file mixes single- and multi-turn cases.
Warnings (run goes on): cases a built-in grader of the suite will mark "not checked" because
expected lacks the key it reads. Every problem is listed, with its case id.
"""

import json
from collections import Counter
from pathlib import Path

from evalkit import graders
from evalkit.run import load_suites

NEEDS = {graders.correctness: ("answer",), graders.hallucination: ("context", "answer"),
         graders.tools_called: ("tools",)}


def case_problems(cases: list) -> list[str]:
    errors, kinds = [], set()
    ids = Counter(case.get("id") for case in cases if isinstance(case, dict))
    for number, case in enumerate(cases, start=1):
        if not isinstance(case, dict):
            errors.append(f"case #{number}: not a JSON object")
            continue
        where = f"case {case['id']!r}" if case.get("id") else f"case #{number}"
        if not isinstance(case.get("id"), str) or not case["id"]:
            errors.append(f"{where}: needs an \"id\" (text)")
        elif ids[case["id"]] > 1:
            errors.append(f"{where}: the id is used {ids[case['id']]} times")
        for key, example in (("input", '{"message": ...}'), ("expected", '{"answer": ...}')):
            if not isinstance(case.get(key), dict):
                errors.append(f"{where}: \"{key}\" must be a JSON object, such as {example}")
        if not isinstance(case.get("input"), dict):
            continue
        if "turns" not in case["input"]:
            kinds.add("single-turn")
            continue
        kinds.add("multi-turn")
        turns = case["input"]["turns"]
        if not isinstance(turns, list) or not turns or not all(isinstance(t, str) for t in turns):
            errors.append(f"{where}: input.turns must be a non-empty list of messages (text)")
            continue
        expected = case.get("expected") if isinstance(case.get("expected"), dict) else {}
        if not isinstance(expected.get("turns"), list) or len(expected["turns"]) != len(turns):
            errors.append(f"{where}: expected.turns must list one expectation per message "
                          f"({len(turns)})")
    if len(kinds) > 1:
        errors.append("mixes single-turn and multi-turn cases; put them in separate files")
    return list(dict.fromkeys(errors))


def grader_warnings(cases: list, evaluators: list) -> list[str]:
    expectations = []
    for case in cases:
        if isinstance(case, dict) and isinstance(case.get("expected"), dict):
            turns = case["expected"].get("turns")
            expectations += turns if isinstance(turns, list) else [case["expected"]]
    warnings = []
    for evaluator in evaluators:
        keys = NEEDS.get(getattr(evaluator, "grader", evaluator))
        if not keys:
            continue
        missing = sum(1 for expected in expectations
                      if not isinstance(expected, dict)
                      or not any(expected.get(k) not in (None, "") for k in keys))
        if missing:
            warnings.append(f"{evaluator.__name__}: {missing} of {len(expectations)} "
                            f"expectations have no {' or '.join(keys)}, so it marks them "
                            f"not checked")
    return warnings


def check(project: dict, names: list[str] | None = None) -> dict[str, dict]:
    """Each suite's case count, errors and warnings."""
    suites = load_suites(project)
    unknown = set(names or []) - set(suites)
    if unknown:
        raise ValueError(f"no such suite: {sorted(unknown)}; suites: {', '.join(suites)}")
    report = {}
    for name in names or sorted(suites):
        path = Path(suites[name]["dataset"])
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as error:
            report[name] = {"cases": 0, "errors": [f"not valid JSON: {error}"], "warnings": []}
            continue
        cases = document.get("cases") if isinstance(document, dict) else None
        if not isinstance(cases, list) or not cases:
            report[name] = {"cases": 0, "errors": ['needs {"cases": [...]} with at least one case'],
                            "warnings": []}
            continue
        review = sum(1 for case in cases if isinstance(case, dict) and case.get("needs_review"))
        report[name] = {"cases": len(cases), "errors": case_problems(cases),
                        "warnings": grader_warnings(cases, suites[name]["evaluators"])
                        + ([f"{review} case{'s' if review != 1 else ''} still need review "
                            f"(\"needs_review\": true): expected is what the agent did, not what "
                            f"it should do"]
                           if review else [])}
    return report


def describe(report: dict[str, dict]) -> str:
    lines = []
    for name, result in report.items():
        count = len(result["errors"])
        state = f"{count} error{'s' if count > 1 else ''}" if count else "ok"
        lines.append(f"{name}: {result['cases']} case{'s' if result['cases'] != 1 else ''}, "
                     f"{state}")
        lines += [f"  error: {error}" for error in result["errors"]]
        lines += [f"  warning: {warning}" for warning in result["warnings"]]
    return "\n".join(lines)
