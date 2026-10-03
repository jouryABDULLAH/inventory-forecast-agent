"""Approval log helpers; they never affect the interrupt itself."""

# Logging only. LangGraph re-executes a node (and its nested agent) from the start
# whenever it pauses or resumes, so the same approval request reaches this module
# several times. Remember which requests have been announced and announce each once.
_announced: set[tuple[str, str]] = set()


def _thread() -> str:
    try:
        from langgraph.config import get_config

        return str(get_config().get("configurable", {}).get("thread_id", ""))
    except (RuntimeError, KeyError):  # Direct calls have no LangGraph runtime.
        return ""


def first_request(key: str) -> bool:
    """True the first time this approval request is seen on the current thread."""
    entry = (_thread(), key)
    if entry in _announced:
        return False
    _announced.add(entry)
    return True


def decided(key: str) -> None:
    """Forget the request once decided, so a later identical request is announced again."""
    _announced.discard((_thread(), key))
