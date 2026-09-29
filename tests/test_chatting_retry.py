import json

import httpx
import pytest
from groq import BadRequestError

import src.graph as workflow
from src.config import Settings
from langchain_core.messages import AIMessage
from workflow_helpers import ScriptedModel, answer, call, intake, reply, report, route
from test_graph import query_sales


def bad_request(code="json_validate_failed", nested=False):
    body = {"code": code, "message": "Invalid response"}
    return BadRequestError(
        "Invalid response",
        response=httpx.Response(400, request=httpx.Request("POST", "https://example.test")),
        body={"error": body} if nested else body,
    )


def inject_failures(monkeypatch, errors, phase):
    factory = workflow.chat_agent
    attempts = []

    def build(model, *args):
        agent = factory(model, *args)

        class Chatting:
            def invoke(self, payload, config):
                context = next(json.loads(m.content) for m in reversed(payload["messages"])
                               if m.type == "human" and m.content.startswith('{"task":'))
                if context["phase"] == phase:
                    attempts.append(list(payload["messages"]))
                    if len(attempts) <= len(errors):
                        raise errors[len(attempts) - 1]
                return agent.invoke(payload, config)

        return Chatting()

    monkeypatch.setattr(workflow, "chat_agent", build)
    return attempts


@pytest.mark.parametrize("failures", [1, 2])
def test_respond_retry_keeps_analysis_without_repeating_tools(monkeypatch, failures):
    # Respond runs after clarification/failure/email; completed analysis ends without chatting.
    errors = [bad_request(nested=i == 0) for i in range(failures)]
    attempts = inject_failures(monkeypatch, errors, "respond")
    graph = workflow.build_graph(
        model=ScriptedModel(responses=[
            intake(), route("analysis"), call("query_sales"), AIMessage(content="How many days?"),
            report(status="needs_input", question="How many days?"), answer("How many days?"),
        ]),
        tools=[query_sales], settings=Settings(_env_file=None),
    )
    if failures == 2:
        # The empty-reply fallback was disabled with analysis_generated_this_turn.
        with pytest.raises(BadRequestError):
            graph.invoke({"messages": [("user", "Sales")]})
        assert len(attempts) == 2
        return
    result = graph.invoke({"messages": [("user", "Sales")]})
    assert len(attempts) == 2
    assert attempts[1][-1].type == "system"
    assert "ChatReply JSON" in attempts[1][-1].content
    assert result["analysis_result"]["question"] == "How many days?"
    assert len(result["analysis_result"]["tool_results"]) == 1
    assert len(result["result_history"]) == 1
    assert result["messages"][-1].content == "How many days?"


@pytest.mark.parametrize("errors,count", [
    ([bad_request(), bad_request()], 2),
    ([bad_request("tool_use_failed")], 1),
    ([RuntimeError("Unexpected failure")], 1),
    ([bad_request(), bad_request("tool_use_failed")], 2),
])
def test_intake_and_unrelated_errors_propagate(monkeypatch, errors, count):
    attempts = inject_failures(monkeypatch, errors, "intake")
    graph = workflow.build_graph(model=ScriptedModel(responses=[reply("Hello")]),
                                 tools=[], settings=Settings(_env_file=None))
    with pytest.raises(type(errors[-1])) as raised:
        graph.invoke({"messages": [("user", "Hi")]})
    assert raised.value is errors[-1]
    assert len(attempts) == count


def test_intake_retry_can_succeed(monkeypatch):
    attempts = inject_failures(monkeypatch, [bad_request()], "intake")
    graph = workflow.build_graph(model=ScriptedModel(responses=[reply("Hello")]),
                                 tools=[], settings=Settings(_env_file=None))
    result = graph.invoke({"messages": [("user", "Hi")]})
    assert len(attempts) == 2
    assert result["messages"][-1].content == "Hello"
