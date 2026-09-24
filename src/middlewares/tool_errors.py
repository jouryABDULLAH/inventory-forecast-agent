"""Recover from expected tool failures inside the create_agent loop."""

from collections.abc import Awaitable, Callable

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage
from langchain_core.tools import ToolException
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command


class ToolErrorMiddleware(AgentMiddleware):
    """Return declared tool errors to the model; unexpected bugs still propagate."""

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
