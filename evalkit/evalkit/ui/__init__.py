"""evalkit's web UI: python -m evalkit ui [--port 8765], on 127.0.0.1 only.

Screens read evalkit's files (data.py); buttons that change something run the evalkit command
for it in the background (jobs.py), so they behave exactly as in the terminal. Approve and
Discard (cases.review), entry detection (detect.suggest / apply) and Start Phoenix are called
directly.
"""

import json
from pathlib import Path
from urllib.parse import parse_qs

from fastapi import Request
from fastapi.templating import Jinja2Templates
from markdown_it import MarkdownIt

from evalkit.ui import data, jobs

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.filters["pct"] = lambda value: "–" if value is None else f"{value:.0%}"
templates.env.filters["pretty"] = lambda value: json.dumps(value, ensure_ascii=False, indent=2)
templates.env.filters["markdown"] = MarkdownIt("commonmark", {"html": False}).enable("table").render


async def form(request: Request) -> dict[str, list[str]]:
    """The posted form's fields, each with all its values (htmx posts url-encoded forms)."""
    return parse_qs((await request.body()).decode("utf-8"), keep_blank_values=True)


def page(request: Request, template: str, section: str, **context):
    """A full screen: the sidebar's review count, entry and Phoenix link, and the running job
    come with every page."""
    from evalkit.doctor import phoenix_url
    from evalkit.run import config
    return templates.TemplateResponse(request, template, {
        "section": section, "review_count": data.review_count(), "job": jobs.state(),
        "entry": config().get("entry"), "phoenix": phoenix_url(), **context})


def partial(request: Request, template: str, **context):
    return templates.TemplateResponse(request, template, context)


def start_job(request: Request, title: str, commands: list[list[str]]):
    """Start an evalkit command; the job panel shows it (or why it can't start)."""
    try:
        jobs.start(title, commands)
    except ValueError as error:
        return partial(request, "partials/job.html", job=jobs.state(), error=str(error))
    return partial(request, "partials/job.html", job=jobs.state())
