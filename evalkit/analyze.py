"""Error analysis: read failures.json and write error_analysis.json and error_report.md.

One LLM call per failing case writes notes on what went wrong and in which turn and span. It sees
the case, every failing repetition's output and grader reasons, and the first failing
repetition's trace: each span's name, kind and status, LLM replies and tool calls, tool inputs
and outputs, and the state at the end of each turn (AGENT span outputs without "messages",
listed by turn rather than as steps).
A suite's optional "agent_spec" (a path to a text file describing the agent's intended design)
is given to every notes call, so designed behavior is not reported as a failure.
One more call groups all notes into categories, reusing the categories of the suite's newest
earlier analysis (dry runs excluded) so counts can be compared between runs; issues it leaves out get one more call,
and any still left are listed as "uncategorized".

The model is [tool.evalkit] model in pyproject.toml, called through the gateway in
Groq with GROQ_API_KEY.
"""

import json
import os
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from groq import APIStatusError, Groq, RateLimitError

from evalkit.run import config, load_suites

PARALLEL_CALLS = 2
ATTEMPTS = 5

NOTES_PROMPT = """You analyse a failing test case of an AI agent.
You get the case (input, expected), every failing repetition (output, grader reasons) and the
trace of the first failing repetition: the state at the end of each turn, and a numbered list
of steps (spans), each with an id such as "T3-S167" (turn 3, step 167), its turn and its node
path in the agent graph. Turns are numbered from 1. When an agent spec is given, it describes
the agent's intended design: behavior that follows it is not a failure.
Find where the agent went wrong by reading the trace, not by restating the grader reasons.
An issue is a root cause: the first step where the agent made a wrong decision, such as a wrong
route, a missing or wrong tool call, wrong tool arguments, a reply that ignores data it had, or
state that was not updated. Symptoms of the same cause in later turns or other graders are one
issue, not several. "step" is the id of the step that made the wrong decision. Describe what
the agent did there and what it should have done.
A grader can be wrong too: if the agent behaved correctly and the grader misjudged it, say so as
the issue."""

NOTES_SCHEMA = {
    "type": "object",
    "properties": {"issues": {"type": "array", "items": {
        "type": "object",
        "properties": {"step": {"type": ["string", "null"]},
                       "what_went_wrong": {"type": "string"}},
        "required": ["step", "what_went_wrong"],
        "additionalProperties": False}}},
    "required": ["issues"],
    "additionalProperties": False,
}

GROUPING_PROMPT = """You group the issues found in failing test cases of an AI agent into
categories. A category is a kind of failure that could recur in other cases, such as "misread
user intent", "dropped data during an edit", "wrong entity resolved" or "grader error". It never
names a specific node, step or case: each issue keeps its own location. Prefer fewer, broader
categories. Reuse a previous category whenever an issue fits it, keeping its exact name; create a
new category only when none fits. Assign every issue id to exactly one category."""

GROUPING_SCHEMA = {
    "type": "object",
    "properties": {"categories": {"type": "array", "items": {
        "type": "object",
        "properties": {"name": {"type": "string"}, "description": {"type": "string"},
                       "issues": {"type": "array", "items": {"type": "string"}}},
        "required": ["name", "description", "issues"],
        "additionalProperties": False}}},
    "required": ["categories"],
    "additionalProperties": False,
}


def ask(client: Groq, model: str, prompt: str, content: dict, schema: dict) -> dict:
    for attempt in range(ATTEMPTS):
        try:
            response = client.chat.completions.create(
                model=model,
                messages=[{"role": "system", "content": prompt},
                          {"role": "user", "content": json.dumps(content, ensure_ascii=False)}],
                response_format={"type": "json_schema", "json_schema": {
                    "name": "result", "schema": schema, "strict": True}})
            return json.loads(response.choices[0].message.content)
        except APIStatusError as error:
            if attempt == ATTEMPTS - 1:
                raise
            time.sleep(60 if isinstance(error, RateLimitError) else 5)


def node_path(attributes: dict) -> str | None:
    namespace = attributes.get("metadata.langgraph_checkpoint_ns")
    if not namespace:
        return attributes.get("metadata.langgraph_node")
    return " > ".join(part.partition(":")[0] for part in namespace.split("|"))


def trace(spans: list[dict]) -> tuple[list[dict], list[dict]]:
    turns = sorted((span for span in spans if span["span_kind"] == "AGENT"),
                   key=lambda span: span["start_time"])
    turn_of = {span["context"]["span_id"]: number for number, span in enumerate(turns, 1)}
    parents = {span["context"]["span_id"]: span.get("parent_id") for span in spans}
    states = []
    for number, turn in enumerate(turns, 1):
        attributes = turn.get("attributes") or {}
        state = json.loads(attributes["output.value"]) if "output.value" in attributes else None
        if isinstance(state, dict):
            state.pop("messages", None)
        states.append({"turn": number, "state_at_end_of_turn": state})
    steps = []
    for span in sorted(spans, key=lambda span: span["start_time"]):
        if span["span_kind"] == "AGENT":
            continue
        span_id = span["context"]["span_id"]
        while span_id and span_id not in turn_of:
            span_id = parents.get(span_id)
        attributes = span.get("attributes") or {}
        turn = turn_of.get(span_id)
        number = len(steps) + 1
        step = {"step": f"T{turn}-S{number}" if turn else f"S{number}", "turn": turn,
                "span": span["name"],
                "node": node_path(attributes), "kind": span["span_kind"],
                "status": span["status_code"]}
        if span["status_message"]:
            step["error"] = span["status_message"]
        if span["span_kind"] == "LLM":
            step["reply"] = {key.removeprefix("llm.output_messages.0.message."): value
                             for key, value in attributes.items()
                             if key.startswith("llm.output_messages.")}
        elif span["span_kind"] == "TOOL":
            step["input"] = attributes.get("input.value")
            step["output"] = attributes.get("output.value")
        steps.append(step)
    return states, steps


def case_content(runs: list[dict], agent_spec: str | None = None) -> dict:
    first = runs[0]
    states, steps = trace(first["spans"])
    return {
        **({"agent_spec": agent_spec} if agent_spec else {}),
        "case": {"id": first["metadata"].get("id", first["example_id"]),
                 "consistency": first["consistency"], "input": first["input"],
                 "expected": first["expected"]},
        "failing_repetitions": [{"repetition": run["repetition"], "output": run["output"],
                                 "error": run["error"], "reasons": run["reasons"]}
                                for run in runs],
        "trace_of_repetition": first["repetition"],
        "turns": states,
        "trace": steps,
    }


def previous_categories(folder: Path, suite: str) -> tuple[str | None, list[dict]]:
    earlier = [path for path in Path("exp_results").glob(f"{suite}-*/error_analysis.json")
               if path.parent.resolve() != folder.resolve()
               and not json.loads((path.parent / "manifest.json").read_text(
                   encoding="utf-8")).get("dry_run")]
    if not earlier:
        return None, []
    newest = max(earlier, key=lambda path: path.stat().st_mtime)
    analysis = json.loads(newest.read_text(encoding="utf-8"))
    return newest.parent.as_posix(), [{"name": category["name"],
                                       "description": category["description"]}
                                      for category in analysis["categories"]]


def analyze(folder: Path) -> Path:
    report = json.loads((folder / "failures.json").read_text(encoding="utf-8"))
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    project = config()
    model = project["model"]
    spec_path = load_suites(project).get(manifest["suite"], {}).get("agent_spec")
    agent_spec = Path(spec_path).read_text(encoding="utf-8") if spec_path else None
    if report["failures"] and not os.environ.get("GROQ_API_KEY"):
        raise ValueError("error analysis runs on Groq: set GROQ_API_KEY (e.g. in .env)")
    client = Groq(api_key=os.environ["GROQ_API_KEY"]) if report["failures"] else None
    by_case = defaultdict(list)
    for run in report["failures"]:
        by_case[run["example_id"]].append(run)

    def notes(runs):
        first = runs[0]
        content = case_content(runs, agent_spec)
        steps = {step["step"]: step for step in content["trace"]}
        case_id = first["metadata"].get("id", first["example_id"])
        try:
            issues = ask(client, model, NOTES_PROMPT, content, NOTES_SCHEMA)["issues"]
        except Exception as error:
            return [{"case": case_id, "consistency": first["consistency"], "error": str(error)}]
        return [{"id": f"{first['metadata'].get('id', first['example_id'])}#{number}",
                 "case": first["metadata"].get("id", first["example_id"]),
                 "consistency": first["consistency"], "step": issue["step"],
                 **{key: steps.get(issue["step"], {}).get(key) for key in ("turn", "span", "node")},
                 "what_went_wrong": issue["what_went_wrong"]}
                for number, issue in enumerate(issues, 1)]

    with ThreadPoolExecutor(PARALLEL_CALLS) as pool:
        results = [result for case in pool.map(notes, by_case.values()) for result in case]
    issues = [result for result in results if "error" not in result]
    failed = [result for result in results if "error" in result]
    previous_folder, previous = previous_categories(folder, manifest["suite"])
    known = {issue["id"] for issue in issues}
    categories = []
    for _ in range(2):
        assigned = {issue_id for category in categories for issue_id in category["issues"]}
        left = [issue for issue in issues if issue["id"] not in assigned]
        if not left:
            break
        offered = previous + [{"name": category["name"], "description": category["description"]}
                              for category in categories]
        grouped = ask(client, model, GROUPING_PROMPT,
                      {"previous_categories": offered,
                       "issues": [{"id": issue["id"], "turn": issue["turn"],
                                   "span": issue["span"], "node": issue["node"],
                                   "what_went_wrong": issue["what_went_wrong"]}
                                  for issue in left]},
                      GROUPING_SCHEMA)["categories"]
        by_name = {category["name"]: category for category in categories}
        for category in grouped:
            new_ids = [issue_id for issue_id in category["issues"]
                       if issue_id in known and issue_id not in assigned]
            assigned.update(new_ids)
            if category["name"] in by_name:
                by_name[category["name"]]["issues"] += new_ids
            else:
                categories.append({**category, "issues": new_ids})
                by_name[category["name"]] = categories[-1]
    assigned = {issue_id for category in categories for issue_id in category["issues"]}
    if known - assigned:
        categories.append({"name": "uncategorized", "description": "Not assigned by the grouping.",
                           "issues": sorted(known - assigned)})
    categories = sorted((category for category in categories if category["issues"]),
                        key=lambda category: -len(category["issues"]))
    analysis = {"experiment_id": report["experiment_id"], "suite": report["suite"],
                "model": model, "previous_analysis": previous_folder,
                "categories": categories, "issues": issues, "failed_cases": failed}
    (folder / "error_analysis.json").write_text(
        json.dumps(analysis, ensure_ascii=False, indent=2), encoding="utf-8")
    (folder / "error_report.md").write_text(markdown(manifest, report, analysis, previous),
                                            encoding="utf-8")
    return folder / "error_report.md"


def markdown(manifest: dict, report: dict, analysis: dict, previous: list[dict]) -> str:
    summary = report["summary"]
    issues = {issue["id"]: issue for issue in analysis["issues"]}
    previous_names = {category["name"] for category in previous}
    lines = [f"# Error report: {manifest['suite']} / {manifest['name']}", ""]
    if manifest.get("url"):
        lines += [f"Experiment: {manifest['url']}", ""]
    lines += [f"Experiment ID: `{report['experiment_id']}` · snapshot: "
              f"`{manifest.get('snapshot_id')}`", ""]
    if report.get("metrics"):
        measured = report["metrics"]
        lines += [f"**Accuracy:** {measured['runs_passed']}/{summary['runs']} runs passed "
                  f"({measured['run_pass_rate']:.0%}), {measured['cases_passed']} cases fully "
                  f"passed ({measured['case_pass_rate']:.0%}).", "",
                  "| Evaluator | Pass rate | Mean score | Graded | Errors |", "|---|---|---|---|---|"]
        lines += [f"| {name} | {values['pass_rate']:.0%} | {values['mean_score']:.2f} | "
                  f"{values['graded']} | {values['errors']} |" if values["graded"] else
                  f"| {name} | - | - | 0 | {values['errors']} |"
                  for name, values in measured["evaluators"].items()]
        lines.append("")
    lines += [f"{summary['failed_runs']} of {summary['runs']} runs failed: "
              f"{summary['failed_cases']} cases ({summary['consistent_cases']} consistent, "
              f"{summary['flaky_cases']} flaky), {len(issues)} issues.", ""]
    if analysis["previous_analysis"]:
        lines += [f"Categories reused from {analysis['previous_analysis']}.", ""]
    lines += ["| Category | Issues | Cases | New |", "|---|---|---|---|"]
    for category in analysis["categories"]:
        cases = sorted({issues[issue_id]["case"] for issue_id in category["issues"]})
        new = "" if category["name"] in previous_names or not previous_names else "new"
        lines.append(f"| {category['name']} | {len(category['issues'])} | {len(cases)} | {new} |")
    for category in analysis["categories"]:
        lines += ["", f"## {category['name']} ({len(category['issues'])})", "",
                  category["description"], ""]
        for issue_id in category["issues"]:
            issue = issues[issue_id]
            where = "".join([f", turn {issue['turn']}" if issue["turn"] else "",
                             f", `{issue['span']}`" if issue["span"] else "",
                             f" in {issue['node']}" if issue["node"] else ""])
            lines.append(f"- **{issue['case']}** ({issue['consistency']}{where}): "
                         f"{issue['what_went_wrong']}")
    if analysis["failed_cases"]:
        lines += ["", f"## Analysis failed ({len(analysis['failed_cases'])})", ""]
        lines += [f"- **{failed['case']}** ({failed['consistency']}): {failed['error'][:300]}"
                  for failed in analysis["failed_cases"]]
    return "\n".join(lines) + "\n"
