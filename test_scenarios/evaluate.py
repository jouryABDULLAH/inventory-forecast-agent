"""CLI for real-model evaluations. No run occurs on import or --validate-only."""

import argparse
import hashlib
import importlib.metadata
import json
import subprocess
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from test_scenarios.evaluation.contracts import Case, Suite
from test_scenarios.evaluation.environment import inside, load_fixture
from test_scenarios.evaluation.runner import run_case, save

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "test_scenarios" / "evaluation"


def validate_suite(path, fixtures):
    suite = Suite.model_validate_json(path.read_text(encoding="utf-8"))
    from src.tools import get_tools

    tools = {tool.name for tool in get_tools()}
    for case in suite.cases:
        fixture = load_fixture(fixtures / case.fixture)
        for turn in case.turns:
            b = turn.expect.behavior
            unknown = set(b.required_successful_tools + b.allowed_optional_tools + b.forbidden_tools) - tools
            if unknown:
                raise ValueError(f"{case.id}: unknown tool names: {sorted(unknown)}")
            ref = turn.expect.tool_output_reference
            if ref:
                values = json.loads(inside(fixture["root"], ref.file).read_text(encoding="utf-8"))
                if ref.key not in values or ref.tool not in tools:
                    raise ValueError(f"{case.id}: invalid expected-output reference")
    return suite


def metadata(settings, suite_path):
    packages = {}
    for name in ("langgraph", "langchain", "langchain-groq", "pydantic", "pandas"):
        try:
            packages[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            packages[name] = "missing"
    digest = hashlib.sha256()
    for path in sorted((ROOT / "src").rglob("*.py")):
        digest.update(str(path.relative_to(ROOT)).encode())
        digest.update(path.read_bytes())
    # Explicit allowlist: never serialize .env, API keys, endpoint credentials or tokens.
    public_settings = {name: getattr(settings, name) for name in (
        "model", "translator_model", "temperature", "model_timeout_seconds",
        "model_max_retries", "recursion_limit")}
    public_settings["translator_custom_endpoint"] = bool(settings.translator_base_url)
    return {"created_at": datetime.now(timezone.utc).isoformat(), "settings": public_settings,
            "packages": packages, "python": sys.version, "src_sha256": digest.hexdigest(),
            "suite_sha256": hashlib.sha256(suite_path.read_bytes()).hexdigest()}


def write_reports(output, manifest, results, baseline=None):
    counts = Counter(r["status"] for r in results)
    summary = {"metadata": manifest, "counts": dict(counts), "results": results}
    lines = ["# Evaluation report", "", "Real agent models; isolated fixtures; simulated Gmail delivery.",
             "Semantic checks marked needs_review require --judge or manual review.", "",
             "| Case | Repeat | Status | Seconds |", "|---|---:|---|---:|"]
    for r in results:
        lines.append(f"| {r['case_id']} | {r['repeat']} | {r['status']} | {r.get('duration_seconds', 0):.2f} |")
    lines += ["", "## Findings", ""]
    for r in results:
        for turn in r.get("turns", []):
            for check in turn.get("checks", []):
                if check["status"] != "pass":
                    detail = check.get("evidence") or f"expected {check.get('expected')!r}; actual {check.get('actual')!r}"
                    lines.append(f"- {r['case_id']} #{r['repeat']}, turn {turn['turn']}: **{check['status']}** {check['name']} — {' '.join(detail.split())}")
            if turn.get("error"):
                lines.append(f"- {r['case_id']} turn {turn['turn']}: {turn['error']}")
        if r.get("error"):
            lines.append(f"- {r['case_id']}: {r['error']}")
    if baseline:
        old = json.loads(baseline.read_text(encoding="utf-8"))
        changes = []
        for case_id in sorted({r['case_id'] for r in results}):
            previous = [r for r in old['results'] if r['case_id'] == case_id]
            current = [r for r in results if r['case_id'] == case_id]
            comparable = bool(previous) and all(r.get('fixture_hashes') == current[0].get('fixture_hashes') for r in previous)
            changes.append({"case_id": case_id, "same_fixture": comparable,
                            "before": dict(Counter(r['status'] for r in previous)),
                            "after": dict(Counter(r['status'] for r in current))})
        summary['comparison'] = changes
        lines += ["", "## Baseline comparison", "", "Counts include every repeat; changed fixtures are not directly comparable.", ""]
        lines += [f"- {c['case_id']}: {c['before']} → {c['after']} (same fixture: {c['same_fixture']})" for c in changes]
    save(output / "results.json", summary)
    (output / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=["smoke", "sales"], default="smoke")
    parser.add_argument("--cases", type=Path, help="Custom suite JSON (overrides --suite)")
    parser.add_argument("--fixtures", type=Path, default=DATA / "fixtures")
    parser.add_argument("--case", action="append", help="Select case ID; repeat to select several")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--timeout", type=float, default=600, help="Hard timeout per scenario/repeat, seconds")
    parser.add_argument("--output", type=Path, help="New output directory")
    parser.add_argument("--baseline", type=Path, help="Prior results.json")
    parser.add_argument("--judge", action="store_true", help="Enable optional real-model semantic grading")
    parser.add_argument("--validate-only", action="store_true", help="Validate dataset; no model or network calls")
    parser.add_argument("--worker", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.worker:
        from src.config import Settings
        from src.logs import configure_logging

        configure_logging()
        spec = json.loads(args.worker.read_text(encoding="utf-8"))
        settings = Settings()
        try:
            run_case(Case.model_validate(spec['case']), Path(spec['fixtures']), args.worker.parent,
                     settings=settings, judge_enabled=spec['judge'])
        except Exception as exc:
            import traceback
            save(args.worker.parent / "result.json", {"case_id": spec['case']['id'],
                 "status": "error", "error": f"{type(exc).__name__}: {exc}",
                 "traceback": traceback.format_exc(), "turns": []})
            return 1
        return 0
    if args.repeat < 1 or args.timeout <= 0:
        parser.error("repeat and timeout must be positive")
    if args.baseline:
        try:
            previous = json.loads(args.baseline.read_text(encoding="utf-8"))
            if not isinstance(previous.get("results"), list):
                raise ValueError("Baseline requires a results list.")
        except (OSError, ValueError, AttributeError) as exc:
            parser.error(f"Invalid baseline: {exc}")
    if args.baseline:
        try:
            previous = json.loads(args.baseline.read_text(encoding="utf-8"))
            if not isinstance(previous.get("results"), list):
                raise ValueError("Baseline requires a results list.")
        except (OSError, ValueError, AttributeError) as exc:
            parser.error(f"Invalid baseline: {exc}")
    path = (args.cases or DATA / ("smoke_cases.json" if args.suite == "smoke" else "sales_cases.json")).resolve()
    
    try:
        suite = validate_suite(path, args.fixtures.resolve())
        selected = [c for c in suite.cases if not args.case or c.id in args.case]
        missing = set(args.case or []) - {c.id for c in selected}
        if missing:
            raise ValueError(f"Unknown case IDs: {sorted(missing)}")
    except (ValueError, OSError, KeyError) as exc:
        parser.error(str(exc))
    if args.validate_only:
        print(f"Validated {len(selected)} scenarios. No models called.")
        return 0
    from src.config import Settings

    output = (args.output or ROOT / "test_scenarios" / "eval_runs" /
              (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid4().hex[:8])).resolve()
    output.mkdir(parents=True, exist_ok=False)
    manifest = metadata(Settings(), path)
    manifest.update(repeat=args.repeat, judge=args.judge, timeout_seconds=args.timeout)
    save(output / "suite.json", {"format_version": 1, "cases": [c.model_dump(exclude_unset=True) for c in selected]})
    save(output / "suite.json", {"format_version": 1, "cases": [c.model_dump(exclude_unset=True) for c in selected]})
    save(output / "manifest.json", manifest)
    results = []
    for case in selected:
        for repeat in range(1, args.repeat + 1):
            folder = output / f"{case.id}-{repeat}"
            folder.mkdir()
            save(folder / "spec.json", {"case": case.model_dump(exclude_unset=True),
                                       "fixtures": str(args.fixtures.resolve()), "judge": args.judge})
            print(f"Running {case.id} [{repeat}/{args.repeat}]", flush=True)
            with (folder / "console.log").open("w", encoding="utf-8") as log:
                try:
                    process = subprocess.run([sys.executable, "-m", "test_scenarios.evaluate", "--worker",
                                              str(folder / "spec.json")], cwd=ROOT, stdout=log,
                                             stderr=subprocess.STDOUT, timeout=args.timeout)
                    file = folder / "result.json"
                    result = json.loads(file.read_text(encoding="utf-8")) if file.exists() else {
                        "case_id": case.id, "status": "error", "error": f"Worker exited {process.returncode} without results"}
                    if "status" not in result:
                        result.update(status="error", error="Worker stopped before completing the scenario")
                except subprocess.TimeoutExpired:
                    file = folder / "result.json"
                    try:
                        result = json.loads(file.read_text(encoding="utf-8")) if file.exists() else {"case_id": case.id}
                    except ValueError:
                        result = {"case_id": case.id}
                    result.update(status="error", error="Scenario timed out; worker terminated")
            result.update(repeat=repeat, artifact_directory=folder.name)
            results.append(result)
            write_reports(output, manifest, results, args.baseline)
            print(f"  {result['status']}", flush=True)
    print(f"Report: {output / 'report.md'}")
    return 1 if any(r['status'] in ('fail', 'error') for r in results) else 2 if any(r['status'] == 'needs_review' for r in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
