"""Check email language before the send tool can perform its side effect."""

import asyncio

from langchain.agents.middleware import AgentMiddleware
from langchain_core.tools import ToolException


class EmailLanguageMiddleware(AgentMiddleware):
    def __init__(self, translator):
        self.translator = translator

    def prepare(self, request):
        if request.tool_call["name"] not in ("send_email", "draft_email"):
            return request
        if request.tool_call["name"] == "send_email" and "draft_id" in request.tool_call["args"]:
            return request  # Never rewrite an already-previewed saved draft.
        config = request.runtime.config
        language = config.get("configurable", {}).get("email_language")
        if not language:
            raise ToolException("Email language is missing; email was not sent.")
        args = dict(request.tool_call["args"])
        latest = (config.get("configurable", {}).get("latest_user_message") or "").casefold()
        # A subject the user dictated for a draft edit is kept exactly as written.
        keep_subject = (request.tool_call["name"] == "draft_email" and args.get("draft_id")
                        and args.get("subject", "").strip()
                        and args["subject"].strip().casefold() in latest)
        try:
            for field in ("subject", "content"):
                if field == "subject" and keep_subject:
                    continue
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
