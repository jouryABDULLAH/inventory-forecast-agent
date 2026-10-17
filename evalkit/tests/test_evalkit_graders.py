from evalkit.graders import correctness, hallucination, text, tools_called
from evalkit.per_turn import per_turn


def test_tools_called_with_alternatives():
    expected = {"tools": ["search", ["sales_summary", "sales_breakdown"]]}
    assert tools_called({}, {"tools": ["search", "sales_breakdown"]}, expected)["score"] == 1.0
    result = tools_called({}, {"tools": ["search"]}, expected)
    assert result["score"] == 0.0
    assert result["explanation"] == "missing [['sales_summary', 'sales_breakdown']]; called ['search']"


def test_cases_without_the_expected_key_are_not_checked():
    assert "score" not in tools_called({}, {"tools": []}, {"answer": "x"})
    assert correctness({"message": "q"}, {"answer": "a"}, {"tools": []})["label"] == "not checked"
    assert hallucination({"message": "q"}, {"answer": "a"}, {})["label"] == "not checked"


def test_question_and_answer_fall_back_to_the_whole_object():
    assert text({"message": "hi"}, "message") == "hi"
    assert text({"query": "hi", "lang": "ar"}, "message") == '{"query": "hi", "lang": "ar"}'
    assert text("plain", "answer") == "plain"


def test_tools_called_per_turn():
    grade = per_turn(tools_called)
    results = grade({"turns": ["a", "b"]},
                    {"turns": [{"answer": "x", "tools": ["t1"]}, {"answer": "y", "tools": []}]},
                    {"turns": [{"tools": ["t1"]}, {"tools": ["t2"]}]})
    assert [(result["name"], result["score"]) for result in results] == [
        ("tools_called", 0.5), ("tools_called_pass", 0.0)]
