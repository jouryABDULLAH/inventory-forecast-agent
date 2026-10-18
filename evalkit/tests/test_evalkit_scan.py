import ast
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from evalkit.scan import (agent, components, prompt_texts, renames, snapshots_in_git, splice, tool_name,
                          unstable)


def write(files: dict):
    for path, text in files.items():
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(textwrap.dedent(text).lstrip(), encoding="utf-8")


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    for name in [name for name in sys.modules if name.split(".")[0] == "app"]:
        monkeypatch.delitem(sys.modules, name)
    write({
        "app/__init__.py": "",
        "app/graph.py": """
            import json
            from langgraph.graph import StateGraph
            from app.prompts import CHAT_PROMPT
            from app.builder import build_prompt
            from .tools import lookup
            from app.schemas import Reply

            def chat(state):
                instruction = "local"
                messages = [("system", instruction), ("system", CHAT_PROMPT)]
                return {"answer": build_prompt(state["language"])}

            def wire(graph):
                graph.add_node("chat", chat)
                return create_agent(system_prompt=build_prompt("en"))
            """,
        "app/prompts.py": """
            CHAT_PROMPT = "Hello"
            CHAT_PROMPT += " there"
            UNUSED_PROMPT = "kept"
            """,
        "app/builder.py": """
            from app.common import TONE

            HEADER = "Header"

            def unrelated():
                return 1

            def build_prompt(language):
                return f"{HEADER} {TONE} {language}"
            """,
        "app/common.py": """
            TONE = "friendly"
            OTHER = "not used"
            """,
        "app/tools.py": """
            from langchain_core.tools import tool

            @tool
            def lookup(item: str) -> str:
                return item
            """,
        "app/schemas.py": """
            from pydantic import BaseModel

            class Reply(BaseModel):
                text: str
            """,
        "app/unimported.py": "",
    })
    return {"entry": "app/graph.py"}


def test_entry_is_required(project):
    with pytest.raises(ValueError, match="entry"):
        agent({})


def test_files_follow_imports_and_skip_libraries(project):
    found = agent(project)
    assert sorted(found["trees"]) == ["app/__init__.py", "app/builder.py", "app/common.py",
                                      "app/graph.py", "app/prompts.py", "app/schemas.py",
                                      "app/tools.py"]


def test_kinds_come_from_content(project):
    kinds = agent(project)["kinds"]
    assert kinds["nodes"] == ["app/graph.py"]
    assert kinds["tools"] == ["app/tools.py"]
    assert kinds["schemas"] == ["app/schemas.py"]
    assert kinds["prompts"] == ["app/builder.py", "app/prompts.py"]
    assert kinds["other"] == ["app/__init__.py", "app/common.py"]


def test_node_functions_from_the_graphs_file_and_imported_project_files(project):
    write({
        "flow/__init__.py": "",
        "flow/graph.py": """
            import flow.extra
            from langgraph.graph import StateGraph
            from flow import nodes
            from flow.nodes import answer as reply

            def local(state):
                return {"seen": state["question"]}

            builder = StateGraph(dict)
            builder.add_node("local", local)
            builder.add_node("route", nodes.route)
            builder.add_node("reply", reply)
            builder.add_node("extra", flow.extra.check)
            builder.add_node("missing", nodes.nowhere)
            """,
        "flow/nodes.py": """
            def _language(state):
                return state.get("language") or "ar"

            def route(state):
                return {"route": _language(state)}

            def answer(state):
                return {"answer": state["retrieval"]}
            """,
        "flow/extra.py": """
            def check(state):
                return {"checked": state["answer"]}
            """,
    })
    found = components(agent({"entry": "flow/graph.py"}), [], [Path()])
    assert {name: (node["reads"], node["writes"]) for name, node in found["nodes"].items()} == {
        "local": (["question"], ["seen"]),
        "route": (["language"], ["route"]),
        "reply": (["retrieval"], ["answer"]),
        "extra": (["answer"], ["checked"]),
        "missing": ([], []),
    }


def test_tools_from_each_frameworks_decorator():
    tree = ast.parse(textwrap.dedent("""
        @tool
        def lookup(): ...
        @tool("search_web")
        def search(): ...
        @function_tool
        async def order_status(): ...
        @function_tool(name_override="refund")
        def make_refund(): ...
        @agent.tool_plain
        def roll(): ...
        @mcp.tool(name="weather")
        def forecast(): ...
        @cache
        def helper(): ...
        """))
    assert [tool_name(node) for node in tree.body] == [
        "lookup", "search_web", "order_status", "refund", "roll", "weather", None]


def test_prompts_by_name_and_usage(project):
    found = agent(project)
    assert {name: (prompt["file"], prompt["attribute"])
            for name, prompt in found["prompts"].items()} == {
        "build": ("app/builder.py", "build_prompt"),
        "chat": ("app/prompts.py", "CHAT_PROMPT"),
        "unused": ("app/prompts.py", "UNUSED_PROMPT"),
    }
    assert found["unversioned"] == ["app/graph.py:10"]


def test_overrides_rename_add_and_ignore(project):
    found = agent({**project, "prompts": {"greeting": "app.prompts:CHAT_PROMPT",
                                          "tone": "app.common:TONE"},
                   "ignore_prompts": ["unused"]})
    assert sorted(found["prompts"]) == ["build", "greeting", "tone"]


def test_exclude_drops_files(project):
    found = agent({**project, "exclude": ["app/common.py"]})
    assert "app/common.py" not in found["trees"]


def test_version_content(project):
    texts = prompt_texts(project, agent(project))
    assert texts["chat"] == "Hello there"
    assert texts["build"] == (
        '# app/builder.py\nHEADER = "Header"\n\n'
        'def build_prompt(language):\n    return f"{HEADER} {TONE} {language}"'
        '\n\n# app/common.py\nTONE = "friendly"')


def test_splice_replaces_only_the_definition(project):
    old = Path("app/prompts.py").read_text(encoding="utf-8")
    write({"app/prompts.py": """
        import os

        CHAT_PROMPT = "Changed"
        UNUSED_PROMPT = "edited"
        """})
    splice("app/prompts.py", "CHAT_PROMPT", old)
    assert Path("app/prompts.py").read_text(encoding="utf-8") == (
        'import os\n\nCHAT_PROMPT = "Hello"\nCHAT_PROMPT += " there"\n'
        'UNUSED_PROMPT = "edited"\n')


def test_splice_keeps_statements_in_place(project):
    old = 'A_PROMPT = "a"\nB_PROMPT = "b"\n\nA_PROMPT += " more"\n'
    Path("app/placed.py").write_text('A_PROMPT = "x"\nB_PROMPT = "b"\n\nA_PROMPT += " y"\n',
                                     encoding="utf-8")
    splice("app/placed.py", "A_PROMPT", old)
    assert Path("app/placed.py").read_text(encoding="utf-8") == old


def test_splice_keeps_the_spacing(project):
    old = 'import os\n\nSIGN_OFF = "a"\n\n\ndef build(language):\n    return SIGN_OFF\n'
    Path("app/spaced.py").write_text(
        'import os\n\nSIGN_OFF = "b"\n\n\ndef build(language):\n    return language\n',
        encoding="utf-8")
    splice("app/spaced.py", "build", old)
    assert Path("app/spaced.py").read_text(encoding="utf-8") == old


def test_splice_brings_back_same_file_helpers(project):
    old = Path("app/builder.py").read_text(encoding="utf-8")
    write({"app/builder.py": """
        from app.common import TONE

        HEADER = "New header"

        def unrelated():
            return 2

        def build_prompt(language):
            return f"{HEADER} {language}"
        """})
    splice("app/builder.py", "build_prompt", old)
    text = Path("app/builder.py").read_text(encoding="utf-8")
    assert 'HEADER = "Header"' in text and "{TONE}" in text and "return 2" in text
    assert text.count("def build_prompt") == 1


def test_more_system_prompt_patterns(project):
    write({
        "app/main.py": """
            from app import extra
            from app.star import *
            from app.more import ROLE, KEYWORD

            create_react_agent(model, tools, prompt=KEYWORD)
            messages = [{"role": "system", "content": ROLE}]
            agent(system_prompt=extra.ATTRIBUTE)
            agent(system_prompt=STARRED)

            async def build():
                return agent(system_prompt=await extra.make())
            """,
        "app/extra.py": 'ATTRIBUTE = "a"\n\n\nasync def make():\n    return "m"\n',
        "app/star.py": 'STARRED = "s"\n',
        "app/more.py": 'ROLE = "r"\nKEYWORD = "k"\n',
    })
    found = agent({"entry": "app/main.py"})
    assert sorted(found["prompts"]) == ["attribute", "keyword", "make", "role", "starred"]
    assert found["unversioned"] == []


def test_values_that_are_not_text_are_versioned_as_source(project):
    write({
        "app/main.py": "import app.values\n",
        "app/values.py": """
            class Template:
                pass

            OBJECT_PROMPT = Template()
            LAMBDA_PROMPT = lambda language: "hi " + language

            async def ASYNC_PROMPT():
                return "x"
            """,
    })
    texts = prompt_texts({"entry": "app/main.py"}, agent({"entry": "app/main.py"}))
    assert texts["object"].startswith("# app/values.py\nclass Template:")
    assert texts["lambda"] == '# app/values.py\nLAMBDA_PROMPT = lambda language: "hi " + language'
    assert texts["async"] == "x"


def test_functions_without_arguments_fall_back_to_code_when_running_fails(project, capsys):
    write({
        "app/main.py": "import app.failing\n",
        "app/failing.py": """
            import os

            def SYNC_PROMPT():
                return os.environ["EVALKIT_TEST_MISSING"]

            async def ASYNC_PROMPT():
                return os.environ["EVALKIT_TEST_MISSING"]
            """,
    })
    texts = prompt_texts({"entry": "app/main.py"}, agent({"entry": "app/main.py"}))
    assert texts["sync"] == ('# app/failing.py\ndef SYNC_PROMPT():\n'
                             '    return os.environ["EVALKIT_TEST_MISSING"]')
    assert texts["async"] == ('# app/failing.py\nasync def ASYNC_PROMPT():\n'
                              '    return os.environ["EVALKIT_TEST_MISSING"]')
    warnings = capsys.readouterr().err
    assert "warning: sync: running SYNC_PROMPT() failed (KeyError" in warnings
    assert "warning: async: running ASYNC_PROMPT() failed (KeyError" in warnings


def test_clear_errors(project):
    with pytest.raises(ValueError, match="does not exist"):
        agent({"entry": "app/missing.py"})
    write({"app/broken.py": "def (:\n", "app/main.py": "import app.broken\n"})
    with pytest.raises(ValueError, match="app/broken.py:1: syntax error"):
        agent({"entry": "app/main.py"})
    write({"app/main.py": ""})
    with pytest.raises(ValueError, match="NOPE is not defined"):
        agent({"entry": "app/main.py", "prompts": {"x": "app.prompts:NOPE"}})


def test_renames_and_prefix_changes():
    ordered = [{"prompts": {"greeting": "v"}, "prefix": "inv",
                "sources": {"greeting": "app.g:build"}, "hashes": {"greeting": "h1"}}]
    project = {"prefix": "inv"}
    assert renames(ordered, project, {"hello": "app.g:build"}, {"hello": "h2"}) == [
        "hello looks like a rename of greeting; its Phoenix history (inv-greeting) won't carry "
        'over. To keep it, set greeting = "app.g:build" in [tool.evalkit.prompts]']
    assert len(renames(ordered, project, {"hello": "app.h:other"}, {"hello": "h1"})) == 1
    assert renames(ordered, project, {"hello": "app.h:other"}, {"hello": "h2"}) == []
    assert renames(ordered, {"prefix": "new"}, {"greeting": "app.g:build"},
                   {"greeting": "h1"})[0].startswith("prefix changed from inv to new")


def test_local_variable_assigned_once_is_followed(project):
    write({
        "app/main.py": """
            from app.more import build_prompt, OTHER

            async def once():
                text = await build_prompt()
                return agent(system_prompt=text)

            def twice(flag):
                text = OTHER
                if flag:
                    text = "inline"
                return agent(system_prompt=text)

            def parameter(instruction):
                return agent(system_prompt=instruction)
            """,
        "app/more.py": 'OTHER = "o"\n\n\nasync def build_prompt():\n    return "b"\n',
    })
    found = agent({"entry": "app/main.py"})
    assert sorted(found["prompts"]) == ["build"]
    assert found["unversioned"] == ["app/main.py:11", "app/main.py:14"]


def test_content_that_changes_without_code_changes_is_reported():
    ordered = [{"id": "a1", "files": {"nodes": {"app/main.py": "b1"}, "other": {"app/x.py": "b2"}},
                "hashes": {"build": "h1", "chat": "c1"}}]
    same = {"app/main.py": "b1", "app/x.py": "b2"}
    assert unstable(ordered, same, {"build": "h2", "chat": "c1"}) == [
        "build's content changed though the code didn't (same files as snapshot a1): it's built "
        "from something outside the code, such as an env var, a service, a file outside the "
        "agent or randomness. Keep prompt functions pure (see the evalkit README)"]
    assert unstable(ordered, {**same, "app/x.py": "b3"}, {"build": "h2", "chat": "c1"}) == []
    assert unstable(ordered, same, {"build": "h1", "chat": "c1"}) == []


def test_snapshots_stay_out_of_git_unless_committed(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    subprocess.run(["git", "init", "-q"], check=True)
    assert snapshots_in_git({"snapshots": "snaps"}) == []
    assert Path("snaps/.gitignore").read_text(encoding="utf-8") == "*\n"
    notes = snapshots_in_git({"snapshots": "snaps", "commit_snapshots": True})
    assert not Path("snaps/.gitignore").exists()
    assert len(notes) == 1 and "git push origin 'refs/evalkit/*'" in notes[0]
    Path(".gitignore").write_text("snaps/\n", encoding="utf-8")
    notes = snapshots_in_git({"snapshots": "snaps", "commit_snapshots": True})
    assert notes[1] == ("commit_snapshots is on, but your .gitignore ignores snaps; remove that "
                        "rule to commit snapshots")
