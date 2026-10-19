"""On every screen: the status bar (doctor's checks), Start Phoenix, Stop Phoenix (only the one
evalkit started), the entry-detection banner,
and the job panel."""

import time

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from evalkit import detect, doctor
from evalkit.run import config
from evalkit.ui import form, jobs, partial

router = APIRouter()

CHECKS_FOR = 60  # seconds the checks are reused (the Groq one is a network call)
checked = {"at": 0.0, "checks": [], "ours": None}
suggestion: dict = {}


@router.get("/status", response_class=HTMLResponse)
def status(request: Request, again: bool = False):
    if again or time.monotonic() - checked["at"] > CHECKS_FOR:
        checked.update(at=time.monotonic(), checks=doctor.checks(), ours=doctor.started_phoenix())
    return partial(request, "partials/status.html", checks=checked["checks"],
                   ours=checked["ours"])


@router.post("/status/phoenix", response_class=HTMLResponse)
def start_phoenix(request: Request):
    line = doctor.start_phoenix(doctor.phoenix_url(), interactive=False, ask=False)
    return phoenix_changed(request, line)


@router.post("/status/phoenix/stop", response_class=HTMLResponse)
def stop_phoenix(request: Request):
    return phoenix_changed(request, doctor.stop_phoenix())


def phoenix_changed(request: Request, line: str):
    checked.update(at=time.monotonic(), checks=doctor.checks(), ours=doctor.started_phoenix())
    return partial(request, "partials/status.html", checks=checked["checks"],
                   ours=checked["ours"], started=line.removeprefix("✅ ").removeprefix("❌ "),
                   started_ok=line.startswith("✅"))


@router.get("/detect", response_class=HTMLResponse)
def banner(request: Request):
    return partial(request, "partials/detect.html", why=detect.needed(config()),
                   found=None)


@router.post("/detect/suggest", response_class=HTMLResponse)
def suggest(request: Request):
    project = config()
    why = detect.needed(project) or "asked for"
    suggestion.clear()
    suggestion.update(detect.suggest(project, why))
    return partial(request, "partials/detect.html", why=why, found=suggestion)


@router.post("/detect/apply", response_class=HTMLResponse)
async def apply(request: Request):
    fields = await form(request)
    if not suggestion:
        return partial(request, "partials/detect.html", why=detect.needed(config()), found=None)
    choice = (fields.get("choice") or ["keep"])[0]
    try:
        result = detect.apply(config(), suggestion, None if choice == "keep" else int(choice),
                              fields.get("exclude", []))
    except ValueError as error:
        return partial(request, "partials/detect.html", why=suggestion["why"], found=suggestion,
                       error=str(error))
    suggestion.clear()
    return partial(request, "partials/detect.html", why=None, found=None, done=result)


@router.get("/job", response_class=HTMLResponse)
def job(request: Request):
    return partial(request, "partials/job.html", job=jobs.state())


@router.post("/job/close", response_class=HTMLResponse)
def close_job(request: Request):
    jobs.clear()
    return partial(request, "partials/job.html", job=jobs.state())
