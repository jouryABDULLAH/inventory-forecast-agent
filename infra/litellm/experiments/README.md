# Small LiteLLM experiments

All scripts read `AGENT_MODEL` from the project-root `.env` and require
`groq/openai/gpt-oss-120b`. Both fallback routes use this same model.
The scripts use HTTP directly so there are no client SDK retries or ChatGroq URL hooks.

## Setup once

Keep your existing gateway running on port 4000, with caching disabled.
Use the existing Python virtual environment. From the **project root**:

```powershell
python infra/litellm/experiments/prepare.py
docker compose --env-file .env -f infra/litellm/experiments/compose.yaml up -d
```

Wait until `http://localhost:4001/health/liveliness` responds successfully.
No new Python packages are needed beyond the project's existing dependencies.
Port 4001 is a separate test gateway; your current gateway config is unchanged.
Re-run prepare and recreate this test gateway if you change `AGENT_MODEL`.

The shared helper starts and stops a tiny failure injector on port 4010 automatically.
Run experiments one at a time. Docker Desktop must be able to reach
`host.docker.internal:4010` (allow local Python through Windows Firewall if prompted).

```text
script -> test LiteLLM :4001 -> failure injector :4010
                                  -> existing LiteLLM :4000 -> Groq GPT-OSS 120B
```

Failures are simulated. Successful attempts in 2 and 3 call the real model and consume tokens.
The `openai/` prefix in the generated config selects the compatible HTTP adapter for the
injector; it does not select an OpenAI-hosted model. The helper forwards the root
`AGENT_MODEL` to your real gateway. No API keys are written to the generated config.

## Run

```powershell
python infra/litellm/experiments/02_retry.py
python infra/litellm/experiments/03_fallback.py
python infra/litellm/experiments/04_rate_limit.py
python infra/litellm/experiments/05_all_fail.py
python infra/litellm/experiments/06_json_validation.py
```

| Script | Expected observation |
|---|---|
| 02 | Upstream 429, 429, then 200; three primary attempts. |
| 03 | Primary 503s, then backup 200. Backup is the same model on a different test route. |
| 04 | First request 200, second request 429 from the key's limit. |
| 05 | Both routes fail; a final error arrives within the client's 120-second timeout. |
| 06 | Malformed JSON and a wrong field type are rejected; printed attempts reveal retry behavior. |

Each script prints results and checks its expectation. An assertion failure is a failed
experiment, not evidence that recovery worked. Keep the attempt counts and elapsed time
for your demo. Upstream failures at the real gateway can also make 2 or 3 fail.

This setup tests LiteLLM's gateway behavior, not full agent completion. It does not prove
that a different provider is available during a real Groq outage: both routes use Groq.
JSON validation detects output problems; it does not guarantee repair or replace Python
business validators. Experiment 6 intentionally keeps returning invalid output.

## Extra setup for experiment 4 only

In your existing gateway dashboard (port 4000), create a **fresh virtual key**:

- Allowed model: `groq/openai/gpt-oss-120b` (the same as `AGENT_MODEL`).
- RPM / requests per minute: **1**.
- Leave TPM unset so it does not interfere.

Add this to the project-root `.env`:

```dotenv
LITELLM_RATE_LIMIT_KEY=<the new virtual key>
```

Use this key only for experiment 4, not your master key. The first call reaches the real
model; the second should be rejected. If the first call takes over a minute or the rate
window rolls over between calls, repeat with a fresh key. To observe recovery, wait for
the limit to reset and run again. If both calls return 200, verify the saved RPM limit.

## Stop the test gateway

```powershell
docker compose --env-file .env -f infra/litellm/experiments/compose.yaml down
```

The existing gateway stays running. The shared helper keeps retry/fallback logic out of
the calling scripts: LiteLLM performs it. The test gateway uses two retries, one fallback,
no caching, and no cooldowns so independent experiments are reproducible.

## Official references

- [Retries and router settings](https://docs.litellm.ai/docs/routing)
- [Fallbacks](https://docs.litellm.ai/docs/proxy/reliability)
- [Virtual-key rate limits](https://docs.litellm.ai/docs/proxy/users)
- [JSON Schema validation](https://docs.litellm.ai/docs/completion/json_mode)

## Verified locally

- 02: two injected 429s, then real GPT-OSS success (3 attempts).
- 03: three primary 503s, then real GPT-OSS success on backup (1 attempt).
- 05: three attempts on each route, then final HTTP 503.
- 06: both malformed JSON and wrong field type retried 3 times, then HTTP 500
  with `JSONSchemaValidationError`.
- 04: not run against a limited key; create the RPM=1 virtual key described above.

The test gateway was stopped after verification. Use the setup commands to start it again.
