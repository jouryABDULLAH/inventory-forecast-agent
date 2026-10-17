"""Built-in graders for any agent whose cases follow the case schema.

    from evalkit.graders import correctness, hallucination, tools_called

correctness and hallucination are Phoenix's classic LLM judges (QA_PROMPT_TEMPLATE and
HALLUCINATION_PROMPT_TEMPLATE, run with llm_classify), which read a plain-text label, so they
work with any chat model. The judge is [tool.evalkit] model on Groq, with GROQ_API_KEY. The
question is input["message"] (else the whole input), the answer is
output["answer"] (else the whole output).

- correctness: the answer is correct against expected["answer"]. 1 = correct.
- hallucination: the answer is supported by expected["context"] (else expected["answer"]).
  1 = factual, 0 = hallucinated.
- tools_called: every tool in expected["tools"] is in output["tools"], which the task returns.
  An item that is a list means any one of those tools. No LLM.

A case without the expected key is "not checked" (no score). Each works with per_turn.
"""

import json
import os
from functools import cache

import pandas as pd
from phoenix.client.resources.experiments.types import ExperimentEvaluation as EvaluationResult
from phoenix.evals import (HALLUCINATION_PROMPT_RAILS_MAP, HALLUCINATION_PROMPT_TEMPLATE,
                           QA_PROMPT_RAILS_MAP, QA_PROMPT_TEMPLATE, OpenAIModel, llm_classify)

from evalkit.run import config


@cache
def judge() -> OpenAIModel:
    if not os.environ.get("GROQ_API_KEY"):
        raise ValueError("the built-in judges run on Groq: set GROQ_API_KEY (e.g. in .env)")
    return OpenAIModel(model=config()["model"],
                       base_url="https://api.groq.com/openai/v1",
                       api_key=os.environ["GROQ_API_KEY"])


def text(value, key: str) -> str:
    if isinstance(value, dict) and isinstance(value.get(key), str):
        return value[key]
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def classify(template, rails: dict, question: str, answer: str,
             reference: str) -> tuple[str, str]:
    row = pd.DataFrame([{"input": question, "output": answer, "reference": reference}])
    result = llm_classify(data=row, template=template, model=judge(),
                          rails=list(rails.values()), provide_explanation=True,
                          verbose=False).iloc[0]
    if result["label"] not in rails.values():
        raise ValueError(f"the judge's answer has none of {list(rails.values())}: "
                         f"{result.get('explanation')}")
    return result["label"], result["explanation"]


def correctness(input: dict, output: dict, expected: dict) -> EvaluationResult:
    """Phoenix's QA correctness: the answer is correct against expected["answer"]."""
    if not expected.get("answer"):
        return EvaluationResult(label="not checked", explanation="no expected answer")
    label, explanation = classify(QA_PROMPT_TEMPLATE, QA_PROMPT_RAILS_MAP,
                                  text(input, "message"), text(output, "answer"),
                                  text(expected, "answer"))
    return EvaluationResult(score=float(label == "correct"), label=label, explanation=explanation)


def hallucination(input: dict, output: dict, expected: dict) -> EvaluationResult:
    """Phoenix's hallucination check: the answer is supported by expected["context"], else
    expected["answer"]. 1 = factual."""
    reference = expected.get("context") or expected.get("answer")
    if not reference:
        return EvaluationResult(label="not checked", explanation="no expected context or answer")
    label, explanation = classify(HALLUCINATION_PROMPT_TEMPLATE, HALLUCINATION_PROMPT_RAILS_MAP,
                                  text(input, "message"), text(output, "answer"),
                                  reference if isinstance(reference, str)
                                  else json.dumps(reference, ensure_ascii=False))
    return EvaluationResult(score=float(label == "factual"), label=label, explanation=explanation)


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
