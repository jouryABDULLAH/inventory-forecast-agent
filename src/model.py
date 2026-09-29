"""Provider-specific model construction lives at the application boundary."""

from langchain_core.language_models import BaseChatModel
from langchain_groq import ChatGroq

from src.config import Settings


def create_translator_model(settings: Settings, default: BaseChatModel) -> BaseChatModel:
    """Reuse the model by default, or select an independent compatible provider."""
    if settings.translator_base_url:
        from langchain_openai import ChatOpenAI

        if not settings.translator_model or not settings.translator_api_key:
            raise ValueError("Translator endpoint requires translator_model and translator_api_key.")
        return ChatOpenAI(
            model=settings.translator_model, base_url=settings.translator_base_url,
            api_key=settings.translator_api_key, temperature=0,
            timeout=settings.model_timeout_seconds, max_retries=settings.model_max_retries,
        )
    # Reasoning tokens count toward the output cap (3,072 by default); long proposals were cut off.
    translator_params = {"max_tokens": 16000, "reasoning_effort": "low"}
    if settings.translator_model:
        return create_model(
            settings.model_copy(update={"model": settings.translator_model})
        ).bind(**translator_params)
    return default.bind(**translator_params)


def create_model(settings: Settings) -> BaseChatModel:
    """Create a tool-capable model with bounded network calls."""

    return ChatGroq(
        model=settings.model,
        temperature=settings.temperature,
        timeout=settings.model_timeout_seconds,
        max_retries=settings.model_max_retries,
    )
