"""Provider JSON errors retry once without changing conversation context."""

from unittest.mock import Mock

import httpx
import pytest
from groq import BadRequestError
from langchain_core.messages import HumanMessage, SystemMessage

from src.graph import RouteDecision, _invoke_router
from src.prompts.router_prompt import ROUTER_PROMPT


def failure(code="json_validate_failed", nested=False):
    body = {"code": code}
    return BadRequestError(
        "Rejected",
        body={"error": body} if nested else body,
        response=httpx.Response(400, request=httpx.Request("POST", "https://example.test")),
    )


@pytest.mark.parametrize("nested", [False, True])
def test_retry_preserves_history_and_strengthens_instruction(nested):
    messages = [SystemMessage(content=ROUTER_PROMPT), HumanMessage(content="Explain the result")]
    decision = RouteDecision(route="chat")
    router = Mock()
    router.invoke.side_effect = [failure(nested=nested), decision]
    assert _invoke_router(router, messages) is decision
    assert router.invoke.call_count == 2
    retry = router.invoke.call_args.args[0]
    assert retry[1:] == messages[1:]
    assert "previous attempt was rejected" in retry[0].content
    assert messages[0].content == ROUTER_PROMPT


@pytest.mark.parametrize("nested", [False, True])
def test_second_json_failure_falls_back_to_chat(nested, caplog):
    router = Mock()
    router.invoke.side_effect = failure(nested=nested)
    assert _invoke_router(router, [SystemMessage(content=ROUTER_PROMPT)]) == RouteDecision(
        route="chat"
    )
    assert router.invoke.call_count == 2
    assert "falling back to chat" in caplog.text


@pytest.mark.parametrize("after_retry", [False, True])
@pytest.mark.parametrize("error", [failure("invalid_request_error"), RuntimeError("bug")])
def test_unrelated_failure_is_not_retried(after_retry, error, caplog):
    router = Mock()
    router.invoke.side_effect = [failure(), error] if after_retry else [error]
    with pytest.raises(type(error)) as raised:
        _invoke_router(router, [])
    assert raised.value is error
    assert router.invoke.call_count == (2 if after_retry else 1)
    assert "Router failed" in caplog.text


def test_success_is_not_retried():
    router = Mock()
    _invoke_router(router, [])
    router.invoke.assert_called_once_with([])
