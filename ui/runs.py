"""Run history: every chat turn with its trace, tool calls and problem signals.

Turns from the UI are saved with source="ui"; scripts use record_turn() with source="script".
Saving never breaks a chat: failures are logged and the turn continues.
"""

import difflib
import hashlib
import json
import logging
import sqlite3
import subprocess
from contextlib import closing
from datetime import datetime, timezone
from functools import cache
from pathlib import Path
from time import perf_counter

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.runnables.config import var_child_runnable_config

from src.logs import get_logger
from ui.workflow import state_view, task_event

logger = get_logger(__name__)
ROOT = Path(__file__).resolve().parents[1]
RUNS_DB = ROOT / "data" / "runs.sqlite3"

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    started_at TEXT NOT NULL,
    code_version TEXT,
    prompt_hash TEXT,
    model TEXT
);
CREATE TABLE IF NOT EXISTS turns (
    id INTEGER PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id),
    turn_index INTEGER NOT NULL,
    kind TEXT NOT NULL,
    user_text TEXT,
    reply_text TEXT,
    status TEXT NOT NULL,
    duration_seconds REAL,
    nodes_visited TEXT,
    tools_called TEXT,
    trace TEXT,
    state_after TEXT,
    code_version TEXT,
    prompt_hash TEXT,
    verdict TEXT CHECK (verdict IN ('good', 'bad')),
    note TEXT,
    golden INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tool_calls (
    id INTEGER PRIMARY KEY,
    turn_id INTEGER NOT NULL REFERENCES turns(id),
    node TEXT,
    step_instruction TEXT,
    tool TEXT NOT NULL,
    args TEXT,
    status TEXT,
    error TEXT,
    duration_seconds REAL,
    output TEXT
);
CREATE TABLE IF NOT EXISTS signals (
    id INTEGER PRIMARY KEY,
    turn_id INTEGER NOT NULL REFERENCES turns(id),
    kind TEXT NOT NULL,
    detail TEXT
);
CREATE INDEX IF NOT EXISTS turns_conversation ON turns(conversation_id, turn_index);
CREATE INDEX IF NOT EXISTS tool_calls_tool ON tool_calls(tool, status);
CREATE INDEX IF NOT EXISTS signals_kind ON signals(kind);
"""

# Log-detected problems, keyed by conversation (LangGraph thread) ID until the turn is saved.
_PENDING_SIGNALS: dict[str, list[tuple[str, str]]] = {}


class _SignalHandler(logging.Handler):
    """Turns retry and guard log lines into signals for the conversation that logged them."""

    def emit(self, record):
        message = record.getMessage()
        if message.startswith("retry "):
            kind = "retry"
        elif "delegating" in message or message.startswith("Ignoring "):
            kind = "guard_triggered"
        else:
            return
        config = var_child_runnable_config.get() or {}
        thread_id = (config.get("configurable") or {}).get("thread_id")
        if thread_id:
            _PENDING_SIGNALS.setdefault(thread_id, []).append((kind, message))


logging.getLogger("src").addHandler(_SignalHandler(level=logging.DEBUG))


def connect():
    RUNS_DB.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(RUNS_DB, timeout=10)
    connection.executescript(SCHEMA)
    return connection


@cache
def _code_version():
    try:
        commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                                capture_output=True, text=True, timeout=5).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--", "src", "ui"], cwd=ROOT,
                               capture_output=True, text=True, timeout=5).stdout.strip()
        return (commit + ("+dirty" if dirty else "")) or None
    except (OSError, subprocess.SubprocessError):
        return None


def _prompt_hash():
    """Fingerprint of every prompt file, recomputed per turn so uncommitted edits show."""
    digest = hashlib.sha256()
    for path in sorted((ROOT / "src" / "prompts").glob("*.py")):
        digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


@cache
def _model():
    from src.config import Settings

    return Settings().model


def _json(value):
    return json.dumps(value, ensure_ascii=False, default=str)


class TurnRecorder:
    """Collects one turn from the graph stream; save() writes it."""

    def __init__(self, conversation_id, kind, user_text, source="ui"):
        self.conversation_id, self.kind, self.user_text, self.source = (
            conversation_id, kind, user_text, source)
        self.started = perf_counter()
        self.events, self.nodes, self.texts = [], [], []
        self.calls, self.state = {}, {}
        self.running, self.instruction = {}, None
        _PENDING_SIGNALS.pop(conversation_id, None)

    def observe(self, namespace, mode, chunk):
        if not namespace and mode == "values":
            self.state = chunk
        elif not namespace and mode == "tasks":
            self._task(chunk)
        elif mode == "updates":
            node = namespace[0].split(":")[0] if namespace else None
            for update in chunk.values():
                if isinstance(update, dict):
                    for message in update.get("messages") or []:
                        self._message(node, message)

    def _task(self, chunk):
        event = task_event(chunk)
        if event["status"] == "running":
            self.running[event["id"]] = perf_counter()
            self.nodes.append(event["node"])
            return
        started = self.running.pop(event["id"], None)
        event["duration_seconds"] = round(perf_counter() - started, 3) if started else None
        self.events.append(event)
        result = chunk.get("result")
        if isinstance(result, dict):
            if result.get("specialist_instruction"):
                self.instruction = result["specialist_instruction"]
            record = result.get(chunk["name"] + "_result")
            if isinstance(record, dict) and record.get("summary"):
                self.texts.append({"node": chunk["name"], "status": record.get("status"),
                                   "text": record["summary"]})

    def _message(self, node, message):
        # Business tools run only in the specialists; elsewhere tool calls are structured output.
        if node not in ("analysis", "email"):
            return
        if isinstance(message, AIMessage):
            for call in message.tool_calls:
                if call["id"] not in self.calls:
                    self.calls[call["id"]] = {
                        "node": node, "step_instruction": self.instruction, "tool": call["name"],
                        "args": call["args"], "status": "pending", "error": None,
                        "output": None, "started": perf_counter()}
        elif isinstance(message, ToolMessage) and message.tool_call_id in self.calls:
            call = self.calls[message.tool_call_id]
            if call["status"] != "pending":
                return
            call["status"] = message.status
            call["duration_seconds"] = round(perf_counter() - call["started"], 3)
            try:
                call["output"] = json.loads(message.text)
            except (TypeError, ValueError):
                call["output"] = message.text
            if message.status == "error":
                call["error"] = message.text

    def _code_calls(self):
        """Tool results made by code (e.g. sending a saved draft), absent from the message stream."""
        if "email" not in self.nodes:
            return
        for record in (self.state.get("step_results") or {}).values():
            for result in record.get("tool_results") or []:
                if result["tool_call_id"] == "saved-email-send" and result["tool_call_id"] not in self.calls:
                    self.calls[result["tool_call_id"]] = {
                        "node": "email", "step_instruction": self.instruction,
                        "tool": result["tool_name"], "args": None, "status": result["status"],
                        "error": result["output"] if result["status"] == "error" else None,
                        "output": result["output"], "duration_seconds": None}

    def _signals(self, status, error):
        found = [(kind, detail) for kind, detail in _PENDING_SIGNALS.pop(self.conversation_id, [])]
        for event in self.events:
            issues = (event.get("changes") or {}).get("comparison_issues")
            if event["node"] == "compare" and isinstance(issues, list):
                found.append(("comparer_rebuild", " | ".join(issues)))
            if event["status"] == "failed" and event["node"] in ("analysis", "email"):
                found.append(("plan_failed", f"{event['node']}: {event.get('headline')}"))
            if event["status"] == "needs_input":
                found.append(("plan_blocked", f"{event['node']}: {event.get('headline')}"))
        if self.kind == "approval" and self.user_text == "rejected":
            found.append(("approval_rejected", "The user rejected the approval."))
        if status == "error":
            found.append(("error", error or "Turn failed."))
        return found

    def save(self, result=None, reply_text=None, status="finished", error=None):
        """Write the turn; returns its ID, or None if saving failed."""
        try:
            if isinstance(result, dict) and result:
                self.state = {**self.state, **{k: v for k, v in result.items()
                                               if not k.startswith("__")}}
            self._code_calls()
            calls = [c for c in self.calls.values() if c["status"] != "pending" or status != "finished"]
            email = self.state.get("pending_email")
            trace = {"events": self.events, "texts": self.texts,
                     "email": email if isinstance(email, dict) else None}
            version, prompts, now = _code_version(), _prompt_hash(), datetime.now(timezone.utc)
            with closing(connect()) as connection, connection:
                connection.execute(
                    "INSERT OR IGNORE INTO conversations VALUES (?, ?, ?, ?, ?, ?)",
                    (self.conversation_id, self.source, now.isoformat(), version, prompts, _model()))
                previous = connection.execute(
                    "SELECT user_text FROM turns WHERE conversation_id = ? AND kind = 'message' "
                    "ORDER BY turn_index DESC LIMIT 2", (self.conversation_id,)).fetchall()
                index = connection.execute(
                    "SELECT COALESCE(MAX(turn_index), 0) + 1 FROM turns WHERE conversation_id = ?",
                    (self.conversation_id,)).fetchone()[0]
                turn_id = connection.execute(
                    "INSERT INTO turns (conversation_id, turn_index, kind, user_text, reply_text, "
                    "status, duration_seconds, nodes_visited, tools_called, trace, state_after, "
                    "code_version, prompt_hash, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (self.conversation_id, index, self.kind, self.user_text, reply_text, status,
                     round(perf_counter() - self.started, 3), " → ".join(self.nodes),
                     ", ".join(dict.fromkeys(c["tool"] for c in calls)), _json(trace),
                     _json(state_view(self.state, complete=True)) if self.state else None,
                     version, prompts, now.isoformat())).lastrowid
                connection.executemany(
                    "INSERT INTO tool_calls (turn_id, node, step_instruction, tool, args, status, "
                    "error, duration_seconds, output) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [(turn_id, c["node"], c["step_instruction"], c["tool"], _json(c["args"]),
                      c["status"], c["error"], c.get("duration_seconds"), _json(c["output"]))
                     for c in calls])
                signals = self._signals(status, error)
                if self.kind == "message" and self.user_text and any(
                        difflib.SequenceMatcher(None, self.user_text.casefold(),
                                                (text or "").casefold()).ratio() >= 0.85
                        for (text,) in previous):
                    signals.append(("user_repeated", self.user_text))
                connection.executemany("INSERT INTO signals (turn_id, kind, detail) VALUES (?, ?, ?)",
                                       [(turn_id, kind, detail) for kind, detail in signals])
            return turn_id
        except Exception:
            logger.exception("Saving the run failed; the chat is unaffected")
            return None


def label_turn(turn_id, **fields):
    """Set any of verdict, note, golden on a saved turn; returns False if it does not exist."""
    allowed = {key: value for key, value in fields.items() if key in ("verdict", "note", "golden")}
    if "golden" in allowed:
        allowed["golden"] = int(bool(allowed["golden"]))
    with closing(connect()) as connection, connection:
        if not allowed:
            return connection.execute("SELECT 1 FROM turns WHERE id = ?", (turn_id,)).fetchone() is not None
        assignments = ", ".join(f"{key} = ?" for key in allowed)
        cursor = connection.execute(f"UPDATE turns SET {assignments} WHERE id = ?",
                                    (*allowed.values(), turn_id))
        return cursor.rowcount == 1


def record_turn(graph, payload, config, kind="message", user_text=None, source="script"):
    """Run one turn for a script and save it like a UI turn. Returns the final state."""
    recorder = TurnRecorder(config["configurable"]["thread_id"], kind, user_text, source=source)
    result = {}
    try:
        for namespace, mode, chunk in graph.stream(
                payload, config, stream_mode=["values", "updates", "tasks"], subgraphs=True):
            recorder.observe(namespace, mode, chunk)
            if not namespace and mode == "values":
                result = chunk
            elif not namespace and mode == "updates" and "__interrupt__" in chunk:
                result = {**result, "__interrupt__": chunk["__interrupt__"]}
    except Exception as exc:
        recorder.save(result, status="error", error=f"{type(exc).__name__}: {exc}")
        raise
    if result.get("__interrupt__"):
        reply, status = result["__interrupt__"][0].value.get("message"), "paused"
    else:
        reply, status = turn_reply(result), "finished"
    result["turn_id"] = recorder.save(result, reply_text=reply, status=status)
    return result


def turn_reply(result):
    """Every assistant message at the end of the history, joined: this turn's visible reply."""
    turn = []
    for message in reversed(result.get("messages") or []):
        if getattr(message, "type", None) != "ai":
            break
        turn.append(message.text)
    return "\n\n".join(reversed(turn))
