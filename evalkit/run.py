"""Run one suite as a Phoenix experiment and save what was run and what happened.

A project lists its suites in a module named by [tool.evalkit] suites in pyproject.toml:

    SUITES = {
        "regression": {
            "dataset": "path/to/cases.json",       # {"cases": [...]}
            "task": task,                         # (input, metadata) -> output
            "evaluators": [grader, ...],          # (input, output, expected) -> score
            "examples": split,                    # optional: case -> (input, expected, metadata)
            "setup": setup,                       # optional: (settings) -> metadata for the manifest
            "timeout": 600,                       # optional, seconds per task
        },
    }

Without "examples", a case's "input" and "expected" keys are its input and expected output and
every other key is metadata. The run is saved to exp_results/<suite>-<name>/ as manifest.json
and results.json. Before the experiment the agent is scanned (evalkit.scan): the manifest's
snapshot_id names the agent version that ran, and the snapshot lists the run.
"""

import hashlib
import importlib
import json
import tomllib
from datetime import datetime
from pathlib import Path

from phoenix.client import Client


def config() -> dict:
    document = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    return document.get("tool", {}).get("evalkit", {})


def load_suites(settings: dict) -> dict:
    return importlib.import_module(settings["suites"]).SUITES


def default_split(case: dict) -> tuple[dict, dict, dict]:
    """A case's input and expected as they are (both JSON objects); every other key is
    metadata."""
    for key in ("input", "expected"):
        if not isinstance(case.get(key), dict):
            raise ValueError(f"case {case.get('id')!r}: {key} must be a JSON object, such as "
                             f'{{"message": ...}} or {{"answer": ...}}')
    metadata = {key: value for key, value in case.items() if key not in ("input", "expected")}
    return case["input"], case["expected"], metadata


def phoenix_dataset(client: Client, prefix: str, suite_name: str, suite: dict,
                    case_ids: list[str] | None = None):
    path = Path(suite["dataset"])
    text = path.read_text(encoding="utf-8")
    cases = json.loads(text)["cases"]
    if case_ids:
        unknown = set(case_ids) - {case.get("id") for case in cases}
        if unknown:
            raise ValueError(f"not in {path.as_posix()}: {sorted(unknown)}")
        cases = [case for case in cases if case.get("id") in case_ids]
    content = text + ",".join(sorted(case_ids or []))
    name = f"{prefix}-{suite_name}-{hashlib.sha256(content.encode()).hexdigest()[:8]}"
    try:
        return client.datasets.get_dataset(dataset=name)
    except ValueError:
        split = suite.get("examples", default_split)
        inputs, outputs, metadata = zip(*(split(case) for case in cases))
        description = f"{suite_name} cases from {path.as_posix()}"
        return client.datasets.create_dataset(
            name=name, inputs=list(inputs), outputs=list(outputs), metadata=list(metadata),
            dataset_description=description + (f" (only {', '.join(case_ids)})" if case_ids
                                                else ""))


def default_name(settings: dict, repetitions: int, now: datetime) -> str:
    changed = "_".join(f"{key}-{value}" for key, value in settings.items()) or "default"
    return f"{changed}-r{repetitions}-{now:%m%d-%H%M}"


def results(dataset, experiment) -> list[dict]:
    examples = {example["id"]: example for example in dataset.examples}
    order = {example_id: position for position, example_id in enumerate(examples)}
    evaluations = {}
    for evaluation in experiment["evaluation_runs"]:
        result = evaluation.result or {}
        evaluations.setdefault(evaluation.experiment_run_id, []).append({
            "name": evaluation.name,
            "score": result.get("score"),
            "label": result.get("label"),
            "explanation": result.get("explanation"),
            "metadata": result.get("metadata"),
            "error": evaluation.error,
        })
    rows = []
    for run in experiment["task_runs"]:
        example = examples[run["dataset_example_id"]]
        rows.append({
            "example_id": example["id"],
            "metadata": example["metadata"],
            "repetition": run["repetition_number"],
            "input": example["input"],
            "expected": example["output"],
            "output": run.get("output"),
            "error": run.get("error"),
            "trace_id": run.get("trace_id"),
            "evaluations": evaluations.get(run["id"], []),
        })
    return sorted(rows, key=lambda row: (order[row["example_id"]], row["repetition"]))


def run(suite_name: str, *, repetitions: int = 1, name: str | None = None, dry_run: int = 0,
        settings: dict | None = None, case_ids: list[str] | None = None) -> Path:
    project = config()
    suite = load_suites(project)[suite_name]
    settings = settings or {}
    if settings and "setup" not in suite:
        raise ValueError(f"suite {suite_name!r} has no setup to receive {settings}")
    if project.get("tracing", True):
        from phoenix.otel import register
        register(auto_instrument=True, verbose=False)
    metadata = suite["setup"](settings) if "setup" in suite else {}
    from evalkit.scan import link, scan
    snapshot = scan()
    now = datetime.now()
    name = name or default_name(settings, repetitions, now)
    client = Client()
    dataset = phoenix_dataset(client, project["prefix"], suite_name, suite, case_ids)
    experiment = client.experiments.run_experiment(
        dataset=dataset, task=suite["task"], evaluators=suite["evaluators"],
        experiment_name=name, experiment_metadata={**metadata, "snapshot_id": snapshot},
        repetitions=repetitions, timeout=suite.get("timeout", 600), dry_run=dry_run)
    recorded = not dry_run
    manifest = {
        "experiment_id": experiment["experiment_id"] if recorded else None,
        "url": client.experiments.get_experiment_url(
            experiment["dataset_id"], experiment["experiment_id"]) if recorded else None,
        "suite": suite_name,
        "name": name,
        "created_at": now.isoformat(timespec="seconds"),
        "dataset": {"file": Path(suite["dataset"]).as_posix(), "phoenix_name": dataset.name,
                    "id": experiment["dataset_id"], "version_id": experiment["dataset_version_id"]},
        "project": experiment["project_name"],
        "repetitions": repetitions,
        "dry_run": dry_run,
        "cases": case_ids,
        "evaluators": [evaluator.__name__ for evaluator in suite["evaluators"]],
        "settings": settings,
        "metadata": metadata,
        "snapshot_id": snapshot,
    }
    folder = Path("exp_results") / (f"{suite_name}-{name}" if recorded
                                    else f"{suite_name}-dryrun-{now:%m%d-%H%M}")
    save(folder, manifest, results(dataset, experiment))
    if snapshot:
        link(snapshot, folder, manifest)
    if recorded:
        print(f"experiment: {manifest['url']}")
    return folder


def fetch(experiment_id: str) -> Path:
    """Save an experiment already in Phoenix as a run folder, without running anything."""
    project = config()
    client = Client()
    info = client.experiments.get(experiment_id=experiment_id)
    experiment = client.experiments.get_experiment(experiment_id=experiment_id)
    dataset = client.datasets.get_dataset(dataset=info["dataset_id"],
                                          version_id=info["dataset_version_id"])
    suite_name = dataset.name.removeprefix(f"{project['prefix']}-").rpartition("-")[0]
    manifest = {
        "experiment_id": experiment_id,
        "url": client.experiments.get_experiment_url(info["dataset_id"], experiment_id),
        "suite": suite_name,
        "name": info["name"],
        "created_at": info["created_at"],
        "dataset": {"file": None, "phoenix_name": dataset.name, "id": info["dataset_id"],
                    "version_id": info["dataset_version_id"]},
        "project": info["project_name"],
        "repetitions": info["repetitions"],
        "dry_run": 0,
        "evaluators": sorted({evaluation.name for evaluation in experiment["evaluation_runs"]}),
        "settings": {},
        "metadata": info["metadata"],
        "snapshot_id": (info["metadata"] or {}).get("snapshot_id"),
    }
    folder = Path("exp_results") / f"{suite_name}-{info['name']}"
    save(folder, manifest, results(dataset, experiment))
    return folder


def run_folder(reference: str) -> Path:
    """The run folder of a folder path or an experiment ID; an experiment with no folder yet is
    fetched into one."""
    if Path(reference).is_dir():
        return Path(reference)
    for manifest in Path("exp_results").glob("*/manifest.json"):
        if json.loads(manifest.read_text(encoding="utf-8")).get("experiment_id") == reference:
            return manifest.parent
    return fetch(reference)


def grade(reference: str, names: list[str] | None = None) -> Path:
    """Run the suite's current graders (or the named ones) again on an experiment's stored
    outputs, without running the task. Phoenix replaces each grader's earlier score, so the
    folder's results.json is kept first as results.before-grade-<time>.json and the re-grade is
    logged in manifest.json under "graded". Returns the refreshed run folder."""
    folder = run_folder(reference)
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    if not manifest.get("experiment_id"):
        raise ValueError(f"{folder.as_posix()} is a dry run: Phoenix has no stored outputs to grade")
    suites = load_suites(config())
    if manifest["suite"] not in suites:
        raise ValueError(f"suite {manifest['suite']!r} is not in SUITES: {', '.join(suites)}")
    evaluators = suites[manifest["suite"]]["evaluators"]
    if names:
        unknown = set(names) - {evaluator.__name__ for evaluator in evaluators}
        if unknown:
            raise ValueError(f"not graders of suite {manifest['suite']}: {sorted(unknown)}; it "
                             f"has {', '.join(evaluator.__name__ for evaluator in evaluators)}")
        evaluators = [evaluator for evaluator in evaluators if evaluator.__name__ in names]
    now = datetime.now()
    if (folder / "results.json").exists():
        (folder / f"results.before-grade-{now:%Y%m%d-%H%M%S}.json").write_bytes(
            (folder / "results.json").read_bytes())
    client = Client()
    experiment = client.experiments.get_experiment(experiment_id=manifest["experiment_id"])
    client.experiments.evaluate_experiment(experiment=experiment, evaluators=evaluators,
                                           print_summary=False)
    info = client.experiments.get(experiment_id=manifest["experiment_id"])
    dataset = client.datasets.get_dataset(dataset=info["dataset_id"],
                                          version_id=info["dataset_version_id"])
    manifest["graded"] = [*manifest.get("graded", []),
                          {"at": now.isoformat(timespec="seconds"),
                           "evaluators": [evaluator.__name__ for evaluator in evaluators]}]
    save(folder, manifest, results(
        dataset, client.experiments.get_experiment(experiment_id=manifest["experiment_id"])))
    return folder


def save(folder: Path, manifest: dict, rows: list[dict]):
    folder.mkdir(parents=True, exist_ok=True)
    for filename, content in (("manifest.json", manifest), ("results.json", rows)):
        (folder / filename).write_text(json.dumps(content, ensure_ascii=False, indent=2,
                                                  default=str), encoding="utf-8")
