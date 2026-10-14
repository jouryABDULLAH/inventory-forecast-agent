"""The graph agents' system prompts, from the constants in src/prompts or from Phoenix's registry.

PROMPT_SOURCE=file (the default) uses the constants. PROMPT_SOURCE=phoenix pulls the prompt
inventory-<name> at the version tagged "production", or at the tag set in TAGS for this process
(an experiment's --prompt <name>=<tag>). If Phoenix cannot be reached, the constant is used.
Each prompt is pulled once per process.
"""

import functools
import logging
import os

from phoenix.client import Client

from src.prompts.analysis_prompt import ANALYSIS_PROMPT
from src.prompts.chatting_prompt import CHATTING_PROMPT
from src.prompts.email_prompt import EMAILING_PROMPT
from src.prompts.planning import COMPARE_PROMPT, DECOMPOSE_PROMPT, ROUTE_PROMPT

logger = logging.getLogger(__name__)

TAGS: dict[str, str] = {}

PROMPTS = {
    "analysis": ANALYSIS_PROMPT,
    "chatting": CHATTING_PROMPT,
    "email": EMAILING_PROMPT,
    "decompose": DECOMPOSE_PROMPT,
    "compare": COMPARE_PROMPT,
    "route": ROUTE_PROMPT,
}


@functools.cache
def _pull(name: str, tag: str):
    return Client().prompts.get(prompt_identifier=f"inventory-{name}", tag=tag)


def prompt_tag(name: str) -> str:
    return TAGS.get(name, "production")


def get_prompt(name: str) -> tuple[str, str | None]:
    """The system prompt text and its Phoenix version ID (None for the constant)."""
    if os.getenv("PROMPT_SOURCE", "file") != "phoenix":
        return PROMPTS[name], None
    try:
        version = _pull(name, prompt_tag(name))
    except Exception as exc:
        logger.warning("Phoenix prompt inventory-%s unavailable (%s); using the constant", name, exc)
        return PROMPTS[name], None
    messages = version.format(sdk="openai")["messages"]
    return next(m["content"] for m in messages if m["role"] == "system"), version.id


def prompt_versions() -> dict[str, str | None]:
    """Every prompt's Phoenix version ID, for experiment and trace metadata."""
    return {f"{name}_prompt_version_id": get_prompt(name)[1] for name in PROMPTS}
