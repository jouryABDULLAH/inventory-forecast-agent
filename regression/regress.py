"""Regression runs: run a suite of conversations N times, then compare two runs.

    python -m regression.regress run drafts --repeat 3 --label before-fix
    python -m regression.regress compare before-fix after-fix

A suite (regression/suites/<name>.json) lists cases: the turns to send, and checks on what
the agent produced after a given turn. Turns go through the real agent and are also saved
to data/runs.sqlite3 (source="regression"), so a failed check can be traced by turn ID.

run     writes regression/reports/<label>.json
compare writes regression/reports/<before>__vs__<after>.md and prints it

No approval is ever accepted: a pending approval is rejected before the next turn.
"""

import argparse
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SUITES = ROOT / "regression" / "suites"
REPORTS = ROOT / "regression" / "reports"
GATEWAY_CONFIG = ROOT / "infra" / "litellm" / "config.yaml"
PAUSE_SECONDS = 10  # Between turns, to stay clear of provider rate limits.

# What a check can look at, read from one turn's outcome.
FIELDS = {
    "draft": lambda outcome: outcome["draft"] is not None,
    "draft.version": lambda outcome: (outcome["draft"] or {}).get("version"),
    "draft.recipient_email": lambda outcome: (outcome["draft"] or {}).get("recipient_email"),
    "draft.cc_email": lambda outcome: (outcome["draft"] or {}).get("cc_email", ""),
    "draft.subject": lambda outcome: (outcome["draft"] or {}).get("subject"),
    "draft.content": lambda outcome: (outcome["draft"] or {}).get("content"),
    "paused": lambda outcome: outcome["paused"],
    "sent": lambda outcome: outcome["sent"],
    "reply": lambda outcome: outcome["reply"],
}
OPERATORS = ("equals", "contains", "excludes")
TEXT_FIELDS = {"draft.recipient_email", "draft.cc_email", "draft.subject", "draft.content", "reply"}


def load_suite(name: str) -> dict:
    """Read a suite and reject unknown fields, operators or turn numbers before any run."""
    suite = json.loads((SUITES / f"{name}.json").read_text(encoding="utf-8"))
    for case in suite["cases"]:
        for check in case["checks"]:
            operators = [op for op in OPERATORS if op in check]
            if check["field"] not in FIELDS or len(operators) != 1:
                raise ValueError(f"{case['id']}: invalid check {check}")
            if operators[0] != "equals" and check["field"] not in TEXT_FIELDS:
                raise ValueError(f"{case['id']}: {operators[0]} needs a text field: {check}")
            if not 1 <= check["after"] <= len(case["turns"]):
                raise ValueError(f"{case['id']}: no turn {check['after']} for {check}")
    return suite


def outcome(result: dict) -> dict:
    """The observable facts about one turn, as checks see them."""
    from ui.runs import turn_reply

    email = result.get("pending_email")
    interrupt = result.get("__interrupt__")
    return {
        "turn_id": result.get("turn_id"),
        "draft": email if email and email.get("status") == "draft" else None,
        "paused": bool(interrupt),
        "sent": bool(email and email.get("status") == "sent"),
        "reply": interrupt[0].value.get("message") if interrupt else turn_reply(result),
    }


def evaluate(check: dict, turn: dict) -> dict:
    """One check against one turn's outcome; adds the actual value and pass/fail."""
    actual = FIELDS[check["field"]](turn)
    if "equals" in check:
        passed = actual == check["equals"]
    elif actual is None:
        passed = False
    elif "contains" in check:
        passed = check["contains"] in actual
    else:
        passed = check["excludes"] not in actual
    return {**check, "actual": actual, "passed": passed}


def run_case(graph, case: dict, label: str, repeat: int) -> dict:
    """Send one case's turns in one conversation, then evaluate its checks."""
    from langgraph.types import Command

    from ui.runs import record_turn

    session = f"regress-{label}-{case['id']}-{repeat}"
    # Phoenix groups traces into sessions by thread_id.
    config = {"configurable": {"thread_id": session}}
    turns, error = [], None
    for number, text in enumerate(case["turns"], 1):
        try:
            if turns and turns[-1]["paused"]:
                record_turn(graph, Command(resume={"decision": "rejected"}), config,
                            kind="approval", user_text="rejected", source="regression")
            result = record_turn(graph, {"messages": [("user", text)]}, config,
                                 user_text=text, source="regression")
        except Exception as exc:  # The turn is saved with status=error; later checks fail.
            error = f"turn {number}: {type(exc).__name__}: {exc}"
            break
        turns.append(outcome(result))
        time.sleep(PAUSE_SECONDS)
    checks = [evaluate(check, turns[check["after"] - 1]) if check["after"] <= len(turns)
              else {**check, "actual": error, "passed": False} for check in case["checks"]]
    return {"case": case["id"], "repeat": repeat, "session": session, "turn_ids": [t["turn_id"] for t in turns],
            "error": error, "checks": checks}


def run(suite_name: str, repeat: int, label: str) -> Path:
    from src.tracing import setup_tracing

    tracer_provider = setup_tracing()  # Must run before LangChain, LangGraph, or src.graph imports.
    try:
        return _run(suite_name, repeat, label)
    finally:
        if tracer_provider is not None:
            tracer_provider.force_flush()


def _run(suite_name: str, repeat: int, label: str) -> Path:
    from langgraph.checkpoint.memory import InMemorySaver

    from src.config import Settings
    from src.graph import build_graph
    from src.logs import configure_logging
    from ui.runs import _code_version, _prompt_hash

    path = REPORTS / f"{label}.json"
    if path.exists():
        sys.exit(f"{path.name} already exists; choose another label.")
    suite = load_suite(suite_name)
    gateway = yaml.safe_load(GATEWAY_CONFIG.read_text(encoding="utf-8"))
    if (gateway.get("litellm_settings") or {}).get("cache"):
        print("WARNING: the gateway cache is on; cached answers make runs incomparable.")
    configure_logging()
    graph = build_graph(checkpointer=InMemorySaver())
    results = []
    for number in range(1, repeat + 1):
        for case in suite["cases"]:
            print(f"run {number}/{repeat} · case {case['id']}", flush=True)
            results.append(run_case(graph, case, label, number))
    report = {"label": label, "suite": suite_name, "repeat": repeat,
              "created_at": datetime.now(UTC).isoformat(),
              "code_version": _code_version(), "prompt_hash": _prompt_hash(),
              "model": Settings().model, "results": results}
    REPORTS.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"Saved {path}")
    return path


def check_name(check: dict) -> str:
    """A readable, Markdown-table-safe name for a check."""
    operator = next(op for op in OPERATORS if op in check)
    name = f"after {check['after']}: {check['field']} {operator} {check[operator]!r}"
    return name.replace("|", r"\|")


def tally(report: dict) -> dict:
    """Passes and runs per (case, check name), across repeats."""
    counts = {}
    for result in report["results"]:
        for check in result["checks"]:
            passed, runs = counts.get((result["case"], check_name(check)), (0, 0))
            counts[(result["case"], check_name(check))] = (passed + check["passed"], runs + 1)
    return counts


def rates(report: dict) -> tuple[float, float]:
    """Check pass rate and case pass rate (every check of a run passed)."""
    checks = [check["passed"] for result in report["results"] for check in result["checks"]]
    cases = [all(check["passed"] for check in result["checks"]) for result in report["results"]]
    return sum(checks) / len(checks), sum(cases) / len(cases)


def compare(before_label: str, after_label: str) -> str:
    before, after = (json.loads((REPORTS / f"{label}.json").read_text(encoding="utf-8"))
                     for label in (before_label, after_label))
    old, new = tally(before), tally(after)
    lines = [f"# {before_label} vs {after_label}", "",
             f"Suite `{before['suite']}` → `{after['suite']}` · "
             f"code {before['code_version']} → {after['code_version']} · "
             f"prompts {before['prompt_hash']} → {after['prompt_hash']}", "",
             "| Case | Check | Before | After | Change |", "|---|---|---|---|---|"]
    for key in sorted(old.keys() | new.keys()):
        (b_pass, b_runs), (a_pass, a_runs) = old.get(key, (0, 0)), new.get(key, (0, 0))
        if not b_runs or not a_runs:
            change = "new" if not b_runs else "removed"
        elif a_pass / a_runs == b_pass / b_runs:
            change = ""
        else:
            change = "improved" if a_pass / a_runs > b_pass / b_runs else "**regressed**"
            if b_runs == a_runs and abs(a_pass - b_pass) == 1:
                change += " (noisy: one run)"
        lines.append(f"| {key[0]} | {key[1]} | {b_pass}/{b_runs} | {a_pass}/{a_runs} | {change} |")
    (b_checks, b_cases), (a_checks, a_cases) = rates(before), rates(after)
    lines += ["", f"Check pass rate: {b_checks:.0%} → {a_checks:.0%}",
              f"Case pass rate (all checks of a run passed): {b_cases:.0%} → {a_cases:.0%}"]
    text = "\n".join(lines) + "\n"
    (REPORTS / f"{before_label}__vs__{after_label}.md").write_text(text, encoding="utf-8")
    return text


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    run_parser = commands.add_parser("run", help="Run a suite and save the results")
    run_parser.add_argument("suite")
    run_parser.add_argument("--repeat", type=int, default=3)
    run_parser.add_argument("--label", required=True)
    compare_parser = commands.add_parser("compare", help="Compare two saved runs")
    compare_parser.add_argument("before")
    compare_parser.add_argument("after")
    args = parser.parse_args(argv)
    if args.command == "run":
        if args.repeat < 1:
            parser.error("--repeat must be at least 1")
        run(args.suite, args.repeat, args.label)
    else:
        print(compare(args.before, args.after))


if __name__ == "__main__":
    main()
