"""The built-in "replay" task: grade responses the agent already gave, without running it.

    [tool.evalkit.suites.<name>]
    task = "replay"

For each case it returns, in this order: the case's own "output" (a response stored in the case,
e.g. exported from logs); else the response in its Phoenix trace ("trace_id" and "project", as
add-case writes them): {"answer", "tools"} read the same way add-case reads a trace (or with
[tool.evalkit] from_trace); for a session case ("trace_ids"), one such output per turn. A run of
a replay suite records "replay" in its manifest, so failure extraction reads the original
traces' spans for error analysis instead of the replay's own trace.
"""

from phoenix.client import Client

from evalkit.cases import default_case, project_name
from evalkit.run import config, resolve


def traced_output(client: Client, project: str, trace_id: str) -> dict:
    spans = client.spans.get_spans(project_identifier=project, trace_ids=[trace_id], limit=10_000)
    ids = {span["context"]["span_id"] for span in spans}
    roots = [span for span in spans if span.get("parent_id") not in ids]
    if not roots:
        raise ValueError(f"trace {trace_id} is not in the Phoenix project {project!r}")
    settings = config()
    convert = resolve(settings["from_trace"]) if settings.get("from_trace") else default_case
    return convert(min(roots, key=lambda span: span["start_time"]), spans)["expected"]


def task(input: dict, metadata: dict) -> dict:
    if isinstance(metadata.get("output"), dict):
        return metadata["output"]
    project = project_name(metadata.get("project"))
    client = Client()
    if metadata.get("trace_ids"):
        return {"turns": [traced_output(client, project, trace_id)
                          for trace_id in metadata["trace_ids"]]}
    if metadata.get("trace_id"):
        return traced_output(client, project, metadata["trace_id"])
    raise ValueError(f"case {metadata.get('id')!r} has nothing to replay: give it an \"output\" "
                     f"or a \"trace_id\"")
