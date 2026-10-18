"""Find the agent's entry file (and files to exclude), ask, and write them to pyproject.toml.

    python -m evalkit detect [--accept 1|2]

scan and run do this by themselves when the project's structure changed since the last detection:
a file or folder added, removed or moved (the set of git-tracked, not ignored, file paths
differs). Changes to files' contents never trigger it; neither does a scan made inside restore,
pull or grade. The first scan of a project counts as changed.

1. Deterministic: the graph file langgraph.json names (with several, the one importing the
   others; when none does, each is an option); else, following imports from <evals>/task.py, the
   nearest file that builds an agent (StateGraph, create_agent, create_react_agent,
   AgentExecutor, initialize_agent, Agent, Crew, or x.compile() but not re.compile); a tie goes
   to the one importing the most other such files. With no agent framework, the nearest file
   that creates a model client (OpenAI, ChatOpenAI, init_chat_model...) or imports a file that
   does. When task.py reaches none of these, any project file outside tests and evals that
   builds an agent. Imports are also looked up in src/; when the entry needs that, roots =
   ["src"] is suggested with it.
2. The LLM (evalkit/llm.py) reviews it every time, unless [tool.evalkit] detect_with_llm = false:
   it gets the file list, the deterministic result, the files the entry would bring in and the
   first lines of the candidate files, and returns an entry with its reason and exclude patterns
   for files that aren't the agent (only those matching a file the entry brings in, and never the
   entry itself). Nothing git ignores, and no .env or key file, is ever sent; secrets
   detect-secrets finds in the candidates' first lines are replaced before sending.

Both are shown with their reasons. 1 or 2 picks one and writes entry (and, after a yes, the
excludes) into [tool.evalkit] with tomlkit, keeping the file's comments; n keeps the current entry.
The answer is recorded in <snapshots>/detection.json with the file paths, so it isn't asked again
until the structure changes. Without a terminal it prints the suggestion and goes on with the
current entry (recorded, so it isn't repeated until the structure changes), or stops when there
is none; --accept picks without asking (excludes included).
"""

import ast
import json
from collections import deque
from datetime import datetime
from fnmatch import fnmatch
from pathlib import Path

import tomlkit
from detect_secrets import SecretsCollection
from detect_secrets.settings import default_settings

from evalkit import llm
from evalkit.scan import agent_trees, call_name, git, imported_modules, module_file, parse, roots

BUILDERS = {"StateGraph", "create_agent", "create_react_agent", "AgentExecutor",
            "initialize_agent", "Agent", "Crew"}
CLIENTS = {"OpenAI", "AsyncOpenAI", "AzureOpenAI", "Anthropic", "AsyncAnthropic", "Groq",
           "AsyncGroq", "ChatOpenAI", "AzureChatOpenAI", "ChatAnthropic", "ChatGroq",
           "ChatOllama", "ChatGoogleGenerativeAI", "ChatBedrock", "init_chat_model"}
SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".crt")
SECRET_WORDS = ("secret", "credential", "password", "token")
HEAD_LINES = 100
MAX_FILES = 2000

PROMPT = """You find the entry file of a Python AI agent project for an eval tool.
The tool follows imports from the entry file to collect the agent's files (its nodes, tools,
prompts and schemas), so the entry is the file that builds the agent (the graph or agent object):
it must import the agent, and it should not be a UI, a CLI, a script, a test or evaluation code.
You get the project's file list, a deterministic guess with its reason, the files that guess would
bring in through its imports, and the first lines of candidate files.
Answer with: entry (a path from the file list), entry_reason (one sentence), and exclude: glob
patterns (such as "ui/*" or "src/service/db.py") for files the entry brings in that are not part of
the agent (UI, storage, deployment, analytics, scripts), each with a one-sentence reason. Never
exclude the agent's own nodes, tools, prompts, schemas or config. Use [] when nothing should go."""

SCHEMA = {
    "type": "object",
    "properties": {
        "entry": {"type": "string"},
        "entry_reason": {"type": "string"},
        "exclude": {"type": "array", "items": {
            "type": "object",
            "properties": {"pattern": {"type": "string"}, "reason": {"type": "string"}},
            "required": ["pattern", "reason"], "additionalProperties": False}},
    },
    "required": ["entry", "entry_reason", "exclude"],
    "additionalProperties": False,
}


def secret(path: str) -> bool:
    name = Path(path).name.lower()
    return (name.startswith(".env") or name.endswith(SECRET_SUFFIXES)
            or any(word in name for word in SECRET_WORDS))


def tracked_files(project: dict) -> list[str]:
    """The project's file paths git tracks or would track (nothing it ignores), minus
    secret-looking files, evalkit's own outputs (snapshots, exp_results) and Python's cache files
    (__pycache__, *.pyc), which importing the agent creates when .gitignore doesn't list them."""
    own = (Path(project.get("snapshots", ".evalkit")).as_posix() + "/", "exp_results/")
    listed = git("ls-files", "--cached", "--others", "--exclude-standard").splitlines()
    return sorted(path for path in listed
                  if path and not secret(path) and not path.startswith(own)
                  and "__pycache__/" not in f"/{path}" and not path.endswith((".pyc", ".pyo")))


def calls(path: str, names: set[str]) -> bool:
    try:
        tree = parse(path)
    except ValueError:
        return False
    return any(isinstance(node, ast.Call) and call_name(node) in names
               for node in ast.walk(tree))


def builds_agent(path: str) -> bool:
    """Calls an agent builder, or compiles a graph (x.compile(), but not re.compile)."""
    try:
        tree = parse(path)
    except ValueError:
        return False
    return any(isinstance(node, ast.Call) and (
        call_name(node) in BUILDERS
        or isinstance(node.func, ast.Attribute) and node.func.attr == "compile"
        and not (isinstance(node.func.value, ast.Name) and node.func.value.id in ("re", "regex")))
        for node in ast.walk(tree))


def project_imports(path: str, folders: list[Path]) -> set[str]:
    """The project files a file imports."""
    try:
        tree = parse(path)
    except ValueError:
        return set()
    found = set()
    for module in imported_modules(path, tree, folders):
        parts = module.split(".")
        found |= {file for end in range(1, len(parts) + 1)
                  if (file := module_file(".".join(parts[:end]), folders))}
    return found - {path}


def search_folders(project: dict) -> list[Path]:
    """The import roots, plus src/ when it exists (a src layout without roots set)."""
    folders = roots(project)
    if Path("src").is_dir() and Path("src") not in folders:
        folders.append(Path("src"))
    return folders


def deterministic(project: dict, files: list[str]) -> dict:
    """{"entry", "reason", "candidates", "others"}; entry is None when nothing was found;
    others are further (entry, reason) options."""
    folders = search_folders(project)
    graphs = Path("langgraph.json")
    specs = {}
    if graphs.is_file():
        for spec in json.loads(graphs.read_text(encoding="utf-8")).get("graphs", {}).values():
            file = spec.partition(":")[0].removeprefix("./")
            if Path(file).is_file():
                specs.setdefault(file, spec)
    if specs:
        # Several graphs: the one importing the others (a supervisor) is the agent.
        uses = {file: project_imports(file, folders) & set(specs) for file in specs}
        best = max(specs, key=lambda file: len(uses[file]))
        if len(specs) == 1 or uses[best]:
            return {"entry": best, "candidates": list(specs), "others": [],
                    "reason": f"langgraph.json names its graph ({specs[best]})"
                              + (f" and it uses the other graphs ({', '.join(sorted(uses[best]))})"
                                 if uses[best] else "")}
        first, *rest = specs
        return {"entry": first, "candidates": list(specs),
                "reason": f"langgraph.json names several graphs; this one is {specs[first]}",
                "others": [(file, f"langgraph.json names several graphs; this one is "
                                  f"{specs[file]}") for file in rest]}
    task = (Path(project.get("evals", "evals")) / "task.py").as_posix()
    depth, imports, queue = {}, {}, deque()
    if Path(task).is_file():
        depth[task] = 0
        queue.append(task)
    while queue:
        path = queue.popleft()
        imports[path] = project_imports(path, folders)
        for file in sorted(imports[path]):
            if file not in depth:
                depth[file] = depth[path] + 1
                queue.append(file)
    reached = sorted(set(depth) - {task})
    candidates = sorted(path for path in reached if builds_agent(path))
    if candidates:
        best = min(candidates, key=lambda path: (depth[path], -len(imports.get(path, set())
                                                                    & set(candidates)), path))
        others = len(imports.get(best, set()) & set(candidates))
        return {"entry": best, "candidates": candidates, "others": [],
                "reason": f"the file nearest {task} that builds an agent"
                          + (f", importing {others} other agent files" if others else "")}
    # No agent framework: the agent is the nearest file that creates a model client or
    # imports one that does (so a model.py that only makes the client loses to its user).
    clients = {path for path in reached if calls(path, CLIENTS)}
    users = sorted(path for path in reached
                   if path in clients or imports.get(path, set()) & clients)
    if users:
        best = min(users, key=lambda path: (depth[path],
                                            not imports.get(path, set()) & clients, path))
        used = sorted(imports.get(best, set()) & clients)
        return {"entry": best, "candidates": users, "reached": reached, "others": [],
                "reason": f"no agent framework found; the file nearest {task} that "
                          + (f"uses the model client from {', '.join(used)}" if used
                             else "creates a model client")}
    # Nothing reachable from task.py builds an agent (it may load it dynamically): any project
    # file that does, outside tests and the evals folder.
    evals = Path(project.get("evals", "evals")).as_posix() + "/"
    anywhere = sorted(path for path in files if path.endswith(".py")
                      and not path.startswith((evals, "tests/", "test/"))
                      and not Path(path).name.startswith("test_") and builds_agent(path))
    if anywhere:
        uses = {path: project_imports(path, folders) & set(anywhere) for path in anywhere}
        best = min(anywhere, key=lambda path: (-len(uses[path]), path))
        return {"entry": best, "candidates": anywhere, "others": [],
                "reason": f"nothing {task} imports builds an agent; this project file does"
                          + (f", importing {len(uses[best])} other agent files"
                             if uses[best] else "")}
    return {"entry": None, "candidates": [], "reached": reached, "others": [],
            "reason": f"no file imported from {task} builds an agent "
                      f"({', '.join(sorted(BUILDERS))}) or creates a model client"}


def has_code(path: str) -> bool:
    """False for an empty file, or one holding only a docstring."""
    try:
        body = parse(path).body
    except ValueError:
        return False
    return bool(body[1:] if body and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant) else body)


def brought_in(project: dict, entry: str) -> list[str]:
    """The files scan would collect from this entry, with the current excludes."""
    try:
        return sorted(agent_trees({**project, "entry": entry}))
    except ValueError:
        return []


def head(path: str) -> str:
    """The file's first lines, with the secrets detect-secrets finds in them replaced."""
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines(keepends=True)[:HEAD_LINES]
    except (OSError, UnicodeDecodeError):
        return ""
    with default_settings():
        found = SecretsCollection()
        found.scan_file(path)
    for _, hit in found:
        number = hit.line_number - 1
        if number < len(lines):
            lines[number] = (lines[number].replace(hit.secret_value, "<secret removed>")
                             if hit.secret_value else "<line with a secret removed>\n")
    return "".join(lines)


def llm_review(project: dict, files: list[str], found: dict) -> dict:
    """The LLM's {"entry", "entry_reason", "exclude"}, or {"note": why it didn't run}."""
    if not project.get("detect_with_llm", True):
        return {"note": "the LLM review is off (detect_with_llm = false)"}
    try:
        llm.api_key("entry detection")
    except ValueError as error:
        return {"note": str(error)}
    shown = sorted({*found["candidates"], *([found["entry"]] if found["entry"] else []),
                    *found.get("reached", [])})
    content = {"files": files[:MAX_FILES], "deterministic": found,
               "files_the_guess_brings_in": (brought_in(project, found["entry"])
                                             if found["entry"] else []),
               "candidate_heads": {path: head(path) for path in shown if not secret(path)}}
    return llm.ask(PROMPT, content, SCHEMA, "entry detection")


def record_path(project: dict) -> Path:
    return Path(project.get("snapshots", ".evalkit")) / "detection.json"


def write_settings(entry: str, excludes: list[str], add_roots: list[str]):
    """Set [tool.evalkit] entry and add the excludes and roots, keeping pyproject.toml's
    comments."""
    path = Path("pyproject.toml")
    raw = path.read_bytes()
    document = tomlkit.parse(raw.decode("utf-8"))
    if "tool" not in document:
        document["tool"] = tomlkit.table(is_super_table=True)
    if "evalkit" not in document["tool"]:
        document["tool"]["evalkit"] = tomlkit.table()
    settings = document["tool"]["evalkit"]
    settings["entry"] = entry
    if excludes:
        current = list(settings.get("exclude", []))
        settings["exclude"] = current + [pattern for pattern in excludes if pattern not in current]
    if add_roots:
        current = list(settings.get("roots", []))
        settings["roots"] = current + [root for root in add_roots if root not in current]
    path.write_text(tomlkit.dumps(document).replace("\r\n", "\n"), encoding="utf-8",
                    newline="\r\n" if b"\r\n" in raw else "\n")


def needed(project: dict) -> str | None:
    """Why detection should run now (first detection, no entry, the structure changed), or
    None."""
    path = record_path(project)
    record = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    if project.get("entry") and record and record["files"] == tracked_files(project):
        return None
    return ("first detection" if not record
            else "the project's files were added, removed or moved")


def suggest(project: dict, why: str = "asked for") -> dict:
    """Detect (deterministic pass, then the LLM review): the options [(entry, reason, source)],
    the excludes [{pattern, reason}] that match a file an option brings in, whether roots = ["src"]
    is needed, notes about ignored LLM answers, and the file list the answer is recorded with."""
    files = tracked_files(project)
    found = deterministic(project, files)
    review = llm_review(project, files, found)
    options = ([(found["entry"], found["reason"], "found")] if found["entry"] else []) + [
        (entry, reason, "found") for entry, reason in found["others"]]
    notes = []
    if review.get("entry") and not Path(review["entry"]).is_file():
        notes.append(f"the LLM suggested {review['entry']}, which doesn't exist; ignored")
    elif review.get("entry") and not has_code(review["entry"]):
        notes.append(f"the LLM suggested {review['entry']}, which holds no code; ignored")
    elif review.get("entry") in [entry for entry, _, _ in options]:
        notes.append(f"the LLM agrees: {review['entry_reason']}")
    elif review.get("entry"):
        options.append((review["entry"], review["entry_reason"], "LLM"))
    if review.get("note"):
        notes.append(review["note"])
    # A src layout without roots set: scan would miss what the entry imports from src/.
    with_src = {**project, "roots": [*project.get("roots", []), "src"]}
    roots_needed = Path("src").is_dir() and "src" not in project.get("roots", []) and any(
        len(brought_in(with_src, entry)) > len(brought_in(project, entry))
        for entry, _, _ in options)
    reachable = {path for entry, _, _ in options
                 for path in brought_in(with_src if roots_needed else project, entry)}
    excludes = [item for item in review.get("exclude", [])
                if any(fnmatch(path, item["pattern"]) for path in reachable)
                and not any(fnmatch(entry, item["pattern"]) for entry, _, _ in options)]
    return {"why": why, "current": project.get("entry"), "options": options, "notes": notes,
            "roots_needed": roots_needed, "excludes": excludes, "files": files}


def apply(project: dict, found: dict, choice: int | None, excludes: list[str],
          answer: str = "kept current") -> dict:
    """Write option number choice (1-based) with these exclude patterns (and roots = ["src"] when
    needed) to pyproject.toml, or keep the current entry (choice None); record the answer with
    the file list, so detection isn't repeated until the structure changes."""
    if choice is None:
        if not project.get("entry"):
            raise ValueError("no entry chosen; set [tool.evalkit] entry in pyproject.toml")
        result = {"entry": project["entry"], "exclude": [], "answer": answer}
    else:
        entry = found["options"][choice - 1][0]
        write_settings(entry, excludes, ["src"] if found["roots_needed"] else [])
        result = {"entry": entry, "exclude": excludes, "answer": f"picked {choice}"}
    path = record_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"files": found["files"], **result,
                                "at": datetime.now().isoformat(timespec="seconds")},
                               indent=2), encoding="utf-8")
    return result


def ensure_entry(project: dict, interactive: bool, accept: int | None = None,
                 force: bool = False):
    """Run detection when the structure changed (or when forced) and apply the answer. Raises
    ValueError when there is no entry and none was chosen."""
    why = "asked for" if force else needed(project)
    if not why:
        return
    found = suggest(project, why)
    options, excludes = found["options"], found["excludes"]
    lines = [f"entry detection ({why}); current entry: {project.get('entry') or 'none'}"]
    lines += [f"  {note}" for note in found["notes"]]
    lines += [f"  {number}) {entry}  ({source}: {reason})"
              for number, (entry, reason, source) in enumerate(options, start=1)]
    if found["roots_needed"]:
        lines.append('  roots = ["src"] is needed too: the entry imports modules from src/')
    if excludes:
        lines.append("  suggested excludes:")
        lines += [f"    {item['pattern']}  ({item['reason']})" for item in excludes]
    print("\n".join(lines))
    if not options and not project.get("entry"):
        raise ValueError('could not find the entry file; set [tool.evalkit] entry in '
                         'pyproject.toml, e.g. entry = "src/graph.py"')
    choice = None
    if not options:
        choice = "n"
        print(f"nothing else found: keeping entry = {project['entry']}")
    elif accept is not None:
        choice = str(accept)
    elif interactive:
        try:
            choice = input(f"use which? [{'/'.join(str(n) for n in range(1, len(options) + 1))}"
                           f"/n] ").strip().lower() or "1"
        except EOFError:  # stdin says it's a terminal but has nothing to read (NUL on Windows)
            pass
    if choice is None:
        if not project.get("entry"):
            suggestion = options[0][0]
            raise ValueError(f"no entry set; add to [tool.evalkit] in pyproject.toml:\n"
                             f'entry = "{suggestion}"'
                             + ('\nroots = ["src"]' if found["roots_needed"] else "") + (
                                 f"\nexclude = {json.dumps([item['pattern'] for item in excludes])}"
                                 if excludes else "")
                             + "\n(or run evalkit detect)")
        print(f"no terminal to ask: keeping entry = {project['entry']} "
              f"(evalkit detect to choose)")
        apply(project, found, None, [], "kept current (no terminal)")
    elif choice.isdigit() and 1 <= int(choice) <= len(options):
        add = [item["pattern"] for item in excludes]
        if add and accept is None and interactive:
            add = add if input("add these excludes? [Y/n] ").strip().lower() in ("", "y", "yes") \
                else []
        result = apply(project, found, int(choice), add)
        print(f"pyproject.toml: entry = {result['entry']}" + (f"; exclude += {add}" if add else "")
              + ('; roots += ["src"]' if found["roots_needed"] else ""))
    else:
        apply(project, found, None, [])
