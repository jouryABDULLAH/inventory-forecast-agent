"""Use a fresh virtual key with RPM=1 on your EXISTING gateway."""
import os

from common import GATEWAY, request

key = os.getenv("LITELLM_RATE_LIMIT_KEY")
if not key:
    raise SystemExit("Create a virtual key with RPM=1; add LITELLM_RATE_LIMIT_KEY to root .env.")
responses = []
for number in (1, 2):
    response = request(GATEWAY, key=key)
    responses.append(response)
    print(f"Request {number}: HTTP {response.status_code}")
    if not response.is_success:
        print(response.text[:500])
assert responses[0].is_success and responses[1].status_code == 429, (
    "Expected 200 then 429. Use a fresh key or wait for its rate-limit window to reset."
)
print("PASS: LiteLLM enforced the virtual key's RPM limit.")
