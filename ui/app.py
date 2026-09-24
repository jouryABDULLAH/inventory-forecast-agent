"""FastAPI web chat. Run: python -m ui.app (or uvicorn ui.app:app)."""

import logging
import secrets
from collections import OrderedDict
from contextlib import asynccontextmanager
from functools import cache
from pathlib import Path
from threading import Lock
from time import perf_counter

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from markdown_it import MarkdownIt
from pydantic import BaseModel, Field, model_validator
from starlette.concurrency import run_in_threadpool

from src.service import db
from src.service.data import load_inventory

logger = logging.getLogger("uvicorn.error")
SESSIONS = OrderedDict()
LOCK, INIT_LOCK = Lock(), Lock()
TRACER_PROVIDER = None
MARKDOWN = MarkdownIt("js-default", {"html": False, "linkify": False}).disable("image")


@cache
def get_agent():
    global TRACER_PROVIDER
    from src.tracing import setup_tracing

    TRACER_PROVIDER = setup_tracing()
    from src.graph import build_graph

    return build_graph()


@asynccontextmanager
async def lifespan(app):
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    await run_in_threadpool(db.init_db)
    if (await run_in_threadpool(db.get_inventory_state)).empty:
        inventory = await run_in_threadpool(load_inventory)
        await run_in_threadpool(db.seed_inventory_if_empty, inventory)
    logger.info("Demo database initialized; existing inventory preserved")
    yield
    if TRACER_PROVIDER is not None:
        await run_in_threadpool(TRACER_PROVIDER.force_flush)


app = FastAPI(title="Inventory Assistant", lifespan=lifespan)


class ChatRequest(BaseModel):
    prompt: str | None = Field(default=None, max_length=4000)
    session_id: str | None = Field(default=None, max_length=128)
    reset: bool = False

    @model_validator(mode="after")
    def require_prompt(self):
        if not self.reset and (not self.prompt or not self.prompt.strip()):
            raise ValueError("Enter a non-empty message.")
        return self


@app.get("/", include_in_schema=False)
@app.get("/index.html", include_in_schema=False)
def index():
    return FileResponse(
        Path(__file__).with_name("index.html"), headers={"Cache-Control": "no-store"}
    )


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
            SESSIONS[session_id] = {"state": {"messages": []}, "busy": False}
        session = SESSIONS[session_id]
        if session["busy"]:
            raise HTTPException(409, "A response is already in progress for this chat.")
        session["busy"] = True
        SESSIONS.move_to_end(session_id)
    try:
        with INIT_LOCK:
            agent = get_agent()
        ready = perf_counter()
        state = session["state"]
        result = agent.invoke(
            {**state, "messages": [*state["messages"], ("user", request.prompt.strip())]}
        )
        finished = perf_counter()
        reply = result["messages"][-1].text
        reply_html = MARKDOWN.render(reply)
        session["state"] = result
        logger.info("Agent setup=%.3fs run=%.3fs", ready - started, finished - ready)
        return {"session_id": session_id, "reply": reply, "reply_html": reply_html}
    except Exception as exc:
        logger.exception("Chat request failed")
        raise HTTPException(
            500, "The agent could not respond. Try again or check server logs."
        ) from exc
    finally:
        with LOCK:
            session["busy"] = False
        logger.info("Chat request completed in %.3fs", perf_counter() - started)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("ui.app:app", host="127.0.0.1", port=8000)
