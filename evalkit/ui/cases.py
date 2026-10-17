"""Cases: each suite's cases and check problems; the review queue (cases made from traces) with
Approve and Discard (evalkit.cases.review)."""

import json

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from evalkit.cases import review
from evalkit.ui import data, form, page, partial

router = APIRouter()


@router.get("/cases", response_class=HTMLResponse)
def cases(request: Request, suite: str = "", tab: str = ""):
    suites = data.suites()
    queue = [(name, case) for name, found in suites.items() for case in found["review"]]
    tab = tab or ("review" if queue else "all")
    suite = suite if suite in suites else next(iter(suites), "")
    failed_runs = [run for run in data.runs()
                   if run["score"] and run["score"]["cases"] < run["score"]["cases_total"]]
    return page(request, "cases.html", "cases", suites=suites, suite=suite, tab=tab, queue=queue,
                failed_runs=failed_runs)


@router.post("/cases/{suite}/{case}/approve", response_class=HTMLResponse)
async def approve(request: Request, suite: str, case: str):
    fields = await form(request)
    text = (fields.get("expected") or [""])[0]
    try:
        expected = json.loads(text)
        if not isinstance(expected, dict):
            raise ValueError('expected must be a JSON object, such as {"answer": "..."}')
        review(suite, case, expected)
    except json.JSONDecodeError as error:
        return partial(request, "partials/notice.html", kind="error",
                       text=f"Not saved: expected isn't valid JSON ({error}).")
    except ValueError as error:
        return partial(request, "partials/notice.html", kind="error", text=f"Not saved: {error}")
    response = partial(request, "partials/notice.html", kind="ok", text=f"{case} approved.")
    response.headers["HX-Refresh"] = "true"
    return response


@router.post("/cases/{suite}/{case}/discard", response_class=HTMLResponse)
def discard(request: Request, suite: str, case: str):
    try:
        review(suite, case)
    except ValueError as error:
        return partial(request, "partials/notice.html", kind="error", text=f"Not removed: {error}")
    response = partial(request, "partials/notice.html", kind="ok", text=f"{case} discarded.")
    response.headers["HX-Refresh"] = "true"
    return response
