"""Inject malformed JSON and a schema violation; observe gateway validation."""
from common import run

schema = {"type": "json_schema", "json_schema": {
    "name": "answer", "strict": True,
    "schema": {"type": "object", "properties": {"answer": {"type": "string"}},
               "required": ["answer"], "additionalProperties": False},
}}
for mode in ("invalid_json", "invalid_schema"):
    print("\nTesting", mode)
    response, attempts = run(mode, response_format=schema)
    assert attempts["primary"] > 0, "The request did not reach the injected response."
    assert response.status_code >= 400, "Gateway returned invalid output without rejecting it."
    assert "JSONSchemaValidationError" in response.text, (
        "An unrelated error occurred; this does not prove schema validation."
    )
    print("PASS: gateway rejected invalid output; attempt counts show whether it retried.")
