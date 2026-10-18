"""Record, compare and restore versions of the agent (snapshots).

The agent is detected on every scan, from the file named by [tool.evalkit] entry in
pyproject.toml, without running anything: the entry and every project file it imports, directly
or not. A module is a project file when it maps to a .py file from the project folder (or a
folder in [tool.evalkit] roots) outside the Python installation and its environment, so
libraries are skipped. Each file gets its kinds from its content: nodes (add_node), tools
(@tool, @function_tool, @agent.tool), schemas (pydantic BaseModel), prompts, or other. include and exclude (globs) add or drop
files.

Prompts are module-level names ending in _PROMPT (CHATTING_PROMPT is "chatting"), and module-level
names, module.NAME attributes or project functions passed as a system prompt (system_prompt=,
prompt=, SystemMessage(...), ("system", ...), {"role": "system", "content": ...}). A local
variable or a literal in those places is listed as unversioned. [tool.evalkit.prompts] name =
"module:attribute" adds a prompt or renames a detected one; ignore_prompts drops names. A
prompt's version content is its final text (a string, or a function without arguments, sync or
async, that returns one; evalkit imports and runs it), or else its source (a function or lambda
that takes arguments, a value that isn't a string, or a function without arguments that failed
when run, with a warning), with the same-file and project helpers it uses, each under
"# <file>". A local variable passed as a system prompt is followed to its value when the
function assigns it once. A new snapshot warns about a prompt that looks renamed
and about a changed prefix, since both start a new Phoenix history.

A snapshot is the current content of the files, uncommitted changes included, plus each prompt's
version content. Its ID is a hash of both, so the same content always gives the same ID and
unrelated commits give none. A new snapshot pushes every changed prompt to Phoenix as a new
version of <prefix>-<name>, records the version IDs, and tags "production" on a prompt that has
no production version yet. The files are stored by git as a commit under refs/evalkit/<id>,
outside every branch; the index, branches and history are not touched. snapshot.json, in
[tool.evalkit] snapshots, holds the files by kind, the prompt versions, the branch and commit
the snapshot was taken on, and the runs that used it.

Prompt versions are numbered v1, v2, ... per prompt: a version no snapshot used before gets the
next number whose vN tag is free in Phoenix (a vN tag made by hand is skipped, never moved). The
number is tagged on the version and stored in snapshot.json.
promote tags a snapshot's versions in Phoenix (a tag sits on one version per prompt, so it
moves) and logs it in promotions.json; pull finds the snapshot that first used a tagged version
and writes back the prompt's definition, and the same-file names it uses, from it.

components() reads the agent's structure from the files: the nodes added in files that call
add_node with the state fields each reads and writes, the fields of the state class given to
StateGraph, functions decorated as tools (tool_name), and pydantic BaseModel classes. A node's
function is found in the graph's file, among the functions it imports from project files, or as
an attribute of a project module it imports (nodes.router). Its reads are state["x"] and
state.get("x") in that function and in same-file functions it passes the state to; its writes are the keys of the dicts its own return statements return. A node that hands
the state to code in another file shows only what it touches itself.
"""

import ast
import asyncio
import difflib
import hashlib
import importlib
import inspect
import json
import os
import subprocess
import sys
import sysconfig
import tempfile
import textwrap
from datetime import datetime
from fnmatch import fnmatch
from pathlib import Path

from evalkit.run import config


def git(*args: str, env: dict | None = None) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True,
                          encoding="utf-8", env=env).stdout.strip()


def branch() -> str:
    """The current branch; also before the first commit. "detached" when HEAD is no branch."""
    try:
        return git("symbolic-ref", "--short", "HEAD")
    except subprocess.CalledProcessError:
        return "detached"


def head() -> str | None:
    """The current commit, or None before the first commit."""
    try:
        return git("rev-parse", "--verify", "HEAD")
    except subprocess.CalledProcessError:
        return None


def roots(project: dict) -> list[Path]:
    return [Path(), *(Path(root) for root in project.get("roots", []))]


LIBRARIES = [Path(folder).resolve() for folder in
             {sys.prefix, sys.base_prefix, *sysconfig.get_paths().values()}]


def module_file(module: str, folders: list[Path]) -> str | None:
    """The project file of a module, or None for a library or the standard library."""
    for folder in folders:
        base = folder.joinpath(*module.split("."))
        for candidate in (base.with_suffix(".py"), base / "__init__.py"):
            if candidate.is_file() and not any(candidate.resolve().is_relative_to(library)
                                               for library in LIBRARIES):
                return candidate.as_posix()
    return None


def module_name(path: str, folders: list[Path]) -> str:
    for folder in sorted(folders, key=lambda folder: len(folder.parts), reverse=True):
        try:
            parts = list(Path(path).relative_to(folder).with_suffix("").parts)
        except ValueError:
            continue
        return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
    raise ValueError(f"{path} is outside the project")


def absolute(node: ast.ImportFrom, module: str, path: str) -> str:
    if not node.level:
        return node.module or ""
    package = module.split(".") if path.endswith("__init__.py") else module.split(".")[:-1]
    package = package[:len(package) - node.level + 1]
    return ".".join([*package, *([node.module] if node.module else [])])


def imported_modules(path: str, tree: ast.Module, folders: list[Path]) -> list[str]:
    module = module_name(path, folders)
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = absolute(node, module, path)
            found += [base, *(f"{base}.{alias.name}" for alias in node.names)]
    return found


def imported_names(path: str, tree: ast.Module, folders: list[Path]) -> dict[str, tuple]:
    """Each name a file imports at module level from a project module: (that file, the name)."""
    module = module_name(path, folders)
    names = {}
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            source = module_file(absolute(node, module, path), folders)
            if source:
                names.update({alias.asname or alias.name: (source, alias.name)
                              for alias in node.names})
    return names


def module_aliases(path: str, tree: ast.Module, folders: list[Path]) -> dict[str, str]:
    """Each name a file binds to a module at module level, with that module's name."""
    module = module_name(path, folders)
    aliases = {}
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                aliases[alias.asname or top] = alias.name if alias.asname else top
        elif isinstance(node, ast.ImportFrom):
            base = absolute(node, module, path)
            aliases.update({alias.asname or alias.name: f"{base}.{alias.name}"
                            for alias in node.names if alias.name != "*"})
    return aliases


def parse(path: str) -> ast.Module:
    try:
        return ast.parse(Path(path).read_text(encoding="utf-8"), filename=path)
    except SyntaxError as error:
        raise ValueError(f"{path}:{error.lineno}: syntax error ({error.msg}); fix it and scan "
                         f"again") from None


def agent_trees(project: dict) -> dict[str, ast.Module | None]:
    """The entry file, the include files and every project file they import, parsed (None for a
    file that is not Python)."""
    if "entry" not in project:
        raise ValueError('set [tool.evalkit] entry in pyproject.toml: the file the agent starts '
                         'from, e.g. entry = "src/graph.py"')
    if not Path(project["entry"]).is_file():
        raise ValueError(f"[tool.evalkit] entry {project['entry']} does not exist")
    folders = roots(project)
    pending = [Path(project["entry"]).as_posix(),
               *sorted({path.as_posix() for pattern in project.get("include", [])
                        for path in Path().glob(pattern) if path.is_file()})]
    trees = {}
    while pending:
        path = pending.pop()
        if path in trees or any(fnmatch(path, pattern) for pattern in project.get("exclude", [])):
            continue
        if not path.endswith(".py"):
            trees[path] = None
            continue
        trees[path] = parse(path)
        for module in imported_modules(path, trees[path], folders):
            parts = module.split(".")
            pending += [file for end in range(1, len(parts) + 1)
                        if (file := module_file(".".join(parts[:end]), folders))]
    return dict(sorted(trees.items()))


def defined_names(statement: ast.stmt) -> set[str]:
    if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return {statement.name}
    if isinstance(statement, ast.Assign):
        targets = statement.targets
    elif isinstance(statement, (ast.AugAssign, ast.AnnAssign)):
        targets = [statement.target]
    else:
        targets = []
    return {target.id for target in targets if isinstance(target, ast.Name)}


def definitions(tree: ast.Module, name: str) -> list[ast.stmt]:
    return [statement for statement in tree.body if name in defined_names(statement)]


def closure(tree: ast.Module, names: set[str]) -> list[ast.stmt]:
    """The module-level statements defining the names and the same-file names they use."""
    top = {name for statement in tree.body for name in defined_names(statement)}
    pending, seen, found = list(names), set(), []
    while pending:
        name = pending.pop()
        if name in seen:
            continue
        seen.add(name)
        for statement in definitions(tree, name):
            if statement not in found:
                found.append(statement)
            pending += [node.id for node in ast.walk(statement)
                        if isinstance(node, ast.Name) and node.id in top]
    return sorted(found, key=lambda statement: statement.lineno)


def first_line(statement: ast.stmt) -> int:
    return min([decorator.lineno for decorator in getattr(statement, "decorator_list", [])]
               + [statement.lineno])


def segment(lines: list[str], statement: ast.stmt) -> str:
    return "".join(lines[first_line(statement) - 1:statement.end_lineno]).rstrip("\n")


def origin(trees: dict, folders: list[Path], path: str, name: str) -> tuple[str, str] | None:
    """Where a module-level name of a file is defined, following imports (star imports too)
    between agent files."""
    seen = set()
    while (path, name) not in seen and trees.get(path):
        seen.add((path, name))
        if definitions(trees[path], name):
            return path, name
        imported = imported_names(path, trees[path], folders).get(name)
        if imported:
            path, name = imported
            continue
        module = module_name(path, folders)
        for node in trees[path].body:
            if isinstance(node, ast.ImportFrom) and any(alias.name == "*" for alias in node.names):
                source = module_file(absolute(node, module, path), folders)
                found = source and source != path and origin(trees, folders, source, name)
                if found:
                    return found
        return None
    return None


def attribute_origin(trees: dict, folders: list[Path], path: str,
                     node: ast.Attribute) -> tuple[str, str] | None:
    """Where module.NAME (or package.module.NAME) used in a file is defined, for a project
    module."""
    parts = ast.unparse(node).split(".")
    if not all(part.isidentifier() for part in parts):
        return None
    module = module_aliases(path, trees[path], folders).get(parts[0])
    if module is None:
        return None
    source = module_file(".".join([module, *parts[1:-1]]), folders)
    return origin(trees, folders, source, parts[-1]) if source else None


def call_name(node: ast.Call) -> str | None:
    return node.func.attr if isinstance(node.func, ast.Attribute) else getattr(
        node.func, "id", None)


def system_values(node: ast.AST) -> list[ast.expr]:
    """What a node passes as a system prompt."""
    if isinstance(node, ast.Call):
        values = [keyword.value for keyword in node.keywords
                  if keyword.arg in ("system_prompt", "prompt")]
        if call_name(node) == "SystemMessage":
            values += node.args[:1] + [keyword.value for keyword in node.keywords
                                       if keyword.arg == "content"]
        return values
    if (isinstance(node, ast.Tuple) and len(node.elts) == 2
            and isinstance(node.elts[0], ast.Constant) and node.elts[0].value == "system"):
        return [node.elts[1]]
    if isinstance(node, ast.Dict):
        items = {key.value: value for key, value in zip(node.keys, node.values)
                 if isinstance(key, ast.Constant)}
        role = items.get("role")
        if isinstance(role, ast.Constant) and role.value == "system" and "content" in items:
            return [items["content"]]
    return []


def prompt_name(attribute: str) -> str:
    return attribute.removesuffix("_PROMPT").removesuffix("_prompt").lower()


def find_prompts(project: dict, trees: dict) -> tuple[dict[str, dict], list[str]]:
    """The prompts by name ({"file", "module", "attribute"}), and where a local variable or a
    literal is passed as a system prompt."""
    folders = roots(project)
    found, unversioned = set(), []
    for path, tree in trees.items():
        if tree is None:
            continue
        found |= {(path, name) for statement in tree.body for name in defined_names(statement)
                  if name.endswith("_PROMPT")}
        owner = {}
        for function in ast.walk(tree):
            if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                owner.update({id(child): function for child in ast.walk(function)})

        def place(value: ast.expr, node: ast.AST, follow: bool = True):
            value = value.value if isinstance(value, ast.Await) else value
            called = isinstance(value, ast.Call) and isinstance(value.func,
                                                                (ast.Name, ast.Attribute))
            target = value.func if called else value
            if isinstance(target, ast.Name):
                where = origin(trees, folders, path, target.id)
            elif isinstance(target, ast.Attribute):
                where = attribute_origin(trees, folders, path, target)
            else:
                where = None
            if where or called or not isinstance(target, ast.Name):
                return where
            assigned = [statement.value for statement in ast.walk(owner.get(id(node), tree))
                        if isinstance(statement, ast.Assign) and any(
                            isinstance(each, ast.Name) and each.id == target.id
                            for each in statement.targets)]
            return place(assigned[0], node, False) if follow and len(assigned) == 1 else None

        for node in ast.walk(tree):
            for value in system_values(node):
                where = place(value, node)
                if where:
                    found.add(where)
                elif isinstance(value, (ast.Name, ast.Constant, ast.JoinedStr, ast.BinOp)):
                    unversioned.append(f"{path}:{value.lineno}")
    names = {}
    for path, attribute in sorted(found):
        names.setdefault(prompt_name(attribute), []).append((path, attribute))
    for name, target in project.get("prompts", {}).items():
        module, _, attribute = target.partition(":")
        path = module_file(module, folders)
        if path is None:
            raise ValueError(f"[tool.evalkit.prompts] {name}: {module} is not a project module")
        if not definitions(trees.get(path) or parse(path), attribute):
            raise ValueError(f"[tool.evalkit.prompts] {name}: {attribute} is not defined at "
                             f"module level in {path}")
        names = {other: [place for place in places if place != (path, attribute)]
                 for other, places in names.items()}
        names[name] = [(path, attribute)]
    for name in project.get("ignore_prompts", []):
        names.pop(name, None)
    clashes = {name: places for name, places in names.items() if len(places) > 1}
    if clashes:
        raise ValueError("prompts with the same name, rename them in [tool.evalkit.prompts]: "
                         + "; ".join(f"{name}: " + ", ".join(f"{path}:{attribute}"
                                                             for path, attribute in places)
                                     for name, places in clashes.items()))
    prompts = {name: {"file": places[0][0], "module": module_name(places[0][0], folders),
                      "attribute": places[0][1]}
               for name, places in sorted(names.items()) if places}
    return prompts, sorted(set(unversioned))


# @tool (LangChain, CrewAI, smolagents), @function_tool (OpenAI Agents SDK), and @agent.tool or
# @agent.tool_plain (Pydantic AI, FastMCP's @mcp.tool).
TOOL_DECORATORS = {"tool", "function_tool"}
TOOL_METHODS = {"tool", "tool_plain"}


def tool_name(function: ast.AST) -> str | None:
    if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return None
    for decorator in function.decorator_list:
        call = decorator if isinstance(decorator, ast.Call) else None
        target = call.func if call else decorator
        if (isinstance(target, ast.Name) and target.id in TOOL_DECORATORS
                or isinstance(target, ast.Attribute) and target.attr in TOOL_METHODS):
            names = [*(call.args[:1] if call else []),
                     *(keyword.value for keyword in (call.keywords if call else [])
                       if keyword.arg in ("name", "name_override"))]
            named = [name.value for name in names
                     if isinstance(name, ast.Constant) and isinstance(name.value, str)]
            return named[0] if named else function.name
    return None


def is_schema(node: ast.AST) -> bool:
    return isinstance(node, ast.ClassDef) and any(ast.unparse(base) == "BaseModel"
                                                  for base in node.bases)


def agent(project: dict) -> dict:
    """The agent's files ("trees"), their kinds, its prompts and its unversioned prompts."""
    trees = agent_trees(project)
    prompts, unversioned = find_prompts(project, trees)
    for prompt in prompts.values():
        if prompt["file"] not in trees:
            trees[prompt["file"]] = parse(prompt["file"])
    kinds = {"nodes": [], "tools": [], "schemas": [], "prompts": [], "other": []}
    prompt_files = {prompt["file"] for prompt in prompts.values()}
    for path, tree in sorted(trees.items()):
        nodes = list(ast.walk(tree)) if tree else []
        found = [kind for kind, present in (
            ("nodes", any(isinstance(node, ast.Call) and call_name(node) == "add_node"
                          for node in nodes)),
            ("tools", any(tool_name(node) for node in nodes)),
            ("schemas", any(is_schema(node) for node in nodes)),
            ("prompts", path in prompt_files)) if present]
        for kind in found or ["other"]:
            kinds[kind].append(path)
    return {"trees": dict(sorted(trees.items())), "kinds": kinds, "prompts": prompts,
            "unversioned": unversioned}


def write_tree(paths: list[str]) -> str:
    try:
        git("rev-parse", "--git-dir")
    except (subprocess.CalledProcessError, FileNotFoundError):
        raise ValueError("evalkit stores snapshots in git: run it inside a git repository "
                         "(git init)") from None
    with tempfile.TemporaryDirectory() as folder:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(folder) / "index")}
        git("update-index", "--add", "--", *paths, env=env)
        return git("write-tree", env=env)


def snapshot_id(tree: str, prompts: dict) -> str:
    content = json.dumps({"tree": tree, "prompts": prompts}, sort_keys=True)
    return hashlib.sha256(content.encode()).hexdigest()[:12]


def takes_arguments(function: ast.stmt) -> bool:
    arguments = function.args
    return (len(arguments.posonlyargs + arguments.args) > len(arguments.defaults)
            or any(default is None for default in arguments.kw_defaults))


def prompt_source(found: dict, folders: list[Path], path: str, name: str) -> str:
    """A function's source with the same-file names it uses, then the project names it imports
    (and theirs), each file's part under "# <file>"."""
    blocks, pending, seen = [], [(path, name)], set()
    while pending:
        path, name = pending.pop(0)
        if (path, name) in seen:
            continue
        statements = closure(found["trees"][path], {name})
        seen |= {(path, name)} | {(path, defined) for statement in statements
                                  for defined in defined_names(statement)}
        lines = Path(path).read_text(encoding="utf-8").splitlines(keepends=True)
        blocks.append(f"# {path}\n" + "\n\n".join(segment(lines, statement)
                                                  for statement in statements))
        imported = imported_names(path, found["trees"][path], folders)
        used = {node.id for statement in statements for node in ast.walk(statement)
                if isinstance(node, ast.Name)}
        pending += [where for used_name in sorted(used & set(imported))
                    if (where := origin(found["trees"], folders, *imported[used_name]))]
    return "\n\n".join(blocks)


def prompt_texts(project: dict, found: dict) -> dict[str, str]:
    """Each prompt's version content: its final text (a string, or a function without arguments,
    sync or async, that returns one, however it is built), or its source for a function that
    takes arguments or a value that is not a string (such as a prompt template object). A
    function without arguments that fails when run (or an async one while an event loop is
    running) is versioned as source with a warning."""
    folders = roots(project)
    for folder in folders:
        if str(folder.resolve()) not in sys.path:
            sys.path.insert(0, str(folder.resolve()))
    texts = {}
    for name, prompt in found["prompts"].items():
        functions = [statement if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef))
                     else statement.value
                     for statement in definitions(found["trees"][prompt["file"]],
                                                  prompt["attribute"])
                     if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef))
                     or isinstance(getattr(statement, "value", None), ast.Lambda)]
        if functions and takes_arguments(functions[-1]):
            texts[name] = prompt_source(found, folders, prompt["file"], prompt["attribute"])
            continue
        try:
            value = getattr(importlib.import_module(prompt["module"]), prompt["attribute"])
        except Exception as error:
            raise ValueError(f"prompt {name}: importing {prompt['module']}:{prompt['attribute']} "
                             f"failed with {type(error).__name__}: {error}") from error
        if callable(value):
            try:
                value = value()
                if inspect.iscoroutine(value):
                    coroutine = value
                    try:
                        value = asyncio.run(coroutine)
                    except RuntimeError:
                        coroutine.close()
                        raise
            except Exception as error:
                print(f"warning: {name}: running {prompt['attribute']}() failed "
                      f"({type(error).__name__}: {error}); versioned its code instead",
                      file=sys.stderr)
                value = None
        texts[name] = value if isinstance(value, str) else prompt_source(
            found, folders, prompt["file"], prompt["attribute"])
    return texts


def system_text(data: dict) -> str:
    return "\n".join(message["content"] for message in data["template"].get("messages", [])
                     if message["role"] == "system" and isinstance(message["content"], str))


def sync_prompts(project: dict, texts: dict,
                 identifier: str) -> tuple[dict[str, str], dict[str, int], set]:
    """Each prompt's Phoenix version ID and number, and the prompts pushed. A prompt whose text
    matches the newest version of <prefix>-<name>, or a version an earlier snapshot used, reuses
    it; otherwise it gets a new version. A version no snapshot used before gets the next number
    whose vN tag is free in Phoenix, tagged on it. A prompt without a production version gets
    this one tagged production, logged in promotions.json."""
    from phoenix.client import Client
    from phoenix.client.types import PromptVersion
    client = Client()
    versions, numbers, pushed = {}, {}, set()
    ordered = snapshots()
    path = promotions_path()
    log = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    for name, text in texts.items():
        identifier_name = f"{project['prefix']}-{name}"
        try:
            latest = client.prompts.get(prompt_identifier=identifier_name)
        except Exception:
            latest = None
        data = latest._dumps() if latest else {}
        known = list(dict.fromkeys(snapshot["prompts"][name] for snapshot in reversed(ordered)
                                   if snapshot.get("prompts", {}).get(name)))
        if latest and system_text(data) == text:
            versions[name] = latest.id
        elif same := next((version for version in known if latest and version != latest.id
                           and prompt_text(client, version) == text), None):
            versions[name] = same
        else:
            version = PromptVersion(
                [{"role": "system", "content": text}],
                model_name=data.get("model_name", "unspecified"),
                model_provider=data.get("model_provider", "OPENAI"),
                template_format="NONE",
                description=f"evalkit snapshot {identifier}")
            versions[name] = client.prompts.create(name=identifier_name, version=version).id
            pushed.add(name)
        used = version_numbers(ordered).get(name, {})
        if versions[name] in used:
            numbers[name] = used[versions[name]]
        else:
            numbers[name] = max(used.values(), default=0) + 1
            while tagged(client, project, name, f"v{numbers[name]}") is not None:
                numbers[name] += 1
            client.prompts.tags.create(prompt_version_id=versions[name], name=f"v{numbers[name]}",
                                       description="evalkit version number")
        if tagged(client, project, name, "production") is None:
            client.prompts.tags.create(prompt_version_id=versions[name], name="production",
                                       description=f"evalkit scan: first production version, "
                                                   f"snapshot {identifier}")
            log.append({"prompt": name, "tag": "production", "version": versions[name],
                        "previous": None, "snapshot": identifier,
                        "at": datetime.now().isoformat(timespec="seconds")})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(log, ensure_ascii=False, indent=2), encoding="utf-8")
    return versions, numbers, pushed


def state_access(function: ast.FunctionDef, functions: dict, seen: set,
                 position: int = 0) -> tuple[set, set]:
    seen = seen | {function.name}
    if len(function.args.args) <= position:
        return set(), set()
    state = function.args.args[position].arg
    reads, helper_writes, assigned, item_keys, returns = set(), {}, {}, {}, []
    for node in ast.walk(function):
        if (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name)
                and node.value.id == state and isinstance(node.slice, ast.Constant)):
            reads.add(node.slice.value)
        elif isinstance(node, ast.Call):
            if (isinstance(node.func, ast.Attribute) and node.func.attr == "get"
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == state
                    and node.args and isinstance(node.args[0], ast.Constant)):
                reads.add(node.args[0].value)
            name = node.func.id if isinstance(node.func, ast.Name) else None
            passed = [index for index, arg in enumerate(node.args)
                      if isinstance(arg, ast.Name) and arg.id == state]
            if name in functions and name not in seen and passed:
                inner_reads, inner_writes = state_access(functions[name], functions, seen,
                                                         passed[0])
                reads |= inner_reads
                helper_writes[id(node)] = inner_writes
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    assigned.setdefault(target.id, []).append(node.value)
                elif (isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name)
                      and isinstance(target.slice, ast.Constant)):
                    item_keys.setdefault(target.value.id, set()).add(target.slice.value)
        elif isinstance(node, ast.Return) and node.value is not None:
            returns.append(node.value)

    def keys(expression, names=frozenset()) -> set:
        if isinstance(expression, ast.Dict):
            found = {key.value for key in expression.keys
                     if isinstance(key, ast.Constant) and isinstance(key.value, str)}
            for key, value in zip(expression.keys, expression.values):
                if key is None:
                    found |= keys(value, names)
            return found
        if isinstance(expression, ast.Name) and expression.id not in names:
            inner = names | {expression.id}
            return item_keys.get(expression.id, set()).union(
                *(keys(value, inner) for value in assigned.get(expression.id, [])))
        return helper_writes.get(id(expression), set())

    writes = set().union(*(keys(value) for value in returns))
    return reads, {key for key in writes if isinstance(key, str)}


def node_function(graph: str, value: ast.expr, trees: dict,
                  folders: list[Path]) -> tuple[ast.FunctionDef | None, dict]:
    """The function add_node is given and the functions of its file: defined in the graph's file,
    imported from a project file (from x import f), or an attribute of an imported project
    module (nodes.f, with from pkg import nodes or import pkg.nodes)."""
    def functions(path):
        return {node.name: node for node in ast.walk(trees[path])
                if isinstance(node, ast.FunctionDef)} if path in trees else {}

    path, name = graph, ast.unparse(value)
    if isinstance(value, ast.Name) and value.id not in functions(graph):
        path, name = imported_names(graph, trees[graph], folders).get(value.id, (graph, name))
    elif isinstance(value, ast.Attribute):
        module, path, name = ast.unparse(value.value), None, value.attr
        for node in trees[graph].body:
            if isinstance(node, ast.ImportFrom):
                base = absolute(node, module_name(graph, folders), graph)
                path = path or next((module_file(f"{base}.{alias.name}", folders)
                                     for alias in node.names
                                     if (alias.asname or alias.name) == module), None)
            elif isinstance(node, ast.Import):
                path = path or next((module_file(alias.name, folders) for alias in node.names
                                     if (alias.asname or alias.name) == module), None)
    found = functions(path)
    return found.get(name), found


def components(found: dict, prompts: list, folders: list[Path]) -> dict:
    trees = {path: tree for path, tree in found["trees"].items() if tree}
    classes = {node.name: node for tree in trees.values() for node in ast.walk(tree)
               if isinstance(node, ast.ClassDef)}
    tools, schemas = [], []
    for tree in trees.values():
        for node in ast.walk(tree):
            if tool_name(node):
                tools.append(tool_name(node))
            elif is_schema(node):
                schemas.append(node.name)

    def fields(name: str) -> list[str]:
        if name not in classes:
            return [f"<{name}: not in the agent files>"]
        inherited = [field for base in classes[name].bases for field in fields(ast.unparse(base))]
        return inherited + [node.target.id for node in classes[name].body
                            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)]

    nodes, state = {}, []
    for graph in found["kinds"]["nodes"]:
        for node in ast.walk(trees[graph]):
            if not isinstance(node, ast.Call):
                continue
            name = call_name(node)
            if name == "StateGraph" and node.args:
                state = fields(ast.unparse(node.args[0]))
            elif (name == "add_node" and len(node.args) == 2
                  and isinstance(node.args[0], ast.Constant)):
                function, functions = node_function(graph, node.args[1], trees, folders)
                reads, writes = state_access(function, functions, set()) if function else (
                    set(), set())
                nodes[node.args[0].value] = {"function": ast.unparse(node.args[1]),
                                             "reads": sorted(reads), "writes": sorted(writes)}
    return {"nodes": nodes, "state": state, "tools": sorted(set(tools)),
            "schemas": sorted(set(schemas)), "prompts": prompts}


def snapshot_path(identifier: str) -> Path:
    return Path(config()["snapshots"]) / identifier / "snapshot.json"


def snapshots() -> list[dict]:
    """Every snapshot, oldest first."""
    found = [json.loads(path.read_text(encoding="utf-8"))
             for path in Path(config()["snapshots"]).glob("*/snapshot.json")]
    return sorted(found, key=lambda snapshot: snapshot["created_at"])


def resolve(reference: str) -> str:
    """A snapshot ID from a snapshot ID, "latest", "latest~N" (N snapshots before the newest) or
    the ID of an experiment that ran on it."""
    ordered = snapshots()
    if reference == "latest" or reference.startswith("latest~"):
        back = int(reference.partition("~")[2] or 0)
        if back >= len(ordered):
            raise ValueError(f"{reference}: there are only {len(ordered)} snapshots")
        return ordered[-1 - back]["id"]
    for snapshot in ordered:
        if snapshot["id"] == reference or any(run["experiment_id"] == reference
                                              for run in snapshot["runs"]):
            return snapshot["id"]
    raise ValueError(f"{reference}: not a snapshot or an experiment that ran on one")


def version_numbers(ordered: list[dict]) -> dict[str, dict[str, int]]:
    """Each prompt's Phoenix version IDs with the numbers the snapshots recorded for them."""
    numbers = {}
    for snapshot in ordered:
        for name, version in snapshot.get("prompts", {}).items():
            numbers.setdefault(name, {})[version] = snapshot["numbers"][name]
    return numbers


def wrap(label: str, values: list[str], indent: int) -> list[str]:
    return textwrap.wrap(", ".join(values) or "-", 100, initial_indent=label.ljust(indent),
                         subsequent_indent=" " * indent, break_on_hyphens=False)


def describe(identifier: str, new: bool, parts: dict, prompts: dict, pushed: set,
             unversioned: list[str]) -> str:
    numbers = version_numbers(snapshots())
    lines = [f"snapshot {identifier}  {'new' if new else 'unchanged'}  "
             f"(branch {branch()})", "", "nodes"]
    width = max((len(name) for name in parts["nodes"]), default=0) + 4
    for name, node in parts["nodes"].items():
        lines += wrap(f"  {name}".ljust(width) + "reads", node["reads"], width + 8)
        lines += wrap(" " * width + "writes", node["writes"], width + 8)
    lines += ["", "prompts"]
    width = max((len(name) for name in prompts), default=0) + 4
    for name, version in prompts.items():
        marker = "   new version pushed to Phoenix" if name in pushed else ""
        lines.append(f"  {name}".ljust(width) + f"v{numbers[name][version]}{marker}")
    if unversioned:
        lines += ["", "unversioned prompts (a local variable or literal passed as system prompt)"]
        lines += [f"  {place}" for place in unversioned]
    lines.append("")
    for kind in ("state", "tools", "schemas"):
        lines += wrap(f"{kind} ({len(parts[kind])})", parts[kind], 14)
    return "\n".join(lines)


def snapshots_in_git(project: dict) -> list[str]:
    """Keep the snapshots folder out of git with its own .gitignore ("*"), unless
    [tool.evalkit] commit_snapshots = true; then remove that file and return notes on sharing."""
    folder = Path(project["snapshots"])
    folder.mkdir(parents=True, exist_ok=True)
    ignore = folder / ".gitignore"
    if not project.get("commit_snapshots", False):
        if not ignore.exists():
            ignore.write_text("*\n", encoding="utf-8")
        return []
    if ignore.exists() and ignore.read_text(encoding="utf-8") == "*\n":
        ignore.unlink()
    notes = ["commit_snapshots is on: commit the snapshot folder, and share the files it points "
             "to with: git push origin 'refs/evalkit/*' (teammates: git fetch origin "
             "'refs/evalkit/*:refs/evalkit/*')"]
    probe = subprocess.run(["git", "check-ignore", "-q", (folder / "snapshot.json").as_posix()])
    if probe.returncode == 0:
        notes.append(f"commit_snapshots is on, but your .gitignore ignores {folder.as_posix()}; "
                     f"remove that rule to commit snapshots")
    return notes


def file_ids(snapshot: dict) -> dict[str, str]:
    return {file: blob for files in snapshot.get("files", {}).values()
            for file, blob in files.items()}


def unstable(ordered: list[dict], files: dict[str, str], hashes: dict) -> list[str]:
    """Warnings for a prompt whose content changed though the files (and their git blob IDs)
    are the same as in an earlier snapshot: it is built from something outside the code."""
    same = next((snapshot for snapshot in reversed(ordered) if file_ids(snapshot) == files),
                None)
    if same is None:
        return []
    return [f"{name}'s content changed though the code didn't (same files as snapshot "
            f"{same['id']}): it's built from something outside the code, such as an env var, a "
            f"service, a file outside the agent or randomness. Keep prompt functions pure (see "
            f"the evalkit README)"
            for name, value in sorted(hashes.items())
            if name in same.get("hashes", {}) and same["hashes"][name] != value]


def renames(ordered: list[dict], project: dict, sources: dict, hashes: dict) -> list[str]:
    """Warnings for a prompt that looks renamed (a name no snapshot had before, with the same
    module and attribute or the same content as a name that is gone now, in the latest snapshot
    that had it) and for a changed prefix: both start a new Phoenix history."""
    if not ordered:
        return []
    warnings = []
    if ordered[-1].get("prefix", project["prefix"]) != project["prefix"]:
        warnings.append(f"prefix changed from {ordered[-1]['prefix']} to {project['prefix']}: "
                        f"prompts start new Phoenix histories under {project['prefix']}-<name>")
    last = {}
    for snapshot in ordered:
        last.update({name: snapshot for name in snapshot.get("prompts", {})})
    for name in sorted(set(sources) - set(last)):
        for old in sorted(set(last) - set(sources)):
            if (last[old].get("sources", {}).get(old) == sources[name]
                    or last[old].get("hashes", {}).get(old) == hashes[name]):
                warnings.append(f"{name} looks like a rename of {old}; its Phoenix history "
                                f"({project['prefix']}-{old}) won't carry over. To keep it, set "
                                f'{old} = "{sources[name]}" in [tool.evalkit.prompts]')
    return warnings


def scan(show: bool = True, detect: bool = False) -> str:
    """Record the current agent version. detect: first run entry detection when the project's
    structure changed (evalkit/detect.py); only scan and run from the command line ask for it."""
    if detect:
        from evalkit.detect import ensure_entry
        ensure_entry(config(), interactive=sys.stdin.isatty())
    project = config()
    found = agent(project)
    files = found["kinds"]
    tree = write_tree(list(found["trees"]))
    texts = prompt_texts(project, found)
    hashes = {name: hashlib.sha256(text.encode()).hexdigest() for name, text in texts.items()}
    sources = {name: f"{prompt['module']}:{prompt['attribute']}"
               for name, prompt in found["prompts"].items()}
    identifier = snapshot_id(tree, hashes)
    path = snapshot_path(identifier)
    new = not path.exists()
    ordered = snapshots()
    parts = components(found, sorted(texts), roots(project))
    if new:
        import httpx
        try:
            prompts, numbers, pushed = (sync_prompts(project, texts, identifier) if texts
                                        else ({}, {}, set()))
        except httpx.ConnectError as error:
            raise ValueError(f"Phoenix is not reachable ({error}); start it and scan "
                             f"again") from None
        commit = git("commit-tree", tree, "-m", f"evalkit snapshot {identifier}")
        git("update-ref", f"refs/evalkit/{identifier}", commit)
        blobs = dict(line.split(" ", 2)[2].split("\t")[::-1]
                     for line in git("ls-tree", "-r", tree).splitlines())
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "id": identifier,
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "git": {"ref": f"refs/evalkit/{identifier}", "commit": commit,
                    "branch": branch(), "head": head()},
            "files": {kind: {file: blobs[file] for file in paths}
                      for kind, paths in files.items()},
            "prompts": prompts,
            "numbers": numbers,
            "prefix": project["prefix"],
            "sources": sources,
            "hashes": hashes,
            "components": parts,
            "runs": [],
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        for note in snapshots_in_git(project):
            print(note, file=sys.stderr)
        for warning in [*renames(ordered, project, sources, hashes),
                        *unstable(ordered, {file: blobs[file] for paths in files.values()
                                            for file in paths}, hashes)]:
            print(f"warning: {warning}", file=sys.stderr)
    else:
        prompts, pushed = json.loads(path.read_text(encoding="utf-8"))["prompts"], set()
    if show:
        print(describe(identifier, new, parts, prompts, pushed, found["unversioned"]))
    return identifier


def link(identifier: str, folder: Path, manifest: dict):
    path = snapshot_path(identifier)
    snapshot = json.loads(path.read_text(encoding="utf-8"))
    snapshot["runs"].append({"folder": folder.as_posix(), "suite": manifest["suite"],
                             "experiment_id": manifest["experiment_id"],
                             "dry_run": manifest["dry_run"]})
    path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")


def prompt_text(client, version_id: str | None) -> str:
    if not version_id:
        return ""
    return system_text(client.prompts.get(prompt_version_id=version_id)._dumps())


def diff(first: str, second: str | None = None, files_only: bool = False) -> str:
    """Changes from snapshot `first` to snapshot `second`, or to the current files and prompts.
    By default: the lines of every file except those that define a listed prompt, then each
    changed prompt's final text (from its Phoenix version). files_only: every file's lines."""
    from phoenix.client import Client
    project = config()
    old = json.loads(snapshot_path(first).read_text(encoding="utf-8"))
    found = agent(project)
    if second:
        new = json.loads(snapshot_path(second).read_text(encoding="utf-8"))
        new_tree = new["git"]["ref"]
    else:
        new_tree = write_tree(list(found["trees"]))
    if files_only:
        return git("diff", old["git"]["ref"], new_tree) or "no changes"
    excluded = [f":(exclude){path}"
                for path in sorted({prompt["file"] for prompt in found["prompts"].values()})]
    parts = [git("diff", old["git"]["ref"], new_tree, "--", ".", *excluded)]
    client = Client()
    if second:
        new_texts = {name: prompt_text(client, version) for name, version in new["prompts"].items()
                     if version != old["prompts"].get(name)}
    else:
        new_texts = prompt_texts(project, found)
    for name in sorted({*old["prompts"], *new_texts}):
        before = prompt_text(client, old["prompts"].get(name))
        after = new_texts.get(name, before)
        if before != after:
            parts.append(f"\nprompt {name}:")
            parts += difflib.unified_diff(before.splitlines(), after.splitlines(),
                                          f"{name}@{first}", f"{name}@{second or 'current'}",
                                          lineterm="")
    return "\n".join(part for part in parts if part).strip() or "no changes"


def restore(identifier: str, prompts_only: bool = False) -> tuple[str | None, list[str]]:
    """Write the snapshot's files back, or only its files that define prompts. The current state
    is scanned first, so it can be restored too. Returns that snapshot's ID and the current files
    the snapshot doesn't have (left as is)."""
    before = scan(show=False)
    snapshot = json.loads(snapshot_path(identifier).read_text(encoding="utf-8"))
    current = agent(config())["kinds"]
    if prompts_only:
        paths = sorted(snapshot["files"].get("prompts", {}))
        current = current.get("prompts", [])
    else:
        paths = git("ls-tree", "-r", "--name-only", snapshot["git"]["ref"]).splitlines()
        current = [path for paths in current.values() for path in paths]
    git("restore", f"--source={snapshot['git']['ref']}", "--worktree", "--", *paths)
    return before, sorted(set(current) - set(paths))


def tagged(client, project: dict, name: str, tag: str) -> str | None:
    try:
        return client.prompts.get(prompt_identifier=f"{project['prefix']}-{name}", tag=tag).id
    except ValueError:
        return None


def accuracy(run: dict) -> str:
    path = Path(run["folder"]) / "failures.json"
    if not path.exists():
        return "no failures.json"
    measured = json.loads(path.read_text(encoding="utf-8")).get("metrics")
    if measured is None:
        return "failures.json has no metrics (written before accuracy was recorded)"
    return (f"runs {measured['runs_passed']} passed ({measured['run_pass_rate']:.0%}), "
            f"cases {measured['cases_passed']} passed ({measured['case_pass_rate']:.0%})")


def version_label(numbers: dict, version: str | None) -> str:
    if version in numbers:
        return f"v{numbers[version]}"
    return "outside evalkit" if version else "none"


def promotions_path() -> Path:
    return Path(config()["snapshots"]) / "promotions.json"


def promote(identifier: str, names: list[str] | None = None, tag: str = "production") -> str:
    """Tag the snapshot's Phoenix versions of the given prompts (all by default). Phoenix keeps a
    tag on one version per prompt, so it moves; the version's other tags stay. Each move is
    logged in promotions.json. Then reports whether the prompts now carrying the tag match a
    snapshot that was evaluated."""
    from phoenix.client import Client
    project = config()
    client = Client()
    versions = json.loads(snapshot_path(identifier).read_text(encoding="utf-8"))["prompts"]
    unknown = set(names or []) - set(versions)
    if unknown:
        raise ValueError(f"not prompts of snapshot {identifier}: {sorted(unknown)}")
    numbers = version_numbers(snapshots())
    path = promotions_path()
    log = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    lines = []
    for name in names or sorted(versions):
        previous = tagged(client, project, name, tag)
        label = version_label(numbers[name], versions[name])
        if previous == versions[name]:
            lines.append(f"{name}: {label} is already {tag}")
            continue
        client.prompts.tags.create(prompt_version_id=versions[name], name=tag,
                                   description=f"evalkit promote from snapshot {identifier}")
        log.append({"prompt": name, "tag": tag, "version": versions[name], "previous": previous,
                    "snapshot": identifier,
                    "at": datetime.now().isoformat(timespec="seconds")})
        lines.append(f"{name}: {version_label(numbers[name], previous)} -> {label}")
    path.write_text(json.dumps(log, ensure_ascii=False, indent=2), encoding="utf-8")
    current = {name: tagged(client, project, name, tag) for name in agent(project)["prompts"]}
    missing = [name for name, version in current.items() if version is None]
    evaluated = [snapshot for snapshot in snapshots()
                 if snapshot.get("prompts") == current and snapshot["runs"]]
    if missing:
        lines.append(f"no {tag} version yet: {', '.join(missing)}")
    elif evaluated:
        run = evaluated[-1]["runs"][-1]
        lines.append(f"{tag} prompts = snapshot {evaluated[-1]['id']}, last run "
                     f"{run['folder']}: {accuracy(run)}")
    else:
        lines.append(f"warning: this combination of {tag} prompts was never evaluated; "
                     f"pull --tag {tag}, then run, evaluates it")
    return "\n".join(lines)


def splice(path: str, name: str, source: str):
    """Replace the module-level statements defining `name` in the file, and the same-file names
    they use, with those in `source` (the file in a snapshot): each in its place when both have
    the same statements, otherwise together where the first of them was. The rest of the file
    stays as it is."""
    old_tree = ast.parse(source)
    statements = closure(old_tree, {name})
    if not definitions(old_tree, name):
        raise ValueError(f"{name} is not defined in {path} of that snapshot")
    names = {defined for statement in statements for defined in defined_names(statement)}
    old_lines = source.splitlines(keepends=True)
    block = []
    for previous, statement in zip([None, *statements], statements):
        if previous:
            gap = old_lines[previous.end_lineno:first_line(statement) - 1]
            block.append("\n" + ("".join(gap) if all(not line.strip() for line in gap)
                                 else "\n"))
        block.append(segment(old_lines, statement))
    raw = Path(path).read_bytes()
    text = raw.decode("utf-8").replace("\r\n", "\n")
    lines = text.splitlines(keepends=True)
    current = [statement for statement in ast.parse(text).body
               if defined_names(statement) & names]
    if [defined_names(statement) for statement in current] == [
            defined_names(statement) for statement in statements]:
        for statement, old in reversed(list(zip(current, statements))):
            lines[first_line(statement) - 1:statement.end_lineno] = [
                segment(old_lines, old) + "\n"]
    else:
        spans = [[first_line(statement), statement.end_lineno] for statement in current]
        for span, following in zip(spans, spans[1:]):
            if all(not line.strip() for line in lines[span[1]:following[0] - 1]):
                span[1] = following[0] - 1
        for start, end in reversed(spans):
            del lines[start - 1:end]
        lines.insert(spans[0][0] - 1, "".join(block) + "\n")
    Path(path).write_text("".join(lines), encoding="utf-8",
                          newline="\r\n" if b"\r\n" in raw else "\n")


def pull(names: list[str] | None = None,
         tag: str = "production") -> tuple[str, dict[str, str]]:
    """Write back the definition of each given prompt's tagged version (all prompts by default),
    and the same-file names it uses, from the first snapshot that used that version. The current
    state is scanned first, so it can be restored. Returns that snapshot's ID and each pulled
    prompt's tagged version ID."""
    from phoenix.client import Client
    project = config()
    client = Client()
    ordered = snapshots()
    prompts = agent(project)["prompts"]
    names = names or sorted(prompts)
    pulled = {}
    for name in names:
        if name not in prompts:
            last = next((snapshot for snapshot in reversed(ordered)
                         if name in snapshot.get("prompts", {})), None)
            if last is None:
                raise ValueError(f"{name} is not a prompt of the agent: "
                                 f"{', '.join(sorted(prompts))}")
            module = last.get("sources", {}).get(name, "").partition(":")[0]
            file = module_file(module, roots(project)) if module else None
            raise ValueError(
                f"{name} is not in the code now; it was last in snapshot {last['id']}"
                + (f" ({file})" if file else "") + ". To bring it back, run "
                f"`evalkit restore {last['id']}` for the whole snapshot"
                + (f", or `git restore --source=refs/evalkit/{last['id']} -- {file}` for that "
                   f"file only" if file else "")
                + "; then add its import or call back where the agent uses it.")
        version = tagged(client, project, name, tag)
        if version is None:
            raise ValueError(f"{name} has no {tag} version in Phoenix")
        source = next((snapshot["id"] for snapshot in ordered
                       if snapshot.get("prompts", {}).get(name) == version), None)
        if source is None:
            raise ValueError(f"{name}'s {tag} version {version} is in no snapshot: it was not "
                             f"made by evalkit, so its source is unknown")
        path = prompts[name]["file"]
        try:
            text = git("show", f"refs/evalkit/{source}:{path}")
        except subprocess.CalledProcessError:
            raise ValueError(f"{path} is not in snapshot {source}") from None
        pulled[name] = (version, path, text)
    before = scan(show=False)
    for name, (_, path, text) in pulled.items():
        splice(path, prompts[name]["attribute"], text)
    return before, {name: version for name, (version, _, _) in pulled.items()}


def history(limit: int = 10) -> str:
    """The production version of each prompt, the newest snapshots with the prompt versions they
    changed and their runs, and the latest promotions."""
    from phoenix.client import Client
    project = config()
    ordered = snapshots()
    numbers = version_numbers(ordered)
    try:
        client = Client()
        production = {name: tagged(client, project, name, "production")
                      for name in agent(project)["prompts"]}
        lines = ["production  " + "   ".join(
            f"{name} {version_label(numbers.get(name, {}), version)}"
            for name, version in production.items())]
    except Exception as error:
        lines = [f"production  (Phoenix not reachable: {type(error).__name__})"]
    for position in range(len(ordered) - 1, max(len(ordered) - 1 - limit, -1), -1):
        snapshot = ordered[position]
        previous = ordered[position - 1].get("prompts", {}) if position else {}
        changed = [f"{name} v{numbers[name][version]}"
                   for name, version in snapshot.get("prompts", {}).items()
                   if previous.get(name) != version]
        removed = sorted(set(previous) - set(snapshot.get("prompts", {}))) if position else []
        if removed:
            changed.append(f"removed: {', '.join(removed)}")
        lines += ["", f"{snapshot['id']}  {snapshot['created_at'].replace('T', ' ')[:16]}  "
                      f"{snapshot['git']['branch']}",
                  f"  prompts  {', '.join(changed) or 'unchanged'}"]
        for run in snapshot["runs"]:
            manifest = Path(run["folder"]) / "manifest.json"
            name = (json.loads(manifest.read_text(encoding="utf-8"))["name"]
                    if manifest.exists() else Path(run["folder"]).name)
            result = "dry run" if run["dry_run"] else f"{run['experiment_id']}  {accuracy(run)}"
            lines.append(f"  run      {run['suite']}  {name}  {result}")
    path = promotions_path()
    log = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    if log:
        lines += ["", "promotions"]
        for entry in log[-limit:][::-1]:
            known = numbers.get(entry["prompt"], {})
            lines.append(f"  {entry['at'].replace('T', ' ')[:16]}  {entry['prompt']} "
                         f"{version_label(known, entry['previous'])} -> "
                         f"{version_label(known, entry['version'])}  {entry['tag']}  "
                         f"(snapshot {entry['snapshot']})")
    return "\n".join(lines)
