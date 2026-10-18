"""One evalkit command at a time, run as `python -m evalkit ...` in the background.

Its output is kept for the job panel, which polls it while it runs. stdin is closed, as in CI:
nothing can stop to ask a question (the UI asks entry detection itself before a run or scan).
"""

import os
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path

import evalkit

MAX_LINES = 400
# The commands use the same evalkit as the UI, wherever it is imported from.
HOME = str(Path(evalkit.__file__).resolve().parent.parent)

lock = threading.Lock()
job: dict | None = None


def start(title: str, commands: list[list[str]]) -> dict:
    """Run the evalkit commands one after another (stopping at the first that fails). Raises
    ValueError while another job runs."""
    global job
    with lock:
        if job and not job["done"]:
            raise ValueError(f"wait for {job['title']!r} to finish first")
        job = {"title": title, "commands": [" ".join(command) for command in commands],
               "lines": [], "done": False, "code": None, "results": None,
               "started": datetime.now().strftime("%H:%M:%S")}
        current = job
    threading.Thread(target=work, args=(current, commands), daemon=True).start()
    return current


def work(current: dict, commands: list[list[str]]):
    env = environment() | {"PYTHONUNBUFFERED": "1"}
    code = 0
    for command in commands:
        add(current, f"$ python -m evalkit {' '.join(command)}")
        process = subprocess.Popen([sys.executable, "-m", "evalkit", *command],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                   errors="replace", env=env)
        for line in process.stdout:
            add(current, line.rstrip("\n"))
        code = process.wait()
        if code:
            break
    with lock:
        current["code"], current["done"] = code, True


def add(current: dict, line: str):
    if not line.strip():
        return
    with lock:
        if line.startswith("results: "):
            current["results"] = line.removeprefix("results: ").strip()
        current["lines"] = (current["lines"] + [line])[-MAX_LINES:]


def output(command: list[str]) -> str:
    """Run a quick read-only evalkit command (such as diff) in a fresh process and return what
    it printed; a fresh process imports the agent's current files, not ones loaded earlier."""
    env = environment()
    result = subprocess.run([sys.executable, "-m", "evalkit", *command], stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, encoding="utf-8", errors="replace",
                            env=env, timeout=300)
    return (result.stdout + ("\n" + result.stderr if result.returncode else "")).strip()


def environment() -> dict:
    path = os.pathsep.join(part for part in (HOME, os.environ.get("PYTHONPATH")) if part)
    return {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONPATH": path}


def clear():
    """Forget the finished job, so the panel stops showing it (a running job stays)."""
    global job
    with lock:
        if job and job["done"]:
            job = None


def state() -> dict | None:
    with lock:
        return dict(job, lines=list(job["lines"])) if job else None
