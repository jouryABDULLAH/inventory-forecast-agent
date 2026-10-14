"""Reviewed instruction decomposition with sequential specialist execution."""

import json
import re
import time
from collections.abc import Sequence
from uuid import uuid4

from groq import BadRequestError
from langchain.agents.structured_output import StructuredOutputValidationError
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.errors import GraphBubbleUp
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from src.agents.analysis import analysis_agent
from src.agents.chatting import chat_agent
from src.agents.email import email_agent
from langchain.agents import create_agent
from src.schemas.planning import Instructions, InstructionReview, InstructionRoutes
from src.prompts.registry import get_prompt
from src.config import Settings
from src.model import create_model, create_translator_model
from src.agents.translation import Translator, _protected
from src.logs import get_logger, preview, short_id
from src.schemas.chatting import ChatDecision, ChatReply
from src.schemas.specialist import SpecialistReport, SpecialistResult, ToolResult
from src.state import WorkflowState
from src.tools.email import send_saved_email

logger = get_logger(__name__)


def _node(name):
    """Log one start/finish pair per node visit, with its duration."""
    def decorate(function):
        def run(state, config):
            logger.info("%s start", name)
            started = time.monotonic()
            try:
                update = function(state, config)
            except GraphBubbleUp:
                # An approval pause or resume signal, not a failure; the tool logs the pause.
                logger.info("%s paused %.1fs", name, time.monotonic() - started)
                raise
            except Exception as exc:
                logger.error("%s failed %.1fs | %s: %s", name, time.monotonic() - started,
                             type(exc).__name__, _shorten_error(exc))
                raise
            logger.info("%s finish %.1fs", name, time.monotonic() - started)
            return update
        return run
    return decorate


def _log_issues(blocking: list[str], advisory: list[str]) -> None:
    """List every comparison issue in full, one per line."""
    for issue in blocking:
        logger.warning("  blocking | %s", issue)
    for issue in advisory:
        logger.warning("  advisory | %s", issue)


def _shorten_error(exc: Exception) -> str:
    """Short reason plus provider error code, when the provider supplied one."""
    body = getattr(exc, "body", None)
    error = body.get("error", body) if isinstance(body, dict) else {}
    code = error.get("code") if isinstance(error, dict) else None
    return f"{code} {preview(exc, 60)}" if code else preview(exc, 60)

def _compact(record: dict | None) -> dict | None:
    """Copy a result without raw tool outputs, adding facts verified from those outputs."""
    if not record:
        return record
    verified = {}
    for result in record.get("tool_results", []):
        output = result["output"] if isinstance(result["output"], dict) else {}
        succeeded = result["status"] == "success"
        proposal_id = output.get("proposal_id")
        if result["tool_name"] == "propose_purchase_request" and succeeded and proposal_id:
            verified.setdefault("saved_proposal_ids", []).append(proposal_id)
        elif result["tool_name"] == "draft_email" and succeeded and output.get("status") == "draft":
            verified["email_draft"] = {key: output["draft"][key] for key in
                                       ("id", "version", "status", "recipient_email", "subject",
                                        "cc_email") if key in output["draft"]}
        elif result["tool_name"] == "send_email":
            sent = succeeded and output.get("status") == "sent" and output.get("message_id")
            verified["email"] = (
                {key: output[key] for key in ("status", "recipient_email", "message_id", "subject") if key in output}
                if sent else {"status": "rejected" if output.get("status") == "rejected" else "failed",
                              "error": str(result["output"])}
            )
        elif result["tool_name"] == "execute_proposal":
            verified.setdefault("executions", []).append(
                {key: output[key] for key in ("proposal_id", "status", "transfers_created",
                                              "orders_created", "message") if key in output}
                if succeeded and output else {"status": "error", "error": str(result["output"])}
            )
    return {**{k: v for k, v in record.items() if k != "tool_results"}, "verified": verified}


def _context(state: WorkflowState, phase: str, agent: str) -> HumanMessage:
    """Pass explicit workflow context without polluting user-visible history.

    Only analysis receives raw tool outputs; other agents get code-verified facts instead.
    """
    fields = ("latest_user_message", "task", "specialist_instruction", "analysis_result",
              "email_result",
              # "analysis_generated_this_turn",
              "result_history", "response_language", "email_language", "pending_email")
    context = {key: state.get(key) for key in fields}
    if agent != "analysis":
        context["analysis_result"] = _compact(context["analysis_result"])
        context["email_result"] = _compact(context["email_result"])
        context["result_history"] = [_compact(r) for r in context["result_history"] or []]
    blocked = state.get("blocked_plan")
    context["blocked_plan"] = (
        {key: blocked[key] for key in ("plan_id", "step_id", "question")} if blocked else None
    )
    context["phase"] = phase
    return HumanMessage(
        content=json.dumps(
            context, ensure_ascii=False, default=lambda value: value.model_dump(mode="json")
        )
    )


def _source_result(state: WorkflowState, reference: str) -> dict | None:
    """Resolve a step ID (s1) from this plan or a result ID (R1) from result_history."""
    if reference.startswith("s"):
        return (state.get("step_results") or {}).get(reference)
    history = state.get("result_history") or []
    index = int(reference[1:]) - 1
    return history[index] if 0 <= index < len(history) else None


def _unresolved_sources(state: WorkflowState, step: dict) -> list[str]:
    return [ref for ref in step["depends_on"] if _source_result(state, ref) is None]


# Address-shaped text, including malformed addresses such as "name@domain" (no TLD).
_ADDRESS = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*")


def _address_errors(steps: list[dict], user_texts: list[str]) -> list[str]:
    """Every address in a planned instruction must exactly match one the user wrote.

    Checks provenance only; it does not decide which recipient belongs to which step.
    """
    provided = {address for text in user_texts for address in _ADDRESS.findall(text)}
    allowed = ", ".join(sorted(provided)) or "none"
    return [
        f"{step['id']} uses the email address {address}, which the user did not write. "
        f"Use an address exactly as the user wrote it (user-provided: {allowed})."
        for step in steps for address in _ADDRESS.findall(step["instruction"])
        if address not in provided
    ]


def _supported(issue, user_texts: list[str], steps: list[dict]) -> bool:
    """A review issue counts only if its quote appears verbatim in its evidence source."""
    quote = issue.evidence_quote.strip()
    sources = ([step["instruction"] for step in steps] if issue.category == "extra_part"
               else user_texts)
    return bool(quote) and any(quote in text for text in sources)


def _email_outcome(step_id: str, record: dict, raw: dict) -> dict:
    """Verified delivery facts for one email step; the subject comes from the actual call."""
    subject = next((call["args"].get("subject") for message in reversed(raw["messages"])
                    if isinstance(message, AIMessage) for call in message.tool_calls
                    if call["name"] == "send_email"), None)
    verified = _compact(record)["verified"]
    draft = verified.get("email_draft")
    email = verified.get("email") or ({"status": "draft", **draft} if draft else {"status": "not_sent"})
    return {"step_id": step_id, "subject": subject, **email}


def _specialist_messages(state: WorkflowState, name: str) -> list[HumanMessage]:
    """Give a specialist its checked scope and compact evidence, not raw chat history.

    Email receives only the results its step depends on; analysis also keeps prior results.
    """
    instruction = state["specialist_instruction"]
    step = state["instructions"][state["instruction_idx"]]
    sources = {ref: _compact(_source_result(state, ref)) for ref in step["depends_on"]}
    task = state["task"] or {}
    scoped_task = {
        "request": instruction,
        "context": "",
        "email_requested": bool(task.get("email_requested")) if name == "email" else False,
        "recipient_email": task.get("recipient_email") if name == "email" else None,
        "proposal_id": task.get("proposal_id"),
    }
    context = {
        "task": scoped_task,
        "specialist_instruction": instruction,
        "source_results": sources,
        "response_language": state.get("response_language"),
        "email_language": state.get("email_language"),
        "phase": "working",
    }
    if name == "email":
        context["pending_email"] = state.get("pending_email")
    if name == "analysis":
        context.update(
            analysis_result=_compact(state.get("analysis_result")),
            email_result=_compact(state.get("email_result")),
            result_history=[_compact(result) for result in state.get("result_history", [])],
        )
    return [
        HumanMessage(content=instruction),
        HumanMessage(content=json.dumps(context, ensure_ascii=False)),
    ]


def _planning_messages(state: WorkflowState) -> list:
    """Expose both the latest clarification and intake's resolved task to planners."""
    latest = state["latest_user_message"]
    resolved = (state.get("task") or {}).get("request") or latest
    earlier = [
        {"id": f"R{number}", "agent": record.get("agent"), "status": record.get("status"),
         "summary": (record.get("summary") or "")[:300]}
        for number, record in enumerate(state.get("result_history") or [], start=1)
    ]
    return [*state["messages"], HumanMessage(content=json.dumps({
        "latest_user_message": latest,
        "resolved_request": resolved,
        "earlier_results": earlier,
        "pending_email": state.get("pending_email"),
        "instructions": state["instructions"],
        "comparison_feedback": state["comparison_issues"],
    }, ensure_ascii=False))]


def _specialist_result(result: dict, name: str) -> SpecialistResult:
    calls = {
        call["id"]: call["name"]
        for message in result["messages"]
        if isinstance(message, AIMessage)
        for call in message.tool_calls
    }
    outputs = []
    for message in result["messages"]:
        if not isinstance(message, ToolMessage):
            continue
        tool_name = calls.get(message.tool_call_id, message.name)
        output = message.content
        if isinstance(output, str):
            try:
                output = json.loads(output)
            except json.JSONDecodeError:
                pass
        outputs.append(
            ToolResult(
                tool_call_id=message.tool_call_id,
                tool_name=tool_name or "unknown",
                status=message.status,
                output=output,
            )
        )
    if name == "email":
        drafted = next((r for r in outputs if r.tool_name == "draft_email"
                        and r.status == "success" and isinstance(r.output, dict)
                        and r.output.get("status") == "draft"), None)
        draft_error = next((r.output for r in outputs if r.tool_name == "draft_email" and r.status == "error"), None)
        rejected = any(r.tool_name == "send_email" and isinstance(r.output, dict)
                       and r.output.get("status") == "rejected" for r in outputs)
        sent = next((r for r in outputs if r.tool_name == "send_email"
                     and r.status == "success" and isinstance(r.output, dict)
                     and r.output.get("status") == "sent" and r.output.get("message_id")), None)
        attempted = any(r.tool_name in ("draft_email", "send_email") for r in outputs)
        report = SpecialistReport(
            status="completed" if sent or drafted else "failed",
            summary=(f"Email sent successfully. Message ID: {sent.output['message_id']}"
                     if sent else "Email draft saved for preview. Nothing was sent. Request edits in chat or use Send." if drafted
                     else "The user rejected the email; nothing was sent." if rejected
                     else f"Email draft was not saved: {draft_error}" if draft_error
                     # No draft or send call at all: not a delivery problem.
                     else "No email was drafted or sent: required information is missing. "
                          "Ask the user for the missing detail; do not describe a delivery outcome."
                     if not attempted
                     else "Email sending is unconfirmed. Do not claim success or resend automatically."),
            question=None,
        )
    else:
        report = SpecialistReport.model_validate(result["structured_response"])
        executions = [r for r in outputs if r.tool_name == "execute_proposal"]
        if executions and not all(r.status == "success" and isinstance(r.output, dict)
                                  and r.output.get("status") in ("executed", "transfers_executed")
                                  for r in executions):
            report = SpecialistReport(
                status="failed", question=None,
                summary="Execution was not confirmed as successful. Explain the actual execution results; do not claim execution or retry automatically.",
            )
    return SpecialistResult(**report.model_dump(), tool_results=outputs)


def build_graph(
    *,
    model: BaseChatModel | None = None,
    tools: Sequence[BaseTool] | None = None,
    settings: Settings | None = None,
    checkpointer: BaseCheckpointSaver | None = None,
    translator: Translator | None = None,
) -> CompiledStateGraph:
    """Build intake -> decompose -> compare -> route -> specialists.

    Optional tools replace specialist tools for tests; send_email belongs only to email.
    Child invocations inherit the parent's checkpoints, interrupts, and stream config.
    """
    settings = settings if settings is not None else Settings()
    model = model if model is not None else create_model(settings)
    translator = translator or Translator(create_translator_model(settings, model))

    # agents:
    chatting = chat_agent(model)
    responder = chat_agent(model, ChatReply)  # The final response cannot delegate.
    decompose_agent = create_agent(model, tools=[], system_prompt=get_prompt("decompose")[0],
                                   response_format=Instructions, name="decompose").with_retry(
        retry_if_exception_type=(StructuredOutputValidationError,), stop_after_attempt=2
    )
    compare_agent = create_agent(model, tools=[], system_prompt=get_prompt("compare")[0],
                                 response_format=InstructionReview, name="compare").with_retry(
        retry_if_exception_type=(StructuredOutputValidationError,), stop_after_attempt=2
    )
    route_agent = create_agent(model, tools=[], system_prompt=get_prompt("route")[0],
                               response_format=InstructionRoutes, name="route").with_retry(
        retry_if_exception_type=(StructuredOutputValidationError,), stop_after_attempt=2
    )
    analysis = analysis_agent(
        model, tools=None if tools is None else [t for t in tools if t.name not in ("send_email", "draft_email")]
    )
    email = email_agent(
        model, tools=None if tools is None else [t for t in tools if t.name in ("send_email", "draft_email")],
        translator=translator,
    )

    def saved_email_update(kind, draft, state, config, languages):
        """Send or discard the saved draft by code, whether a button or a message asked.

        languages must travel with the update; the later reply step reads them from state.
        """
        logger.info("saved email | %s %s v%s", kind, draft["id"], draft["version"])
        if kind == "discard":
            text = translator.translate(("Email draft discarded. Nothing was sent. Remaining steps of its request were cancelled."
                                         if state.get("email_continuation") else "Email draft discarded. Nothing was sent."),
                                        state.get("response_language") or "Arabic", config)
            return {**languages, "pending_email": None, "email_action": None,
                    "email_continuation": None, "phase": "intake",
                    "messages": [AIMessage(content=text)]}
        return {
            **languages,
            "phase": "resume", "plan_id": f"plan-{uuid4().hex[:8]}",
            # The specialist sends this exact version; the model never rebuilds the content.
            "email_action": {"action": "send", "draft_id": draft["id"], "version": draft["version"]},
            "task": {"request": "Send the saved email draft.", "context": "",
                     "email_requested": True, "recipient_email": draft["recipient_email"],
                     "proposal_id": None},
            "instructions": [{"id": "s1", "instruction": "Send the saved email draft.", "depends_on": []}],
            "instruction_routes": ["email"], "instruction_idx": 0, "step_results": {},
            "analysis_result": None, "email_result": None,
        }

    @_node("chatting")
    def chatting_node(state: WorkflowState, config: RunnableConfig):
        action = state.get("email_action")
        if action:
            draft = state.get("pending_email")
            if not draft or draft.get("status") != "draft" or (action["draft_id"], action["version"]) != (draft["id"], draft["version"]):
                raise ValueError("This draft is no longer active. Refresh the preview.")
            return saved_email_update(
                action["action"], draft, state, config,
                {key: state.get(key) or "Arabic" for key in ("response_language", "email_language")})
        responding = state.get("phase") == "respond"
        phase = "respond" if responding else "intake"
        languages = {key: state.get(key) for key in ("response_language", "email_language")}
        if not responding:
            latest_user = next(m for m in reversed(state["messages"]) if m.type == "human")
            logger.info("request | %s", preview(latest_user.text))
            languages = translator.resolve(latest_user.text, languages, config)
            logger.info("translate | lang reply=%s email=%s",
                        languages["response_language"], languages["email_language"])
            # State still holds the previous turn's message until this node returns.
            state = {**state, **languages, "latest_user_message": latest_user.text} # type: ignore
            
        email_outcomes = [
            record["email_outcome"]
            for step in state.get("instructions") or []
            if (record := (state.get("step_results") or {}).get(step["id"]))
            and "email_outcome" in record
        ]
        if responding and email_outcomes and all(o["status"] == "draft" for o in email_outcomes):
            # A saved draft is confirmed by code: the model restated edits as suggestions.
            draft = email_outcomes[-1]
            reply = (f"The email draft to {draft['recipient_email']} was updated (version {draft['version']})."
                     if draft["version"] > 1 else
                     f"The email draft to {draft['recipient_email']} is ready.")
            reply += (" Nothing has been sent. Review it in the preview, ask here for more changes, "
                      "or press Send.")
            if state.get("email_continuation"):
                reply += " The remaining steps of your request will run after it is sent."
            logger.info("chatting | final respond | %s", preview(reply))
            reply = translator.translate(reply, state["response_language"], config)
            labels = (("Cc", "Subject") if state["response_language"] == "English"
                      else ("نسخة إلى", "الموضوع"))
            fields = [f"- {label}: {draft[key]}" for label, key in zip(labels, ("cc_email", "subject"))
                      if draft.get(key)]
            reply = "\n\n".join([reply, "\n".join(fields)]) if fields else reply
            return {**languages, "messages": [AIMessage(content=reply)], "phase": "intake",
                    "task": None, "specialist_instruction": None}
        if responding and email_outcomes:
            # After email, chatting only confirms delivery; without the analysis it can't repeat it.
            # The latest user message is kept so the reply follows the user's language.
            latest_user = next(m for m in reversed(state["messages"]) if m.type == "human")
            delivery = {
                "task": state.get("task"),
                "specialist_instruction": state.get("specialist_instruction"),
                "email_outcomes": email_outcomes,
                "phase": phase,
                **languages,
            }
            messages = [latest_user, HumanMessage(content=json.dumps(delivery, ensure_ascii=False))]
        else:
            messages = [*state["messages"], _context(state, phase, "chatting")]
        for attempt in range(2):
            try:
                agent = responder if responding else chatting
                output = agent.invoke({"messages": messages}, config)["structured_response"]
                decision = (
                    ChatDecision(
                        needs_work=False, reply=ChatReply.model_validate(output).reply, task=None,
                        resume_plan_id=None, replace_blocked_plan=False, saved_email_action=None,
                    )
                    if responding else ChatDecision.model_validate(output)
                )
                break
            except (BadRequestError, StructuredOutputValidationError) as exc:
                # Provider-native structured output is not retried by the agent itself.
                if isinstance(exc, BadRequestError):
                    body = exc.body if isinstance(exc.body, dict) else {}
                    error = body.get("error", body)
                    if not isinstance(error, dict) or error.get("code") != "json_validate_failed":
                        raise
                if attempt == 0:
                    logger.warning("retry chatting JSON 1/1 | %s phase", phase)
                    schema = "ChatReply JSON object with reply" if responding else (
                        "ChatDecision JSON object with needs_work, reply, and task"
                    )
                    messages = [*messages, SystemMessage(content=(
                        f"Return only the required {schema}. Put any text inside reply. Do not "
                        "output raw Markdown or wrap the JSON in code fences. Follow the current "
                        "phase instructions."
                    ))]
                # Completed analysis no longer reaches chatting, so this fallback is disabled.
                # elif (responding and state.get("analysis_generated_this_turn")
                #       and (state.get("analysis_result") or {}).get("status") == "completed"):
                #     logger.warning("Chatting retry failed; delivering completed analysis without accompanying reply")
                #     decision = ChatDecision(needs_work=False, reply="", task=None)
                #     break
                else:
                    raise

        if not responding and decision.saved_email_action:
            draft = state.get("pending_email") or {}
            if draft.get("status") == "draft":
                return saved_email_update(decision.saved_email_action, draft, state, config,
                                          languages)
            # Nothing to act on: let the normal reply path answer instead of failing.
            logger.warning("Ignoring saved_email_action %r: no open draft",
                           decision.saved_email_action)
            decision = decision.model_copy(update={"saved_email_action": None})

        # Checked before the number guard, so a repeated draft is delegated as an email edit.
        draft = state.get("pending_email") or {}
        if not responding and not decision.needs_work and draft.get("status") == "draft":
            # Only the email agent edits a draft; a reply repeating its text is an edit done in chat.
            lines = {line.strip() for line in draft["content"].splitlines() if len(line.strip()) >= 10}
            shared = sum(line in (decision.reply or "") for line in lines)
            if lines and shared >= min(3, len(lines)):
                logger.warning("Direct reply repeats %d draft lines; delegating as an edit", shared)
                decision = ChatDecision(needs_work=True, reply=None, task={
                    "request": latest_user.text, "context": "", "email_requested": True,
                    "recipient_email": draft["recipient_email"], "proposal_id": None,
                }, resume_plan_id=None, replace_blocked_plan=False, saved_email_action=None)

        if not responding and not decision.needs_work:
            # A direct reply may only restate numbers and IDs stated in earlier results.
            prior = "\n".join([m.text for m in state["messages"] if m.type == "ai"]
                              + [r["summary"] for r in state.get("result_history") or []])
            if not set(_protected(decision.reply or "")) <= set(_protected(prior)):
                logger.warning("Direct reply has values absent from prior results; delegating")
                decision = ChatDecision(needs_work=True, reply=None, task={
                    "request": latest_user.text, "context": "", "email_requested": False,
                    "recipient_email": None, "proposal_id": None,
                }, resume_plan_id=None, replace_blocked_plan=False, saved_email_action=None)

        blocked = None if responding else state.get("blocked_plan")
        if not responding and decision.resume_plan_id and not (
            blocked and decision.resume_plan_id == blocked["plan_id"]
        ):
            # Chatting only names a plan; Python decides whether that plan is really blocked.
            logger.warning("Ignoring resume_plan_id %r: no matching blocked plan",
                           decision.resume_plan_id)
            decision = decision.model_copy(update={"resume_plan_id": None})

        if decision.needs_work and decision.resume_plan_id:
            # Attach the reply to the blocked step; completed steps are neither re-planned nor rerun.
            index = blocked["step_index"]
            instructions = [dict(step) for step in blocked["instructions"]]
            instructions[index]["instruction"] += f"\nUser's answer: {latest_user.text}"
            task = dict(blocked["task"])
            new_task = decision.task or {}
            if new_task.get("recipient_email"):
                task.update(email_requested=True, recipient_email=new_task["recipient_email"])
            logger.info("chatting | resume %s at %s", blocked["plan_id"], blocked["step_id"])
            return {
                **languages,
                "phase": "resume",
                "task": task,
                "plan_id": blocked["plan_id"],
                "instructions": instructions,
                "instruction_routes": blocked["instruction_routes"],
                "step_results": blocked["step_results"],
                "instruction_idx": index,
                "blocked_plan": None,
                "latest_user_message": latest_user.text,
                "comparison_issues": [],
                "specialist_instruction": None,
                "analysis_result": None,
                "email_result": None,
            }
        if decision.needs_work:
            plan_id = f"plan-{uuid4().hex[:8]}"
            task = decision.task or {}
            logger.info("chatting | new %s%s%s", plan_id,
                        " email→" + short_id(task.get("recipient_email"))
                        if task.get("email_requested") else "",
                        " replaces blocked" if decision.replace_blocked_plan else "")
            # A side task keeps the blocked plan; only an explicit replacement abandons it.
            # Completed actions of an abandoned plan stay in result_history.
            return {
                **languages,
                "phase": "working",
                "task": decision.task, # type: ignore
                "latest_user_message": latest_user.text,
                "plan_id": plan_id,
                "instructions": [], "comparison_issues": [], "step_results": {},
                "decomposition_attempts": 0, "instruction_routes": [], "instruction_idx": 0,
                "specialist_instruction": None,
                "analysis_result": None,
                "email_result": None,
                **({"blocked_plan": None} if decision.replace_blocked_plan else {}),
                # "analysis_generated_this_turn": False,
            }
        reply = decision.reply or ""
        # Every chatting response is displayed as its own message, so it must not be empty.
        # if not reply.strip() and not (responding and state.get("analysis_generated_this_turn")):
        if not reply.strip():
            raise ValueError("A direct response requires a non-empty reply.")
        logger.info("chatting | %s | %s", "final respond" if responding else "reply",
                    preview(reply))
        reply = translator.translate(reply, state["response_language"], config)
        return {
            **languages,
            "messages": [AIMessage(content=reply)],
            "phase": "intake",
            "task": None,
            "specialist_instruction": None,
            # **({} if responding else {"analysis_generated_this_turn": False}),
        }

    @_node("decompose")
    def decompose_node(state, config):
        output = decompose_agent.invoke({"messages": _planning_messages(state)}, config)
        instructions = Instructions.model_validate(output["structured_response"]).instructions
        attempt = state["decomposition_attempts"] + 1
        logger.info("decompose#%d | %d steps", attempt, len(instructions))
        for step in instructions:
            logger.info("  %s%s | %s", step.id,
                        f" ← {','.join(step.depends_on)}" if step.depends_on else "",
                        step.instruction)
        return {"instructions": [step.model_dump() for step in instructions],
                "decomposition_attempts": attempt}

    @_node("compare")
    def compare_node(state, config):
        """Blocking code checks plus advisory model review; at most one reconstruction."""
        output = compare_agent.invoke({"messages": _planning_messages(state)}, config)
        review = InstructionReview.model_validate(output["structured_response"])
        steps = state["instructions"]
        user_texts = [m.text for m in state["messages"] if m.type == "human"]
        # Blocking: references to earlier results must exist; addresses must be the user's.
        blocking = [
            f"{step['id']} depends on {ref}, which is not an earlier result."
            for step in steps for ref in step["depends_on"]
            if ref.startswith("R") and _source_result(state, ref) is None
        ] + _address_errors(steps, user_texts)
        # Advisory: only issues whose quote appears verbatim in their evidence source.
        advisory = [
            f"{issue.category}: {issue.detail} (evidence: \"{issue.evidence_quote}\")"
            for issue in review.issues if _supported(issue, user_texts, steps)
        ]
        dropped = len(review.issues) - len(advisory)
        attempt = state["decomposition_attempts"]
        if state["decomposition_attempts"] < 2:
            issues = blocking + advisory
            logger.info("compare#%d | %s (blocking %d, advisory %d, dropped %d)", attempt,
                        "rebuild" if issues else "accepted", len(blocking), len(advisory), dropped)
            _log_issues(blocking, advisory)
            return {"comparison_issues": issues}
        if blocking:
            logger.warning("compare#%d | rejected (blocking %d)", attempt, len(blocking))
            _log_issues(blocking, advisory)
            return {"comparison_issues": blocking, "phase": "respond", "specialist_instruction": (
                "Request planning failed verification. No specialist actions were performed. "
                "Explain the failure briefly; do not invent missing user requirements."
            )}
        if advisory:
            logger.warning("compare#%d | accepted with %d advisory issue(s)",
                           attempt, len(advisory))
            _log_issues([], advisory)
        else:
            logger.info("compare#%d | accepted", attempt)
        return {"comparison_issues": []}

    def blocked_plan(state, routes, index, question):
        """Snapshot a plan waiting for the user; completed step results are kept as receipts."""
        return {
            "plan_id": state.get("plan_id"), "step_id": state["instructions"][index]["id"],
            "step_index": index, "question": question, "instructions": state["instructions"],
            "instruction_routes": routes, "step_results": state.get("step_results") or {},
            "task": state["task"],
        }

    @_node("route")
    def route_node(state, config):
        steps = state["instructions"]
        routes = state["instruction_routes"]
        if not routes:
            output = route_agent.invoke({"messages": [HumanMessage(content=json.dumps({
                "instructions": [step["instruction"] for step in steps],
            }, ensure_ascii=False))]}, config)

            routes = InstructionRoutes.model_validate(output["structured_response"]).next_steps
            logger.info("route | classified %d steps | %s", len(routes), " · ".join(
                f"{step['id']} {route}"
                for step, route in zip(steps, routes, strict=False)))

            if (len(routes) != len(steps)):  
                logger.warning("%s failed | routing returned %d routes for %d steps",
                               state.get("plan_id"), len(routes), len(steps))
                return {"phase": "respond", "next_step": "chatting",
                        "specialist_instruction": "Instruction routing failed; no actions were performed."}
        index = state["instruction_idx"]
        if not state["instruction_routes"]:
            logger.info("%s %s | %d steps", state.get("plan_id"),
                        "resume at " + steps[index]["id"] if index else "start", len(steps))
            for step, route in zip(steps, routes, strict=False):
                logger.info("  %s %s%s | %s", step["id"], route,
                            f" ← {','.join(step['depends_on'])}" if step["depends_on"] else "",
                            preview(step["instruction"], 60))
        if index:
            previous = state["step_results"][steps[index - 1]["id"]]
            if previous.get("email_outcome", {}).get("status") == "draft" and state.get("email_continuation"):
                return {"instruction_routes": routes, "next_step": "chatting", "phase": "respond",
                        "specialist_instruction": "The email draft is ready for edits or Send. Later steps wait until it is sent."}
            if previous["status"] != "completed":
                update = {"instruction_routes": routes, "next_step": "chatting",
                          "phase": "respond", "specialist_instruction": previous["summary"]}
                if previous["status"] == "needs_input":
                    update["blocked_plan"] = blocked_plan(state, routes, index - 1,
                                                          previous["summary"])
                logger.info("route | to chatting")
                return update
            
        if index == len(routes): # every step is done. Count the emails and send them to Chatting agent to confirm
            emails = sum("email_outcome" in state["step_results"].get(step["id"], {})
                         for step in steps)
            if emails:
                logger.info("route | to chatting")
                return {"next_step": "chatting", "phase": "respond",
                        "specialist_instruction": "Confirm every email outcome in email_outcomes."}
            logger.info("route | end")
            return {"next_step": "end", "phase": "intake", "task": None,
                    "specialist_instruction": None}
        
        next_step = routes[index]
        task = state["task"]
        question = None
        if next_step == "email":
            if not task["email_requested"]:
                question = "Email was not authorized; no email was sent."
            elif not task["recipient_email"] and not (state.get("pending_email") or {}).get("status") == "draft":
                question = "Ask for the recipient email address."
            elif ((not steps[index]["depends_on"] or _unresolved_sources(state, steps[index]))
                  and not (state.get("pending_email") or {}).get("status") == "draft"):
                question = "Ask which established results should be emailed."
        
        update = {"instruction_routes": routes,
                  "next_step": "chatting" if question else next_step,
                  "phase": "respond" if question else "working",
                  "specialist_instruction": question or steps[index]["instruction"]}
        
        if question and task["email_requested"]:
            # The user can supply the recipient or the results; the email step then resumes.
            update["blocked_plan"] = blocked_plan(state, routes, index, question)
            logger.warning("%s blocked | %s %s", state.get("plan_id"), steps[index]["id"],
                           preview(question))
        if question:
            logger.info("route | to chatting | %s", preview(question))
        else:
            logger.info("route | to %s - %s | %s", next_step, steps[index]["id"],
                        preview(steps[index]["instruction"], 60))
        return update

    def run_specialist(agent, name, state, config):
        # Fresh child input per task; nested checkpoint resumes continue paused tool execution.
        config = {**config, "configurable": {
            **config.get("configurable", {}), "email_language": state.get("email_language"),
            "response_language": state.get("response_language"),
            "pending_email": state.get("pending_email"),
            "latest_user_message": state.get("latest_user_message"),
        }}
        step_id = state["instructions"][state["instruction_idx"]]["id"]
        if name == "email" and (state.get("email_action") or {}).get("action") == "send":
            draft = state["pending_email"]
            args = {"draft_id": draft["id"], "version": draft["version"]}
            output = send_saved_email.invoke(args, config)
            raw = {"messages": [
                AIMessage(content="", tool_calls=[{"id": "saved-email-send", "name": "send_email", "args": args}]),
                ToolMessage(content=output, tool_call_id="saved-email-send", name="send_email"),
            ]}
        else:
            raw = agent.invoke({"messages": _specialist_messages(state, name)}, config)
        result = _specialist_result(raw, name)
        record = result.model_dump(mode="json")
        if name == "email":
            record["email_outcome"] = _email_outcome(step_id, record, raw)
            outcome = record["email_outcome"]
            # A rejected send has no verified recipient; fall back to the attempted one.
            recipient = outcome.get("recipient_email") or next(
                (call["args"].get("recipient_email") for message in reversed(raw["messages"])
                 if isinstance(message, AIMessage) for call in message.tool_calls
                 if call["name"] == "send_email"), None)
            logger.info("email %s %s | %s", step_id, outcome.get("status"), short_id(recipient))
       
        tools = ", ".join(f"{r['tool_name']} {r['status']}" for r in record["tool_results"])
        logger.info("%s %s result %s | tools: %s", name, step_id, record["status"], tools or "none")
        plan_id, steps = state.get("plan_id"), state["instructions"]
        if record["status"] == "needs_input":
            logger.warning("%s blocked | %s %s", plan_id, step_id, preview(record["summary"]))
        elif record["status"] != "completed":
            logger.warning("%s failed | %s %s", plan_id, step_id, record["status"])
        elif state["instruction_idx"] + 1 == len(steps):
            emails = sum("email_outcome" in results
                         for results in [*state.get("step_results", {}).values(), record])
            logger.info("%s completed | %d steps, %d email(s)", plan_id, len(steps), emails)
        email_update = {}
        if name == "email":
            email_update["email_action"] = None
            drafted = next((r["output"]["draft"] for r in record["tool_results"]
                            if r["tool_name"] == "draft_email" and r["status"] == "success"
                            and isinstance(r["output"], dict) and r["output"].get("status") == "draft"), None)
            if drafted:
                email_update["pending_email"] = drafted
                if not state.get("email_continuation") and state["instruction_idx"] + 1 < len(steps):
                    email_update["email_continuation"] = {
                        key: state.get(key) for key in ("plan_id", "instructions", "instruction_routes",
                                                        "instruction_idx", "step_results", "task")
                    }
            elif state.get("pending_email") and outcome.get("status") == "sent":
                email_update["pending_email"] = {**state["pending_email"], "status": "sent"}
        update = {
            **email_update,
            "instruction_idx": state["instruction_idx"] + 1,
            name + "_result": record,
            "step_results": {**(state.get("step_results") or {}), step_id: record},
            "result_history": [*state.get("result_history", []), {"agent": name, **record}],
        }

        continuation = state.get("email_continuation")
        if name == "email" and outcome.get("status") == "sent" and continuation:
            original_step = continuation["instructions"][continuation["instruction_idx"]]["id"]
            record["email_outcome"]["step_id"] = original_step
            update.update(continuation)
            update.update(
                instruction_idx=continuation["instruction_idx"] + 1,
                step_results={**continuation["step_results"], original_step: record},
                email_continuation=None,
            )
        return update

    @_node("analysis")
    def analysis_node(state: WorkflowState, config: RunnableConfig):
        update = run_specialist(analysis, "analysis", state, config)
        # update["analysis_generated_this_turn"] = update["analysis_result"]["status"] != "failed"
        result = update["analysis_result"]
        # Clarification/failure: chatting writes the only displayed response.
        if result["status"] != "completed":
            return {**update, "phase": "respond",
                    "specialist_instruction": result["summary"]}
        # Completed: the analysis text itself is the displayed response, unchanged.
        update["messages"] = [AIMessage(content=translator.translate(
            result["summary"], state["response_language"], config
        ))]
        return update

    @_node("email")
    def email_node(state: WorkflowState, config: RunnableConfig):
        return run_specialist(email, "email", state, config)

    
    builder = StateGraph(WorkflowState)
    builder.add_node("chatting", chatting_node)
    builder.add_node("decompose", decompose_node)
    builder.add_node("compare", compare_node)
    builder.add_node("route", route_node)
    builder.add_node("analysis", analysis_node)
    builder.add_node("email", email_node)

    builder.add_edge(START, "chatting")
    builder.add_conditional_edges(
        "chatting", lambda state: state["phase"],
        {"working": "decompose", "resume": "route", "intake": END} # set phase="intake" to prepare for the next turn -> routes to END
    )
    builder.add_edge("decompose", "compare")
    builder.add_conditional_edges(
        "compare", lambda s: ("route" if not s["comparison_issues"] else
                              "decompose" if s["decomposition_attempts"] < 2 else "chatting"),
        {name: name for name in ("route", "decompose", "chatting")},
    )
    builder.add_conditional_edges(
        "route", lambda s: s["next_step"],
        {"analysis": "analysis", "email": "email", "chatting": "chatting", "end": END},
    )
    builder.add_edge("analysis", "route")
    builder.add_edge("email", "route")

    return builder.compile(checkpointer=checkpointer, name="inventory_agent").with_config(
        {"recursion_limit": settings.recursion_limit}
    )


def make_graph(config: RunnableConfig) -> CompiledStateGraph:
    """LangGraph server factory."""
    return build_graph()
