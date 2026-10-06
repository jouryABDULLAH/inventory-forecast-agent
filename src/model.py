"""Provider-specific model construction lives at the application boundary."""

import json

import httpx
from langchain_core.language_models import BaseChatModel
from langchain_groq import ChatGroq

from src.config import Settings
from src.logs import get_logger

logger = get_logger(__name__)


def _requested_model(request: httpx.Request) -> str | None:
    """The model name the app asked the gateway for, from the JSON request body."""
    try:
        return json.loads(request.content).get("model")
    except (ValueError, AttributeError, httpx.RequestNotRead):
        return None


def _log_gateway_retries(response: httpx.Response) -> None:
    """Log calls the LiteLLM gateway retried or served with a fallback model, and rate limits."""
    headers = response.headers
    fallbacks = headers.get("x-litellm-attempted-fallbacks")
    served = headers.get("x-litellm-model-group")
    requested = _requested_model(response.request)
    if (fallbacks and fallbacks != "0") or (served and requested and served != requested):
        logger.warning("gateway fallback %s -> %s | attempted fallbacks %s", requested or "?",
                       served or "?", fallbacks or "?")
    retries = headers.get("x-litellm-attempted-retries")
    if retries and retries != "0":
        logger.warning("gateway retried %s/%s | %s %s %sms", retries,
                       headers.get("x-litellm-max-retries", "?"),
                       headers.get("x-litellm-model-group", "model"), response.status_code,
                       round(float(headers.get("x-litellm-response-duration-ms", 0))))
    if response.status_code == 429:
        logger.warning("gateway 429 rate limit | retries exhausted (%s)", retries or "unknown")


async def _log_gateway_retries_async(response: httpx.Response) -> None:
    _log_gateway_retries(response)


def _rewrite_groq_path(request: httpx.Request) -> None:
    if request.url.path == "/openai/v1/chat/completions":
        request.url = request.url.copy_with(path="/v1/chat/completions")


async def _rewrite_groq_path_async(request: httpx.Request) -> None:
    _rewrite_groq_path(request)


def create_model(settings: Settings) -> BaseChatModel:
    """Create a tool-capable model with bounded network calls."""

    if not settings.litellm_api_key:
        raise ValueError("Set LITELLM_API_KEY to a gateway credential.")
    return ChatGroq(
        model=settings.model,
        base_url=settings.litellm_base_url.rstrip("/"),
        api_key=settings.litellm_api_key,
        temperature=settings.temperature,
        timeout=settings.model_timeout_seconds,
        max_retries=settings.model_max_retries,
        http_client=httpx.Client(event_hooks={
            "request": [_rewrite_groq_path], "response": [_log_gateway_retries]}),
        http_async_client=httpx.AsyncClient(event_hooks={
            "request": [_rewrite_groq_path_async], "response": [_log_gateway_retries_async]}),
    )



def create_translator_model(settings: Settings, default: BaseChatModel) -> BaseChatModel:
    """Reuse the business model, or another model on the same gateway (AGENT_TRANSLATOR_MODEL)."""
    # Reasoning tokens count toward the output cap (3,072 by default); long proposals were cut off.
    translator_params = {"max_tokens": 16000, "reasoning_effort": "low"}
    if settings.translator_model:
        return create_model(
            settings.model_copy(update={"model": settings.translator_model})
        ).bind(**translator_params)
    return default.bind(**translator_params)


