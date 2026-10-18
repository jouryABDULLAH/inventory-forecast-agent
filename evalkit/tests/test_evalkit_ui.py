import json
import subprocess
import sys
from pathlib import Path

import pytest
from evalkit.ui import jobs
from fastapi.testclient import TestClient

from evalkit import cases

EVALS = "uitest_evals"
CASES = [{"id": "greet", "input": {"message": "hi"}, "expected": {"answer": "hello"}},
         {"id": "sales", "input": {"message": "sales?"}, "expected": {"answer": "120"}},
         {"id": "email", "input": {"message": "send it"}, "expected": {"answer": "drafted"}}]
RUN = Path("exp_results/regression-try1")
DRAFT = {"id": "trace-abc", "input": {"message": "stock?"}, "expected": {"answer": "what it said"},
         "needs_review": True, "source": "trace", "trace_id": "abc123"}


def write_json(path: str, value):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(value, indent=2), encoding="utf-8")


def row(case: dict, repetition: int, score: float) -> dict:
    return {"example_id": f"ex-{case['id']}", "metadata": {"id": case["id"]},
            "repetition": repetition, "input": case["input"], "expected": case["expected"],
            "output": {"answer": "x"}, "error": None, "trace_id": None,
            "evaluations": [{"name": "correctness", "score": score, "label": None,
                             "explanation": "why", "metadata": None, "error": None}]}


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A sandbox project: one suite (3 cases + a draft from a trace), one run in which "sales"
    failed once of 2 attempts and "email" failed both."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, f"{EVALS}.task", raising=False)
    monkeypatch.delitem(sys.modules, EVALS, raising=False)
    subprocess.run(["git", "init", "-q"], check=True)
    Path("pyproject.toml").write_text(
        f'[project]\nname = "shop"\n\n[tool.evalkit]\nevals = "{EVALS}"\nsnapshots = "snaps"\n'
        f'entry = "agent.py"\ngraders = ["correctness", "tools_called"]\n', encoding="utf-8")
    Path("agent.py").write_text("x = 1\n", encoding="utf-8")
    Path(EVALS).mkdir()
    Path(f"{EVALS}/__init__.py").write_text("", encoding="utf-8")
    Path(f"{EVALS}/task.py").write_text("def task(input):\n    return {}\n", encoding="utf-8")
    write_json(f"{EVALS}/datasets/regression.json", {"cases": [*CASES, DRAFT]})
    rows = [row(CASES[0], 1, 1.0), row(CASES[0], 2, 1.0), row(CASES[1], 1, 0.0),
            row(CASES[1], 2, 1.0), row(CASES[2], 1, 0.0), row(CASES[2], 2, 0.0)]
    failing = [dict(item, reasons=[{"type": "low_score"}]) for item in rows
               if item["evaluations"][0]["score"] < 1]
    folder = "exp_results/regression-try1"
    write_json(f"{folder}/manifest.json", {
        "experiment_id": "EXP1", "url": None, "suite": "regression", "name": "try1",
        "created_at": "2026-10-17T10:00:00", "repetitions": 2, "dry_run": 0,
        "evaluators": ["correctness"], "snapshot_id": None})
    write_json(f"{folder}/results.json", rows)
    write_json(f"{folder}/failures.json", {
        "metrics": {"run_pass_rate": 0.5, "runs_passed": 3, "case_pass_rate": 0.333,
                    "cases_passed": 1, "evaluators": {"correctness": {
                        "mean_score": 0.5, "pass_rate": 0.5, "graded": 6, "errors": 0}}},
        "summary": {"runs": 6, "failed_cases": 2}, "failures": failing})
    write_json(f"{folder}/error_analysis.json", {"categories": [
        {"name": "Wrong numbers", "description": "Totals are off.", "issues": ["sales#1"]}],
        "issues": [{"id": "sales#1", "case": "sales", "what_went_wrong": "summed twice",
                    "step": "T1-S3", "consistency": "flaky", "node": "analysis", "span": "x"}]})
    (Path(folder) / "error_report.md").write_text("# Report\n\n<script>alert(1)</script>\n",
                                                 encoding="utf-8")
    return tmp_path


def suite_cases() -> list[dict]:
    path = Path(f"{EVALS}/datasets/regression.json")
    return json.loads(path.read_text(encoding="utf-8"))["cases"]


# --- add-case --cases, approve and discard ---------------------------------------------------

def test_add_cases_keeps_only_the_picked_failures(project):
    path, added, skipped = cases.add_cases("capability", failures=RUN, case_ids=["email"])
    assert [case["id"] for case in added] == ["email"] and skipped == []
    saved = json.loads(path.read_text(encoding="utf-8"))["cases"]
    assert [case["id"] for case in saved] == ["email"]


def test_add_cases_without_ids_adds_every_failure(project):
    _, added, _ = cases.add_cases("capability", failures=RUN)
    assert sorted(case["id"] for case in added) == ["email", "sales"]


def test_add_cases_refuses_an_id_that_did_not_fail(project):
    with pytest.raises(ValueError, match=r"not failures of exp_results/regression-try1: \['gree"):
        cases.add_cases("capability", failures=RUN, case_ids=["email", "greet"])
    assert not Path(f"{EVALS}/datasets/capability.json").exists()


def test_approve_saves_the_expected_and_removes_the_mark(project):
    cases.review("regression", "trace-abc", {"answer": "42 units"})
    draft = suite_cases()[-1]
    assert draft["expected"] == {"answer": "42 units"} and "needs_review" not in draft
    assert draft["trace_id"] == "abc123"


def test_discard_removes_only_that_case(project):
    cases.review("regression", "trace-abc")
    assert [case["id"] for case in suite_cases()] == ["greet", "sales", "email"]


def test_an_edit_that_fails_check_leaves_the_file_untouched(project):
    multi = {"id": "chat", "input": {"turns": ["hi", "bye"]},
             "expected": {"turns": [{"answer": "a"}, {"answer": "b"}]}, "needs_review": True}
    write_json(f"{EVALS}/datasets/multi.json", {"cases": [multi]})
    before = Path(f"{EVALS}/datasets/multi.json").read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="expected.turns must list one expectation per message"):
        cases.review("multi", "chat", {"turns": [{"answer": "only one"}]})
    with pytest.raises(ValueError, match="needs at least one case"):
        cases.review("multi", "chat")
    with pytest.raises(ValueError, match="no case 'nope'"):
        cases.review("multi", "nope")
    assert Path(f"{EVALS}/datasets/multi.json").read_text(encoding="utf-8") == before


# --- run --graders -----------------------------------------------------------------------------

def test_run_graders_picks_from_the_suite_and_refuses_others():
    from evalkit.graders import correctness, tools_called
    from evalkit.run import pick_graders
    assert pick_graders("s", [correctness, tools_called], None) == [correctness, tools_called]
    assert pick_graders("s", [correctness, tools_called], ["tools_called"]) == [tools_called]
    with pytest.raises(ValueError, match=r"not graders of suite s: \['judge'\]"):
        pick_graders("s", [correctness], ["judge"])


def test_the_run_command_passes_graders_on(project, monkeypatch):
    from evalkit import __main__ as cli
    called = {}
    monkeypatch.setattr("evalkit.run.run", lambda suite, **options: called.update(
        suite=suite, **options) or Path("exp_results/regression-try1"))
    monkeypatch.setattr(cli, "report", lambda folder: None)
    cli.main(["run", "regression", "--graders", "correctness"])
    assert called["graders"] == ["correctness"]
    cli.main(["run", "regression"])
    assert called["graders"] is None


# --- the UI ------------------------------------------------------------------------------------

@pytest.fixture
def client(project, monkeypatch):
    from evalkit.detect import record_path, tracked_files
    from evalkit.run import config
    from evalkit.ui import app, setup
    write_json(record_path(config()), {"files": tracked_files(config()), "entry": "agent.py"})
    started = []
    monkeypatch.setattr(jobs, "start", lambda title, commands: started.append(
        (title, commands)) or {"title": title})
    monkeypatch.setattr(jobs, "state", lambda: None)
    monkeypatch.setattr(setup.doctor, "checks", lambda: [("git", True, "git repository")])
    test_client = TestClient(app.app, base_url="http://127.0.0.1:8765")
    test_client.started = started
    return test_client


def test_every_screen_renders(client):
    for url in ["/", "/runs/regression-try1", "/runs/regression-try1/report",
                "/runs/regression-try1/case/sales", "/runs/graders?suite=regression",
                "/cases", "/cases?tab=all&suite=regression", "/versions", "/compare",
                "/detect", "/job", "/status"]:
        assert client.get(url).status_code == 200, url


def test_the_sidebar_shows_the_entry_and_links_the_projects_phoenix(client, monkeypatch):
    monkeypatch.setenv("PHOENIX_COLLECTOR_ENDPOINT", "https://phoenix.example.com/")
    page = client.get("/versions").text
    assert '<span class="entry mono">agent.py</span>' in page
    assert 'href="https://phoenix.example.com" target="_blank"' in page


def test_runs_show_cases_passed_and_attempts(client):
    page = client.get("/").text
    assert "1/3" in page and "3/6" in page
    detail = client.get("/runs/regression-try1").text
    assert "Wrong numbers" in detail and "Not grouped" in detail
    assert "1/2 passed" in detail  # sales: one of its two attempts passed


def test_the_error_report_does_not_run_html_from_the_file(client):
    report = client.get("/runs/regression-try1/report").text
    assert "<script>alert(1)</script>" not in report


def test_unknown_run_folders_are_refused(client):
    assert client.get("/runs/..%2F..%2Fsecrets").status_code in (400, 404)
    assert client.post("/runs/nope/analyze").status_code == 400


def test_start_run_builds_the_command(client):
    client.post("/runs/start", data={"suite": "regression", "name": "try2", "reps": "3",
                                     "cases": "greet, sales", "graders": ["correctness"],
                                     "dry_run": "0"})
    assert client.started[-1] == ("Run regression", [[
        "run", "regression", "--reps", "3", "--name", "try2", "--cases", "greet,sales",
        "--graders", "correctness"]])
    client.post("/runs/start", data={"suite": "regression", "reps": "1",
                                     "graders": ["correctness", "tools_called"], "dry_run": "2"})
    assert client.started[-1][1] == [["run", "regression", "--reps", "1", "--dry-run", "2"]]


def test_start_run_waits_for_the_entry_question(client, monkeypatch):
    monkeypatch.setattr("evalkit.ui.runs.needed", lambda project: "first detection")
    page = client.post("/runs/start", data={"suite": "regression", "graders": ["correctness"]})
    assert "answer the entry question" in page.text and client.started == []


def test_run_detail_actions_build_their_commands(client):
    client.post("/runs/regression-try1/grade", data={"graders": ["correctness"]})
    client.post("/runs/regression-try1/add", data={"cases": ["email"], "suite": "capability"})
    client.post("/runs/regression-try1/analyze")
    assert [commands for _, commands in client.started] == [
        [["grade", "exp_results/regression-try1", "--graders", "correctness"]],
        [["add-case", "--failures", "exp_results/regression-try1", "--suite", "capability",
          "--cases", "email"]],
        [["failures", "exp_results/regression-try1"], ["analyze", "exp_results/regression-try1"]]]


def test_version_actions_build_their_commands(client):
    client.post("/versions/abc123/restore", data={"prompts": "1"})
    client.post("/versions/abc123/restore")
    client.post("/versions/promote", data={"prompt": "chatting"})
    client.post("/versions/pull", data={"prompt": "chatting"})
    client.post("/versions/scan")
    assert [commands[0] for _, commands in client.started] == [
        ["restore", "abc123", "--prompts"], ["restore", "abc123"],
        ["promote", "latest", "--prompt", "chatting"], ["pull", "chatting"], ["scan"]]


def test_suggested_excludes_start_unticked(client, monkeypatch):
    from evalkit.ui import setup
    found = {"why": "asked for", "current": "agent.py", "options": [("agent.py", "builds it",
             "found")], "notes": [], "roots_needed": False, "files": [],
             "excludes": [{"pattern": "state.py", "reason": "storage"}]}
    monkeypatch.setattr(setup.detect, "suggest", lambda project, why: found)
    page = client.post("/detect/suggest").text
    assert 'name="exclude" value="state.py">' in page


def test_destructive_buttons_ask_first(client):
    detail = client.get("/runs/regression-try1").text
    assert "Phoenix can't compare them" in detail and "Phoenix replaces" in detail
    assert "data-confirm-title=\"Discard trace-abc?\"" in client.get("/cases").text


def test_approve_and_discard_from_the_review_queue(client):
    page = client.get("/cases").text
    assert "Needs review (1)" in page and "trace-abc" in page
    bad = client.post("/cases/regression/trace-abc/approve", data={"expected": "not json"})
    assert "Not saved" in bad.text and suite_cases()[-1]["needs_review"]
    good = client.post("/cases/regression/trace-abc/approve",
                       data={"expected": '{"answer": "42 units"}'})
    assert good.headers["HX-Refresh"] == "true"
    assert suite_cases()[-1]["expected"] == {"answer": "42 units"}
    client.post("/cases/regression/trace-abc/discard")
    assert [case["id"] for case in suite_cases()] == ["greet", "sales", "email"]


def test_another_website_cannot_post(client):
    response = client.post("/versions/scan", headers={"origin": "https://evil.example"})
    assert response.status_code == 403 and client.started == []
    assert TestClient(client.app).get("/").status_code == 403  # a host other than this machine


def test_jobs_run_one_at_a_time_and_keep_the_output(project):
    import time
    jobs.start("Check", [["check"]])
    with pytest.raises(ValueError, match="wait for 'Check' to finish first"):
        jobs.start("Scan", [["scan"]])
    deadline = time.monotonic() + 120
    while not jobs.state()["done"] and time.monotonic() < deadline:
        time.sleep(0.2)
    state = jobs.state()
    assert state["done"] and state["code"] == 0, state["lines"]
    assert state["lines"][0] == "$ python -m evalkit check"
    assert any("regression: 4 cases" in line for line in state["lines"])


def test_close_clears_a_finished_job_but_not_a_running_one(project, monkeypatch):
    from evalkit.ui import app
    client = TestClient(app.app, base_url="http://127.0.0.1:8765")
    finished = {"title": "Run regression", "commands": [], "lines": ["results: x"], "done": True,
                "code": 0, "results": "x", "started": "10:00:00"}
    monkeypatch.setattr(jobs, "job", dict(finished, done=False))
    assert "Run regression" in client.post("/job/close").text
    monkeypatch.setattr(jobs, "job", finished)
    assert "✕ Close" in client.get("/job").text
    assert "Run regression" not in client.post("/job/close").text
    assert jobs.state() is None and "Run regression" not in client.get("/job").text
