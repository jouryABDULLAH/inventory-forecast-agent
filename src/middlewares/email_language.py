"""Check email language before the send tool can perform its side effect."""

import asyncio

from langchain.agents.middleware import AgentMiddleware
from langchain_core.tools import ToolException


class EmailLanguageMiddleware(AgentMiddleware):
    def __init__(self, translator):
        self.translator = translator

    def prepare(self, request):
        if request.tool_call["name"] != "send_email":
            return request
        config = request.runtime.config
        language = config.get("configurable", {}).get("email_language")
        if not language:
            raise ToolException("Email language is missing; email was not sent.")
        args = dict(request.tool_call["args"])
        try:
            for field in ("subject", "content"):
                if field in args:
                    args[field] = self.translator.translate(
                        args[field], language, config, strict=True
                    )
        except Exception as exc:
            raise ToolException("Email language check failed; email was not sent.") from exc
        return request.override(tool_call={**request.tool_call, "args": args})

    def wrap_tool_call(self, request, handler):
        return handler(self.prepare(request))

    async def awrap_tool_call(self, request, handler):
        prepared = await asyncio.to_thread(self.prepare, request)
        return await handler(prepared)
