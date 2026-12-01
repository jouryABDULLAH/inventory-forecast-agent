# evalkit: from install to the first run

Everything runs from the project's root, in its own environment, with Phoenix running locally.

## 1. Install the package

evalkit lives in a private GitHub repo, installed by tag. You need read access to the repo
(your GitHub account; git asks you to sign in the first time).

```
uv add "agent-evalkit @ git+https://github.com/jouryABDULLAH/agent-evalkit" --tag v0.1.2
```

or with pip:

```
pip install "agent-evalkit @ git+https://github.com/jouryABDULLAH/agent-evalkit@v0.1.2"
```

Never put a token in `pyproject.toml` or the lock file; they're committed.

The agent's traces need the OpenInference instrumentor of its framework, here
`openinference-instrumentation-langchain` (`doctor` names any that are missing).

## 2. Set it up

```
evalkit init
```

Creates what's missing: `evals/task.py` (a template), `evals/datasets/example.json` (one
example case) and a `[tool.evalkit]` section in `pyproject.toml` with the settings as comments.
Then it finds the entry file and runs `doctor`. Existing files are left alone.

```
evalkit doctor
```

Checks, and says how to fix each problem: a git repository (snapshots are stored in git),
`GROQ_API_KEY` and the model, Phoenix reachable (offers to start a local one), the entry file,
the tracing packages, `evals/task.py` importable, the datasets valid.

```
evalkit detect
```

Finds the agent's entry file (deterministic first, then one LLM review) and suggests folders to
exclude; writes the answer to `[tool.evalkit]` after you accept it. `scan` and `run` rerun it
on their own when files are added, removed or moved.

```
evalkit scan
```

Records the agent's current version: its files (nodes, tools, schemas, prompts), the state
fields each node reads and writes, and every prompt's text. A new version pushes each changed
prompt to Phoenix as a new version (`<prefix>-<name>`, v1, v2, ...).

A prompt the scanner doesn't find (or one you want under another name) is named in
`pyproject.toml`, as `module:ATTRIBUTE`:

```toml
[tool.evalkit.prompts]
email = "src.prompts.email_prompt:EMAILING_PROMPT"
```

```
evalkit phoenix start      # a local Phoenix in the background; evalkit phoenix stop ends it
evalkit ui                 # http://127.0.0.1:8765: runs, compare, cases, versions
```

## 3. Add a suite

A suite is one file: `evals/datasets/<suite>.json`. The file name is the suite name.

```json
{"cases": [
  {"id": "sales-riyadh-total",
   "input": {"message": "كم مبيعات فرع الرياض؟"},
   "expected": {"answer": "...", "tools": [["get_sales_summary", "get_sales_breakdown"]],
                "route": ["analysis"], "state": null}}
]}
```

`id`, `input` and `expected` are fixed; any other key is metadata. A multi-turn case has
`input.turns` (the messages) and `expected.turns` (one expectation per message).

```
evalkit check              # validates every suite's cases
```

## 4. Write the task: `evals/task.py`

evalkit calls `task(input, metadata)` for each case and grades what it returns. The task runs
the agent on the case's input and returns what the graders read:

```python
def task(input, metadata):
    ...                     # run the agent on input["message"] (or input["turns"])
    return {"answer": reply, "route": nodes_that_ran, "tools": tools_called, "draft": draft}
```

For a multi-turn case, play `input["turns"]` on one conversation and return
`{"turns": [one output per message]}`.

## 5. Define the graders: `evals/graders.py`

A grader is a function `(input, output, expected)` that returns a score (1 = pass). The
built-in ones (`correctness`, `hallucination`, `tools_called`) run when none are listed; this
project needs its own, which read `route` and `state`:

```python
def route_followed(input, output, expected):
    """Every expected graph node ran."""
    missing = [node for node in expected["route"] if node not in output["route"]]
    return EvaluationResult(score=float(not missing), explanation=...)
```

List them in `pyproject.toml`:

```toml
[tool.evalkit]
graders = ["evals.graders:tools_called", "evals.graders:answer_correct",
           "evals.graders:route_followed", "evals.graders:state_matches"]
```

For a multi-turn suite, write graders for one message: evalkit grades every turn with them.

## 6. Run

```
evalkit run regression                  # the suite, as a Phoenix experiment
evalkit run regression --reps 2         # repetitions, to tell flaky from consistent
evalkit run regression --cases a,b      # only these cases
```

Each run scans first (so the experiment is tied to the agent's version), saves the results
in `exp_results/<suite>-<name>/`, extracts the failures with their traces, and writes the error
report (`error_report.md`: one issue per root cause, grouped by category).

## 7. The loop

```
evalkit run regression            # fails
evalkit diff latest~1 latest      # what changed between two versions (prompts as text)
(edit the prompt)
evalkit run regression            # passes; compare the two runs in the UI
evalkit promote latest            # tags this version's prompts "production" in Phoenix
evalkit history                   # versions, their runs and promotions
```

`add-case <trace-id> --suite regression` turns a Phoenix trace into a case (marked
"needs review" until its expected is corrected); `grade <experiment>` re-grades stored outputs
without running the agent.

## 8. Prompt 'promotion'

- evalkit promote latest --prompt route: only that prompt.
- evalkit promote <experiment-id>: the snapshot a specific experiment ran on, so you promote exactly what passed.
- evalkit promote latest --tag staging: another tag.
- evalkit history: shows which versions are production now and the promotion log.
