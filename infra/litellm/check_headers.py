"""Send one small request through the LiteLLM gateway and print its x-litellm-* headers.

Shows whether the gateway accepts the app's model name and how it retried, e.g.
x-litellm-attempted-retries and x-litellm-max-retries. Reads the same settings as the app.

Run from the repository root:
    python infra/litellm/check_headers.py
"""

import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # The repository root, for src.
from src.config import Settings  # noqa: E402

settings = Settings()
if not settings.litellm_api_key:
    raise SystemExit("Set LITELLM_API_KEY first.")

# The app's model name as configured, then with the groq/ prefix the wildcard route expects.
for model in dict.fromkeys((settings.model, "groq/" + settings.model.removeprefix("groq/"))):
    response = httpx.post(
        settings.litellm_base_url.rstrip("/") + "/v1/chat/completions",
        timeout=60,
        headers={"Authorization": f"Bearer {settings.litellm_api_key.get_secret_value()}"},
        json={
            "model": model,
            "max_tokens": 20,
            # A unique message, so the gateway's response cache cannot answer instead.
            "messages": [{"role": "user", "content": f"Say OK. ({time.time()})"}],
        },
    )
    print(f"model={model!r} status={response.status_code}")
    if response.status_code != 200:
        print("  body:", response.text[:300])
    for name, value in sorted(response.headers.items()):
        if name.lower().startswith("x-litellm"):
            print(f"  {name}: {value}")
