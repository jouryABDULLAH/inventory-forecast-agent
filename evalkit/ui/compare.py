"""Compare: two runs' scores side by side, and what changed in the agent between their snapshots
(evalkit diff). Case-by-case comparison isn't here yet."""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from evalkit.ui import data, jobs, page

router = APIRouter()


@router.get("/compare", response_class=HTMLResponse)
def compare(request: Request, a: str = "", b: str = ""):
    runs = [run for run in data.runs() if run["score"]]
    if not (a and b) and runs:
        # Default: the newest run and the run before it on the same suite.
        newest = runs[0]
        older = next((run for run in runs[1:] if run["suite"] == newest["suite"]), None)
        a, b = (older or newest)["folder"], newest["folder"]
    before = data.run(a) if a else None
    after = data.run(b) if b else None
    diff = None
    if before and after:
        first, second = before["manifest"].get("snapshot_id"), after["manifest"].get("snapshot_id")
        if first and second:
            diff = jobs.output(["diff", first, second]) if first != second else ""
    graders = sorted({*((before or {}).get("score") or {}).get("graders", {}),
                      *((after or {}).get("score") or {}).get("graders", {})})
    return page(request, "compare.html", "compare", runs=runs, a=a, b=b, before=before,
                after=after, diff=diff, graders=graders)
