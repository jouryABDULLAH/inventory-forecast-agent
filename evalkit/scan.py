"""Record, compare and restore versions of the agent (snapshots).

The agent's files are listed by kind in [tool.evalkit.agent] in pyproject.toml, as globs:

    [tool.evalkit.agent]
    prompts = ["src/prompts/*.py"]
    nodes = ["src/graph.py", "src/agents/*.py"]

The prompts are listed by name in [tool.evalkit.prompts] as "module:name", a string or a
function without arguments that returns one; evalkit imports it, so the prompt can be built in
any way. A snapshot is the current content of the files, uncommitted changes included, plus each
prompt's final text. Its ID is a hash of both, so the same content always gives the same ID and
unrelated commits give none. A new snapshot pushes every changed prompt to Phoenix as a new
version of <prefix>-<name> and records the version IDs. The files are stored
by git as a commit under refs/evalkit/<id>, outside every branch; the index, branches and history
are not touched. snapshot.json, in [tool.evalkit] snapshots, holds the files by kind, the prompt
versions, the branch and commit the snapshot was taken on, and the runs that used it.

components() reads the agent's structure from the files without running them: the nodes added
in the graph file ([tool.evalkit] graph) with the state fields each reads and writes, the
fields of the state class given to StateGraph, functions decorated with @tool, and pydantic
BaseModel classes. A node's reads are state["x"] and state.get("x") in its function and in
same-file functions it passes the state to; its writes are the keys of the dicts its own
return statements return. A node that hands the state to code in another file shows only what
it touches itself.
"""

import ast
import difflib
import hashlib
import importlib
import json
import os
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path

from evalkit.run import config


def git(*args: str, env: dict | None = None) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True,
                          encoding="utf-8", env=env).stdout.strip()


def agent_files(project: dict) -> dict[str, list[str]]:
    return {kind: sorted({path.as_posix() for pattern in patterns for path in Path().glob(pattern)
                          if path.is_file()})
            for kind, patterns in project.get("agent", {}).items()}


def write_tree(paths: list[str]) -> str:
    with tempfile.TemporaryDirectory() as folder:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(folder) / "index")}
        git("add", "--force", "--", *paths, env=env)
        return git("write-tree", env=env)


def snapshot_id(tree: str, prompts: dict) -> str:
    content = json.dumps({"tree": tree, "prompts": prompts}, sort_keys=True)
    return hashlib.sha256(content.encode()).hexdigest()[:12]


def prompt_texts(project: dict) -> dict[str, str]:
    """Each prompt in [tool.evalkit.prompts] ("module:name") as its final text. The target is a
    string, or a function without arguments that returns one, however it is built."""
    texts = {}
    for name, target in project.get("prompts", {}).items():
        module, _, attribute = target.partition(":")
        value = getattr(importlib.import_module(module), attribute)
        texts[name] = value() if callable(value) else value
    return texts


def system_text(data: dict) -> str:
    return "\n".join(message["content"] for message in data["template"].get("messages", [])
                     if message["role"] == "system" and isinstance(message["content"], str))


def sync_prompts(project: dict, texts: dict, identifier: str) -> dict[str, str]:
    """Each prompt's Phoenix version ID. A prompt whose text differs from the newest version of
    <prefix>-<name> (or that Phoenix doesn't have yet) gets a new version first."""
    from phoenix.client import Client
    from phoenix.client.types import PromptVersion
    client = Client()
    versions = {}
    for name, text in texts.items():
        identifier_name = f"{project['prefix']}-{name}"
        try:
            latest = client.prompts.get(prompt_identifier=identifier_name)
        except Exception:
            latest = None
        data = latest._dumps() if latest else {}
        if latest and system_text(data) == text:
            versions[name] = latest.id
            continue
        version = PromptVersion(
            [{"role": "system", "content": text}],
            model_name=data.get("model_name", "unspecified"),
            model_provider=data.get("model_provider", "OPENAI"),
            template_format="NONE",
            description=f"evalkit snapshot {identifier}")
        versions[name] = client.prompts.create(name=identifier_name, version=version).id
        print(f"  prompt {name}: new Phoenix version {versions[name]}")
    return versions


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


def components(project: dict, prompts: list) -> dict:
    trees = {path: ast.parse(Path(path).read_text(encoding="utf-8"))
             for paths in agent_files(project).values() for path in paths
             if path.endswith(".py")}
    classes = {node.name: node for tree in trees.values() for node in ast.walk(tree)
               if isinstance(node, ast.ClassDef)}
    tools, schemas = [], []
    for tree in trees.values():
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef):
                for decorator in node.decorator_list:
                    call = decorator if isinstance(decorator, ast.Call) else None
                    target = call.func if call else decorator
                    if isinstance(target, ast.Name) and target.id == "tool":
                        named = call and call.args and isinstance(call.args[0], ast.Constant)
                        tools.append(call.args[0].value if named else node.name)
            elif isinstance(node, ast.ClassDef) and any(
                    ast.unparse(base) == "BaseModel" for base in node.bases):
                schemas.append(node.name)

    def fields(name: str) -> list[str]:
        if name not in classes:
            return [f"<{name}: not in the agent files>"]
        inherited = [field for base in classes[name].bases for field in fields(ast.unparse(base))]
        return inherited + [node.target.id for node in classes[name].body
                            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)]

    nodes, state = {}, []
    graph = project.get("graph")
    if graph and graph in trees:
        functions = {node.name: node for node in ast.walk(trees[graph])
                     if isinstance(node, ast.FunctionDef)}
        for node in ast.walk(trees[graph]):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(
                node.func, "id", None)
            if name == "StateGraph" and node.args:
                state = fields(ast.unparse(node.args[0]))
            elif (name == "add_node" and len(node.args) == 2
                  and isinstance(node.args[0], ast.Constant)):
                function = functions.get(ast.unparse(node.args[1]))
                reads, writes = state_access(function, functions, set()) if function else (
                    set(), set())
                nodes[node.args[0].value] = {"function": ast.unparse(node.args[1]),
                                             "reads": sorted(reads), "writes": sorted(writes)}
    return {"nodes": nodes, "state": state, "tools": sorted(set(tools)),
            "schemas": sorted(set(schemas)), "prompts": prompts}


def describe(identifier: str, new: bool, parts: dict) -> str:
    lines = [f"snapshot {identifier} ({'new' if new else 'unchanged'})"]
    for name, node in parts["nodes"].items():
        lines.append(f"  node {name}: reads {', '.join(node['reads']) or '-'}"
                     f" | writes {', '.join(node['writes']) or '-'}")
    for kind in ("state", "tools", "schemas", "prompts"):
        lines.append(f"  {kind} ({len(parts[kind])}): {', '.join(parts[kind])}")
    return "\n".join(lines)


def snapshot_path(identifier: str) -> Path:
    return Path(config()["snapshots"]) / identifier / "snapshot.json"


def scan() -> str | None:
    project = config()
    files = agent_files(project)
    if not files:
        return None
    tree = write_tree([path for paths in files.values() for path in paths])
    texts = prompt_texts(project)
    identifier = snapshot_id(tree, {name: hashlib.sha256(text.encode()).hexdigest()
                                    for name, text in texts.items()})
    path = snapshot_path(identifier)
    parts = components(project, sorted(texts))
    print(describe(identifier, not path.exists(), parts))
    if path.exists():
        return identifier
    prompts = sync_prompts(project, texts, identifier) if texts else {}
    commit = git("commit-tree", tree, "-m", f"evalkit snapshot {identifier}")
    git("update-ref", f"refs/evalkit/{identifier}", commit)
    blobs = dict(line.split(" ", 2)[2].split("\t")[::-1]
                 for line in git("ls-tree", "-r", tree).splitlines())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "id": identifier,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "git": {"ref": f"refs/evalkit/{identifier}", "commit": commit,
                "branch": git("rev-parse", "--abbrev-ref", "HEAD"),
                "head": git("rev-parse", "HEAD")},
        "files": {kind: {file: blobs[file] for file in paths} for kind, paths in files.items()},
        "prompts": prompts,
        "components": parts,
        "runs": [],
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return identifier


def link(identifier: str, folder: Path, manifest: dict):
    path = snapshot_path(identifier)
    snapshot = json.loads(path.read_text(encoding="utf-8"))
    snapshot["runs"].append({"folder": folder.as_posix(), "suite": manifest["suite"],
                             "experiment_id": manifest["experiment_id"],
                             "dry_run": manifest["dry_run"]})
    path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")


def prompt_text(client, version_id: str | None) -> str:
    return system_text(client.prompts.get(prompt_version_id=version_id)._dumps()) if version_id         else ""


def diff(first: str, second: str | None = None) -> str:
    """Changes from snapshot `first` to snapshot `second`, or to the current files and prompts:
    the files' lines, then each changed prompt's final text (from its Phoenix version)."""
    from phoenix.client import Client
    old = json.loads(snapshot_path(first).read_text(encoding="utf-8"))
    client = Client()
    if second:
        new = json.loads(snapshot_path(second).read_text(encoding="utf-8"))
        new_tree = new["git"]["ref"]
        new_texts = {name: prompt_text(client, version) for name, version in new["prompts"].items()
                     if version != old["prompts"].get(name)}
    else:
        files = agent_files(config())
        new_tree = write_tree([path for paths in files.values() for path in paths])
        new_texts = prompt_texts(config())
    parts = [git("diff", old["git"]["ref"], new_tree)]
    for name in sorted({*old["prompts"], *new_texts}):
        before = prompt_text(client, old["prompts"].get(name))
        after = new_texts.get(name, before)
        if before != after:
            parts.append(f"prompt {name}:")
            parts += difflib.unified_diff(before.splitlines(), after.splitlines(),
                                          f"{name}@{first}", f"{name}@{second or 'current'}",
                                          lineterm="")
    return "\n".join(part for part in parts if part) or "no changes"


def restore(identifier: str) -> tuple[str | None, list[str]]:
    """Write the snapshot's files back. The current state is scanned first, so it can be restored
    too. Returns that snapshot's ID and the current files the snapshot doesn't have (left as is).
    Prompts come back with their files; Phoenix keeps every version."""
    before = scan()
    ref = json.loads(snapshot_path(identifier).read_text(encoding="utf-8"))["git"]["ref"]
    paths = git("ls-tree", "-r", "--name-only", ref).splitlines()
    git("restore", f"--source={ref}", "--worktree", "--", *paths)
    current = [path for paths in agent_files(config()).values() for path in paths]
    return before, sorted(set(current) - set(paths))
