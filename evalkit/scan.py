"""Record, compare and restore versions of the agent (snapshots).

The agent's files are listed by kind in [tool.evalkit.agent] in pyproject.toml, as globs:

    [tool.evalkit.agent]
    prompts = ["src/prompts/*.py"]
    nodes = ["src/graph.py", "src/agents/*.py"]

A snapshot is the current content of those files, uncommitted changes included, plus the
Phoenix prompt versions the suite's setup returns under "prompts". Its ID is a hash of both, so
the same content always gives the same ID and unrelated commits give none. The files are stored
by git as a commit under refs/evalkit/<id>, outside every branch; the index, branches and history
are not touched. snapshot.json, in [tool.evalkit] snapshots, holds the files by kind, the prompt
versions, the branch and commit the snapshot was taken on, and the runs that used it.
"""

import difflib
import hashlib
import json
import os
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path

from evalkit.run import config, load_suites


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


def current_prompts(settings: dict) -> dict:
    project = config()
    suite = load_suites(project)[project["default"]]
    return suite["setup"](settings).get("prompts", {}) if "setup" in suite else {}


def snapshot_path(identifier: str) -> Path:
    return Path(config()["snapshots"]) / identifier / "snapshot.json"


def scan(prompts: dict) -> str | None:
    project = config()
    files = agent_files(project)
    if not files:
        return None
    tree = write_tree([path for paths in files.values() for path in paths])
    identifier = snapshot_id(tree, prompts)
    path = snapshot_path(identifier)
    if path.exists():
        return identifier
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


def prompt_text(client, version_id: str | None) -> list[str]:
    if not version_id:
        return []
    data = client.prompts.get(prompt_version_id=version_id)._dumps()
    lines = [f"description: {data.get('description')}"]
    for message in data["template"].get("messages", []):
        content = message["content"]
        text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False,
                                                                     indent=2)
        lines += [f"[{message['role']}]", *text.splitlines()]
    return lines


def diff(first: str, second: str | None = None, settings: dict | None = None) -> str:
    """Changes from snapshot `first` to snapshot `second`, or to the current files and prompts."""
    old = json.loads(snapshot_path(first).read_text(encoding="utf-8"))
    if second:
        new = json.loads(snapshot_path(second).read_text(encoding="utf-8"))
        new_tree, new_prompts = new["git"]["ref"], new["prompts"]
    else:
        files = agent_files(config())
        new_tree = write_tree([path for paths in files.values() for path in paths])
        new_prompts = current_prompts(settings or {})
    parts = [git("diff", old["git"]["ref"], new_tree)]
    changed = sorted(name for name in {*old["prompts"], *new_prompts}
                     if old["prompts"].get(name) != new_prompts.get(name))
    if changed:
        from phoenix.client import Client
        client = Client()
        for name in changed:
            parts.append(f"prompt {name}: {old['prompts'].get(name)} -> {new_prompts.get(name)}")
            parts += difflib.unified_diff(prompt_text(client, old["prompts"].get(name)),
                                          prompt_text(client, new_prompts.get(name)),
                                          f"{name}@{first}", f"{name}@{second or 'current'}",
                                          lineterm="")
    return "\n".join(part for part in parts if part) or "no changes"


def restore(identifier: str, settings: dict | None = None) -> tuple[str | None, list[str]]:
    """Write the snapshot's files back. The current state is scanned first, so it can be restored
    too. Returns that snapshot's ID and the current files the snapshot doesn't have (left as is).
    Prompts are not restored: run with --set prompt.<name>=<tag> instead."""
    before = scan(current_prompts(settings or {}))
    ref = json.loads(snapshot_path(identifier).read_text(encoding="utf-8"))["git"]["ref"]
    paths = git("ls-tree", "-r", "--name-only", ref).splitlines()
    git("restore", f"--source={ref}", "--worktree", "--", *paths)
    current = [path for paths in agent_files(config()).values() for path in paths]
    return before, sorted(set(current) - set(paths))
