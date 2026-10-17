"""Runs: the run list and New run; Run detail with Re-grade, Add to a suite, Redo analysis and
the error report."""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from evalkit.detect import needed
from evalkit.run import config
from evalkit.ui import data, form, page, partial, start_job

router = APIRouter()


def first(fields: dict, key: str, default: str = "") -> str:
    return (fields.get(key) or [default])[0].strip()


@router.get("/", response_class=HTMLResponse)
def runs_page(request: Request):
    suites = data.suites()
    project = config()
    default = (project.get("default") if project.get("default") in suites
               else next(iter(suites), None))
    return page(request, "runs.html", "runs", runs=data.runs(), suites=suites, default=default)


@router.get("/runs/graders", response_class=HTMLResponse)
def graders(request: Request, suite: str):
    return partial(request, "partials/run_options.html", suite=data.suites()[suite])


@router.post("/runs/start", response_class=HTMLResponse)
async def start(request: Request):
    fields = await form(request)
    suite = first(fields, "suite")
    if needed(config()):
        return partial(request, "partials/job.html", error="The project's files changed since "
                       "the entry was last checked: answer the entry question above first, then "
                       "start the run again.")
    command = ["run", suite, "--reps", first(fields, "reps", "1") or "1"]
    if first(fields, "name"):
        command += ["--name", first(fields, "name")]
    if first(fields, "cases"):
        command += ["--cases", ",".join(part.strip() for part in first(fields, "cases").split(",")
                                        if part.strip())]
    chosen, offered = fields.get("graders", []), data.suites()[suite]["graders"]
    if not chosen:
        return partial(request, "partials/job.html", error="Pick at least one grader.")
    if set(chosen) != set(offered):
        command += ["--graders", ",".join(chosen)]
    for line in first(fields, "settings").splitlines():
        if line.strip():
            command += ["--set", line.strip()]
    if first(fields, "dry_run") not in ("", "0"):
        command += ["--dry-run", first(fields, "dry_run")]
    return start_job(request, f"Run {suite}", [command])


@router.get("/runs/{folder}", response_class=HTMLResponse)
def detail(request: Request, folder: str):
    found = data.run(folder)
    suites = data.suites()
    suite = suites.get(found["manifest"]["suite"])
    return page(request, "run.html", "runs", run=found, suites=suites,
                graders=suite["graders"] if suite else [])


@router.get("/runs/{folder}/case/{case}", response_class=HTMLResponse)
def case(request: Request, folder: str, case: str):
    found = data.run(folder)
    return partial(request, "partials/case.html", run=found, case=found["cases"][case])


@router.get("/runs/{folder}/report", response_class=HTMLResponse)
def report(request: Request, folder: str):
    return page(request, "report.html", "runs", run=data.run(folder))


@router.post("/runs/{folder}/grade", response_class=HTMLResponse)
async def grade(request: Request, folder: str):
    fields = await form(request)
    chosen = fields.get("graders", [])
    if not chosen:
        return partial(request, "partials/job.html", error="Pick at least one grader.")
    data.run(folder)
    return start_job(request, f"Re-grade {folder}",
                     [["grade", f"exp_results/{folder}", "--graders", ",".join(chosen)]])


@router.post("/runs/{folder}/add", response_class=HTMLResponse)
async def add(request: Request, folder: str):
    fields = await form(request)
    chosen, suite = fields.get("cases", []), first(fields, "suite")
    if not chosen:
        return partial(request, "partials/job.html", error="Pick at least one failing case.")
    data.run(folder)
    return start_job(request, f"Add {len(chosen)} case(s) to {suite}",
                     [["add-case", "--failures", f"exp_results/{folder}", "--suite", suite,
                       "--cases", ",".join(chosen)]])


@router.post("/runs/{folder}/analyze", response_class=HTMLResponse)
def analyze(request: Request, folder: str):
    data.run(folder)
    return start_job(request, f"Redo failures and analysis of {folder}",
                     [["failures", f"exp_results/{folder}"], ["analyze", f"exp_results/{folder}"]])
