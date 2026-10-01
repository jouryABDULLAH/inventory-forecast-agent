"""Reviewed instruction decomposition with sequential specialist execution."""

import json
import logging
import re
from collections.abc import Sequence
from uuid import uuid4

from groq import BadRequestError
from langchain.agents.structured_output import StructuredOutputValidationError
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from src.agents.analysis import analysis_agent
from src.agents.chatting import chat_agent
from src.agents.email import email_agent
from langchain.agents import create_agent
from src.schemas.planning import Instructions, InstructionReview, InstructionRoutes
from src.prompts.planning import DECOMPOSE_PROMPT, COMPARE_PROMPT, ROUTE_PROMPT
from src.config import Settings
from src.model import create_model, create_translator_model
from src.agents.translation import Translator, _protected
from src.schemas.chatting import ChatDecision, ChatReply
from src.schemas.specialist import SpecialistReport, SpecialistResult, ToolResult
from src.state import WorkflowState

logger = logging.getLogger(__name__)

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
    fields = ("task", "specialist_instruction", "analysis_result", "email_result",
              # "analysis_generated_this_turn",
              "result_history", "response_language", "email_language")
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
    email = _compact(record)["verified"].get("email") or {"status": "not_sent"}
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
        rejected = any(r.tool_name == "send_email" and isinstance(r.output, dict)
                       and r.output.get("status") == "rejected" for r in outputs)
        sent = next((r for r in outputs if r.tool_name == "send_email"
                     and r.status == "success" and isinstance(r.output, dict)
                     and r.output.get("status") == "sent" and r.output.get("message_id")), None)
        report = SpecialistReport(
            status="completed" if sent else "failed",
            summary=(f"Email sent successfully. Message ID: {sent.output['message_id']}"
                     if sent else "The user rejected the email; nothing was sent." if rejected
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
    decompose_agent = create_agent(model, tools=[], system_prompt=DECOMPOSE_PROMPT,
                                   response_format=Instructions, name="decompose").with_retry(
        retry_if_exception_type=(StructuredOutputValidationError,), stop_after_attempt=2
    )
    compare_agent = create_agent(model, tools=[], system_prompt=COMPARE_PROMPT,
                                 response_format=InstructionReview, name="compare").with_retry(
        retry_if_exception_type=(StructuredOutputValidationError,), stop_after_attempt=2
    )
    route_agent = create_agent(model, tools=[], system_prompt=ROUTE_PROMPT,
                               response_format=InstructionRoutes, name="route").with_retry(
        retry_if_exception_type=(StructuredOutputValidationError,), stop_after_attempt=2
    )
    analysis = analysis_agent(
        model, tools=None if tools is None else [t for t in tools if t.name != "send_email"]
    )
    email = email_agent(
        model, tools=None if tools is None else [t for t in tools if t.name == "send_email"],
        translator=translator,
    )

    def chatting_node(state: WorkflowState, config: RunnableConfig):
        responding = state.get("phase") == "respond"
        phase = "respond" if responding else "intake"
        languages = {key: state.get(key) for key in ("response_language", "email_language")}
        if not responding:
            latest_user = next(m for m in reversed(state["messages"]) if m.type == "human")
            languages = translator.resolve(latest_user.text, languages, config)
            state = {**state, **languages} # type: ignore
        # Analysis text is now its own message; the separate-display flag is disabled.
        # if not responding:
        #     state = {**state, "analysis_generated_this_turn": False}

        # One entry per email step in this plan, from verified send results, in plan order.
        email_outcomes = [
            record["email_outcome"]
            for step in state.get("instructions") or []
            if (record := (state.get("step_results") or {}).get(step["id"]))
            and "email_outcome" in record
        ]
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
                        resume_plan_id=None, replace_blocked_plan=False,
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
                    logger.warning("Chatting JSON validation failed during %s; retrying once", phase)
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

        if not responding and not decision.needs_work:
            # A direct reply may only restate numbers and IDs stated in earlier results.
            prior = "\n".join([m.text for m in state["messages"] if m.type == "ai"]
                              + [r["summary"] for r in state.get("result_history") or []])
            if not set(_protected(decision.reply or "")) <= set(_protected(prior)):
                logger.warning("Direct reply has values absent from prior results; delegating")
                decision = ChatDecision(needs_work=True, reply=None, task={
                    "request": latest_user.text, "context": "", "email_requested": False,
                    "recipient_email": None, "proposal_id": None,
                }, resume_plan_id=None, replace_blocked_plan=False)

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
            # A side task keeps the blocked plan; only an explicit replacement abandons it.
            # Completed actions of an abandoned plan stay in result_history.
            return {
                **languages,
                "phase": "working",
                "task": decision.task, # type: ignore
                "latest_user_message": latest_user.text,
                "plan_id": f"plan-{uuid4().hex[:8]}",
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
        reply = translator.translate(reply, state["response_language"], config)
        return {
            **languages,
            "messages": [AIMessage(content=reply)],
            "phase": "intake",
            "task": None,
            "specialist_instruction": None,
            # **({} if responding else {"analysis_generated_this_turn": False}),
        }

    def decompose_node(state, config):
        output = decompose_agent.invoke({"messages": _planning_messages(state)}, config)
        instructions = Instructions.model_validate(output["structured_response"]).instructions
        return {"instructions": [step.model_dump() for step in instructions],
                "decomposition_attempts": state["decomposition_attempts"] + 1}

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
        if len(advisory) < len(review.issues):
            logger.info("Dropped %d review issues without verbatim evidence",
                        len(review.issues) - len(advisory))
        if state["decomposition_attempts"] < 2:
            return {"comparison_issues": blocking + advisory}
        if blocking:
            return {"comparison_issues": blocking, "phase": "respond", "specialist_instruction": (
                "Request planning failed verification. No specialist actions were performed. "
                "Explain the failure briefly; do not invent missing user requirements."
            )}
        if advisory:
            logger.warning("Proceeding with plan despite advisory review issues: %s", advisory)
        return {"comparison_issues": []}

    def blocked_plan(state, routes, index, question):
        """Snapshot a plan waiting for the user; completed step results are kept as receipts."""
        return {
            "plan_id": state.get("plan_id"), "step_id": state["instructions"][index]["id"],
            "step_index": index, "question": question, "instructions": state["instructions"],
            "instruction_routes": routes, "step_results": state.get("step_results") or {},
            "task": state["task"],
        }

    def route_node(state, config):
        steps = state["instructions"]
        routes = state["instruction_routes"]
        if not routes:
            output = route_agent.invoke({"messages": [HumanMessage(content=json.dumps({
                "instructions": [step["instruction"] for step in steps],
            }, ensure_ascii=False))]}, config)

            routes = InstructionRoutes.model_validate(output["structured_response"]).next_steps

            if (len(routes) != len(steps)):  # or len(set(routes)) != len(routes)  or routes == ["email", "analysis"]):
                return {"phase": "respond", "next_step": "chatting",
                        "specialist_instruction": "Instruction routing failed; no actions were performed."}
        index = state["instruction_idx"]
        if index:
            previous = state["step_results"][steps[index - 1]["id"]]
            if previous["status"] != "completed":
                update = {"instruction_routes": routes, "next_step": "chatting",
                          "phase": "respond", "specialist_instruction": previous["summary"]}
                if previous["status"] == "needs_input":
                    update["blocked_plan"] = blocked_plan(state, routes, index - 1,
                                                          previous["summary"])
                return update
        if index == len(routes):
            if any("email_outcome" in state["step_results"].get(step["id"], {}) for step in steps):
                return {"next_step": "chatting", "phase": "respond",
                        "specialist_instruction": "Confirm every email outcome in email_outcomes."}
            return {"next_step": "end", "phase": "intake", "task": None,
                    "specialist_instruction": None}
        next_step = routes[index]
        task = state["task"]
        question = None
        if next_step == "email":
            if not task["email_requested"]:
                question = "Email was not authorized; no email was sent."
            elif not task["recipient_email"]:
                question = "Ask for the recipient email address."
            elif not steps[index]["depends_on"] or _unresolved_sources(state, steps[index]):
                question = "Ask which established results should be emailed."
        update = {"instruction_routes": routes,
                  "next_step": "chatting" if question else next_step,
                  "phase": "respond" if question else "working",
                  "specialist_instruction": question or steps[index]["instruction"]}
        if question and task["email_requested"]:
            # The user can supply the recipient or the results; the email step then resumes.
            update["blocked_plan"] = blocked_plan(state, routes, index, question)
        return update

    def run_specialist(agent, name, state, config):
        # Fresh child input per task; nested checkpoint resumes continue paused tool execution.
        config = {**config, "configurable": {
            **config.get("configurable", {}), "email_language": state.get("email_language"),
        }}
        step_id = state["instructions"][state["instruction_idx"]]["id"]
        raw = agent.invoke({"messages": _specialist_messages(state, name)}, config)
        result = _specialist_result(raw, name)
        record = result.model_dump(mode="json")
        if name == "email":
            record["email_outcome"] = _email_outcome(step_id, record, raw)
        return {
            "instruction_idx": state["instruction_idx"] + 1,
            name + "_result": record,
            "step_results": {**(state.get("step_results") or {}), step_id: record},
            "result_history": [*state.get("result_history", []), {"agent": name, **record}],
        }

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
