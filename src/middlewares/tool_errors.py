"""Recover from expected tool failures inside the create_agent loop."""

from collections.abc import Awaitable, Callable

from groq import BadRequestError
from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse
from langchain_core.messages import HumanMessage, ToolMessage
from langchain_core.tools import ToolException
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command


def _rejected_tool_call(exc: BadRequestError) -> str | None:
    """Return the provider's message when it rejected a tool call's arguments."""
    body = exc.body if isinstance(exc.body, dict) else {}
    error = body.get("error", body)
    if isinstance(error, dict) and error.get("code") == "tool_use_failed":
        return str(error.get("message", ""))
    return None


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
        try:
            return handler(request)
        except ToolException as exc:
            return ToolMessage(
                content=str(exc), tool_call_id=request.tool_call["id"], status="error"
            )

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
