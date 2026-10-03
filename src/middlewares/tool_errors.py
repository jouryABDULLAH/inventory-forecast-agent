"""Recover from expected tool failures inside the create_agent loop."""

import time
from collections.abc import Awaitable, Callable

from groq import BadRequestError
from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse
from langchain_core.messages import HumanMessage, ToolMessage
from langchain_core.tools import ToolException
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command

from src.logs import get_logger, preview

logger = get_logger(__name__)


def _rejected_tool_call(exc: BadRequestError) -> str | None:
    """Return the provider's message when it rejected a tool call's arguments."""
    body = exc.body if isinstance(exc.body, dict) else {}
    error = body.get("error", body)
    if isinstance(error, dict) and error.get("code") == "tool_use_failed":
        return str(error.get("message", ""))
    return None


def _arguments(request: ToolCallRequest) -> str:
    """Only the arguments the model supplied, so a picked tool shows its scope."""
    supplied = {key: value for key, value in request.tool_call["args"].items()
                if value is not None and value != ""}
    return ", ".join(f"{key}={preview(value, 24)}" for key, value in supplied.items()) or "no args"


def _with_rejection(request: ModelRequest, message: str) -> ModelRequest:
    return request.override(messages=[*request.messages, HumanMessage(content=(
        f"Your previous tool call was rejected: {message} "
        "Call the tool again with arguments that match its schema."
    ))])


class ToolErrorMiddleware(AgentMiddleware):
    """Return declared tool errors to the model; unexpected bugs still propagate.

    A tool call the provider rejects for invalid arguments is retried once with the
    rejection message; a second rejection propagates.
    """

    def wrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], ModelResponse],
    ) -> ModelResponse:
        try:
            return handler(request)
        except BadRequestError as exc:
            message = _rejected_tool_call(exc)
            if message is None:
                raise
            logger.warning("retry tool_use_failed 1/1 | %s", preview(message, 60))
            return handler(_with_rejection(request, message))

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        try:
            return await handler(request)
        except BadRequestError as exc:
            message = _rejected_tool_call(exc)
            if message is None:
                raise
            return await handler(_with_rejection(request, message))

    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command],
    ) -> ToolMessage | Command:
        name = request.tool_call["name"]
        logger.info("tool %s start | %s", name, _arguments(request))
        started = time.monotonic()
        try:
            message = handler(request)
        except ToolException as exc:
            logger.warning("tool %s error %.1fs | %s", name, time.monotonic() - started,
                           preview(exc, 60))
            return ToolMessage(
                content=str(exc), tool_call_id=request.tool_call["id"], status="error"
            )
        logger.info("tool %s %s %.1fs", name, getattr(message, "status", "success"),
                    time.monotonic() - started)
        return message

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command]],
    ) -> ToolMessage | Command:
        try:
            return await handler(request)
        except ToolException as exc:
            return ToolMessage(
                content=str(exc), tool_call_id=request.tool_call["id"], status="error"
            )
