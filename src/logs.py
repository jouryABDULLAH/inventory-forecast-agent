"""One-line workflow logging shared by every entry point.

Call configure_logging() once at startup; modules only call get_logger(__name__)
and the helpers below. Prompts, tool outputs, and full replies are never logged.
"""

import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

_PACKAGE_LOGGER = "src"
# The Groq SDK logs each 429/5xx retry ("Retrying request to … in N seconds") at INFO here.
PROVIDER_RETRY_LOGGER = "groq._base_client"

# `%(name)s`, not `%(module)s`: a line must say which layer emitted it, and
# `module` truncates `src.agents.translation` to `translation`.
_LOG_FORMAT = "%(asctime)s | %(levelname)s | %(name)s | %(message)s"
_DATE_FORMAT = "%H:%M:%S"
_MAX_BYTES = 10 * 1024 * 1024
_BACKUP_COUNT = 5

# Env var an operator can set without editing the application that configures logging.
_LEVEL_ENV_VAR = "AGENT_LOG_LEVEL"
_FILE_ENV_VAR = "AGENT_LOG_FILE"

# How many characters of one quoted value a line may carry: enough to recognise a
# request or question, short enough to keep every event on one line.
_PREVIEW_CHARS = 40

_configured = False


def preview(value: object, limit: int = _PREVIEW_CHARS) -> str:
    """Quote one value for a log line, shortened and on a single line."""
    text = " ".join(str(value or "").split())
    return f'"{_shorten(text, limit)}"'


def _shorten(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def short_id(value: object, keep: int = 8) -> str:
    """Shorten an identifier or email address so it stays recognisable."""
    text = str(value or "")
    if "@" in text:
        name, _, domain = text.partition("@")
        return f"{_shorten(name, keep)}@{domain.split('.')[0]}…"
    return _shorten(text, keep + 1)


def get_logger(name: str) -> logging.Logger:
    """Logger under the package namespace, so the whole package filters as one."""
    return logging.getLogger(name)


def _level_from_environment() -> int:
    level = os.getenv(_LEVEL_ENV_VAR, "INFO").upper()
    return getattr(logging, level, logging.INFO) if level.isalpha() else logging.INFO


def _utf8_console_stream():
    """Arabic log lines must not raise or mojibake on a cp1252 console."""
    stream = sys.stderr
    if hasattr(stream, "reconfigure"):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            pass
    return stream


def configure_logging(*, level: int | None = None) -> None:
    """Install the package's console handler, and a rotating file when requested."""
    global _configured
    if _configured:
        return
    logger = logging.getLogger(_PACKAGE_LOGGER)
    logger.setLevel(level if level is not None else _level_from_environment())
    formatter = logging.Formatter(_LOG_FORMAT, datefmt=_DATE_FORMAT)

    console = logging.StreamHandler(_utf8_console_stream())
    console.setFormatter(formatter)
    logger.addHandler(console)

    path = os.getenv(_FILE_ENV_VAR)
    if path:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        rotating = RotatingFileHandler(
            path, maxBytes=_MAX_BYTES, backupCount=_BACKUP_COUNT, encoding="utf-8"
        )
        rotating.setFormatter(formatter)
        logger.addHandler(rotating)

    logger.propagate = False  # The root handler would print every line twice.

    retries = logging.getLogger(PROVIDER_RETRY_LOGGER)
    retries.setLevel(logging.INFO)
    for handler in logger.handlers:
        retries.addHandler(handler)
    retries.propagate = False
    _configured = True
