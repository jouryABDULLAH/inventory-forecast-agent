"""evalkit commands:

    evalkit init
    evalkit doctor
    evalkit phoenix start|stop
    evalkit ui [--port 8765]
    evalkit run [suite] [--reps N] [--name NAME] [--dry-run N] [--cases ID,...]
          [--graders NAME,...] [--set KEY=VALUE ...]
    evalkit fetch <experiment-id>
    evalkit grade <experiment-id or run folder> [--graders NAME,...]
    evalkit check [suite ...]
    evalkit add-case [trace-id ...] --suite SUITE [--session ID] [--failures FOLDER]
               [--cases ID,...]
    evalkit failures <run folder>
    evalkit analyze <run folder>
    evalkit scan [--no-detect]
    evalkit detect [--accept 1|2]
    evalkit history [--limit N]
    evalkit diff <snapshot> [<snapshot>] [--files]
    evalkit restore <snapshot> [--prompts]
    evalkit promote <snapshot> [--prompt NAME ...] [--tag TAG]
    evalkit pull [NAME ...] [--tag TAG]

A <snapshot> is a snapshot ID, "latest", "latest~N" (N before the newest) or an experiment ID.

run: the suite defaults to [tool.evalkit] default in pyproject.toml; each --set is passed to the
suite's setup; --cases runs only those case IDs, recorded as their own Phoenix dataset;
--graders runs only those of the suite's graders. Failure extraction and error analysis follow
the run. fetch: saves an experiment already in Phoenix as a
run folder. grade: runs the suite's current graders (or --graders) again on an experiment's
stored outputs without running the agent, then failure extraction and error analysis; Phoenix
replaces the old scores, so the folder keeps results.before-grade-<time>.json. failures: writes the folder's failing runs, with their spans, to failures.json.
analyze: writes error_analysis.json and error_report.md from failures.json.

scan: detects the agent from [tool.evalkit] entry and records its current version (run does
this too); a new snapshot pushes changed prompts to Phoenix as new versions. history: production
versions, the newest snapshots with their changed prompts and runs, and promotions. diff: what
changed between two snapshots, or from one to the current files; prompts as their version
content, --files for the raw file diff. restore: writes a snapshot's files back (--prompts: only
the files defining prompts), after scanning the current state. promote: tags the snapshot's
prompt versions in Phoenix (default tag production). pull: writes back the definitions of the
tagged prompt versions (all prompts by default), then scans.
"""

import argparse
import json
import sys
from pathlib import Path

from dotenv import find_dotenv, load_dotenv


def main(argv=None):
    parser = argparse.ArgumentParser(prog="evalkit", description=__doc__,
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
    run_parser.add_argument("--graders", metavar="NAME,...",
                            help="Run only these of the suite's graders")
    fetch_parser = commands.add_parser("fetch", help="Save an existing experiment as a run folder")
    fetch_parser.add_argument("experiment_id")
    add_parser = commands.add_parser("add-case", help="Add cases from traces or a run's failures")
    add_parser.add_argument("trace_ids", nargs="*", metavar="trace-id")
    add_parser.add_argument("--suite", required=True)
    add_parser.add_argument("--session", help="One multi-turn case from a Phoenix session")
    add_parser.add_argument("--failures", type=Path, metavar="FOLDER",
                            help="The failing cases of a run folder")
    add_parser.add_argument("--cases", metavar="ID,...",
                            help="With --failures: only these of its failing cases")
    add_parser.add_argument("--project",
                            help="Phoenix project (default: PHOENIX_PROJECT_NAME, else prefix)")
    check_parser = commands.add_parser("check", help="Check the suites' case files")
    check_parser.add_argument("suites", nargs="*", metavar="suite")
    grade_parser = commands.add_parser("grade", help="Re-grade an experiment's stored outputs")
    grade_parser.add_argument("reference", metavar="experiment-or-folder")
    grade_parser.add_argument("--graders", metavar="NAME,...",
                              help="Only these graders (default: all of the suite's graders)")
    failures_parser = commands.add_parser("failures", help="Write failures.json for a run folder")
    failures_parser.add_argument("folder", type=Path)
    analyze_parser = commands.add_parser("analyze", help="Write the error report for a run folder")
    analyze_parser.add_argument("folder", type=Path)
    scan_parser = commands.add_parser("scan", help="Record the current agent version")
    scan_parser.add_argument("--no-detect", action="store_true",
                             help="Skip entry detection even if the project's files changed")
    commands.add_parser("init", help="Create task.py, an example dataset and the settings")
    commands.add_parser("doctor", help="Check that evalkit can run here")
    phoenix_parser = commands.add_parser(
        "phoenix", help="Start a local Phoenix, or stop the one evalkit started")
    phoenix_parser.add_argument("action", choices=["start", "stop"])
    ui_parser = commands.add_parser("ui", help="Open the web UI (127.0.0.1 only)")
    ui_parser.add_argument("--port", type=int, default=8765)
    detect_parser = commands.add_parser("detect", help="Find the entry file and excludes")
    detect_parser.add_argument("--accept", type=int, choices=[1, 2],
                               help="Pick suggestion 1 or 2 (with its excludes) without asking")
    history_parser = commands.add_parser("history", help="Show snapshots, runs and promotions")
    history_parser.add_argument("--limit", type=int, default=10)
    diff_parser = commands.add_parser("diff", help="Show changes between agent versions")
    diff_parser.add_argument("snapshots", nargs="+", metavar="snapshot")
    diff_parser.add_argument("--files", action="store_true", help="Raw diff of every file")
    restore_parser = commands.add_parser("restore", help="Write a snapshot's files back")
    restore_parser.add_argument("snapshot")
    restore_parser.add_argument("--prompts", action="store_true", help="Only the prompt files")
    promote_parser = commands.add_parser("promote", help="Tag a snapshot's prompt versions")
    promote_parser.add_argument("snapshot")
    promote_parser.add_argument("--prompt", action="append", metavar="NAME")
    promote_parser.add_argument("--tag", default="production")
    pull_parser = commands.add_parser("pull", help="Write back the tagged prompt versions")
    pull_parser.add_argument("names", nargs="*", metavar="NAME")
    pull_parser.add_argument("--tag", default="production")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    load_dotenv(find_dotenv(usecwd=True))
    # The project's modules (evals/task.py, its graders) import from the current folder, as
    # with python -m; the installed evalkit command doesn't add it by itself.
    if str(Path.cwd()) not in sys.path:
        sys.path.insert(0, str(Path.cwd()))

    if args.command == "fetch":
        from evalkit.run import fetch
        print(f"results: {fetch(args.experiment_id)}")
        return
    if args.command == "ui":
        from evalkit.ui.app import serve
        serve(args.port)
        return
    if args.command == "phoenix":
        from evalkit.doctor import phoenix_command
        line = phoenix_command(args.action)
        print(line)
        sys.exit(0 if line.startswith("✅") else 1)
    if args.command in ("init", "doctor"):
        from evalkit import doctor
        command = doctor.init if args.command == "init" else doctor.doctor
        sys.exit(0 if command(interactive=sys.stdin.isatty()) else 1)
    if args.command == "detect":
        from evalkit.detect import ensure_entry
        from evalkit.run import config
        try:
            ensure_entry(config(), interactive=sys.stdin.isatty(), accept=args.accept, force=True)
        except ValueError as error:
            sys.exit(str(error))
        return
    if args.command == "add-case":
        from evalkit.cases import add_cases
        if not (args.trace_ids or args.session or args.failures):
            parser.error("add-case needs trace IDs, --session or --failures")
        if args.cases and not args.failures:
            parser.error("--cases goes with --failures")
        try:
            path, added, skipped = add_cases(args.suite, args.trace_ids, args.session,
                                             args.failures, args.project,
                                             args.cases.split(",") if args.cases else None)
        except ValueError as error:
            sys.exit(str(error))
        print(f"{path.as_posix()}: added {', '.join(case['id'] for case in added) or 'nothing'}"
              + (f"; already there: {', '.join(skipped)}" if skipped else ""))
        if any(case.get("needs_review") for case in added):
            print("the new trace cases expect what the agent did: correct each one's expected, "
                  "then remove its \"needs_review\"")
        return
    if args.command == "check":
        from evalkit.check import check, describe
        from evalkit.run import config
        try:
            results = check(config(), args.suites)
        except ValueError as error:
            sys.exit(str(error))
        print(describe(results))
        sys.exit(1 if any(result["errors"] for result in results.values()) else 0)
    if args.command == "grade":
        from evalkit.run import grade
        try:
            folder = grade(args.reference, args.graders.split(",") if args.graders else None)
        except ValueError as error:
            sys.exit(str(error))
        report(folder)
        return
    if args.command == "failures":
        from evalkit.failures import failures
        print(f"failures: {failures(args.folder)}")
        return
    if args.command == "analyze":
        from evalkit.analyze import analyze
        print(f"error report: {analyze(args.folder)}")
        return

    if args.command == "scan":
        from evalkit.scan import scan
        try:
            print(f"snapshot: {scan(detect=not args.no_detect)}")
        except ValueError as error:
            sys.exit(str(error))
        return
    if args.command == "history":
        from evalkit.scan import history
        try:
            print(history(args.limit))
        except ValueError as error:
            sys.exit(str(error))
        return
    if args.command in ("diff", "restore", "promote"):
        from evalkit.scan import resolve
        try:
            references = args.snapshots if args.command == "diff" else [args.snapshot]
            identifiers = [resolve(reference) for reference in references]
        except ValueError as error:
            parser.error(str(error))
    if args.command == "diff":
        from evalkit.scan import diff
        if len(identifiers) > 2:
            parser.error("diff takes one or two snapshots")
        print(diff(*identifiers, files_only=args.files))
        return
    if args.command == "restore":
        from evalkit.scan import restore
        before, extra = restore(identifiers[0], prompts_only=args.prompts)
        print(f"restored {'the prompt files of ' if args.prompts else ''}{identifiers[0]}; "
              f"the previous state is snapshot {before}")
        if extra:
            print("not in that snapshot, left as is: " + ", ".join(extra))
        return
    if args.command == "promote":
        import httpx

        from evalkit.scan import promote
        try:
            print(promote(identifiers[0], args.prompt, args.tag))
        except ValueError as error:
            sys.exit(str(error))
        except httpx.ConnectError as error:
            sys.exit(f"Phoenix is not reachable ({error}); start it and try again")
        return
    if args.command == "pull":
        import subprocess

        import httpx

        from evalkit.scan import pull, snapshot_path
        try:
            before, versions = pull(args.names, args.tag)
        except ValueError as error:
            sys.exit(str(error))
        except httpx.ConnectError as error:
            sys.exit(f"Phoenix is not reachable ({error}); start it and try again")
        print(f"pulled {args.tag}: {', '.join(versions)}; the previous state is snapshot {before}")
        sys.stdout.flush()
        result = subprocess.run([sys.executable, "-m", "evalkit", "scan", "--no-detect"],
                                check=True,
                                stdout=subprocess.PIPE, text=True, encoding="utf-8")
        print(result.stdout, end="")
        identifier = result.stdout.strip().splitlines()[-1].removeprefix("snapshot: ")
        current = json.loads(snapshot_path(identifier).read_text(encoding="utf-8"))["prompts"]
        previous = json.loads(snapshot_path(before).read_text(encoding="utf-8"))["prompts"]
        for name, version in versions.items():
            if current.get(name) != version:
                print(f"warning: {name} still differs from its {args.tag} version: code it uses "
                      f"outside its own definition (another file) changed since")
        for name in sorted(set(current) - set(versions)):
            if current[name] != previous.get(name):
                print(f"warning: {name} changed too: it uses code the pull brought back "
                      f"(a same-file helper shared with a pulled prompt)")
        return

    settings = {}
    for choice in args.set:
        key, _, value = choice.partition("=")
        if not key or not value:
            parser.error(f"--set {choice}: expected KEY=VALUE")
        settings[key] = value
    from evalkit.run import config, load_suites, run

    project = config()
    suites = load_suites(project)
    suite = args.suite or project.get("default")
    if suite not in suites:
        sys.exit(f"Choose a suite: {', '.join(suites)}")
    try:
        folder = run(suite, repetitions=args.reps, name=args.name, dry_run=args.dry_run,
                     settings=settings, case_ids=args.cases.split(",") if args.cases else None,
                     graders=args.graders.split(",") if args.graders else None, detect=True)
    except ValueError as error:
        sys.exit(str(error))
    report(folder)


def report(folder: Path):
    """Failure extraction, the accuracy summary and error analysis for a run folder."""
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
    stale = json.loads(failures_path.read_text(encoding="utf-8"))["summary"]["not_in_suite"]
    if stale:
        print(f"  not counted (graders no longer in the suite): {', '.join(stale)}")
    from evalkit.analyze import analyze
    try:
        print(f"error report: {analyze(folder)}")
    except ValueError as error:
        sys.exit(f"error analysis did not run: {error}")


if __name__ == "__main__":
    main()
