import json
import subprocess
import textwrap
from pathlib import Path

import pytest
from evalkit.detect import deterministic, ensure_entry, secret, tracked_files, write_settings

from evalkit import detect

GRAPH = "from langgraph.graph import StateGraph\ngraph = StateGraph(dict).compile()\n"
TASK = "def task(input):\n    return {}\n"


def write(files: dict):
    for path, text in files.items():
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(textwrap.dedent(text).lstrip(), encoding="utf-8")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    subprocess.run(["git", "init", "-q"], check=True)
    write({"pyproject.toml": '[project]\nname = "x"\n\n# settings\n[tool.evalkit]\n'
                             'evals = "evals"  # the evals folder\nsnapshots = "snaps"\n'})
    return {"evals": "evals", "snapshots": "snaps", "detect_with_llm": False}


def found(project: dict) -> dict:
    return deterministic(project, tracked_files(project))


def test_nearest_builder_wins_and_ties_go_to_the_supervisor(repo):
    write({"app/__init__.py": "", "app/billing.py": GRAPH, "app/shipping.py": GRAPH,
           "app/supervisor.py": "from app.billing import graph\nfrom app.shipping import graph\n"
                                + GRAPH,
           "evals/task.py": "from app.supervisor import graph\nfrom app.billing import graph\n"
                            + TASK})
    assert found(repo)["entry"] == "app/supervisor.py"


def test_compile_counts_but_re_compile_does_not(repo):
    write({"agent/__init__.py": "",
           "agent/builder.py": "from langgraph.graph import StateGraph\nbuilder = StateGraph(dict)\n",
           "agent/graph.py": "import re\nfrom agent.builder import builder\n"
                             "PATTERN = re.compile('x')\ngraph = builder.compile()\n",
           "agent/util.py": "import re\nWORD = re.compile('w')\n",
           "evals/task.py": "from agent.util import WORD\nfrom agent.graph import graph\n" + TASK})
    result = found(repo)
    assert result["entry"] == "agent/graph.py"
    assert "agent/util.py" not in result["candidates"]


def test_the_user_of_a_model_client_beats_the_file_that_makes_it(repo):
    write({"bot/__init__.py": "",
           "bot/model.py": "from langchain_openai import ChatOpenAI\nllm = ChatOpenAI()\n",
           "bot/agent.py": "from bot.model import llm\n\ndef reply(q):\n    return llm.invoke(q)\n",
           "evals/task.py": "from bot.model import llm\nfrom bot.agent import reply\n" + TASK})
    assert found(repo)["entry"] == "bot/agent.py"


def test_a_project_file_that_builds_an_agent_when_task_imports_none(repo):
    write({"agent/__init__.py": "", "agent/graph.py": GRAPH, "tests/test_graph.py": GRAPH,
           "evals/task.py": "import importlib\n"
                            "graph = importlib.import_module('agent.graph').graph\n" + TASK})
    result = found(repo)
    assert result["entry"] == "agent/graph.py"
    assert result["candidates"] == ["agent/graph.py"]


def test_langgraph_json_prefers_the_graph_using_the_others(repo):
    write({"langgraph.json": json.dumps({"graphs": {"r": "./research/graph.py:graph",
                                                    "s": "./supervisor/graph.py:graph"}}),
           "research/__init__.py": "", "research/graph.py": GRAPH,
           "supervisor/__init__.py": "", "supervisor/graph.py": "import research.graph\n" + GRAPH})
    result = found(repo)
    assert (result["entry"], result["others"]) == ("supervisor/graph.py", [])


def test_unrelated_graphs_in_langgraph_json_are_each_an_option(repo):
    write({"langgraph.json": json.dumps({"graphs": {"a": "./a.py:graph", "b": "./b.py:graph"}}),
           "a.py": GRAPH, "b.py": GRAPH})
    result = found(repo)
    assert result["entry"] == "a.py"
    assert [file for file, _ in result["others"]] == ["b.py"]


def test_src_layout_is_followed_and_roots_suggested(repo, capsys):
    write({"src/myapp/__init__.py": "", "src/myapp/tools.py": "X = 1\n",
           "src/myapp/graph.py": "from myapp.tools import X\n" + GRAPH,
           "evals/task.py": "from myapp.graph import graph\n" + TASK})
    ensure_entry(repo, interactive=False, accept=1)
    settings = (Path("pyproject.toml").read_text(encoding="utf-8"))
    assert 'entry = "src/myapp/graph.py"' in settings and 'roots = ["src"]' in settings
    assert 'roots = ["src"] is needed' in capsys.readouterr().out


def test_secret_and_own_outputs_are_left_out(repo):
    write({".env": "KEY=1\n", "app/api_token.py": "", "certs/server.pem": "", "app/agent.py": "",
           "snaps/detection.json": "{}", "exp_results/run/manifest.json": "{}",
           "ignored/notes.py": "", ".gitignore": "ignored/\n",
           "app/__pycache__/agent.cpython-312.pyc": "", "__pycache__/x.pyc": "", "old.pyc": ""})
    assert tracked_files(repo) == [".gitignore", "app/agent.py", "pyproject.toml"]
    assert secret("config/credentials.json") and not secret("app/graph.py")


def test_secrets_in_a_candidates_first_lines_are_replaced(repo):
    write({"app/graph.py": 'GROQ = "gsk_8fJk2LmNoPqRsTuVwXyZ0123456789abcdefABCDEFghijk"\n'
                           'password = "hunter2hunter2"\n'
                           'MODEL = "openai/gpt-oss-120b"\n'
                           'key = os.environ["GROQ_API_KEY"]\n'})
    assert detect.head("app/graph.py") == ('GROQ = "<secret removed>"\n'
                                           'password = "<secret removed>"\n'
                                           'MODEL = "openai/gpt-oss-120b"\n'
                                           'key = os.environ["GROQ_API_KEY"]\n')


def test_write_settings_keeps_comments_and_merges(repo):
    write_settings("app/graph.py", ["ui/*"], ["src"])
    write_settings("app/graph.py", ["ui/*", "db.py"], ["src"])
    text = Path("pyproject.toml").read_text(encoding="utf-8")
    assert "# settings" in text and "# the evals folder" in text
    assert 'exclude = ["ui/*", "db.py"]' in text and 'roots = ["src"]' in text
    assert text.count("entry =") == 1


def test_detection_reruns_only_when_the_structure_changes(repo, capsys):
    write({"app/__init__.py": "", "app/graph.py": GRAPH,
           "evals/task.py": "from app.graph import graph\n" + TASK})
    ensure_entry(repo, interactive=False, accept=1)
    project = {**repo, "entry": "app/graph.py"}
    capsys.readouterr()
    Path("app/graph.py").write_text(GRAPH + "# edited\n", encoding="utf-8")
    ensure_entry(project, interactive=False)
    assert capsys.readouterr().out == ""
    write({"app/tools.py": "X = 1\n"})
    ensure_entry(project, interactive=False)
    assert "added, removed or moved" in capsys.readouterr().out
    ensure_entry(project, interactive=False)
    assert capsys.readouterr().out == ""
    assert json.loads(Path("snaps/detection.json").read_text())["answer"] == \
        "kept current (no terminal)"


def test_no_terminal_and_no_entry_stops_with_the_lines_to_add(repo, monkeypatch):
    write({"app/__init__.py": "", "app/graph.py": GRAPH,
           "evals/task.py": "from app.graph import graph\n" + TASK})

    def no_input(prompt):
        raise EOFError

    monkeypatch.setattr("builtins.input", no_input)
    with pytest.raises(ValueError, match='entry = "app/graph.py"'):
        ensure_entry(repo, interactive=True)


def test_excludes_must_match_a_brought_in_file_and_never_the_entry(repo, monkeypatch):
    write({"app/__init__.py": "", "app/db.py": "def save():\n    pass\n",
           "app/graph.py": "from app.db import save\n" + GRAPH,
           "evals/task.py": "from app.graph import graph\n" + TASK})
    review = {"entry": "app/graph.py", "entry_reason": "builds it", "exclude": [
        {"pattern": "app/db.py", "reason": "storage"}, {"pattern": "ui/*", "reason": "ui"},
        {"pattern": "app/graph.py", "reason": "should not be excluded"}]}
    monkeypatch.setattr(detect, "llm_review", lambda project, files, found: review)
    ensure_entry(repo, interactive=False, accept=1)
    assert 'exclude = ["app/db.py"]' in Path("pyproject.toml").read_text(encoding="utf-8")


def test_an_llm_entry_without_code_is_ignored(repo, monkeypatch, capsys):
    write({"brain/__init__.py": "", "evals/task.py": TASK})
    review = {"entry": "brain/__init__.py", "entry_reason": "x", "exclude": []}
    monkeypatch.setattr(detect, "llm_review", lambda project, files, found: review)
    with pytest.raises(ValueError, match="could not find the entry file"):
        ensure_entry(repo, interactive=False)
    assert "holds no code; ignored" in capsys.readouterr().out


def test_suggest_then_apply_writes_the_shown_choice_and_only_picked_excludes(repo, monkeypatch):
    write({"app/__init__.py": "", "app/db.py": "def save():\n    pass\n",
           "app/graph.py": "from app.db import save\n" + GRAPH, "other.py": GRAPH,
           "evals/task.py": "from app.graph import graph\n" + TASK})
    calls = []
    review = {"entry": "other.py", "entry_reason": "the LLM's pick", "exclude": [
        {"pattern": "app/db.py", "reason": "storage"}]}
    monkeypatch.setattr(detect, "llm_review",
                        lambda project, files, found: calls.append(1) or review)
    assert detect.needed(repo) == "first detection"
    found = detect.suggest(repo)
    assert [(entry, source) for entry, _, source in found["options"]] == [
        ("app/graph.py", "found"), ("other.py", "LLM")]
    assert found["excludes"] == [{"pattern": "app/db.py", "reason": "storage"}]
    result = detect.apply(repo, found, 2, [])
    text = Path("pyproject.toml").read_text(encoding="utf-8")
    assert 'entry = "other.py"' in text and "exclude" not in text
    assert result == {"entry": "other.py", "exclude": [], "answer": "picked 2"}
    assert calls == [1]  # one LLM call: apply writes what suggest showed
    assert detect.needed({**repo, "entry": "other.py"}) is None


def test_apply_keeps_the_current_entry_and_refuses_when_there_is_none(repo):
    write({"app/__init__.py": "", "app/graph.py": GRAPH,
           "evals/task.py": "from app.graph import graph\n" + TASK})
    found = detect.suggest(repo)
    with pytest.raises(ValueError, match="no entry chosen"):
        detect.apply(repo, found, None, [])
    result = detect.apply({**repo, "entry": "app/graph.py"}, found, None, [])
    assert result["answer"] == "kept current"
    assert 'entry =' not in Path("pyproject.toml").read_text(encoding="utf-8")
