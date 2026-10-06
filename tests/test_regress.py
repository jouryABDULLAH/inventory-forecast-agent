"""Regression runner logic: suite validation, checks and comparison. No model calls."""

import json

import pytest

from regression import regress


def turn(draft=None, paused=False, sent=False, reply="Done"):
    return {"turn_id": 1, "draft": draft, "paused": paused, "sent": sent, "reply": reply}


DRAFT = {"version": 2, "recipient_email": "a@example.com, b@example.com",
         "subject": "Riyadh report", "content": "- Riyadh sold 52 units"}


@pytest.mark.parametrize("check, passed", [
    ({"field": "draft.version", "equals": 2}, True),
    ({"field": "draft.version", "equals": 3}, False),
    ({"field": "draft.recipient_email", "contains": "b@example.com"}, True),
    ({"field": "draft.content", "excludes": "|"}, True),
    ({"field": "draft.content", "excludes": "Riyadh"}, False),
    ({"field": "draft.cc_email", "equals": ""}, True),  # No Cc reads as an empty string.
    ({"field": "draft", "equals": True}, True),
    ({"field": "sent", "equals": False}, True),
])
def test_checks_against_a_draft(check, passed):
    result = regress.evaluate({"after": 1, **check}, turn(DRAFT))
    assert result["passed"] is passed
    assert "actual" in result


def test_text_checks_fail_when_there_is_no_draft():
    for operator in ("contains", "excludes"):
        result = regress.evaluate({"after": 1, "field": "draft.subject", operator: "x"}, turn())
        assert result == {"after": 1, "field": "draft.subject", operator: "x",
                          "actual": None, "passed": False}


@pytest.mark.parametrize("check", [
    {"after": 1, "field": "draft.colour", "equals": 1},           # Unknown field.
    {"after": 1, "field": "draft.version", "equals": 1, "contains": "1"},  # Two operators.
    {"after": 1, "field": "draft.version", "contains": "1"},      # contains on a number.
    {"after": 3, "field": "draft", "equals": True},               # No turn 3.
])
def test_invalid_suites_are_rejected_before_running(tmp_path, monkeypatch, check):
    monkeypatch.setattr(regress, "SUITES", tmp_path)
    (tmp_path / "bad.json").write_text(json.dumps(
        {"cases": [{"id": "X", "turns": ["one", "two"], "checks": [check]}]}), encoding="utf-8")
    with pytest.raises(ValueError):
        regress.load_suite("bad")


def test_the_shipped_suites_are_valid():
    for path in regress.SUITES.glob("*.json"):
        assert regress.load_suite(path.stem)["cases"]


def report(label, passes):
    """A saved run: one case, one check, one result per repeat."""
    check = {"after": 1, "field": "draft", "equals": True}
    return {"label": label, "suite": "drafts", "repeat": len(passes), "code_version": "abc",
            "prompt_hash": "123", "results": [
                {"case": "E1", "repeat": number, "turn_ids": [], "error": None,
                 "checks": [{**check, "actual": passed, "passed": passed}]}
                for number, passed in enumerate(passes, 1)]}


@pytest.mark.parametrize("before, after, change", [
    ([False, False, False], [True, True, True], "| 0/3 | 3/3 | improved |"),
    ([True, True, True], [True, False, False], "| 3/3 | 1/3 | **regressed** |"),
    ([True, True, False], [True, True, True], "| 2/3 | 3/3 | improved (noisy: one run) |"),
    ([True, True, True], [True, True, True], "| 3/3 | 3/3 |  |"),
])
def test_compare_marks_each_check(tmp_path, monkeypatch, before, after, change):
    monkeypatch.setattr(regress, "REPORTS", tmp_path)
    for label, passes in (("before", before), ("after", after)):
        (tmp_path / f"{label}.json").write_text(json.dumps(report(label, passes)), encoding="utf-8")
    text = regress.compare("before", "after")
    assert change in text
    assert (tmp_path / "before__vs__after.md").read_text(encoding="utf-8") == text


def test_case_pass_rate_needs_every_check_of_a_run():
    two_checks = report("x", [True, True])
    two_checks["results"][1]["checks"].append({"after": 1, "field": "sent", "equals": False,
                                               "actual": True, "passed": False})
    assert regress.rates(two_checks) == (2 / 3, 1 / 2)


class FakeAgent:
    """Streams one fixed final state per turn, the way the real graph streams values."""

    def __init__(self, states):
        self.states = iter(states)

    def stream(self, payload, config, **kwargs):
        self.payloads = [*getattr(self, "payloads", []), payload]
        state = next(self.states)
        yield (), "values", {key: value for key, value in state.items() if key != "__interrupt__"}
        if "__interrupt__" in state:
            yield (), "updates", {"__interrupt__": state["__interrupt__"]}


def test_run_case_records_turns_and_evaluates_checks(monkeypatch, isolated_runs_db):
    from langchain_core.messages import AIMessage

    monkeypatch.setattr(regress, "PAUSE_SECONDS", 0)
    draft = {"id": "E-1", "status": "draft", "recipient_email": "a@example.com",
             "subject": "Sales", "content": "52 units."}
    agent = FakeAgent([
        {"messages": [AIMessage(content="Draft ready.")], "pending_email": {**draft, "version": 1}},
        {"messages": [AIMessage(content="Updated.")],
         "pending_email": {**draft, "version": 2, "subject": "Report"}},
    ])
    case = {"id": "T", "turns": ["email it", "change the subject"], "checks": [
        {"after": 1, "field": "draft.version", "equals": 1},
        {"after": 2, "field": "draft.subject", "equals": "Report"},
        {"after": 2, "field": "reply", "equals": "Updated."},
        {"after": 2, "field": "sent", "equals": False},
    ]}
    result = regress.run_case(agent, case, "test", 1)
    assert result["error"] is None
    assert [check["passed"] for check in result["checks"]] == [True] * 4
    assert len(result["turn_ids"]) == 2 and all(result["turn_ids"])  # Saved to the run database.


def test_run_case_fails_remaining_checks_after_an_error(monkeypatch, isolated_runs_db):
    class Broken:
        def stream(self, *args, **kwargs):
            raise RuntimeError("boom")

    monkeypatch.setattr(regress, "PAUSE_SECONDS", 0)
    case = {"id": "T", "turns": ["one", "two"],
            "checks": [{"after": 2, "field": "draft", "equals": True}]}
    result = regress.run_case(Broken(), case, "test", 1)
    assert result["error"] == "turn 1: RuntimeError: boom"
    assert result["checks"][0]["passed"] is False


def test_a_paused_turn_is_rejected_before_the_next_message(monkeypatch, isolated_runs_db):
    from types import SimpleNamespace

    from langchain_core.messages import AIMessage

    monkeypatch.setattr(regress, "PAUSE_SECONDS", 0)
    approval = SimpleNamespace(value={"kind": "email", "message": "Approve?"})
    agent = FakeAgent([
        {"messages": [], "__interrupt__": [approval]},           # Turn 1 asks for approval.
        {"messages": [AIMessage(content="Not sent.")]},           # The rejection.
        {"messages": [AIMessage(content="Hello again.")]},        # Turn 2.
    ])
    case = {"id": "T", "turns": ["send it", "hi"], "checks": [
        {"after": 1, "field": "paused", "equals": True},
        {"after": 1, "field": "reply", "equals": "Approve?"},
        {"after": 2, "field": "reply", "equals": "Hello again."},
    ]}
    result = regress.run_case(agent, case, "test", 1)
    assert [check["passed"] for check in result["checks"]] == [True] * 3
    assert agent.payloads[1].resume == {"decision": "rejected"}


def test_check_names_are_safe_in_a_markdown_table():
    name = regress.check_name({"after": 3, "field": "draft.content", "excludes": "|"})
    assert name == r"after 3: draft.content excludes '\|'"
