"""Phoenix tracing setup shared by application entry points.

Call setup_tracing() before importing LangChain, LangGraph, or src.graph.
Importing this module alone does not enable tracing.
"""

import os
from functools import cache
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from phoenix.otel import TracerProvider


@cache
def setup_tracing() -> "TracerProvider":
    """Register Phoenix once and reuse its provider on subsequent startup calls.

    Set PHOENIX_COLLECTOR_ENDPOINT and, if required, PHOENIX_API_KEY in
    the environment or .env. Existing environment variables take precedence.
    """
    from dotenv import load_dotenv
    from phoenix.otel import register

    load_dotenv()
    return register(
        project_name=os.getenv("PHOENIX_PROJECT_NAME", "inventory-agent"),
        auto_instrument=True,
        batch=True,
    )  # type: ignore
