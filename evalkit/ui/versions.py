"""Versions: case pass rate per snapshot, the snapshots with their runs, prompts (in code vs
production) with Promote and Pull, Scan, Diff and Restore."""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from evalkit.detect import needed
from evalkit.run import config
from evalkit.ui import data, form, jobs, page, partial, start_job

router = APIRouter()


@router.get("/versions", response_class=HTMLResponse)
def versions(request: Request, suite: str = ""):
    found = data.versions()
    suite = suite if suite in found["chart"] else (
        config().get("default") if config().get("default") in found["chart"]
        else next(iter(found["chart"]), ""))
    return page(request, "versions.html", "versions", versions=found, suite=suite)


@router.get("/versions/diff", response_class=HTMLResponse)
def diff(request: Request, a: str, b: str = "", files: bool = False):
    command = ["diff", a, *([b] if b else []), *(["--files"] if files else [])]
    return partial(request, "partials/diff.html", diff=jobs.output(command), a=a, b=b,
                   files=files)


@router.post("/versions/scan", response_class=HTMLResponse)
def scan(request: Request):
    if needed(config()):
        return partial(request, "partials/job.html", error="The project's files changed since "
                       "the entry was last checked: answer the entry question above first.")
    return start_job(request, "Scan", [["scan"]])


@router.post("/versions/{snapshot}/restore", response_class=HTMLResponse)
async def restore(request: Request, snapshot: str):
    prompts = (await form(request)).get("prompts") == ["1"]
    return start_job(request, f"Restore {'the prompt files of ' if prompts else ''}{snapshot}",
                     [["restore", snapshot, *(["--prompts"] if prompts else [])]])


@router.post("/versions/promote", response_class=HTMLResponse)
async def promote(request: Request):
    prompt = (await form(request))["prompt"][0]
    return start_job(request, f"Promote {prompt}", [["promote", "latest", "--prompt", prompt]])


@router.post("/versions/pull", response_class=HTMLResponse)
async def pull(request: Request):
    prompt = (await form(request))["prompt"][0]
    return start_job(request, f"Pull {prompt}", [["pull", prompt]])
