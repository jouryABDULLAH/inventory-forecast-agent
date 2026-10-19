import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from evalkit.run import config

from evalkit import doctor

DOCTOR = doctor.doctor  # the fixture below replaces it for init's tests


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    subprocess.run(["git", "init", "-q"], check=True)
    Path("pyproject.toml").write_text('[project]\nname = "weather-bot"\n', encoding="utf-8")
    monkeypatch.setattr(doctor, "doctor", lambda interactive: True)
    monkeypatch.setattr("evalkit.detect.llm_review", lambda project, files, found: {"note": "off"})


def test_prefix_defaults_to_the_project_name_then_the_folder(fresh):
    assert config()["prefix"] == "weather-bot"
    Path("pyproject.toml").write_text('[tool.evalkit]\nevals = "evals"\n', encoding="utf-8")
    assert config()["prefix"] == Path.cwd().name


def test_snapshots_default_to_dot_evalkit(fresh):
    assert config()["snapshots"] == ".evalkit"


def test_the_installed_command_imports_the_project_task(fresh):
    Path("evals/datasets").mkdir(parents=True)
    Path("evals/task.py").write_text("def task(input):\n    return {}\n", encoding="utf-8")
    Path("evals/datasets/smoke.json").write_text(
        '{"cases": [{"id": "a", "input": {"message": "hi"}, "expected": {"answer": "x"}}]}',
        encoding="utf-8")
    command = shutil.which("evalkit", path=str(Path(sys.executable).parent))
    result = subprocess.run([command, "check"], capture_output=True, text=True, encoding="utf-8")
    assert result.returncode == 0, result.stderr
    assert "smoke: 1 case, ok" in result.stdout


def test_init_creates_the_missing_files_and_settings(fresh):
    Path("agent.py").write_text("from langgraph.graph import StateGraph\n"
                                "graph = StateGraph(dict).compile()\n", encoding="utf-8")
    doctor.init(interactive=False)
    settings = Path("pyproject.toml").read_text(encoding="utf-8")
    assert '# prefix = "weather-bot"' in settings and "# detect_with_llm = true" in settings
    assert Path("evals/task.py").exists() and Path("evals/datasets/example.json").exists()
    assert config()["prefix"] == "weather-bot" and "entry" not in config()


def test_init_leaves_existing_files_and_settings_alone(fresh):
    Path("pyproject.toml").write_text('[tool.evalkit]\nevals = "mine"\nentry = "a.py"\n',
                                      encoding="utf-8")
    Path("a.py").write_text("x = 1\n", encoding="utf-8")
    Path("mine").mkdir()
    Path("mine/task.py").write_text("def task(input):\n    return {}\n", encoding="utf-8")
    doctor.init(interactive=False)
    assert Path("pyproject.toml").read_text(encoding="utf-8") == \
        '[tool.evalkit]\nevals = "mine"\nentry = "a.py"\n'
    assert Path("mine/task.py").read_text(encoding="utf-8") == \
        "def task(input):\n    return {}\n"
    assert Path("mine/datasets/example.json").exists()


def test_run_stops_early_when_phoenix_is_down(monkeypatch):
    monkeypatch.setenv("PHOENIX_COLLECTOR_ENDPOINT", "http://127.0.0.1:1")
    with pytest.raises(ValueError, match="Phoenix isn't reachable at http://127.0.0.1:1"):
        doctor.require_phoenix()


def test_checks_return_data_and_doctor_counts_every_failure(fresh, monkeypatch, capsys):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setenv("PHOENIX_COLLECTOR_ENDPOINT", "http://127.0.0.1:1")
    found = {name: ok for name, ok, _ in doctor.checks()}
    assert found["git"] and not found["groq"] and not found["phoenix-local"]
    assert not found["entry"]
    monkeypatch.setattr(doctor, "start_phoenix",
                        lambda url, interactive, ask=True: "✅ Phoenix started (test)")
    # Starting Phoenix doesn't hide the failures printed before it.
    assert DOCTOR(interactive=False) is False
    out = capsys.readouterr().out
    assert "❌ GROQ_API_KEY isn't set" in out and "✅ Phoenix started (test)" in out


def test_doctor_flags_the_phoenix_server_installed_next_to_evalkit(fresh, monkeypatch):
    monkeypatch.setenv("PHOENIX_COLLECTOR_ENDPOINT", "http://127.0.0.1:1")
    real = doctor.importlib.util.find_spec
    installed = set()
    monkeypatch.setattr(doctor.importlib.util, "find_spec",
                        lambda name: object() if name in installed else real(name))
    assert "phoenix-server" not in {name for name, _, _ in doctor.checks()}
    installed.add("phoenix.server")
    found = {name: (ok, text) for name, ok, text in doctor.checks()}
    assert found["phoenix-server"][0] is False
    assert "uv tool install arize-phoenix" in found["phoenix-server"][1]


def test_tracing_says_it_was_not_checked_until_the_entry_is_set(fresh, monkeypatch):
    monkeypatch.setenv("PHOENIX_COLLECTOR_ENDPOINT", "http://127.0.0.1:1")
    found = {name: (ok, text) for name, ok, text in doctor.checks()}
    assert found["tracing"] == (False, "tracing not checked: set the entry first (evalkit detect)")
    Path("pyproject.toml").write_text('[tool.evalkit]\ntracing = false\n', encoding="utf-8")
    assert "tracing" not in {name for name, _, _ in doctor.checks()}


def test_tracing_needs_the_instrumentor_of_each_framework_the_agent_calls(fresh, monkeypatch):
    Path("agent.py").write_text("from langgraph.graph import StateGraph\n"
                                "from openai import OpenAI\nfrom groq import BadRequestError\n",
                                encoding="utf-8")
    project = {"entry": "agent.py", "evals": "evals"}
    installed = {"openinference.instrumentation.langchain"}
    monkeypatch.setattr(doctor.importlib.util, "find_spec",
                        lambda name: object() if name in installed else None)
    name, ok, text = doctor.tracing(project)
    assert not ok and text.endswith("pip install openinference-instrumentation-openai")
    installed.add("openinference.instrumentation.openai")
    assert doctor.tracing(project) == ("tracing", True, "tracing instrumented: langchain, openai")


def test_stop_never_ends_a_process_evalkit_did_not_start_as_phoenix(fresh):
    assert doctor.stop_phoenix().startswith("❌ no Phoenix started by evalkit")
    # A recorded ID that now belongs to another program (IDs are reused) is left alone.
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        doctor.pid_file().parent.mkdir(parents=True)
        doctor.pid_file().write_text(str(other.pid), encoding="utf-8")
        assert doctor.started_phoenix() is None
        assert doctor.stop_phoenix().startswith("❌")
        assert other.poll() is None and not doctor.pid_file().exists()
    finally:
        other.kill()
