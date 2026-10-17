import json
import sys
from pathlib import Path

from evalkit.failures import failures


def test_only_the_suites_current_graders_count(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    for name in [name for name in sys.modules if name.split(".")[0] == "stale_evals"]:
        monkeypatch.delitem(sys.modules, name)
    Path("pyproject.toml").write_text(
        '[tool.evalkit]\nevals = "stale_evals"\ngraders = ["stale_evals.graders:kept"]\n',
        encoding="utf-8")
    Path("stale_evals/datasets").mkdir(parents=True)
    Path("stale_evals/__init__.py").write_text("", encoding="utf-8")
    Path("stale_evals/task.py").write_text("def task(input):\n    return {}\n", encoding="utf-8")
    Path("stale_evals/graders.py").write_text(
        "def kept(input, output, expected):\n    return 1.0\n", encoding="utf-8")
    Path("stale_evals/datasets/s.json").write_text(json.dumps({"cases": [
        {"id": "c1", "input": {"turns": ["hi"]}, "expected": {"turns": [{}]}}]}),
        encoding="utf-8")
    folder = Path("run")
    folder.mkdir()
    (folder / "manifest.json").write_text(json.dumps(
        {"experiment_id": "e1", "suite": "s", "project": None}), encoding="utf-8")
    evaluation = {"label": None, "explanation": "", "metadata": None, "error": None}
    (folder / "results.json").write_text(json.dumps([{
        "example_id": "c1", "trace_id": None, "error": None,
        "evaluations": [{**evaluation, "name": "kept", "score": 1.0},
                        {**evaluation, "name": "kept_pass", "score": 1.0},
                        {**evaluation, "name": "renamed_away", "score": 0.0}]}]), encoding="utf-8")
    report = json.loads(failures(folder).read_text(encoding="utf-8"))
    assert report["metrics"]["runs_passed"] == 1
    assert sorted(report["metrics"]["evaluators"]) == ["kept", "kept_pass"]
    assert report["summary"]["not_in_suite"] == ["renamed_away"]


def test_suites_by_convention(tmp_path, monkeypatch):
    from evalkit.graders import correctness, tools_called
    from evalkit.run import load_suites
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    for name in [name for name in sys.modules if name.split(".")[0] == "conv_evals"]:
        monkeypatch.delitem(sys.modules, name)
    Path("conv_evals/datasets").mkdir(parents=True)
    Path("conv_evals/__init__.py").write_text("", encoding="utf-8")
    Path("conv_evals/task.py").write_text(
        "def task(input):\n    return {}\n\n\ndef chat(input):\n    return {}\n", encoding="utf-8")
    Path("conv_evals/agent_spec.md").write_text("spec", encoding="utf-8")
    case = {"id": "c", "input": {"message": "hi"}, "expected": {"answer": "x"}}
    Path("conv_evals/datasets/basic.json").write_text(json.dumps({"cases": [case]}),
                                                      encoding="utf-8")
    Path("conv_evals/datasets/chat.json").write_text(json.dumps({"cases": [
        {"id": "t", "input": {"turns": ["a"]}, "expected": {"turns": [{}]}}]}), encoding="utf-8")
    project = {"evals": "conv_evals", "suites": {"chat": {
        "task": "conv_evals.task:chat", "graders": ["tools_called"],
        "conversation_graders": ["evalkit.graders:correctness"], "timeout": 60}}}
    suites = load_suites(project)
    assert suites["basic"]["task"].__name__ == "task"
    assert suites["basic"]["evaluators"] == [correctness, tools_called]
    assert suites["basic"]["default_graders"] is True
    assert suites["basic"]["agent_spec"] == "conv_evals/agent_spec.md"
    chat = suites["chat"]
    assert chat["task"].__name__ == "chat" and chat["timeout"] == 60
    assert [getattr(grader, "names", [grader.__name__]) for grader in chat["evaluators"]] == [
        ["tools_called", "tools_called_pass"], ["correctness"]]
    assert chat["default_graders"] is False
