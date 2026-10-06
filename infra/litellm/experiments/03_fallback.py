"""Primary fails; backup uses the SAME GPT-OSS 120B model."""
from common import BACKUP, run

response, attempts = run("fallback", fallbacks=[BACKUP])
assert response.is_success and attempts["primary"] > 0 and attempts["backup"] > 0
print("PASS: LiteLLM switched deployment routes and returned a real GPT-OSS answer.")
