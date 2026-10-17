import json
import sys
from pathlib import Path

from evalkit.failures import failures


def test_only_the_suites_current_graders_count(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "stale_suites", raising=False)
    Path("pyproject.toml").write_text('[tool.evalkit]\nsuites = "stale_suites"\n', encoding="utf-8")
    Path("stale_suites.py").write_text(
        "from evalkit.per_turn import per_turn\n\n\n"
        "def kept(input, output, expected):\n    return 1.0\n\n\n"
        'SUITES = {"s": {"dataset": "x.json", "task": None,\n'
        '                "evaluators": [kept, per_turn(kept, "kept_all")]}}\n', encoding="utf-8")
    folder = Path("run")
    folder.mkdir()
    (folder / "manifest.json").write_text(json.dumps(
        {"experiment_id": "e1", "suite": "s", "project": None}), encoding="utf-8")
    evaluation = {"label": None, "explanation": "", "metadata": None, "error": None}
    (folder / "results.json").write_text(json.dumps([{
        "example_id": "c1", "trace_id": None, "error": None,
        "evaluations": [{**evaluation, "name": "kept", "score": 1.0},
                        {**evaluation, "name": "kept_all", "score": 1.0},
                        {**evaluation, "name": "renamed_away", "score": 0.0}]}]), encoding="utf-8")
    report = json.loads(failures(folder).read_text(encoding="utf-8"))
    assert report["metrics"]["runs_passed"] == 1
    assert sorted(report["metrics"]["evaluators"]) == ["kept", "kept_all"]
    assert report["summary"]["not_in_suite"] == ["renamed_away"]
