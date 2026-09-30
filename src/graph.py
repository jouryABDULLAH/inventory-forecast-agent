"""Four-node conversation workflow with isolated specialist tool loops."""

import json
import logging
from collections.abc import Sequence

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
from src.agents.orchestrator import orchestrator_agent
from src.config import Settings
from src.model import create_model, create_translator_model
from src.agents.translation import Translator, _protected
from src.schemas.chatting import ChatDecision, ChatReply
from src.schemas.orchestrator import OrchestratorDecision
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
                {key: output.get(key) for key in ("status", "recipient_email", "message_id")}
                if sent else {"status": "failed", "error": str(result["output"])}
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
    context["phase"] = phase
    return HumanMessage(
        content=json.dumps(
            context, ensure_ascii=False, default=lambda value: value.model_dump(mode="json")
        )
    )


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
        sent = next((r for r in outputs if r.tool_name == "send_email"
                     and r.status == "success" and isinstance(r.output, dict)
                     and r.output.get("status") == "sent" and r.output.get("message_id")), None)
        report = SpecialistReport(
            status="completed" if sent else "failed",
            summary=(f"Email sent successfully. Message ID: {sent.output['message_id']}"
                     if sent else "Email sending is unconfirmed. Do not claim success or resend automatically."),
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
    """Build chatting -> orchestration -> specialists -> chatting, with conditional edges.

    Optional tools replace specialist tools for tests; send_email belongs only to email.
    Child invocations inherit the parent's checkpoints, interrupts, and stream config.
    """
    settings = settings if settings is not None else Settings()
    model = model if model is not None else create_model(settings)
    translator = translator or Translator(create_translator_model(settings, model))

    # agents:
    chatting = chat_agent(model)
    responder = chat_agent(model, ChatReply)  # The final response cannot delegate.
    orchestrator = orchestrator_agent(model)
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
            state = {**state, **languages}
        # Analysis text is now its own message; the separate-display flag is disabled.
        # if not responding:
        #     state = {**state, "analysis_generated_this_turn": False}

        if responding and state.get("email_result"):
            # After email, chatting only confirms delivery; without the analysis it can't repeat it.
            # The latest user message is kept so the reply follows the user's language.
            latest_user = next(m for m in reversed(state["messages"]) if m.type == "human")
            delivery = {
                "task": state.get("task"),
                "specialist_instruction": state.get("specialist_instruction"),
                "email_result": _compact(state["email_result"]),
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
                        needs_work=False, reply=ChatReply.model_validate(output).reply, task=None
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
                })

        if decision.needs_work:
            return {
                **languages,
                "phase": "working",
                "task": decision.task, # type: ignore
                "specialist_instruction": None,
                "analysis_result": None,
                "email_result": None,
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

    def orchestrator_node(state: WorkflowState, config: RunnableConfig):
        # Clarifications/failures go straight back to chatting, not another side effect.
        for key in ("analysis_result", "email_result"):
            if state.get(key):
                result = SpecialistResult.model_validate(state[key])
                if result.status != "completed":
                    return {
                        "phase": "respond",
                        "next_step": "chatting",
                        "specialist_instruction": result.summary,
                    }
        messages = [*state["messages"], _context(state, "working", "orchestrator")]
        for attempt in range(2):
            try:
                output = orchestrator.invoke({"messages": messages}, config)["structured_response"]
                break
            except StructuredOutputValidationError:
                if attempt == 1:
                    raise
                logger.warning("Orchestrator structured output failed validation; retrying once")
                messages = [*messages, SystemMessage(content=(
                    "Return only the required OrchestratorDecision JSON object with next_step."
                ))]
        decision = OrchestratorDecision.model_validate(output)

        # The model only selects the next specialist, which works from task.request.
        # Chatting is reached only through the code-written routes below.
        next_step, instruction = decision.next_step, None
        task = state["task"]
        if next_step == "email" and not (task and task["email_requested"]):
            # Email was not requested; the task's work belongs to analysis.
            next_step, instruction = "analysis", None
        # One invocation per specialist per user task. Each agent can call many tools.
        if state.get(next_step + "_result") is not None:
            next_step, instruction = (
                "chatting",
                "Explain the completed results; do not repeat actions.",
            )
        if next_step == "email":
            if not task["recipient_email"]:
                next_step, instruction = "chatting", "Ask the user for the recipient email address."
            elif not (state.get("analysis_result") or state.get("result_history")):
                next_step, instruction = (
                    "chatting",
                    "Ask which established results should be emailed.",
                )
        return {
            "next_step": next_step,
            "specialist_instruction": instruction,
            "phase": "respond" if next_step == "chatting" else "working",
        }

    def run_specialist(agent, name, state, config):
        # Fresh child input per task; nested checkpoint resumes continue paused tool execution.
        config = {**config, "configurable": {
            **config.get("configurable", {}), "email_language": state.get("email_language"),
        }}
        raw = agent.invoke(
            {"messages": [*state["messages"], _context(state, "working", name)]}, config
        )
        result = _specialist_result(raw, name)
        record = result.model_dump(mode="json")
        return {
            name + "_result": record,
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
        if (state.get("task") or {}).get("email_requested"):
            return update  # The orchestrator routes to email next.
        return {**update, "phase": "intake", "task": None, "specialist_instruction": None}

    def email_node(state: WorkflowState, config: RunnableConfig):
        return run_specialist(email, "email", state, config)

    builder = StateGraph(WorkflowState)
    builder.add_node("chatting", chatting_node)
    builder.add_node("orchestrator", orchestrator_node)
    builder.add_node("analysis", analysis_node)
    builder.add_node("email", email_node)

    builder.add_edge(START, "chatting")
    builder.add_conditional_edges(
        "chatting", lambda state: state["phase"], {"working": "orchestrator", "intake": END} # set phase="intake" to prepare for the next turn -> routes to END
    )
    builder.add_conditional_edges(
        "orchestrator",
        lambda state: state["next_step"],
        {name: name for name in ("analysis", "email", "chatting")},
    )
    builder.add_conditional_edges(
        "analysis",
        lambda state: state["phase"],
        {"respond": "chatting", "working": "orchestrator", "intake": END},
    )
    builder.add_edge("email", "orchestrator")

    return builder.compile(checkpointer=checkpointer, name="inventory_agent").with_config(
        {"recursion_limit": settings.recursion_limit}
    )


def make_graph(config: RunnableConfig) -> CompiledStateGraph:
    """LangGraph server factory."""
    return build_graph()
