"""Shared setup and a tiny failure injector. No application-side retries."""
import json
import os
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[3]
load_dotenv(ROOT / ".env")
MODEL = os.environ["AGENT_MODEL"]
KEY = os.environ["LITELLM_API_KEY"]
GATEWAY = os.getenv("LITELLM_BASE_URL", "http://localhost:4000").rstrip("/")
TEST_GATEWAY = "http://localhost:4001"
BACKUP = "experiment-backup"
if MODEL != "groq/openai/gpt-oss-120b":
    raise ValueError("These experiments require AGENT_MODEL=groq/openai/gpt-oss-120b")


def request(base_url, key=KEY, **extra):
    return httpx.post(
        base_url + "/v1/chat/completions",
        headers={"Authorization": "Bearer " + key},
        json={"model": MODEL, "messages": [{"role": "user", "content": "Say hello briefly."}],
              "max_tokens": 1024, **extra},
        timeout=120,
    )


def run(mode, **extra):
    """Inject upstream failures; successful attempts reach the real GPT-OSS model."""
    attempts = Counter()
    started = time.monotonic()

    class Upstream(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            route = self.path.split("/")[1]  # primary or backup
            attempts[route] += 1
            code = 200
            if mode == "retry" and attempts[route] <= 2:
                code = 429
            elif mode == "fail" or (mode == "fallback" and route == "primary"):
                code = 503
            if code != 200:
                data = {"error": {"message": "Injected experiment failure",
                                  "type": "rate_limit_error" if code == 429 else "server_error",
                                  "code": str(code)}}
            elif mode.startswith("invalid"):
                content = "not JSON" if mode == "invalid_json" else '{"answer": 123}'
                data = {"id": "injected", "object": "chat.completion", "created": 0,
                        "model": MODEL, "choices": [{"index": 0, "finish_reason": "stop",
                        "message": {"role": "assistant", "content": content}}],
                        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}
            else:
                # Forward to your existing gateway. No different model is used by the backup.
                fields = {k: body[k] for k in ("messages", "max_tokens", "response_format")
                          if k in body}
                try:
                    response = request(GATEWAY, **fields)
                    code, data = response.status_code, response.json()
                except (httpx.HTTPError, ValueError) as exc:
                    code, data = 502, {"error": {"message": type(exc).__name__}}
            print(f"{time.monotonic() - started:.1f}s {route} "
                  f"attempt {attempts[route]} -> {code}", flush=True)
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            if code == 429:
                self.send_header("Retry-After", "1")
            self.end_headers()
            self.wfile.write(json.dumps(data).encode())

    # Docker Desktop reaches this listener through host.docker.internal.
    with ThreadingHTTPServer(("0.0.0.0", 4010), Upstream) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            response = request(TEST_GATEWAY, **extra)
        finally:
            server.shutdown()
            thread.join()
    print(f"Final HTTP {response.status_code}; {time.monotonic() - started:.1f}s; {dict(attempts)}")
    if response.is_success:
        print(response.json()["choices"][0]["message"]["content"])
    else:
        print(response.text[:800])
    return response, attempts
