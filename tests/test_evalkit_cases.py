import json

from evalkit.cases import default_case, messages


def test_messages_from_the_common_shapes():
    assert messages(json.dumps({"messages": [["user", "hi"]]})) == [("user", "hi")]
    assert messages(json.dumps({"messages": [
        {"type": "human", "content": "q"},
        {"type": "ai", "data": {"content": "a", "type": "ai"}},
        {"role": "assistant", "content": [{"type": "text", "text": "b"}]},
        {"role": "tool", "content": "ignored"}]})) == [("user", "q"), ("assistant", "a"),
                                                       ("assistant", "b")]
    assert messages("plain question") == [("user", "plain question")]
    assert messages(json.dumps([{"role": "user", "content": "x"}])) == [("user", "x")]


def span(name, kind, start, **attributes):
    return {"name": name, "span_kind": kind, "start_time": start, "attributes": attributes,
            "context": {"trace_id": "t1", "span_id": name}}


def test_a_trace_becomes_a_case():
    root = span("agent", "CHAIN", "1",
                **{"input.value": json.dumps({"messages": [["user", "earlier"], ["ai", "reply"],
                                                           ["user", "now"]]}),
                   "output.value": json.dumps({"messages": [{"type": "ai", "content": "done"}]})})
    spans = [root, span("search", "TOOL", "3"), span("lookup", "TOOL", "2")]
    assert default_case(root, spans) == {
        "input": {"message": "now", "history": [{"role": "user", "content": "earlier"},
                                                {"role": "assistant", "content": "reply"}]},
        "expected": {"answer": "done", "tools": ["lookup", "search"]}}


def test_a_trace_with_plain_text_and_no_tools():
    root = span("fn", "CHAIN", "1", **{"input.value": "hello", "output.value": "hi there"})
    assert default_case(root, [root]) == {"input": {"message": "hello"},
                                          "expected": {"answer": "hi there"}}
