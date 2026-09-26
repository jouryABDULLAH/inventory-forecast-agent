"""Tool progress for the UI; direct script calls remain supported."""

from langgraph.config import get_stream_writer


def report_progress(message: str) -> None:
    try:
        writer = get_stream_writer()
    except (RuntimeError, KeyError):  # Direct calls have no LangGraph runtime.
        return
    writer(message)
