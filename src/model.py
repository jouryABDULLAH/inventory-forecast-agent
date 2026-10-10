"""Provider-specific model construction lives at the application boundary."""

import json
import re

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
        _log_rate_limit(response, headers.get("x-litellm-model-group") or requested or "model")


# Provider limit names as they appear in rate-limit messages.
_LIMITS = (("tokens per minute", "tokens per minute (TPM)"),
           ("requests per minute", "requests per minute (RPM)"),
           ("tokens per day", "tokens per day (TPD)"),
           ("requests per day", "requests per day (RPD)"))


def _log_rate_limit(response: httpx.Response, model: str) -> None:
    """Log which limit a 429 hit and, when the provider gives them, its numbers."""
    try:
        message = json.loads(response.text)["error"]["message"]
    except (ValueError, KeyError, TypeError):
        message = response.text
    lowered = message.lower()
    limit = next((name for phrase, name in _LIMITS if phrase in lowered), None)
    if limit is None:
        # Not a provider limit, e.g. a per-key limit set on the gateway.
        logger.warning("rate limit: gateway or other limit | %s | %s",
                       " ".join(message.split())[:200], model)
        return
    usage = re.search(r"Limit (\d+), Used (\d+), Requested (\d+)", message)
    wait = re.search(r"try again in ([\dhm.]*\d+m?s)", message)  # 156ms, 2.1s, 1m26.4s
    numbers = f"used {usage[2]} of {usage[1]}, requested {usage[3]}" if usage else "no numbers"
    logger.warning("rate limit: %s | %s | retry in %s | %s", limit, numbers,
                   wait[1] if wait else "?", model)


def _log_gateway_retries_sync(response: httpx.Response) -> None:
    if response.status_code == 429:
        response.read()  # The limit details are in the body.
    _log_gateway_retries(response)


async def _log_gateway_retries_async(response: httpx.Response) -> None:
    if response.status_code == 429:
        await response.aread()
    _log_gateway_retries(response)


# def _rewrite_groq_path(request: httpx.Request) -> None:
#     """ChatGroq calls <base>/openai/v1/chat/completions; LiteLLM serves <base>/v1/chat/completions.

#     Any base path prefix (e.g. a gateway deployed under /litellm) is kept.
#     """
#     groq_suffix = "/openai/v1/chat/completions"
#     if request.url.path.endswith(groq_suffix):
#         prefix = request.url.path.removesuffix(groq_suffix)
#         request.url = request.url.copy_with(path=prefix + "/v1/chat/completions")


# async def _rewrite_groq_path_async(request: httpx.Request) -> None:
#     _rewrite_groq_path(request)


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
            # "request": [_rewrite_groq_path],
            "response": [_log_gateway_retries_sync]}),
        http_async_client=httpx.AsyncClient(event_hooks={
            # "request": [_rewrite_groq_path_async], 
            "response": [_log_gateway_retries_async]}),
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


