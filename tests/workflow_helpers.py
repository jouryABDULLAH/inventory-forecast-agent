"""Structured model responses shared by workflow tests."""

import json
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langchain_core.output_parsers import PydanticOutputParser
from langchain_core.outputs import ChatGeneration, ChatResult


class ScriptedModel(FakeMessagesListChatModel):
    def with_structured_output(self, schema, *, method, **kwargs):
        assert method == "json_schema"
        return self | PydanticOutputParser(pydantic_object=schema)

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, *args, **kwargs):
        messages = args[0]
        if messages[0].content.startswith(("LANGUAGE_RESOLUTION:", "LANGUAGE_DELIVERY:")):
            payload = json.loads(messages[1].content)
            result = ({"text": payload["text"]} if "text" in payload else
                      {"response_language": "English", "email_language": "English"})
            return ChatResult(generations=[ChatGeneration(
                message=AIMessage(content=json.dumps(result))
            )])
        return super()._generate(*args, **kwargs).model_copy(deep=True)


def call(name, **args):
    return AIMessage(content="", tool_calls=[dict(name=name, args=args, id=name + "-call")])


def intake(email_requested=False, recipient_email=None, proposal_id=None):
    return call(
        "ChatDecision",
        needs_work=True,
        reply=None,
        task=dict(
            request="Perform the requested work",
            context="",
            email_requested=email_requested,
            recipient_email=recipient_email,
            proposal_id=proposal_id,
        ),
    )


def route(node):
    return call("OrchestratorDecision", next_step=node, instruction="Perform the requested step.")


def report(summary="Done", status="completed", question=None):
    return AIMessage(content=json.dumps(dict(status=status, question=question)))


def reply(text="Done"):
    return call("ChatDecision", needs_work=False, reply=text, task=None)


def answer(text="Done"):
    """Respond-phase chatting output."""
    return call("ChatReply", reply=text)


def analysis_flow(*tool_calls, text="Done", proposal_id=None):
    """A completed analysis turn; its text is the final message, so chatting is not called."""
    return [
        intake(proposal_id=proposal_id),
        route("analysis"),
        *tool_calls,
        AIMessage(content=text),
        report(text),
    ]
