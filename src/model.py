"""Provider-specific model construction lives at the application boundary."""

from langchain_core.language_models import BaseChatModel
from langchain_groq import ChatGroq

from src.config import Settings


def create_model(settings: Settings) -> BaseChatModel:
    """Create a tool-capable model with bounded network calls."""

    return ChatGroq(
        model=settings.model,
        temperature=settings.temperature,
        timeout=settings.model_timeout_seconds,
        max_retries=settings.model_max_retries,
    )
