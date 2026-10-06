"""Two upstream 429s, then a real GPT-OSS response. LiteLLM does the retries."""
from common import run

response, attempts = run("retry")
assert response.is_success and attempts["primary"] == 3, "Expected 429, 429, then success."
print("PASS: LiteLLM recovered without a retry loop in the calling code.")
