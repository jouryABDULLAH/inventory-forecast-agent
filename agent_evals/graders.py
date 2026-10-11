"""Graders on run_task's output against a case's expected block.

The code graders return Phoenix's EvaluationResult (score 0 or 1, explanation);
answer_correct asks an LLM judge.
Import after .env is loaded: the judge reads JUDGE_MODEL and the gateway settings.
"""

import os

from langchain_groq import ChatGroq
from openevals.llm import create_llm_as_judge
from openevals.prompts import CORRECTNESS_PROMPT
from phoenix.client.resources.experiments.types import ExperimentEvaluation as EvaluationResult

judge_model = ChatGroq(
    model=os.environ["JUDGE_MODEL"],  # A gateway model of a different family than the agent.
    base_url=os.environ["LITELLM_BASE_URL"].strip().rstrip("/"),
    api_key=os.environ["LITELLM_API_KEY"], # type: ignore
    temperature=0,
)

# The judge compares the agent's answer against expected.answer
_correctness = create_llm_as_judge(
    prompt=CORRECTNESS_PROMPT,
    judge=judge_model,
    feedback_key="correctness",
)


def tools_called(output: dict, expected: dict) -> EvaluationResult:
    """Every expected tool was called (a subset check; order and extra calls are ignored)."""
    missing = [tool for tool in expected["tools"] if tool not in output["tools"]]
    return EvaluationResult(
        score=float(not missing),
        explanation=f"missing {missing}; called {output['tools']}" if missing
        else f"called {output['tools']}",
    )


def route_followed(output: dict, expected: dict) -> EvaluationResult:
    """Every expected graph node ran."""
    missing = [node for node in expected["route"] if node not in output["route"]]
    return EvaluationResult(
        score=float(not missing),
        explanation=f"missing {missing}; ran {' → '.join(output['route'])}" if missing
        else f"ran {' → '.join(output['route'])}",
    )


def answer_correct(input: dict, output: dict, expected: dict) -> bool:
    return _correctness(
        inputs=input["input"],
        outputs=output["answer"],
        reference_outputs=expected["answer"],
    )["score"]
