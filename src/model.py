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
    """The model name the app asked for, from the JSON request body."""
    try:
        return json.loads(request.content).get("model")
    except (ValueError, AttributeError, httpx.RequestNotRead):
        return None


# Provider limit names as they appear in rate-limit messages.
_LIMITS = (("tokens per minute", "tokens per minute (TPM)"),
           ("requests per minute", "requests per minute (RPM)"),
           ("tokens per day", "tokens per day (TPD)"),
           ("requests per day", "requests per day (RPD)"))


def _log_rate_limit(response: httpx.Response) -> None:
    """Log which limit a 429 hit and, when the provider gives them, its numbers."""
    if response.status_code != 429:
        return
    model = _requested_model(response.request) or "model"
    try:
        message = json.loads(response.text)["error"]["message"]
    except (ValueError, KeyError, TypeError):
        message = response.text
    lowered = message.lower()
    limit = next((name for phrase, name in _LIMITS if phrase in lowered), None)
    if limit is None:
        logger.warning("rate limit: other limit | %s | %s",
                       " ".join(message.split())[:200], model)
        return
    usage = re.search(r"Limit (\d+), Used (\d+), Requested (\d+)", message)
    wait = re.search(r"try again in ([\dhm.]*\d+m?s)", message)  # 156ms, 2.1s, 1m26.4s
    numbers = f"used {usage[2]} of {usage[1]}, requested {usage[3]}" if usage else "no numbers"
    logger.warning("rate limit: %s | %s | retry in %s | %s", limit, numbers,
                   wait[1] if wait else "?", model)


def _log_rate_limit_sync(response: httpx.Response) -> None:
    if response.status_code == 429:
        response.read()  # The limit details are in the body.
    _log_rate_limit(response)


async def _log_rate_limit_async(response: httpx.Response) -> None:
    if response.status_code == 429:
        await response.aread()
    _log_rate_limit(response)


def create_model(settings: Settings) -> BaseChatModel:
    """Create a tool-capable model with bounded network calls."""

    if not settings.groq_api_key:
        raise ValueError("Set GROQ_API_KEY to a Groq API key.")
    return ChatGroq(
        model=settings.model,
        api_key=settings.groq_api_key,
        temperature=settings.temperature,
        timeout=settings.model_timeout_seconds,
        max_retries=settings.model_max_retries,
        http_client=httpx.Client(event_hooks={"response": [_log_rate_limit_sync]}),
        http_async_client=httpx.AsyncClient(event_hooks={"response": [_log_rate_limit_async]}),
    )


def create_translator_model(settings: Settings, default: BaseChatModel) -> BaseChatModel:
    """Reuse the business model, or another Groq model (AGENT_TRANSLATOR_MODEL)."""
    # Reasoning tokens count toward the output cap (3,072 by default); long proposals were cut off.
    translator_params = {"max_tokens": 16000, "reasoning_effort": "low"}
    if settings.translator_model:
        return create_model(
            settings.model_copy(update={"model": settings.translator_model})
        ).bind(**translator_params)
    return default.bind(**translator_params)
