"""Public progress metadata from LangGraph task events (never prompts or state)."""


def task_event(chunk: dict) -> dict:
    event = {"id": chunk["id"], "node": chunk["name"], "status": "running"}
    if "triggers" in chunk:
        return event
    event["status"] = ("paused" if chunk.get("interrupts") else
                       "failed" if chunk.get("error") else "finished")
    result = chunk.get("result")
    if isinstance(result, dict) and event["status"] == "finished":
        specialist = result.get(chunk["name"] + "_result")
        if isinstance(specialist, dict):
            status = specialist.get("status")
            if status in ("needs_input", "failed"):
                event["status"] = status
    return event
