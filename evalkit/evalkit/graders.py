"""Built-in graders for any agent whose cases follow the case schema.

    from evalkit.graders import correctness, hallucination, tools_called

correctness and hallucination keep the prompts of Phoenix's classic LLM judges (the QA and
hallucination templates of arize-phoenix-evals 2.x, which 3.x removed) without their "answer in
a single word" lines, run as phoenix.evals classifiers that ask for a JSON label and
explanation, so the judge model must support tool calling or structured output. The judge is
[tool.evalkit] model on Groq (evalkit/llm.py), through the openai client. The question is
input["message"] (else the whole input), the answer is output["answer"] (else the whole output).

- correctness: the answer is correct against expected["answer"]. 1 = correct.
- hallucination: the answer is supported by expected["context"] (else expected["answer"]).
  1 = factual, 0 = hallucinated.
- tools_called: every tool in expected["tools"] is in output["tools"], which the task returns.
  An item that is a list means any one of those tools. No LLM.

A case without the expected key is "not checked" (no score). Each works with per_turn.
"""

import json
from functools import cache

from phoenix.client.resources.experiments.types import ExperimentEvaluation as EvaluationResult
from phoenix.evals import LLM, ClassificationEvaluator, create_classifier

from evalkit import llm

QA_TEMPLATE = """
You are given a question, an answer and reference text. You must determine whether the
given answer correctly answers the question based on the reference text. Here is the data:
    [BEGIN DATA]
    ************
    [Question]: {input}
    ************
    [Reference]: {reference}
    ************
    [Answer]: {output}
    [END DATA]
"correct" means that the question is correctly and fully answered by the answer.
"incorrect" means that the question is not correctly or only partially answered by the
answer.
"""

HALLUCINATION_TEMPLATE = """
In this task, you will be presented with a query, a reference text and an answer. The answer is
generated to the question based on the reference text. The answer may contain false information. You
must use the reference text to determine if the answer to the question contains false information,
if the answer is a hallucination of facts. Your objective is to determine whether the answer text
contains factual information and is not a hallucination. A 'hallucination' refers to
an answer that is not based on the reference text or assumes information that is not available in
the reference text. "hallucinated" indicates that the answer
provides factually inaccurate information to the query based on the reference text. "factual"
indicates that the answer to the question is correct relative to the reference text, and does not
contain made up information. Please read the query and reference text carefully before determining
your response.

    [BEGIN DATA]
    ************
    [Query]: {input}
    ************
    [Reference text]: {reference}
    ************
    [Answer]: {output}
    ************
    [END DATA]

    Is the answer above factual or hallucinated based on the query and reference text?
"""


@cache
def judge(name: str) -> ClassificationEvaluator:
    model = LLM(provider="openai", client="openai", model=llm.model(),
                base_url="https://api.groq.com/openai/v1",
                api_key=llm.api_key("the built-in judges"))
    if name == "correctness":
        return create_classifier(name=name, prompt_template=QA_TEMPLATE, llm=model,
                                 choices={"correct": 1.0, "incorrect": 0.0})
    return create_classifier(name=name, prompt_template=HALLUCINATION_TEMPLATE, llm=model,
                             choices={"factual": 1.0, "hallucinated": 0.0})


def text(value, key: str) -> str:
    if isinstance(value, dict) and isinstance(value.get(key), str):
        return value[key]
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def classify(name: str, question: str, answer: str, reference: str) -> EvaluationResult:
    score = judge(name).evaluate({"input": question, "output": answer,
                                  "reference": reference})[0]
    if score.score is None:
        raise ValueError(f"the judge's answer has no label: {score.explanation}")
    return EvaluationResult(score=score.score, label=score.label, explanation=score.explanation)


def correctness(input: dict, output: dict, expected: dict) -> EvaluationResult:
    """The answer is correct against expected["answer"]."""
    if not expected.get("answer"):
        return EvaluationResult(label="not checked", explanation="no expected answer")
    return classify("correctness", text(input, "message"), text(output, "answer"),
                    text(expected, "answer"))


def hallucination(input: dict, output: dict, expected: dict) -> EvaluationResult:
    """The answer is supported by expected["context"], else expected["answer"]. 1 = factual."""
    reference = expected.get("context") or expected.get("answer")
    if not reference:
        return EvaluationResult(label="not checked", explanation="no expected context or answer")
    return classify("hallucination", text(input, "message"), text(output, "answer"),
                    reference if isinstance(reference, str)
                    else json.dumps(reference, ensure_ascii=False))


def tools_called(input: dict, output: dict, expected: dict) -> EvaluationResult:
    """Every tool in expected["tools"] is in output["tools"]; a list item means any one of
    those tools."""
    if "tools" not in expected:
        return EvaluationResult(label="not checked", explanation="no expected tools")
    called = set(output.get("tools") or [])
    missing = [tool for tool in expected["tools"]
               if not called & set(tool if isinstance(tool, list) else [tool])]
    return EvaluationResult(score=float(not missing),
                            explanation=f"missing {missing}; called {sorted(called)}"
                            if missing else f"called {sorted(called)}")
