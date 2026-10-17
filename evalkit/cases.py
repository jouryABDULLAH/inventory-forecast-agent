"""Add cases to a suite from Phoenix traces or from a run's failures.

    python -m evalkit add-case <trace-id> [<trace-id> ...] --suite <suite>
    python -m evalkit add-case --session <session-id> --suite <suite>
    python -m evalkit add-case --failures <run folder> --suite <suite> [--cases ID,...]

A trace becomes a single-turn case: input.message is the last user message of the root span's
input, input.history the messages before it (when the input holds them), expected.answer the
last assistant message of its output, and expected.tools the tools its TOOL spans ran. A session
(every root span with that session.id, oldest first) becomes one multi-turn case. Both are
drafts: expected is what the agent did, not what it should have done, so the case is marked
"needs_review": true until you correct it and remove the mark. A project whose traces hold
something else sets [tool.evalkit] from_trace = "module:function": it gets the root span and all
the trace's spans and returns {"input": ..., "expected": ...}.

--failures copies the failing cases of a run folder (their own input and expected, from the run's
dataset) into the suite, e.g. to keep a capability failure as a regression case; --cases keeps only
those case IDs of them.

review() approves a case (its corrected expected replaces the old one and needs_review goes) or
discards it; the UI's Approve and Discard call it, and nothing is written unless check passes.

The traces are read from the Phoenix project in --project, else PHOENIX_PROJECT_NAME, else
[tool.evalkit] prefix. A case whose id is already in the suite is skipped.
"""

import json
import os
from pathlib import Path

from phoenix.client import Client

from evalkit.run import config, resolve

ROLES = {"human": "user", "user": "user", "ai": "assistant", "assistant": "assistant"}


def message(item) -> tuple[str | None, str | None]:
    """A message's role (user or assistant) and text, from the common message shapes."""
    if isinstance(item, (list, tuple)) and len(item) == 2:
        role, content = item
    elif isinstance(item, dict):
        data = item.get("data") if isinstance(item.get("data"), dict) else item
        role = item.get("role") or item.get("type") or data.get("type")
        content = data.get("content")
    else:
        return None, None
    if isinstance(content, list):
        content = "".join(part.get("text", "") if isinstance(part, dict) else str(part)
                          for part in content)
    return ROLES.get(str(role).lower()), content if isinstance(content, str) else None


def messages(value) -> list[tuple[str, str]]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return [("user", value)]
    if isinstance(value, dict):
        value = value.get("messages", value.get("input", []))
    if isinstance(value, str):
        return [("user", value)]
    return [(role, text) for role, text in map(message, value if isinstance(value, list) else [])
            if role and text]


def default_case(root: dict, spans: list[dict]) -> dict:
    attributes = root.get("attributes") or {}
    sent = messages(attributes.get("input.value"))
    users = [number for number, (role, _) in enumerate(sent) if role == "user"]
    if not users:
        raise ValueError(f"trace {root['context']['trace_id']}: no user message in the root span's "
                         f"input; set [tool.evalkit] from_trace to read this project's traces")
    case_input = {"message": sent[users[-1]][1]}
    if users[-1]:
        case_input["history"] = [{"role": role, "content": text}
                                 for role, text in sent[:users[-1]]]
    replies = [text for role, text in messages(attributes.get("output.value"))
               if role == "assistant"]
    output = attributes.get("output.value")
    answer = replies[-1] if replies else (output if isinstance(output, str) else None)
    expected = {"answer": answer} if answer else {}
    tools = [span["name"] for span in sorted(spans, key=lambda span: span["start_time"])
             if span["span_kind"] == "TOOL"]
    if tools:
        expected["tools"] = tools
    return {"input": case_input, "expected": expected}


def project_name(project: str | None) -> str:
    return project or os.environ.get("PHOENIX_PROJECT_NAME") or config()["prefix"]


def trace_case(client: Client, project: str, trace_id: str, convert) -> dict:
    spans = client.spans.get_spans(project_identifier=project, trace_ids=[trace_id], limit=10_000)
    ids = {span["context"]["span_id"] for span in spans}
    roots = [span for span in spans if span.get("parent_id") not in ids]
    if not roots:
        raise ValueError(f"trace {trace_id} is not in the Phoenix project {project!r}")
    root = min(roots, key=lambda span: span["start_time"])
    return {"id": f"trace-{trace_id[:12]}", **convert(root, spans), "needs_review": True,
            "source": "trace", "trace_id": trace_id, "project": project}


def session_case(client: Client, project: str, session: str, convert) -> dict:
    roots = client.spans.get_spans(project_identifier=project, parent_id="null",
                                   attributes={"session.id": session}, limit=1000)
    if not roots:
        raise ValueError(f"no traces with session.id {session} in the Phoenix project {project!r}")
    turns = [trace_case(client, project, root["context"]["trace_id"], convert)
             for root in sorted(roots, key=lambda span: span["start_time"])]
    return {"id": f"session-{session}",
            "input": {"turns": [turn["input"]["message"] for turn in turns]},
            "expected": {"turns": [turn["expected"] for turn in turns]},
            "needs_review": True, "source": "session", "session_id": session, "project": project,
            "trace_ids": [turn["trace_id"] for turn in turns]}


def failure_cases(folder: Path) -> list[dict]:
    rows = json.loads((folder / "results.json").read_text(encoding="utf-8"))
    report = json.loads((folder / "failures.json").read_text(encoding="utf-8"))
    failing = {row["example_id"] for row in report["failures"]}
    cases = {}
    for row in rows:
        if row["example_id"] in failing and row["example_id"] not in cases:
            metadata = row["metadata"] or {}
            cases[row["example_id"]] = {
                "id": metadata.get("id") or row["example_id"], "input": row["input"],
                "expected": row["expected"],
                **{key: value for key, value in metadata.items() if key != "id"},
                "source_run": folder.as_posix()}
    return list(cases.values())


def add_cases(suite: str, trace_ids: list[str] | None = None, session: str | None = None,
              failures: Path | None = None, project: str | None = None,
              case_ids: list[str] | None = None) -> tuple[Path, list, list]:
    """Append the cases to <evals>/datasets/<suite>.json (made if missing); case_ids keeps only
    those of the run's failures. Returns the file, the cases added and the ids skipped (already
    there)."""
    settings = config()
    convert = resolve(settings["from_trace"]) if settings.get("from_trace") else default_case
    client, name = Client(), project_name(project)
    new = [trace_case(client, name, trace_id, convert) for trace_id in trace_ids or []]
    if session:
        new.append(session_case(client, name, session, convert))
    if failures:
        failing = failure_cases(failures)
        if case_ids:
            unknown = set(case_ids) - {case["id"] for case in failing}
            if unknown:
                raise ValueError(f"not failures of {failures.as_posix()}: {sorted(unknown)}")
            failing = [case for case in failing if case["id"] in case_ids]
        new += failing
    path = suite_path(settings, suite)
    document = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"cases": []}
    known = {case.get("id") for case in document["cases"] if isinstance(case, dict)}
    added, skipped = [], []
    for case in new:
        (skipped if case["id"] in known else added).append(case)
        known.add(case["id"])
    document["cases"] += added
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path, added, [case["id"] for case in skipped]


def suite_path(settings: dict, suite: str) -> Path:
    return Path(settings.get("evals", "evals")) / "datasets" / f"{suite}.json"


def review(suite: str, case_id: str, expected: dict | None = None) -> Path:
    """Approve a case that needs review (expected given: it replaces the case's expected and the
    needs_review mark goes) or discard it (expected None: the case is removed). The file is
    written only when the result passes check."""
    path = suite_path(config(), suite)
    document = json.loads(path.read_text(encoding="utf-8"))
    cases = document["cases"]
    matches = [index for index, case in enumerate(cases)
               if isinstance(case, dict) and case.get("id") == case_id]
    if not matches:
        raise ValueError(f"no case {case_id!r} in {path.as_posix()}")
    if expected is None:
        del cases[matches[0]]
    else:
        cases[matches[0]]["expected"] = expected
        cases[matches[0]].pop("needs_review", None)
    from evalkit.check import case_problems
    problems = case_problems(cases) if cases else ["needs at least one case"]
    if problems:
        raise ValueError(f"not saved, {path.as_posix()} would have problems:\n"
                         + "\n".join(problems))
    path.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path
