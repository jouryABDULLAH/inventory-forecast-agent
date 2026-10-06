"""Generate a test-gateway config using AGENT_MODEL. No secrets are written."""
import json
from pathlib import Path

from common import BACKUP, MODEL

config = {
    "model_list": [
        {"model_name": name, "litellm_params": {
            "model": "openai/" + MODEL,
            "api_base": f"http://host.docker.internal:4010/{route}/v1",
            "api_key": "experiment-placeholder",
        }} for name, route in [(MODEL, "primary"), (BACKUP, "backup")]
    ],
    "litellm_settings": {"cache": False, "enable_json_schema_validation": True},
    "router_settings": {
        "num_retries": 2, "retry_after": 1, "timeout": 90,
        "disable_cooldowns": True, "max_fallbacks": 1,
    },
}
path = Path(__file__).with_name("config.generated.json")
path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
print(f"Prepared {path.name} for {MODEL}. Start the test gateway next (see README).")
