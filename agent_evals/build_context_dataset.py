"""Build the multi_turn_context dataset from the multi_turn_regression conversations.

    python -m agent_evals.build_context_dataset

Every turn from the second on becomes a case whose history and state are the thread after the
earlier turns, taken from a real agent run. Each earlier turn is run in the context built so far
and graded with tools_called, route_followed, state_matches and answer_correct; it is retried up
to three times until all pass. When a turn never passes, that conversation's later turns get no
case and are reported. A conversation's last turn is never run: no case needs its context.
Writes agent_evals/datasets/multi_turn_context_dataset.json after each conversation; a rerun
keeps the conversations already in it and builds the rest.
"""

import json
import time
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from agent_evals.graders import answer_correct, route_followed, state_matches, tools_called
from agent_evals.task import run_in_context

DATASETS = Path(__file__).parent / "datasets"
ATTEMPTS = 3
PAUSE_SECONDS = 5


def passed(input: dict, output: dict, expected: dict) -> bool:
    results = [grader(input, output, expected)
               for grader in (tools_called, route_followed, state_matches, answer_correct)]
    return all(result.get("score", 1.0) == 1.0 for result in results)


def main():
    conversations = json.loads((DATASETS / "multi_turn_regression_dataset.json")
                               .read_text(encoding="utf-8"))["cases"]
    path = DATASETS / "multi_turn_context_dataset.json"
    cases = json.loads(path.read_text(encoding="utf-8"))["cases"] if path.exists() else []
    built = {case["conversation"] for case in cases}
    for index, conversation in enumerate(c for c in conversations if c["id"] not in built):
        if index:
            time.sleep(PAUSE_SECONDS)
        history, state = [], {}
        turns = list(zip(conversation["input"]["turns"], conversation["expected"]["turns"],
                         conversation["turn_origins"]))
        for number, (message, expected, origin) in enumerate(turns, start=1):
            if number > 1:
                cases.append({
                    "id": f"{conversation['id']}-t{number}",
                    "input": {"message": message, "history": history, "state": state},
                    "expected": expected,
                    "conversation": conversation["id"],
                    "turn": number,
                    "source": conversation["source"],
                    "origin": origin,
                    "suite": "multi_turn_context",
                    "category": conversation["category"],
                    "grader": conversation["grader"],
                })
            if number == len(turns):
                break
            input = {"message": message, "history": history, "state": state}
            for attempt in range(1, ATTEMPTS + 1):
                output = run_in_context(input, case_id=conversation["id"])
                if passed(input, output, expected):
                    break
                print(f"{conversation['id']} t{number}: attempt {attempt} failed")
            else:
                break
            history = [{"role": "user" if m.type == "human" else "assistant", "content": m.text}
                       for m in output["messages"] if m.type in ("human", "ai")]
            state = output["state"]
        print(f"{conversation['id']}: {sum(c['conversation'] == conversation['id'] for c in cases)}"
              f" of {len(turns) - 1} cases")
        path.write_text(
            json.dumps({"cases": cases}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    missing = sorted({f"{c['id']}-t{number}" for c in conversations
                      for number in range(2, len(c["input"]["turns"]) + 1)}
                     - {case["id"] for case in cases})
    print(f"{len(cases)} cases; no context for {len(missing)}: {missing}")


if __name__ == "__main__":
    main()
