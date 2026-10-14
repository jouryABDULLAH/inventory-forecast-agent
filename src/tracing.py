"""OpenTelemetry tracing to Phoenix.

Call setup_tracing() before the graph is built (the instrumentor patches LangChain's
callback manager, so graphs invoked afterwards are traced). Entry points load .env themselves.
"""

import os
from functools import cache

from openinference.instrumentation.langchain import LangChainInstrumentor
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor


def _exporter() -> OTLPSpanExporter:
    base = os.getenv("PHOENIX_COLLECTOR_ENDPOINT", "http://localhost:6006").rstrip("/")
    headers = {}
    if key := os.getenv("PHOENIX_API_KEY"):
        headers["authorization"] = f"Bearer {key}"
    return OTLPSpanExporter(endpoint=f"{base}/v1/traces", headers=headers)


@cache
def setup_tracing() -> TracerProvider:
    """Instrument LangChain once and export its spans to Phoenix.

    Spans are batched in the background; an unreachable Phoenix drops them without affecting
    the agent. Call force_flush() on the returned provider before a CLI run exits.
    """
    provider = TracerProvider(resource=Resource.create({
        "service.name": os.getenv("SERVICE_NAME", "inventory-agent"),
        "openinference.project.name": os.getenv("PHOENIX_PROJECT_NAME", "inventory-agent"),
    }))
    provider.add_span_processor(BatchSpanProcessor(_exporter()))
    LangChainInstrumentor().instrument(tracer_provider=provider)
    return provider