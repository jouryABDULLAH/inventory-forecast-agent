"""Graders on run_task's output against a case's expected block.

Every grader takes (input, output, expected) and returns Phoenix's EvaluationResult (score 0 or 1
and an explanation, or only a label when the case is not checked); answer_correct asks an LLM judge.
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


def tools_called(input: dict, output: dict, expected: dict) -> EvaluationResult:
    """Every expected tool was called (a subset check; order and extra calls are ignored)."""
    missing = [tool for tool in expected["tools"] if tool not in output["tools"]]
    return EvaluationResult(
        score=float(not missing),
        explanation=f"missing {missing}; called {output['tools']}" if missing
        else f"called {output['tools']}",
    )


def route_followed(input: dict, output: dict, expected: dict) -> EvaluationResult:
    """Every expected graph node ran."""
    missing = [node for node in expected["route"] if node not in output["route"]]
    return EvaluationResult(
        score=float(not missing),
        explanation=f"missing {missing}; ran {' → '.join(output['route'])}" if missing
        else f"ran {' → '.join(output['route'])}",
    )


def _field(key: str, value):
    """Address fields as a set: several recipients may be listed in any order."""
    if key in ("recipient_email", "cc_email"):
        return {address.strip().lower() for address in (value or "").split(",") if address.strip()}
    return value


def state_matches(input: dict, output: dict, expected: dict) -> EvaluationResult:
    """The saved email draft matches expected.state (no draft when it expects null)."""
    if expected["state"] is None:
        return EvaluationResult(label="not checked")
    draft, want = output["draft"], expected["state"]["draft"]
    ok = draft is None if want is None else (
        draft is not None and all(_field(key, draft.get(key)) == _field(key, value)
                                  for key, value in want.items()))
    got = draft and {key: draft.get(key) for key in ("recipient_email", "cc_email", "version")}
    return EvaluationResult(score=float(ok), explanation=f"expected draft {want}; got {got}")


def answer_correct(input: dict, output: dict, expected: dict) -> EvaluationResult:
    """The LLM judge finds the answer correct against expected.answer."""
    result = _correctness(
        inputs=input["input"],
        outputs=output["answer"],
        reference_outputs=expected["answer"],
    )
    return EvaluationResult(score=float(result["score"]), explanation=result["comment"])
