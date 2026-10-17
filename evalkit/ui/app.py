"""The FastAPI app: static files, the screens' routers, and a guard that only accepts requests
addressed to this machine from this UI (so another website can't post to it)."""

from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles

from evalkit.ui import cases, compare, runs, setup, versions

LOCAL = ("127.0.0.1", "localhost")

app = FastAPI(title="evalkit", docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
for module in (runs, compare, cases, versions, setup):
    app.include_router(module.router)


@app.middleware("http")
async def local_only(request: Request, call_next):
    host = request.headers.get("host", "").rsplit(":", 1)[0]
    origin = request.headers.get("origin")
    if host not in LOCAL or (request.method != "GET" and origin
                             and origin.split("//")[-1].rsplit(":", 1)[0] not in LOCAL):
        return PlainTextResponse("evalkit's UI only answers this machine", status_code=403)
    return await call_next(request)


@app.exception_handler(ValueError)
async def refused(request: Request, error: ValueError):
    return PlainTextResponse(str(error), status_code=400)


def serve(port: int):
    print(f"evalkit UI: http://127.0.0.1:{port}  (Ctrl+C stops it)")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
