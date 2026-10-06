"""Phoenix tracing setup shared by application entry points.

Call setup_tracing() before importing LangChain, LangGraph, or src.graph.
Importing this module alone does not enable tracing.
"""

import logging
import os
import socket
from functools import cache
from typing import TYPE_CHECKING
from urllib.parse import urlparse

if TYPE_CHECKING:
    from phoenix.otel import TracerProvider


logger = logging.getLogger(__name__)


def _reachable(endpoint: str) -> bool:
    """Whether something accepts connections at the collector's host and port."""
    parsed = urlparse(endpoint if "//" in endpoint else f"//{endpoint}")
    port = parsed.port or (443 if parsed.scheme == "https" else 6006)
    try:
        with socket.create_connection((parsed.hostname or "localhost", port), timeout=1):
            return True
    except OSError:
        return False


@cache
def setup_tracing() -> "TracerProvider | None":
    """Register Phoenix once and reuse its provider on subsequent startup calls.

    Set PHOENIX_COLLECTOR_ENDPOINT and, if required, PHOENIX_API_KEY in
    the environment or .env. Existing environment variables take precedence.
    Returns None, with tracing off for this run, when Phoenix is not reachable at startup.
    """
    from dotenv import load_dotenv

    load_dotenv()
    endpoint = os.getenv("PHOENIX_COLLECTOR_ENDPOINT", "http://localhost:6006")
    if not _reachable(endpoint):
        logger.warning("Phoenix is not reachable at %s; tracing is off. Start Phoenix and "
                       "restart to trace.", endpoint)
        return None
    from phoenix.otel import register

    return register(
        project_name=os.getenv("PHOENIX_PROJECT_NAME", "inventory-agent"),
        auto_instrument=True,
        batch=True,
    )  # type: ignore
