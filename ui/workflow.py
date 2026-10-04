"""Trace metadata from LangGraph task events: what each node did and the state it wrote.

Values are compacted for display. Email content, raw tool outputs and result history
are never forwarded; the email preview panel already shows the draft.
"""

# Display order for the state snapshot.
STATE_KEYS = (
    "phase", "plan_id", "task", "instructions", "instruction_routes", "instruction_idx",
    "next_step", "specialist_instruction", "step_results", "comparison_issues",
    "blocked_plan", "pending_email", "email_continuation", "response_language",
    "email_language", "latest_user_message",
)


def _shorten(text, limit=160):
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _display(key, value):
    """A string or list of strings for one state value."""
    if value is None or value == [] or value == {}:
        return "none"
    if key == "task":
        recipient = value.get("recipient_email") or "(no recipient yet)"
        email = f" · email → {recipient}" if value.get("email_requested") else ""
        return _shorten(value.get("request", "")) + email
    if key == "instructions":
        return [f"{step['id']}{' ← ' + ', '.join(step['depends_on']) if step['depends_on'] else ''}"
                f" · {_shorten(step['instruction'], 120)}" for step in value]
    if key == "instruction_routes":
        return " · ".join(value)
    if key == "step_results":
        return [f"{step_id} · {result.get('status')}" for step_id, result in value.items()]
    if key == "comparison_issues":
        return [_shorten(issue, 240) for issue in value]
    if key == "blocked_plan":
        return f"{value['plan_id']} at {value['step_id']} · {_shorten(value.get('question', ''))}"
    if key == "pending_email":
        return (f"{value['id']} v{value['version']} · {value['status']}"
                f" · → {value['recipient_email']}")
    if key == "email_continuation":
        return f"waiting · {value.get('plan_id')} resumes after the email is sent"
    return _shorten(value)


def state_view(values: dict, complete: bool = False) -> dict:
    """Compact display of tracked state keys, in display order.

    By default only keys present in values (what a node wrote); complete=True lists every
    tracked key, with "none" for unset ones, for the snapshot after a turn.
    """
    return {key: _display(key, values.get(key)) for key in STATE_KEYS
            if complete or key in values}


def _messages(update):
    return [_shorten(getattr(m, "text", m), 220) for m in update.get("messages") or []
            if getattr(m, "type", None) == "ai"]


def _summary(node: str, update: dict) -> tuple[str, list[list[str]]]:
    """A one-line headline and label/value facts for one finished node visit."""
    facts = []
    replies = _messages(update)
    if node == "chatting":
        task = update.get("task")
        if update.get("phase") == "working" and task:
            headline = "New plan · " + _shorten(task.get("request", ""), 90)
            facts.append(["Plan", update.get("plan_id") or ""])
        elif update.get("phase") == "resume":
            action = update.get("email_action")
            headline = (f"Saved email · {action['action']}" if action
                        else f"Resume {update.get('plan_id')}")
        else:
            headline = "Reply · " + (replies[-1] if replies else "")
        if update.get("response_language"):
            facts.append(["Languages", f"reply {update['response_language']}"
                                       f" · email {update.get('email_language')}"])
    elif node == "decompose":
        steps = update.get("instructions") or []
        headline = f"{len(steps)} step{'s' if len(steps) != 1 else ''}"
        facts += [[step["id"], _shorten(step["instruction"], 200)] for step in steps]
    elif node == "compare":
        issues = update.get("comparison_issues") or []
        headline = f"{len(issues)} issue(s) → rebuild" if issues else "Accepted"
        facts += [["Issue", _shorten(issue, 240)] for issue in issues]
    elif node == "route":
        target = update.get("next_step") or "end"
        instruction = update.get("specialist_instruction")
        headline = f"→ {target}" + (f" · {_shorten(instruction, 90)}" if instruction else "")
        if update.get("blocked_plan"):
            facts.append(["Blocked", _display("blocked_plan", update["blocked_plan"])])
    else:
        record = update.get(node + "_result") or {}
        headline = f"{record.get('status', 'done')}"
        tools = record.get("tool_results") or []
        if tools:
            facts.append(["Tools", " · ".join(f"{t['tool_name']} {t['status']}" for t in tools)])
        outcome = record.get("email_outcome")
        if outcome:
            facts.append(["Email", f"{outcome.get('status')} → {outcome.get('recipient_email') or '—'}"])
            headline += f" · email {outcome.get('status')}"
        if record.get("question"):
            facts.append(["Question", _shorten(record["question"], 240)])
        summary = record.get("summary")
        if summary:
            facts.append(["Summary", _shorten(summary, 240)])
    if replies and node != "chatting":
        facts.append(["Shown", replies[-1]])
    return _shorten(headline, 120), facts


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
    if event["status"] == "paused":
        # A paused node has not finished; it writes its state after the decision.
        event["headline"], event["facts"], event["changes"] = "Waiting for approval", [], {}
    elif isinstance(result, dict):
        event["headline"], event["facts"] = _summary(chunk["name"], result)
        event["changes"] = state_view(result)
    elif event["status"] == "failed":
        # Error text can carry private details; it stays in the server logs.
        event["headline"], event["facts"], event["changes"] = "Failed", [], {}
    else:
        event["headline"], event["facts"], event["changes"] = event["status"], [], {}
    return event
