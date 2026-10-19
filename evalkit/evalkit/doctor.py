"""Setting evalkit up in a project, and checking that it can run there.

    python -m evalkit init
    python -m evalkit doctor

init creates what's missing: <evals>/task.py (a template to fill in), <evals>/datasets/example.json
(one example case) and a [tool.evalkit] section listing the optional settings as comments; then
it runs entry detection and doctor. Existing files and an existing [tool.evalkit] are left alone.

doctor checks, and prints how to fix each problem: a git repository (snapshots live in git);
GROQ_API_KEY set, valid, and [tool.evalkit] model available on Groq; Phoenix reachable (a local
Phoenix that isn't running can be started with phoenix serve, after asking; Phoenix Cloud needs
PHOENIX_API_KEY); entry set; the OpenInference instrumentor installed for each LLM framework the
agent's files import (run traces only those); <evals>/task.py importable; the datasets pass
check. It reads .env and the environment and never writes them.

    python -m evalkit phoenix start|stop

start starts a local Phoenix that isn't running, without asking. evalkit records the Phoenix it
starts (<snapshots>/phoenix.pid), and stop ends only that one: a Phoenix started another way
(a terminal, Docker) is left running.
"""

import ast
import importlib
import importlib.util
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx
from phoenix.client.utils.config import get_base_url, get_env_phoenix_api_key

from evalkit import llm
from evalkit.run import config

# The OpenInference instrumentor (openinference-instrumentation-<name>) for each framework module
# the agent can import; a prefix ending in "_" matches every module starting with it.
INSTRUMENTORS = {"langchain_": "langchain", "langchain": "langchain", "langgraph": "langchain",
                 "openai": "openai", "agents": "openai-agents", "anthropic": "anthropic",
                 "groq": "groq", "mistralai": "mistralai", "google.genai": "google-genai",
                 "litellm": "litellm", "llama_index": "llama-index", "crewai": "crewai",
                 "dspy": "dspy", "smolagents": "smolagents", "haystack": "haystack"}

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
    url = phoenix_url()
    if not phoenix_up(url):
        raise ValueError(f"Phoenix isn't reachable at {url}; start it (evalkit doctor "
                         f"checks the setup and can start it)")


def phoenix_url() -> str:
    return str(get_base_url()).rstrip("/")


def start_phoenix(url: str, interactive: bool, ask: bool = True) -> str:
    """Offer to start a local Phoenix with phoenix serve (ask=False: start it without asking);
    what happened, as a line to print."""
    command = shutil.which("phoenix")
    if not command:
        return ("❌ Phoenix isn't running and the phoenix command isn't installed (or not on "
                "PATH): uv tool install arize-phoenix or pipx install arize-phoenix (its own "
                "environment, not evalkit's), then phoenix serve (or run its Docker image)")
    try:
        start = not ask or interactive and input(
            f"Phoenix isn't running at {url}; start it now (phoenix serve)? [Y/n] "
        ).strip().lower() in ("", "y", "yes")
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
    pid_file().write_text(str(process.pid), encoding="utf-8")
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if phoenix_up(url):
            return f"✅ Phoenix started at {url} (log: {log.as_posix()})"
        if process.poll() is not None:
            return f"❌ Phoenix exited while starting; see {log.as_posix()}"
        time.sleep(1)
    return f"❌ Phoenix was started but isn't answering yet; see {log.as_posix()}"


def pid_file() -> Path:
    """Where start_phoenix records the process it started, so stop_phoenix ends only that one."""
    return Path(config().get("snapshots", ".evalkit")) / "phoenix.pid"


def started_phoenix() -> int | None:
    """The process ID of the Phoenix evalkit started here, if it still runs."""
    try:
        pid = int(pid_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if os.name == "nt":
        found = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                               capture_output=True, text=True).stdout
    else:
        found = subprocess.run(["ps", "-p", str(pid), "-o", "command="],
                               capture_output=True, text=True).stdout
    # The ID may have been reused by another program since.
    return pid if "phoenix" in found.lower() else None


def phoenix_command(action: str) -> str:
    """evalkit phoenix start|stop, as a line to print."""
    if action == "stop":
        return stop_phoenix()
    url = phoenix_url()
    if phoenix_up(url):
        return f"✅ Phoenix is already running at {url}"
    if urlparse(url).hostname not in ("localhost", "127.0.0.1", "0.0.0.0"):
        return f"❌ Phoenix at {url} isn't local; evalkit only starts a local one"
    return start_phoenix(url, interactive=False, ask=False)


def stop_phoenix() -> str:
    """Stop the Phoenix evalkit started here (with the processes it started); never another one.
    What happened, as a line to print."""
    pid = started_phoenix()
    pid_file().unlink(missing_ok=True)
    if pid is None:
        return ("❌ no Phoenix started by evalkit is running here; a Phoenix started another way "
                "is stopped where it was started")
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    else:
        os.killpg(pid, signal.SIGTERM)
    return f"✅ Phoenix stopped (process {pid})"


def tracing(project: dict) -> tuple[str, bool, str]:
    """Whether the OpenInference instrumentor of every LLM framework the agent's files import is
    installed: run's tracing (phoenix.otel auto_instrument) only traces those that are."""
    from evalkit.scan import agent_trees
    imported = set()
    for tree in agent_trees(project).values():
        for node in ast.walk(tree) if tree else []:
            if isinstance(node, ast.Import):
                imported |= {alias.name for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level and any(
                    not alias.name.endswith(("Error", "Exception")) for alias in node.names):
                imported.add(node.module)  # importing only its errors makes no calls
    needed = sorted({name for module in imported for prefix, name in INSTRUMENTORS.items()
                     if module == prefix or module.startswith(prefix + ".")
                     or prefix.endswith("_") and module.startswith(prefix)})
    missing = [name for name in needed if importlib.util.find_spec(
        f"openinference.instrumentation.{name.replace('-', '_')}") is None]
    if missing:
        return ("tracing", False, "run can't trace the agent's "
                f"{', '.join(missing)} calls: pip install "
                + " ".join(f"openinference-instrumentation-{name}" for name in missing))
    if not needed:
        return ("tracing", True, "tracing: no known LLM framework imported by the agent's files")
    return ("tracing", True, f"tracing instrumented: {', '.join(needed)}")


def checks() -> list[tuple[str, bool, str]]:
    """Each check as (name, passed, what it found or how to fix it); nothing is started or
    asked. The Phoenix check is named "phoenix-local" when a local Phoenix isn't running (doctor
    offers to start it)."""
    project = config()
    found = []
    try:
        subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], check=True,
                       capture_output=True)
        found.append(("git", True, "git repository"))
    except (subprocess.CalledProcessError, FileNotFoundError):
        found.append(("git", False, "not a git repository (snapshots are stored in git): run "
                                    "git init"))

    if not os.environ.get("GROQ_API_KEY"):
        found.append(("groq", False, "GROQ_API_KEY isn't set: add it to .env (error analysis, "
                                     "entry detection and the judges use it)"))
    else:
        from groq import AuthenticationError, Groq
        try:
            models = {model.id for model in Groq().models.list().data}
            found.append(("groq", True, "GROQ_API_KEY works"))
            found.append(("model", True, f"model {llm.model()} is available on Groq")
                         if llm.model() in models else
                         ("model", False, f"model {llm.model()} isn't available on Groq: set "
                                          f"[tool.evalkit] model to one listed at "
                                          f"console.groq.com/docs/models"))
        except AuthenticationError:
            found.append(("groq", False, "GROQ_API_KEY is rejected by Groq: check the key in .env"))

    url = phoenix_url()
    local = urlparse(url).hostname in ("localhost", "127.0.0.1", "0.0.0.0")
    if not local and not get_env_phoenix_api_key():
        found.append(("phoenix-key", False, f"Phoenix at {url} is remote: add PHOENIX_API_KEY "
                                            f"to .env"))
    if phoenix_up(url):
        found.append(("phoenix", True, f"Phoenix is reachable at {url}"))
    elif local:
        found.append(("phoenix-local", False, f"Phoenix isn't running at {url}: start it with "
                                              f"phoenix serve"))
    else:
        found.append(("phoenix", False, f"Phoenix isn't reachable at {url}: check "
                                        f"PHOENIX_COLLECTOR_ENDPOINT and PHOENIX_API_KEY in .env"))
    if importlib.util.find_spec("phoenix.server"):
        # Any phoenix.* import runs the server package's __init__, which loads the whole server.
        found.append(("phoenix-server", False, "the Phoenix server (arize-phoenix) is installed "
                      "here too, so every evalkit command loads it (slow, ~350 MB more): "
                      "pip uninstall arize-phoenix, and run Phoenix from its own environment "
                      "(uv tool install arize-phoenix or pipx install arize-phoenix, or Docker)"))

    entry = project.get("entry")
    found.append(("entry", True, f"entry {entry}") if entry and Path(entry).is_file()
                 else ("entry", False, "no entry file: run evalkit detect"))
    if project.get("tracing", True):
        # The packages needed come from the agent's imports, which are read from the entry.
        found.append(tracing(project) if entry and Path(entry).is_file()
                     else ("tracing", False, "tracing not checked: set the entry first "
                                             "(evalkit detect)"))

    evals = project.get("evals", "evals")
    module = f"{Path(evals).as_posix().replace('/', '.')}.task"
    sys.path.insert(0, str(Path.cwd()))
    try:
        importlib.import_module(module)
        found.append(("task", True, f"{evals}/task.py imports"))
    except Exception as error:  # any import failure is the user's to see
        found.append(("task", False, f"{evals}/task.py doesn't import: "
                                     f"{type(error).__name__}: {error}"))

    from evalkit.check import check
    try:
        results = check(project)
        errors = sum(len(result["errors"]) for result in results.values())
        found.append(("datasets", True, f"{len(results)} dataset(s) pass check") if not errors
                     else ("datasets", False, f"{errors} problem(s) in the datasets: run "
                                              f"evalkit check"))
    except ValueError as error:
        found.append(("datasets", False, f"datasets: {error}"))
    return found


def doctor(interactive: bool) -> bool:
    """Print a ✅/❌ line per check, offering to start a local Phoenix that isn't running; True
    when everything passed."""
    passed = True
    for name, ok, text in checks():
        line = f"{'✅' if ok else '❌'} {text}"
        if name == "phoenix-local":
            line = start_phoenix(phoenix_url(), interactive)
            ok = line.startswith("✅")
        print(line, flush=True)
        passed = passed and ok
    return passed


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
