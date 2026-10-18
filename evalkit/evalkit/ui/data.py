"""What the screens show, read from evalkit's files: run folders (exp_results/), the suites'
case files, snapshots and promotions. Nothing here writes."""

import json
from collections import Counter
from functools import cache
from pathlib import Path

from evalkit.run import config, load_suites

RESULTS = Path("exp_results")


def load(path: Path, default=None):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def case_id(row: dict) -> str:
    return (row.get("metadata") or {}).get("id") or row["example_id"]


def score(folder: Path) -> dict | None:
    """Cases passed (every repetition passed) and attempts passed, with their totals, from
    results.json (failures.json holds the spans too, which can be too big to read for a list)."""
    from evalkit.failures import grader_names
    path = folder / "results.json"
    manifest = load(folder / "manifest.json", {})
    names = grader_names(load_suites(config()).get(manifest.get("suite")))
    return scored(path, path.stat().st_mtime_ns if path.exists() else 0, names)


@cache
def scored(path: Path, modified: int, names: frozenset | None) -> dict | None:
    """score() of a results.json as it was at that modification time, counting only these
    graders' scores (as failures does)."""
    from evalkit.failures import graded_rows, metrics, reasons
    rows = graded_rows(load(path) or [], names)
    failed = Counter(row["example_id"] for row in rows if reasons(row))
    found = metrics(rows, failed)
    if found["case_pass_rate"] is None:
        return None
    return {"cases": found["cases_passed"], "cases_total": found["cases_passed"] + len(failed),
            "case_rate": found["case_pass_rate"], "attempts": found["runs_passed"],
            "attempts_total": len(rows), "attempt_rate": found["run_pass_rate"],
            "graders": found["evaluators"]}


def runs() -> list[dict]:
    """Every run folder, newest first."""
    found = []
    for path in RESULTS.glob("*/manifest.json"):
        manifest = load(path)
        found.append({**manifest, "folder": path.parent.name, "score": score(path.parent),
                      "analyzed": (path.parent / "error_report.md").exists()})
    return sorted(found, key=lambda run: run.get("created_at", ""), reverse=True)


def run(folder_name: str) -> dict:
    """A run with its cases (attempts passed per case), the failures grouped by the error
    analysis' categories, and its error report."""
    folder = RESULTS / folder_name
    if not (folder / "manifest.json").exists() or folder.resolve().parent != RESULTS.resolve():
        raise ValueError(f"no run folder {folder_name!r}")
    manifest = load(folder / "manifest.json")
    rows = load(folder / "results.json", [])
    failing = {}
    for failure in (load(folder / "failures.json") or {}).get("failures", []):
        failing.setdefault(case_id(failure), []).append(failure)
    cases = {}
    for row in rows:
        case = cases.setdefault(case_id(row), {"id": case_id(row), "rows": [], "failures": []})
        case["rows"].append(row)
    for name, failures in failing.items():
        cases.setdefault(name, {"id": name, "rows": [], "failures": []})["failures"] = failures
    for case in cases.values():
        case["passed"] = not case["failures"]
        case["attempts"] = len(case["rows"]) - len({f["repetition"] for f in case["failures"]})
    analysis = load(folder / "error_analysis.json") or {}
    issues = {issue["id"]: issue for issue in analysis.get("issues", [])}
    groups, grouped = [], set()
    for category in analysis.get("categories", []):
        members = [issues[issue] for issue in category["issues"] if issue in issues]
        names = list(dict.fromkeys(issue["case"] for issue in members))
        grouped.update(names)
        groups.append({"name": category["name"], "description": category["description"],
                       "cases": names, "issues": members})
    rest = [name for name in failing if name not in grouped]
    if rest:
        groups.append({"name": "Not grouped" if groups else "Failures",
                       "description": "" if analysis else "No error analysis for this run yet.",
                       "cases": rest, "issues": []})
    report = folder / "error_report.md"
    return {"folder": folder_name, "manifest": manifest, "score": score(folder),
            "cases": cases, "groups": groups, "issues": issues,
            "report": report.read_text(encoding="utf-8") if report.exists() else None,
            "regraded": manifest.get("graded", [])}


def suites() -> dict:
    """Each suite's file, graders, whether it takes settings, cases and check result."""
    from evalkit.check import check
    project = config()
    loaded = load_suites(project)
    report = check(project)
    found = {}
    for name, suite in loaded.items():
        document = load(Path(suite["dataset"]), {})
        cases = document.get("cases") if isinstance(document, dict) else []
        cases = [case for case in cases or [] if isinstance(case, dict)]
        for case in cases:
            case["problems"] = [error.partition(": ")[2] for error in report[name]["errors"]
                                if error.startswith(f"case {case.get('id')!r}:")]
        found[name] = {"name": name, "file": suite["dataset"], "cases": cases,
                       "graders": [evaluator.__name__ for evaluator in suite["evaluators"]],
                       "setup": "setup" in suite, "errors": report[name]["errors"],
                       "warnings": report[name]["warnings"],
                       "review": [case for case in cases if case.get("needs_review")]}
    return found


def review_count() -> int:
    """Cases still marked needs_review, across the suites (read without importing anything)."""
    folder = Path(config().get("evals", "evals")) / "datasets"
    total = 0
    for path in folder.glob("*.json"):
        try:
            cases = json.loads(path.read_text(encoding="utf-8")).get("cases") or []
        except (json.JSONDecodeError, AttributeError):
            continue
        total += sum(1 for case in cases if isinstance(case, dict) and case.get("needs_review"))
    return total


def versions() -> dict:
    """Snapshots newest first (the prompt versions each changed, its runs with their score), each
    prompt's in-code and production version, the promotions log, and the case pass rate per
    snapshot for each suite (the chart)."""
    from evalkit.scan import promotions_path, snapshots, tagged, version_label, version_numbers
    project = config()
    ordered = snapshots()
    numbers = version_numbers(ordered)
    listed, previous = [], {}
    for snapshot in ordered:
        prompts = snapshot.get("prompts", {})
        changed = [f"{name} v{numbers[name][version]}" for name, version in prompts.items()
                   if previous.get(name) != version]
        removed = sorted(set(previous) - set(prompts)) if listed else []
        snapshot_runs = []
        for entry in snapshot.get("runs", []):
            manifest = load(Path(entry["folder"]) / "manifest.json", {})
            folder = Path(entry["folder"])
            snapshot_runs.append({**entry, "name": manifest.get("name", folder.name),
                                  "folder_name": folder.name,
                                  "score": None if entry["dry_run"] else score(folder)})
        listed.append({"id": snapshot["id"], "created_at": snapshot["created_at"],
                       "branch": snapshot["git"]["branch"], "changed": changed if listed else [],
                       "removed": removed, "runs": snapshot_runs})
        previous = prompts
    chart = {}
    for snapshot in listed:
        for entry in snapshot["runs"]:
            if entry["score"]:
                chart.setdefault(entry["suite"], {})[snapshot["id"]] = entry["score"]["case_rate"]
    latest = ordered[-1] if ordered else {"prompts": {}}
    prompts, phoenix_error = [], None
    try:
        from phoenix.client import Client
        client = Client()
        production = {name: tagged(client, project, name, "production")
                      for name in latest["prompts"]}
    except Exception as error:  # Phoenix down: show the in-code versions without production
        production, phoenix_error = {}, type(error).__name__
    for name, version in sorted(latest["prompts"].items()):
        known = numbers.get(name, {})
        prompts.append({"name": name, "code": version_label(known, version),
                        "production": version_label(known, production.get(name))
                        if not phoenix_error else "?",
                        "same": production.get(name) == version})
    log = load(promotions_path(), [])
    for entry in log:
        known = numbers.get(entry["prompt"], {})
        entry["from"] = version_label(known, entry["previous"])
        entry["to"] = version_label(known, entry["version"])
    return {"snapshots": listed[::-1], "prompts": prompts, "promotions": log[::-1][:20],
            "chart": {suite: [(snapshot["id"], values.get(snapshot["id"]))
                              for snapshot in listed if snapshot["id"] in values]
                      for suite, values in chart.items()},
            "phoenix_error": phoenix_error, "latest": latest.get("id")}
