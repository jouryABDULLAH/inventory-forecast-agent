"""FastAPI web chat. Run: python -m ui.app (or uvicorn ui.app:app)."""

import json
import logging
import re
import secrets
from collections import OrderedDict
from contextlib import asynccontextmanager
from functools import cache
from pathlib import Path
from threading import Lock
from time import perf_counter
from typing import Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from markdown_it import MarkdownIt
from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.concurrency import run_in_threadpool

from src.service import db
from src.service.data import load_inventory
from src.schemas.email import EmailAction, EmailDraft
from ui.runs import TurnRecorder, label_turn
from ui.workflow import state_view, task_event

logger = logging.getLogger("uvicorn.error")
SESSIONS = OrderedDict()
LOCK, INIT_LOCK = Lock(), Lock()
TRACER_PROVIDER = None
MARKDOWN = MarkdownIt("js-default", {"html": False, "linkify": False}).disable("image")


def _line_break(state, silent):
    """Accept only bare break tags; leave other HTML escaped and code unchanged."""
    match = re.match(r"<br\s*/?>", state.src[state.pos:state.posMax], re.IGNORECASE)
    if not match:
        return False
    if not silent:
        state.push("hardbreak", "br", 0)
    state.pos += match.end()
    return True


MARKDOWN.inline.ruler.before("html_inline", "plain_br", _line_break)


@cache
def get_agent():
    global TRACER_PROVIDER
    from dotenv import load_dotenv

    from src.tracing import setup_tracing

    load_dotenv()
    TRACER_PROVIDER = setup_tracing()
    from langgraph.checkpoint.memory import InMemorySaver
    from src.graph import build_graph

    return build_graph(checkpointer=InMemorySaver())


@asynccontextmanager
async def lifespan(app):
    from src.logs import configure_logging

    configure_logging()
    from ui.logs import attach_logs, detach_logs

    attach_logs()
    await run_in_threadpool(db.init_db)
    if (await run_in_threadpool(db.get_inventory_state)).empty:
        inventory = await run_in_threadpool(load_inventory)
        await run_in_threadpool(db.seed_inventory_if_empty, inventory)
    else:
        try:
            inventory = await run_in_threadpool(load_inventory)
            await run_in_threadpool(db.compare_inventory, inventory)
        except Exception:
            logger.warning(
                "Inventory comparison with Sheets failed; existing demo state preserved.",
                exc_info=True,
            )
    logger.info("Demo database initialized; existing inventory preserved")
    # Build the agent (tracing, imports, graph) now, so the first message does not wait for it.
    started = perf_counter()
    await run_in_threadpool(get_agent)  # Lifespan finishes before any request is served.
    logger.info("Agent ready in %.1fs", perf_counter() - started)
    yield
    detach_logs()
    if TRACER_PROVIDER is not None:
        await run_in_threadpool(TRACER_PROVIDER.force_flush)


app = FastAPI(title="Inventory Assistant", lifespan=lifespan)


class ChatRequest(BaseModel):
    stream: bool = False
    prompt: str | None = Field(default=None, max_length=4000)
    session_id: str | None = Field(default=None, max_length=128)
    reset: bool = False
    decision: Literal["approved", "transfers_only", "rejected"] | None = None
    interrupt_id: str | None = None
    email: EmailDraft | None = None
    email_action: EmailAction | None = None

    @model_validator(mode="after")
    def require_prompt(self):
        if self.email is not None and self.decision != "approved":
            raise ValueError("Edited email fields require approval.")
        if (
            sum((self.reset, self.decision is not None, self.email_action is not None, bool(self.prompt and self.prompt.strip())))
            != 1
        ):
            raise ValueError("Send exactly one of prompt, decision, email_action, or reset.")
        if self.decision and (not self.session_id or not self.interrupt_id):
            raise ValueError("A decision requires a session and interrupt ID.")
        if self.email_action and not self.session_id:
            raise ValueError("An email action requires its existing session.")
        if not self.reset and not self.decision and not self.email_action and (not self.prompt or not self.prompt.strip()):
            raise ValueError("Enter a non-empty message.")
        return self


@app.get("/", include_in_schema=False)
@app.get("/index.html", include_in_schema=False)
def index():
    return FileResponse(
        Path(__file__).with_name("index.html"), headers={"Cache-Control": "no-store"}
    )


@app.get("/dashboard.js", include_in_schema=False)
def dashboard_script():
    return FileResponse(Path(__file__).with_name("dashboard.js"), media_type="text/javascript",
                        headers={"Cache-Control": "no-store"})


@app.get("/workflow.js", include_in_schema=False)
def workflow_script():
    return FileResponse(Path(__file__).with_name("workflow.js"), media_type="text/javascript",
                        headers={"Cache-Control": "no-store"})


@app.get("/activity.js", include_in_schema=False)
def activity_script():
    return FileResponse(Path(__file__).with_name("activity.js"), media_type="text/javascript",
                        headers={"Cache-Control": "no-store"})


@app.get("/api/logs")
def recent_logs(after: int = Query(default=0, ge=0)):
    from ui.logs import BUFFER

    return BUFFER.snapshot(after)


@app.get("/api/dashboard")
def dashboard():
    inventory, transfers, orders = db.get_inventory_state(), db.get_transfers(), db.get_orders()
    return {
        "total_branches": int(inventory["branch"].nunique()),
        "total_inventory_records": len(inventory),
        "total_orders": len(orders),
        "transfers_count": len(transfers),
        "inventory": inventory.to_dict(orient="records"),
        "transfers": transfers[:10],
        "orders": orders[:10],
    }


@app.get("/api/dashboard/analysis")
def dashboard_analysis(branch_id: str | None = None, product_id: str | None = None,
                       forecast_period: int = Query(default=14, gt=0),
                       start_date: str | None = None, end_date: str | None = None):
    from src.service.data import load_transactions
    from ui.dashboard import build_dashboard

    try:
        return build_dashboard(load_transactions(), db.get_inventory_state(),
                               db.get_proposals(), db.get_orders(), db.get_transfers(),
                               branch_id, product_id, forecast_period, start_date, end_date)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/api/orders")
def orders():
    return db.get_orders()


@app.get("/api/transfers")
def transfers():
    return db.get_transfers()


@app.get("/api/proposals")
def proposals():
    return db.get_proposals()


class TurnLabel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verdict: Literal["good", "bad"] | None = None
    note: str | None = Field(default=None, max_length=2000)
    golden: bool | None = None


@app.post("/api/runs/turns/{turn_id}/label")
def label_run_turn(turn_id: int, label: TurnLabel):
    """Set the verdict, note or golden flag of a saved turn; omitted fields are unchanged."""
    fields = label.model_dump(include=label.model_fields_set)
    if not label_turn(turn_id, **fields):
        raise HTTPException(404, "No saved turn with that ID.")
    return {"turn_id": turn_id, **fields}


@app.post("/api/chat")
def chat(request: ChatRequest):
    """Run in FastAPI's thread pool; reserve only the active conversation."""
    started = perf_counter()
    session_id = request.session_id
    with LOCK:
        if request.reset:
            if session_id in SESSIONS and SESSIONS[session_id]["busy"]:
                raise HTTPException(409, "Wait for the current response before resetting.")
            SESSIONS.pop(session_id, None)
            logger.info("Chat reset")
            return {"session_id": None}
        if session_id and session_id not in SESSIONS:
            raise HTTPException(404, "This session expired. Start a new chat.")
        if not session_id:
            if len(SESSIONS) >= 100:
                oldest = next((key for key, item in SESSIONS.items() if not item["busy"]), None)
                if oldest is None:
                    raise HTTPException(503, "All sessions are busy. Please try again shortly.")
                SESSIONS.pop(oldest)
            session_id = secrets.token_urlsafe(24)
            SESSIONS[session_id] = {"busy": False}
        session = SESSIONS[session_id]
        if session["busy"]:
            raise HTTPException(409, "A response is already in progress for this chat.")
        if request.decision:
            if request.interrupt_id != session.get("interrupt_id"):
                raise HTTPException(409, "This approval is no longer pending.")
            resume_value = request.decision
            if session.get("interrupt_kind") == "email":
                if request.decision == "transfers_only" or (request.decision == "approved" and request.email is None):
                    raise HTTPException(422, "Email approval requires the complete edited draft.")
                resume_value = {"decision": request.decision}
                if request.email is not None:
                    resume_value["email"] = request.email.model_dump(exclude_defaults=True)
                saved = session.get("approval_draft")
                if saved:
                    if request.decision == "approved" and request.email.model_dump(exclude_defaults=True) != saved["email"]:
                        raise HTTPException(409, "Draft changed. Revise it in chat before approval.")
                    resume_value.update(draft_id=saved["draft_id"], version=saved["version"])
            elif request.email is not None:
                raise HTTPException(422, "This approval is not for an email.")
            if session.get("retry_decision") not in (None, resume_value):
                raise HTTPException(409, "Retry the original decision or start a new chat.")
        elif session.get("interrupt_id"):
            raise HTTPException(409, "Approve or reject the pending action first.")
        if request.email_action:
            draft = session.get("pending_email")
            action = request.email_action
            if not draft or draft.get("status") != "draft" or (action.draft_id, action.version) != (draft["id"], draft["version"]):
                raise HTTPException(409, "This email draft is no longer active. Use the latest preview.")
        session["busy"] = True
        SESSIONS.move_to_end(session_id)
    def events():
        try:
            yield {"type": "session", "data": {"session_id": session_id}}
            with INIT_LOCK:
                agent = get_agent()
            ready = perf_counter()
            payload = {"messages": [("user", request.prompt.strip())]} if request.prompt else None
            if request.email_action:
                action = request.email_action.model_dump()
                payload = {"email_action": action, "messages": [("user",
                    f"{action['action'].capitalize()} saved email {action['draft_id']} version {action['version']}.")]}
            if request.decision:
                from langgraph.types import Command

                payload = (
                    None if session.get("retry_decision") else Command(resume=resume_value)
                )
                session["retry_decision"] = resume_value
            config = {"configurable": {"thread_id": session_id}}
            if request.email_action:
                kind, text = "email_action", (f"{request.email_action.action} "
                                              f"{request.email_action.draft_id} v{request.email_action.version}")
            elif request.decision:
                kind, text = "approval", request.decision
            else:
                kind, text = "message", request.prompt.strip()
            recorder = TurnRecorder(session_id, kind, text)
            if request.stream:
                result = {}
                for namespace, mode, chunk in agent.stream(
                    payload, config, stream_mode=["custom", "values", "updates", "tasks"], subgraphs=True
                ):
                    recorder.observe(namespace, mode, chunk)
                    if not namespace and mode == "tasks":
                        yield {"type": "workflow", "data": task_event(chunk)}
                    elif mode == "custom":
                        yield {"type": "progress", "data": chunk}
                    elif not namespace and mode == "values":
                        result = chunk
                    elif not namespace and mode == "updates" and "__interrupt__" in chunk:
                        result = {**result, "__interrupt__": chunk["__interrupt__"]}
            else:
                result = agent.invoke(payload, config)
            logger.info("Agent setup=%.3fs run=%.3fs", ready - started, perf_counter() - ready)
            if result.get("__interrupt__"):
                interruption = result["__interrupt__"][0]
                session.update(interrupt_id=interruption.id, retry_decision=None,
                               interrupt_kind=interruption.value.get("kind"),
                               approval_draft=interruption.value if interruption.value.get("draft_id") else None)
                data = {"session_id": session_id, "interrupt": interruption.value,
                        "interrupt_id": interruption.id}
            else:
                session.update(interrupt_id=None, retry_decision=None)
                # One bubble for every assistant message this turn (e.g. analysis + email note).
                turn = []
                for message in reversed(result["messages"]):
                    if getattr(message, "type", None) != "ai":
                        break
                    turn.append(message.text)
                reply = "\n\n".join(reversed(turn))
                data = {"session_id": session_id, "reply": reply,
                        "reply_html": MARKDOWN.render(reply)}
                # Analysis is now part of the messages, so it is no longer sent separately.
                # if result.get("analysis_generated_this_turn"):
                #     analysis = result["analysis_result"]
                #     data["analysis_result"] = analysis
                #     # summary is the full analysis text, including any clarification question.
                #     data["analysis_html"] = MARKDOWN.render(analysis["summary"])
            draft = result.get("pending_email")
            session["pending_email"] = draft
            data["pending_email"] = draft if draft and draft.get("status") == "draft" else None
            if data["pending_email"]:
                data["email_content_html"] = MARKDOWN.render(draft["content"])
            # Authoritative state after the turn, for the trace view.
            data["trace_state"] = state_view(result, complete=True)
            data["turn_id"] = recorder.save(
                result, reply_text=data.get("reply") or data.get("interrupt", {}).get("message"),
                status="paused" if data.get("interrupt") else "finished")
            yield {"type": "result", "data": data}
        except Exception as exc:
            logger.exception("Chat request failed")
            if "recorder" in locals():
                recorder.save(status="error", error=f"{type(exc).__name__}: {exc}")
            detail = "The agent could not respond. Try again or check server logs."
            if request.stream:
                yield {"type": "error", "data": detail}
            else:
                raise HTTPException(500, detail) from exc
        finally:
            with LOCK:
                session["busy"] = False
            logger.info("Chat request completed in %.3fs", perf_counter() - started)

    if request.stream:
        return StreamingResponse(
            (json.dumps(event, ensure_ascii=False) + "\n" for event in events()),
            media_type="application/x-ndjson",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
    for event in events():
        if event["type"] == "result":
            data = event["data"]
    return data


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("ui.app:app", host="127.0.0.1", port=8000)
