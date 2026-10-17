"""Translation contracts, protected data and the pre-send boundary (no network)."""

import json
from types import SimpleNamespace

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langchain_core.tools import ToolException
from langgraph.prebuilt.tool_node import ToolCallRequest

from src.agents.translation import Translator
from src.middlewares.email_language import EmailLanguageMiddleware


def translator(**response):
    return Translator(FakeMessagesListChatModel(responses=[
        AIMessage(content=json.dumps(response, ensure_ascii=False))
    ]))


def test_translation_preserves_values_and_table():
    original = "| Product | Units |\n|---|---|\n| SKU-1001 | 37.6 |\nDraft P-0001"
    translated = "| الصنف | الوحدات |\n|---|---|\n| SKU-1001 | 37.6 |\nمسودة P-0001"
    assert translator(text=translated).translate(original, "Arabic") == translated


@pytest.mark.parametrize("changed", ["Quantity 38", "Quantity 37.60", "Quantity"])
def test_changed_quantities_fall_back_to_the_exact_original(changed):
    # Requirement change: a rejected translation is retried once, then the original is shown.
    assert translator(text=changed).translate("Quantity 37.6", "Arabic") == "Quantity 37.6"


def test_truncated_translation_json_falls_back_to_the_exact_original():
    cut = Translator(FakeMessagesListChatModel(responses=[AIMessage(content='{"text": "## Sup')]))
    assert cut.translate("## Supply proposal 37.6", "Arabic") == "## Supply proposal 37.6"


def test_already_matching_text_remains_exact():
    text = "تم إرسال التقرير إلى `a@example.com`."
    assert translator(text=text).translate(text, "Arabic") == text


def test_language_resolution_can_separate_email_language():
    result = translator(response_language="Arabic", email_language="French").resolve(
        "اشرح بالعربي وأرسل البريد بالفرنسية"
    )
    assert result == {"response_language": "Arabic", "email_language": "French"}


def test_arabic_explicit_english_request_overrides_detected_language():
    result = translator(response_language="Arabic", email_language="English").resolve(
        "ابعث ملخص مبيعات القصيم بالانجليزي على jours-222@outlook.com"
    )
    assert result == {"response_language": "English", "email_language": "English"}


def request():
    return ToolCallRequest(
        tool_call={"name": "send_email", "id": "email-1", "type": "tool_call", "args": {
            "recipient_email": "a@example.com", "subject": "Report", "content": "Sold 37",
        }}, tool=None, state={}, runtime=SimpleNamespace(config={
            "configurable": {"email_language": "Arabic"},
        }),
    )


@pytest.mark.parametrize("asynchronous", [False, True])
async def test_email_translated_before_handler_and_recipient_preserved(asynchronous):
    model = FakeMessagesListChatModel(responses=[
        AIMessage(content=json.dumps({"text": "التقرير"})),
        AIMessage(content=json.dumps({"text": "بيع 37"})),
    ])
    middleware = EmailLanguageMiddleware(Translator(model))
    original = request()
    seen = []

    def handler(prepared):
        seen.append(prepared.tool_call["args"])

    async def async_handler(prepared):
        handler(prepared)

    if asynchronous:
        await middleware.awrap_tool_call(original, async_handler)
    else:
        middleware.wrap_tool_call(original, handler)
    assert seen == [{"recipient_email": "a@example.com", "subject": "التقرير", "content": "بيع 37"}]
    assert original.tool_call["args"]["subject"] == "Report"


def test_translation_failure_prevents_send():
    middleware = EmailLanguageMiddleware(translator(text="Invented 99"))
    sent = []
    with pytest.raises(ToolException, match="was not sent"):
        middleware.wrap_tool_call(request(), lambda prepared: sent.append(prepared))
    assert sent == []


def test_graph_stores_displayed_translation_and_retains_original_analysis():
    from src.config import Settings
    from src.graph import build_graph
    from workflow_helpers import ScriptedModel, analysis_flow

    class RecordingTranslator:
        def resolve(self, message, previous, config):
            return {"response_language": "Arabic", "email_language": "Arabic"}

        def translate(self, text, language, config):
            assert language == "Arabic"
            assert text == "Sold 37"
            return "بيع 37"

    graph = build_graph(
        model=ScriptedModel(responses=analysis_flow(text="Sold 37")), tools=[],
        settings=Settings(_env_file=None), translator=RecordingTranslator(),
    )
    result = graph.invoke({"messages": [("user", "حلل المبيعات")]})
    assert result["messages"][-1].text == "بيع 37"
    assert result["analysis_result"]["summary"] == "Sold 37"
    assert result["response_language"] == "Arabic"


def test_address_followup_passes_previous_language_to_resolver():
    class CaptureModel:
        def invoke(self, messages, config):
            payload = json.loads(messages[-1][1])
            assert payload["message"] == "a@example.com"
            assert payload["previous"]["response_language"] == "Arabic"
            return AIMessage(content=json.dumps(payload["previous"]))

    previous = {"response_language": "Arabic", "email_language": "French"}
    assert Translator(CaptureModel()).resolve("a@example.com", previous) == previous


def draft_edit(subject, latest, draft_id="E-1"):
    args = {"recipient_email": "a@example.com", "subject": subject, "content": "Sold 37"}
    if draft_id:
        args["draft_id"] = draft_id
    return ToolCallRequest(
        tool_call={"name": "draft_email", "id": "draft-1", "type": "tool_call", "args": args},
        tool=None, state={}, runtime=SimpleNamespace(config={"configurable": {
            "email_language": "Arabic", "latest_user_message": latest}}),
    )


@pytest.mark.parametrize("subject,latest,draft_id,expected", [
    # A subject the user dictated for an edit stays exactly as written.
    ("Weekly sales", "change the subject to Weekly sales", "E-1", "Weekly sales"),
    # Not dictated: translated as before.
    ("Weekly sales", "make it more formal", "E-1", "المبيعات الأسبوعية"),
    # A new draft is not an edit: translated as before.
    ("Weekly sales", "change the subject to Weekly sales", None, "المبيعات الأسبوعية"),
])
def test_dictated_subject_kept_only_for_draft_edits(subject, latest, draft_id, expected):
    responses = ([] if expected == subject else
                 [AIMessage(content=json.dumps({"text": "المبيعات الأسبوعية"}, ensure_ascii=False))])
    model = FakeMessagesListChatModel(responses=[
        *responses, AIMessage(content=json.dumps({"text": "بيع 37"}, ensure_ascii=False))])
    seen = []
    EmailLanguageMiddleware(Translator(model)).wrap_tool_call(
        draft_edit(subject, latest, draft_id), lambda prepared: seen.append(prepared.tool_call["args"]))
    assert seen[0]["subject"] == expected
    assert seen[0]["content"] == "بيع 37"
