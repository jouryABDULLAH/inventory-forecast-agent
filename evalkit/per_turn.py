"""Grade a conversation turn by turn with a single-turn grader."""

from phoenix.client.resources.experiments.types import ExperimentEvaluation as EvaluationResult


def per_turn(grader, pass_name: str | None = None):
    """Grade every turn of a conversation and report two results: "<grader>", the mean of the
    turn scores (0 to 1), and pass_name (default "<grader>_pass"), 1 only when every turn scored 1.

    input, output and expected hold a "turns" list; each output turn has an "answer". Each turn's
    grader gets {"message": the turn's user message, "history": the conversation so far}. A turn the conversation never reached scores
    0; "not checked" turns are left out of both. Both explanations list the turn scores and the
    first failure with its reason; their metadata holds per_turn and first_failed_turn.
    """
    name = grader.__name__
    pass_name = pass_name or f"{name}_pass"

    def evaluate(input, output, expected):
        results, history = [], []
        for number, (text, want) in enumerate(zip(input["turns"], expected["turns"]), start=1):
            if number > len(output["turns"]):
                results.append(EvaluationResult(score=0.0, explanation="not reached"))
                continue
            turn = output["turns"][number - 1]
            results.append(grader({"message": text, "history": [*history]}, turn, want))
            history += [{"role": "user", "content": text},
                        {"role": "assistant", "content": turn["answer"]}]
        scores = [result.get("score") for result in results]
        graded = [score for score in scores if score is not None]
        if not graded:
            return [EvaluationResult(name=name, label="not checked"),
                    EvaluationResult(name=pass_name, label="not checked")]
        failed = next((number for number, score in enumerate(scores, start=1)
                       if score is not None and score < 1), None)
        per_turn_scores = [None if score is None else int(score) for score in scores]
        explanation = f"turns: {per_turn_scores}; " + (
            f"first failure: turn {failed} ({results[failed - 1].get('explanation')})" if failed
            else "no failures")
        metadata = {"per_turn": per_turn_scores, "first_failed_turn": failed}
        return [EvaluationResult(name=name, score=sum(graded) / len(graded),
                                 explanation=explanation, metadata=metadata),
                EvaluationResult(name=pass_name, score=float(failed is None),
                                 explanation=explanation, metadata=metadata)]

    evaluate.__name__ = evaluate.__qualname__ = name
    evaluate.names = [name, pass_name]
    evaluate.grader = grader
    return evaluate
