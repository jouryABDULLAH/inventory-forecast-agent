"""evalkit commands:

    python -m evalkit run [suite] [--reps N] [--name NAME] [--dry-run N] [--cases ID,...]
                          [--set KEY=VALUE ...]
    python -m evalkit fetch <experiment-id>
    python -m evalkit failures <run folder>
    python -m evalkit analyze <run folder>
    python -m evalkit scan [--set KEY=VALUE ...]
    python -m evalkit diff <snapshot-id> [<snapshot-id>] [--set KEY=VALUE ...]
    python -m evalkit restore <snapshot-id> [--set KEY=VALUE ...]

run: the suite defaults to [tool.evalkit] default in pyproject.toml; each --set is passed to the
suite's setup; --cases runs only those case IDs, recorded as their own Phoenix dataset. Failure
extraction and error analysis follow the run. fetch: saves an experiment already in Phoenix as a
run folder. failures: writes the folder's failing runs, with their spans, to failures.json.
analyze: writes error_analysis.json and error_report.md from failures.json. scan: records the current agent version (run does this too). diff: what changed
between two snapshots, or from one to the current files and prompts. restore: writes a
snapshot's files back, after scanning the current state. scan, diff and restore get the prompt
versions from the default suite's setup, with the --set values.
"""

import argparse
import json
import sys
from pathlib import Path

from dotenv import load_dotenv


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m evalkit", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    run_parser = commands.add_parser("run", help="Run a suite and save its results")
    run_parser.add_argument("suite", nargs="?")
    run_parser.add_argument("--reps", type=int, default=1)
    run_parser.add_argument("--name")
    run_parser.add_argument("--dry-run", type=int, default=0, metavar="N",
                            help="Run N random cases without recording the experiment in Phoenix")
    run_parser.add_argument("--cases", metavar="ID,...",
                            help="Run only these case IDs (recorded, unlike --dry-run)")
    run_parser.add_argument("--set", action="append", default=[], metavar="KEY=VALUE")
    fetch_parser = commands.add_parser("fetch", help="Save an existing experiment as a run folder")
    fetch_parser.add_argument("experiment_id")
    failures_parser = commands.add_parser("failures", help="Write failures.json for a run folder")
    failures_parser.add_argument("folder", type=Path)
    analyze_parser = commands.add_parser("analyze", help="Write the error report for a run folder")
    analyze_parser.add_argument("folder", type=Path)
    scan_parser = commands.add_parser("scan", help="Record the current agent version")
    diff_parser = commands.add_parser("diff", help="Show changes between agent versions")
    diff_parser.add_argument("snapshots", nargs="+", metavar="snapshot-id")
    restore_parser = commands.add_parser("restore", help="Write a snapshot's files back")
    restore_parser.add_argument("snapshot")
    for command_parser in (scan_parser, diff_parser, restore_parser):
        command_parser.add_argument("--set", action="append", default=[], metavar="KEY=VALUE")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    load_dotenv()

    if args.command == "fetch":
        from evalkit.run import fetch
        print(f"results: {fetch(args.experiment_id)}")
        return
    if args.command == "failures":
        from evalkit.failures import failures
        print(f"failures: {failures(args.folder)}")
        return
    if args.command == "analyze":
        from evalkit.analyze import analyze
        print(f"error report: {analyze(args.folder)}")
        return

    settings = {}
    for choice in args.set:
        key, _, value = choice.partition("=")
        if not key or not value:
            parser.error(f"--set {choice}: expected KEY=VALUE")
        settings[key] = value
    if args.command == "scan":
        from evalkit.scan import current_prompts, scan
        print(f"snapshot: {scan(current_prompts(settings))}")
        return
    if args.command == "diff":
        from evalkit.scan import diff
        if len(args.snapshots) > 2:
            parser.error("diff takes one or two snapshot IDs")
        print(diff(*args.snapshots, settings=settings))
        return
    if args.command == "restore":
        from evalkit.scan import restore
        before, extra = restore(args.snapshot, settings)
        print(f"restored {args.snapshot}; the previous state is snapshot {before}")
        if extra:
            print("not in that snapshot, left as is: " + ", ".join(extra))
        return
    from evalkit.run import config, load_suites, run

    project = config()
    suites = load_suites(project)
    suite = args.suite or project.get("default")
    if suite not in suites:
        sys.exit(f"Choose a suite: {', '.join(suites)}")
    folder = run(suite, repetitions=args.reps, name=args.name, dry_run=args.dry_run,
                 settings=settings, case_ids=args.cases.split(",") if args.cases else None)
    print(f"results: {folder}")
    from evalkit.failures import failures
    failures_path = failures(folder)
    print(f"failures: {failures_path}")
    measured = json.loads(failures_path.read_text(encoding="utf-8"))["metrics"]
    print(f"accuracy: {measured['runs_passed']} runs passed ({measured['run_pass_rate']:.0%}), "
          f"{measured['cases_passed']} cases passed ({measured['case_pass_rate']:.0%})")
    for name, values in measured["evaluators"].items():
        if values["graded"]:
            print(f"  {name}: pass rate {values['pass_rate']:.0%}, "
                  f"mean {values['mean_score']:.2f}")
    from evalkit.analyze import analyze
    print(f"error report: {analyze(folder)}")


if __name__ == "__main__":
    main()
