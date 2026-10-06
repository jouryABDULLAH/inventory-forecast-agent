"""Both deployment routes fail; LiteLLM must eventually return an error."""
from common import BACKUP, run

response, attempts = run("fail", fallbacks=[BACKUP])
assert response.status_code == 503
assert attempts["primary"] == attempts["backup"] == 3, "Expected bounded attempts: 3 per route."
print("PASS: LiteLLM tried both routes and surfaced failure. The app must handle this.")
