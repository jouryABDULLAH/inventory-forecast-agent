"""The LLM evalkit calls: [tool.evalkit] model on Groq, with GROQ_API_KEY.

Error analysis and entry detection ask it for JSON with ask(); the built-in judges use model()
and api_key() through Phoenix's judge wrapper. The Groq SDK is not traced, so these calls stay
out of the agent's traces in Phoenix.
"""

import json
import os
import time
from functools import cache

from groq import APIStatusError, Groq, RateLimitError

from evalkit.run import config

ATTEMPTS = 5
DEFAULT_MODEL = "openai/gpt-oss-120b"


@cache
def model() -> str:
    """[tool.evalkit] model, or DEFAULT_MODEL with a note saying where to change it."""
    if "model" not in config():
        print(f"evalkit's LLM: using the default model {DEFAULT_MODEL}; "
              f"set [tool.evalkit] model in pyproject.toml to change it")
    return config().get("model", DEFAULT_MODEL)


def api_key(purpose: str) -> str:
    """GROQ_API_KEY, or a clear error naming what needed it."""
    key = os.environ.get("GROQ_API_KEY")
    if not key:
        raise ValueError(f"{purpose} runs on Groq: set GROQ_API_KEY (e.g. in .env)")
    return key


def ask(prompt: str, content: dict, schema: dict, purpose: str = "evalkit's LLM") -> dict:
    """One JSON answer that follows the schema; rate limits and server errors are retried."""
    client = Groq(api_key=api_key(purpose))
    for attempt in range(ATTEMPTS):
        try:
            response = client.chat.completions.create(
                model=model(),
                messages=[{"role": "system", "content": prompt},
                          {"role": "user", "content": json.dumps(content, ensure_ascii=False)}],
                response_format={"type": "json_schema", "json_schema": {
                    "name": "result", "schema": schema, "strict": True}})
            return json.loads(response.choices[0].message.content)
        except APIStatusError as error:
            if attempt == ATTEMPTS - 1:
                raise
            time.sleep(60 if isinstance(error, RateLimitError) else 5)
