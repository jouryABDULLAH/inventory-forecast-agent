"""The graph agents' system prompts, from the constants in src/prompts or from Phoenix's registry.

PROMPT_SOURCE=file (the default) uses the constants. PROMPT_SOURCE=phoenix pulls the prompt
inventory-<name> at the version tagged PROMPT_TAG_<NAME>, else PROMPT_TAG, else "production";
PROMPT_VERSION_<NAME> pins an exact version ID instead. If Phoenix cannot be reached, the constant
is used. Each prompt is pulled once per process.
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

PROMPTS = {
    "analysis": ANALYSIS_PROMPT,
    "chatting": CHATTING_PROMPT,
    "email": EMAILING_PROMPT,
    "decompose": DECOMPOSE_PROMPT,
    "compare": COMPARE_PROMPT,
    "route": ROUTE_PROMPT,
}


@functools.cache
def _pull(name: str, tag: str, version_id: str | None):
    client = Client()
    if version_id:
        return client.prompts.get(prompt_version_id=version_id)
    return client.prompts.get(prompt_identifier=f"inventory-{name}", tag=tag)


def prompt_tag(name: str) -> str:
    return os.getenv(f"PROMPT_TAG_{name.upper()}", os.getenv("PROMPT_TAG", "production"))


def get_prompt(name: str) -> tuple[str, str | None]:
    """The system prompt text and its Phoenix version ID (None for the constant)."""
    if os.getenv("PROMPT_SOURCE", "file") != "phoenix":
        return PROMPTS[name], None
    try:
        version = _pull(name, prompt_tag(name), os.getenv(f"PROMPT_VERSION_{name.upper()}"))
    except Exception as exc:
        logger.warning("Phoenix prompt inventory-%s unavailable (%s); using the constant", name, exc)
        return PROMPTS[name], None
    messages = version.format(sdk="openai")["messages"]
    return next(m["content"] for m in messages if m["role"] == "system"), version.id


def prompt_versions() -> dict[str, str | None]:
    """Every prompt's Phoenix version ID, for experiment and trace metadata."""
    return {f"{name}_prompt_version_id": get_prompt(name)[1] for name in PROMPTS}
