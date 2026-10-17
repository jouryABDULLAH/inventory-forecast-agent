from evalkit.check import case_problems, grader_warnings
from evalkit.per_turn import per_turn

from evalkit import graders


def test_valid_cases_have_no_problems():
    assert case_problems([
        {"id": "a", "input": {"message": "hi"}, "expected": {"answer": "x"}, "category": "c"},
        {"id": "b", "input": {"message": "yo"}, "expected": {}}]) == []
    assert case_problems([
        {"id": "c", "input": {"turns": ["hi", "bye"]}, "expected": {"turns": [{}, {}]}}]) == []


def test_every_problem_is_listed_with_its_case():
    problems = case_problems([
        {"input": {"message": "no id"}, "expected": {}},
        {"id": "dup", "input": {"message": "a"}, "expected": {}},
        {"id": "dup", "input": {"message": "b"}, "expected": {}},
        {"id": "text", "input": "hi", "expected": "refund"},
        "not an object",
        {"id": "short", "input": {"turns": ["a", "b"]}, "expected": {"turns": [{}]}},
    ])
    assert problems == [
        'case #1: needs an "id" (text)',
        "case 'dup': the id is used 2 times",
        'case \'text\': "input" must be a JSON object, such as {"message": ...}',
        'case \'text\': "expected" must be a JSON object, such as {"answer": ...}',
        "case #5: not a JSON object",
        "case 'short': expected.turns must list one expectation per message (2)",
        "mixes single-turn and multi-turn cases; put them in separate files",
    ]


def test_warnings_for_built_in_graders_that_would_skip_cases():
    cases = [{"id": "a", "input": {}, "expected": {"answer": "x", "tools": []}},
             {"id": "b", "input": {}, "expected": {"label": "refund"}}]
    assert grader_warnings(cases, [graders.correctness, graders.tools_called]) == [
        "correctness: 1 of 2 expectations have no answer, so it marks them not checked",
        "tools_called: 1 of 2 expectations have no tools, so it marks them not checked"]
    turns = [{"id": "c", "input": {"turns": ["a", "b"]},
              "expected": {"turns": [{"answer": "x"}, {}]}}]
    assert grader_warnings(turns, [per_turn(graders.correctness)]) == [
        "correctness: 1 of 2 expectations have no answer, so it marks them not checked"]


def test_own_graders_get_no_warnings():
    def correctness(input, output, expected):
        return 1.0
    assert grader_warnings([{"id": "a", "input": {}, "expected": {}}], [correctness]) == []
