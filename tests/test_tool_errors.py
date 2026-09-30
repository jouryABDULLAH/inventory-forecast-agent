"""Provider-rejected tool calls are retried once with the rejection message."""

import httpx
import pytest
from groq import BadRequestError
from langchain.agents import create_agent
from langchain_core.messages import AIMessage

from src.middlewares.tool_errors import ToolErrorMiddleware
from workflow_helpers import ScriptedModel


def bad_request(code):
    body = {"error": {"code": code, "message": "parameters for tool forecast_demand did not "
                                               "match schema: missing forecast_period"}}
    return BadRequestError(
        "Invalid request",
        response=httpx.Response(400, request=httpx.Request("POST", "https://example.test")),
        body=body,
    )


class RejectingModel(ScriptedModel):
    errors: list = []
    seen: list = []

    def _generate(self, messages, *args, **kwargs):
        self.seen.append(list(messages))
        if len(self.seen) <= len(self.errors):
            raise self.errors[len(self.seen) - 1]
        return super()._generate(messages, *args, **kwargs)


def agent(errors):
    model = RejectingModel(responses=[AIMessage(content="Done")], errors=errors, seen=[])
    return model, create_agent(model=model, tools=[], middleware=[ToolErrorMiddleware()])


def test_rejected_tool_call_is_retried_with_the_rejection_message():
    model, graph = agent([bad_request("tool_use_failed")])
    result = graph.invoke({"messages": [("user", "Forecast")]})
    assert result["messages"][-1].content == "Done"
    assert len(model.seen) == 2
    assert "missing forecast_period" in model.seen[1][-1].content


def test_second_rejection_propagates():
    errors = [bad_request("tool_use_failed"), bad_request("tool_use_failed")]
    model, graph = agent(errors)
    with pytest.raises(BadRequestError) as raised:
        graph.invoke({"messages": [("user", "Forecast")]})
    assert raised.value is errors[-1]
    assert len(model.seen) == 2


def test_other_provider_errors_are_not_retried():
    errors = [bad_request("json_validate_failed")]
    model, graph = agent(errors)
    with pytest.raises(BadRequestError):
        graph.invoke({"messages": [("user", "Forecast")]})
    assert len(model.seen) == 1
