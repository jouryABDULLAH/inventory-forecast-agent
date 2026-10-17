"""Setting evalkit up in a project, and checking that it can run there.

    python -m evalkit init
    python -m evalkit doctor

init creates what's missing: <evals>/task.py (a template to fill in), <evals>/datasets/example.json
(one example case) and a [tool.evalkit] section listing the optional settings as comments; then
it runs entry detection and doctor. Existing files and an existing [tool.evalkit] are left alone.

doctor checks, and prints how to fix each problem: a git repository (snapshots live in git);
GROQ_API_KEY set, valid, and [tool.evalkit] model available on Groq; Phoenix reachable (a local
Phoenix that isn't running can be started with phoenix serve, after asking; Phoenix Cloud needs
PHOENIX_API_KEY); entry set; <evals>/task.py importable; the datasets pass check. It reads .env
and the environment and never writes them.
"""

import importlib
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx
from phoenix.client.utils.config import get_base_url, get_env_phoenix_api_key

from evalkit import llm
from evalkit.run import config

TASK = '''"""The task: evalkit calls task(input) with a case's "input", then grades the result."""


def task(input: dict) -> dict:
    # Run your agent on the case, e.g.:
    #     reply = graph.invoke({"messages": [("user", input["message"])]})
    #     return {"answer": reply["messages"][-1].content}
    # Return whatever your graders read; the built-in ones read "answer" (and "tools", the
    # names of the tools the agent called).
    raise NotImplementedError("fill in {path}: run your agent on input and return its output")
'''

EXAMPLE = '''{
  "cases": [
    {
      "id": "example-1",
      "input": {"message": "Replace with a question your agent should answer"},
      "expected": {"answer": "Replace with the answer you expect"}
    }
  ]
}
'''

SETTINGS = '''
[tool.evalkit]
# evals = "evals"                  # folder with task.py and datasets/<suite>.json
{prefix}# Phoenix dataset and prompt names (default: [project] name, else the folder)
{model}# Groq model for error analysis, entry detection and the judges
# graders = ["correctness", "tools_called"]   # every suite's graders (these are the default)
# snapshots = ".evalkit"           # where snapshots are stored
# commit_snapshots = false         # true: commit snapshots to share them
# tracing = true                   # false: the project sends its own traces to Phoenix
# detect_with_llm = true           # false: entry detection without the LLM review
'''


def phoenix_up(url: str) -> bool:
    key = get_env_phoenix_api_key()
    try:
        return httpx.get(f"{url}/healthz", timeout=3,
                         headers={"Authorization": f"Bearer {key}"} if key else None).is_success
    except httpx.HTTPError:
        return False


def require_phoenix():
    """Stop with a clear message when Phoenix isn't reachable (run calls this first)."""
    url = str(get_base_url()).rstrip("/")
    if not phoenix_up(url):
        raise ValueError(f"Phoenix isn't reachable at {url}; start it (python -m evalkit doctor "
                         f"checks the setup and can start it)")


def start_phoenix(url: str, interactive: bool) -> str:
    """Offer to start a local Phoenix with phoenix serve; what happened, as a line to print."""
    command = shutil.which("phoenix")
    if not command:
        return ("❌ Phoenix isn't running and the phoenix command isn't installed (or not on "
                "PATH): pip install arize-phoenix, then phoenix serve (or run its Docker image)")
    try:
        start = interactive and input(f"Phoenix isn't running at {url}; start it now (phoenix "
                                      f"serve)? [Y/n] ").strip().lower() in ("", "y", "yes")
    except EOFError:
        start = False
    if not start:
        return f"❌ Phoenix isn't running at {url}: start it with phoenix serve"
    log = Path(config().get("snapshots", ".evalkit")) / "phoenix.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    detached = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP
                | subprocess.DETACHED_PROCESS} if os.name == "nt" else {"start_new_session": True}
    with log.open("ab") as output:
        process = subprocess.Popen([command, "serve"], stdout=output, stderr=output,
                                   stdin=subprocess.DEVNULL, **detached)
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if phoenix_up(url):
            return f"✅ Phoenix started at {url} (log: {log.as_posix()})"
        if process.poll() is not None:
            return f"❌ Phoenix exited while starting; see {log.as_posix()}"
        time.sleep(1)
    return f"❌ Phoenix was started but isn't answering yet; see {log.as_posix()}"


def doctor(interactive: bool) -> bool:
    """Print a ✅/❌ line per check; True when everything passed."""
    project = config()
    lines = []
    try:
        subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], check=True,
                       capture_output=True)
        lines.append("✅ git repository")
    except (subprocess.CalledProcessError, FileNotFoundError):
        lines.append("❌ not a git repository (snapshots are stored in git): run git init")

    if not os.environ.get("GROQ_API_KEY"):
        lines.append("❌ GROQ_API_KEY isn't set: add it to .env (error analysis, entry detection "
                     "and the judges use it)")
    else:
        from groq import AuthenticationError, Groq
        try:
            models = {model.id for model in Groq().models.list().data}
            lines.append("✅ GROQ_API_KEY works")
            lines.append(f"✅ model {llm.model()} is available on Groq" if llm.model() in models
                         else f"❌ model {llm.model()} isn't available on Groq: set "
                              f"[tool.evalkit] model to one listed at console.groq.com/docs/models")
        except AuthenticationError:
            lines.append("❌ GROQ_API_KEY is rejected by Groq: check the key in .env")

    url = str(get_base_url()).rstrip("/")
    local = urlparse(url).hostname in ("localhost", "127.0.0.1", "0.0.0.0")
    if not local and not get_env_phoenix_api_key():
        lines.append(f"❌ Phoenix at {url} is remote: add PHOENIX_API_KEY to .env")
    if phoenix_up(url):
        lines.append(f"✅ Phoenix is reachable at {url}")
    elif local:
        print("\n".join(lines))
        lines = [start_phoenix(url, interactive)]
    else:
        lines.append(f"❌ Phoenix isn't reachable at {url}: check PHOENIX_COLLECTOR_ENDPOINT "
                     f"and PHOENIX_API_KEY in .env")

    entry = project.get("entry")
    lines.append(f"✅ entry {entry}" if entry and Path(entry).is_file()
                 else "❌ no entry file: run python -m evalkit detect")

    evals = project.get("evals", "evals")
    module = f"{Path(evals).as_posix().replace('/', '.')}.task"
    sys.path.insert(0, str(Path.cwd()))
    try:
        importlib.import_module(module)
        lines.append(f"✅ {evals}/task.py imports")
    except Exception as error:  # any import failure is the user's to see
        lines.append(f"❌ {evals}/task.py doesn't import: {type(error).__name__}: {error}")

    from evalkit.check import check
    try:
        results = check(project)
        errors = sum(len(result["errors"]) for result in results.values())
        lines.append(f"✅ {len(results)} dataset(s) pass check" if not errors
                     else f"❌ {errors} problem(s) in the datasets: run python -m evalkit check")
    except ValueError as error:
        lines.append(f"❌ datasets: {error}")

    print("\n".join(lines))
    return not any(line.startswith("❌") for line in lines)


def init(interactive: bool) -> bool:
    """Create the missing files and settings, detect the entry, then run doctor."""
    pyproject = Path("pyproject.toml")
    text = pyproject.read_text(encoding="utf-8") if pyproject.exists() else ""
    if "[tool.evalkit]" not in text:
        import tomllib
        name = tomllib.loads(text).get("project", {}).get("name") or Path.cwd().name
        settings = SETTINGS.format(prefix=f'# prefix = "{name}"'.ljust(35),
                                   model=f'# model = "{llm.DEFAULT_MODEL}"'.ljust(35))
        pyproject.write_text(text.rstrip("\n") + "\n" + settings, encoding="utf-8")
        print("pyproject.toml: added [tool.evalkit] (optional settings as comments)")
    evals = Path(config().get("evals", "evals"))
    task = (evals / "task.py").as_posix()
    for path, content in ((Path(task), TASK.replace("{path}", task)),
                          (evals / "datasets" / "example.json", EXAMPLE)):
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
            print(f"created {path.as_posix()}")
    from evalkit.detect import ensure_entry
    try:
        ensure_entry(config(), interactive=interactive, force=True)
    except ValueError as error:
        print(error)
    print()
    return doctor(interactive)
