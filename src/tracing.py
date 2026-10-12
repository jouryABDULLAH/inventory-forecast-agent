"""OpenTelemetry tracing for any OTLP backend: Phoenix, Langfuse, MLflow or Opik.

Instrumentation is the same for every backend; TRACE_BACKEND only picks the exporter's endpoint
and headers. Call setup_tracing() before the graph is built (the instrumentor patches LangChain's
callback manager, so graphs invoked afterwards are traced). Entry points load .env themselves.
"""

import base64
import os
from functools import cache

from openinference.instrumentation.langchain import LangChainInstrumentor
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor


def _exporter() -> OTLPSpanExporter:
    backend = os.getenv("TRACE_BACKEND", "phoenix")
    if backend == "phoenix":
        base = os.getenv("PHOENIX_COLLECTOR_ENDPOINT", "http://localhost:6006").rstrip("/")
        headers = {}
        if key := os.getenv("PHOENIX_API_KEY"):
            headers["authorization"] = f"Bearer {key}"
        return OTLPSpanExporter(endpoint=f"{base}/v1/traces", headers=headers)
    if backend == "langfuse":
        base = os.environ["LANGFUSE_BASE_URL"].rstrip("/")
        token = base64.b64encode(
            f"{os.environ['LANGFUSE_PUBLIC_KEY']}:{os.environ['LANGFUSE_SECRET_KEY']}".encode()
        ).decode()
        return OTLPSpanExporter(endpoint=f"{base}/api/public/otel/v1/traces",
                                headers={"Authorization": f"Basic {token}"})
    if backend == "mlflow":
        base = os.environ["MLFLOW_TRACKING_URI"].rstrip("/")
        headers = {}
        if experiment := os.getenv("MLFLOW_EXPERIMENT_ID"):
            headers["x-mlflow-experiment-id"] = experiment
        return OTLPSpanExporter(endpoint=f"{base}/v1/traces", headers=headers)
    if backend == "opik":
        # Local Opik serves its API under /api; Comet cloud is https://www.comet.com/opik/api.
        base = os.getenv("OPIK_URL_OVERRIDE", "http://localhost:5173/api").rstrip("/")
        headers = {"projectName": os.getenv("OPIK_PROJECT_NAME", "inventory-agent")}
        if key := os.getenv("OPIK_API_KEY"):
            headers["Authorization"] = key
        if workspace := os.getenv("OPIK_WORKSPACE"):
            headers["Comet-Workspace"] = workspace
        return OTLPSpanExporter(endpoint=f"{base}/v1/private/otel/v1/traces", headers=headers)
    raise ValueError(f"unknown TRACE_BACKEND: {backend!r}")


@cache
def setup_tracing() -> TracerProvider:
    """Instrument LangChain once and export its spans to TRACE_BACKEND (default phoenix).

    Spans are batched in the background; an unreachable backend drops them without affecting
    the agent. Call force_flush() on the returned provider before a CLI run exits.
    """
    provider = TracerProvider(resource=Resource.create({
        "service.name": os.getenv("SERVICE_NAME", "inventory-agent"),
        "openinference.project.name": os.getenv("PHOENIX_PROJECT_NAME", "inventory-agent"),
    }))
    provider.add_span_processor(BatchSpanProcessor(_exporter()))
    LangChainInstrumentor().instrument(tracer_provider=provider)
    return provider