"""Graders on run_task's output against a case's expected block.

Every grader takes (input, output, expected) and returns Phoenix's EvaluationResult (score 0 or 1
and an explanation, or only a label when the case is not checked). The LLM graders use one judge,
JUDGE_MODEL. Import after .env is loaded: the judge reads JUDGE_MODEL and the gateway settings.
"""

import os

from groq import BadRequestError
from langchain_groq import ChatGroq
from openevals.llm import create_llm_as_judge
from openevals.prompts import (
    CORRECTNESS_PROMPT, KNOWLEDGE_RETENTION_PROMPT, TASK_COMPLETION_PROMPT)
from phoenix.client.resources.experiments.types import ExperimentEvaluation as EvaluationResult

judge_model = ChatGroq(
    model=os.environ["JUDGE_MODEL"],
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
_retention = create_llm_as_judge(
    prompt=KNOWLEDGE_RETENTION_PROMPT,
    judge=judge_model,
    feedback_key="knowledge_retention",
)
_completion = create_llm_as_judge(
    prompt=TASK_COMPLETION_PROMPT,
    judge=judge_model,
    feedback_key="task_completion",
)


def _judge(evaluator, **inputs) -> dict:
    """Run an openevals judge; retry twice when the model skips its structured-output tool call."""
    for attempt in range(3):
        try:
            return evaluator(**inputs)
        except BadRequestError as error:
            if "tool_use_failed" not in str(error) or attempt == 2:
                raise


def _transcript(messages: list[dict]) -> str:
    return "\n\n".join(f"{m['role']}: {m['content']}" for m in messages)


def _conversation(input: dict, output: dict) -> str:
    return _transcript([message for text, turn in zip(input["turns"], output["turns"])
                        for message in ({"role": "user", "content": text},
                                        {"role": "assistant", "content": turn["answer"]})])


def tools_called(input: dict, output: dict, expected: dict) -> EvaluationResult:
    """Every expected tool was called (a subset check; order and extra calls are ignored).

    A list in expected.tools is a choice: any one of its tools counts.
    """
    missing = [tool for tool in expected["tools"]
               if not set([tool] if isinstance(tool, str) else tool) & set(output["tools"])]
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
    """Address fields as a sorted list: any order, but an address saved twice counts twice."""
    if key in ("recipient_email", "cc_email"):
        return sorted(address.strip().lower() for address in (value or "").split(",")
                      if address.strip())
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


def _question(input: dict) -> str:
    history = input.get("history")
    return (_transcript([*history, {"role": "user", "content": input["message"]}])
            if history else input["message"])


def answer_correct(input: dict, output: dict, expected: dict) -> EvaluationResult:
    """The LLM judge finds the answer correct against expected.answer, given any earlier messages."""
    result = _judge(_correctness, inputs=_question(input), outputs=output["answer"],
                    reference_outputs=expected["answer"])
    return EvaluationResult(score=float(result["score"]), explanation=result["comment"])


def knowledge_retained(input: dict, output: dict, expected: dict) -> EvaluationResult:
    """Conversation grader: the agent kept and applied what earlier turns established."""
    result = _judge(_retention, outputs=_conversation(input, output))
    return EvaluationResult(score=float(result["score"]), explanation=result["comment"])


def requests_completed(input: dict, output: dict, expected: dict) -> EvaluationResult:
    """Conversation grader: every user request in the conversation was fully completed."""
    result = _judge(_completion, outputs=_conversation(input, output))
    return EvaluationResult(score=float(result["score"]), explanation=result["comment"])
