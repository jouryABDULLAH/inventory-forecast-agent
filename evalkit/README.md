# evalkit

Runs an eval suite as a Phoenix experiment and saves what was run and what failed. The project
owns its datasets, tasks and graders; evalkit only knows Phoenix.

```
python -m evalkit run [suite] [--reps N] [--name NAME] [--dry-run N] [--cases ID,...] [--set KEY=VALUE ...]
python -m evalkit fetch <experiment-id>
python -m evalkit failures <run folder>
python -m evalkit analyze <run folder>
python -m evalkit scan
python -m evalkit diff <snapshot-id> [<snapshot-id>]
python -m evalkit restore <snapshot-id>
```

`run` does the eval run, then failure extraction, then error analysis.

## Project configuration (`pyproject.toml`)

```toml
[tool.evalkit]
suites = "agent_evals.suites"   # module that defines SUITES
default = "regression"          # suite used when none is given
prefix = "inventory"            # Phoenix dataset names: <prefix>-<suite>-<content hash>
model = "groq/minimaxai/minimax-m2.7"  # error analysis model, via LITELLM_BASE_URL/LITELLM_API_KEY
snapshots = "agent_evals/artifacts/snapshots"  # where snapshot.json files go
graph = "src/graph.py"          # file that builds the graph, for the component map

[tool.evalkit.prompts]          # name = "module:attribute": a string, or a function returning one
chatting = "src.prompts.chatting_prompt:CHATTING_PROMPT"

[tool.evalkit.agent]            # the agent's files by kind (globs); the scanner versions these
prompts = ["src/prompts/*.py"]
nodes = ["src/graph.py", "src/agents/*.py"]
tools = ["src/tools/*.py"]
schemas = ["src/schemas/*.py"]
```

## Suites

```python
SUITES = {
    "regression": {
        "dataset": "path/to/cases.json",   # required: {"cases": [...]}
        "task": task,                      # required: (input, metadata) -> output dict
        "evaluators": [grader, ...],       # required: (input, output, expected) -> result
        "examples": split,                 # optional: case -> (input, expected, metadata)
        "setup": setup,                    # optional: (settings) -> dict for the manifest
        "timeout": 600,                    # optional: seconds per task
        "agent_spec": "path/to/spec.md",   # optional: the agent's intended design, for error analysis
    },
}
```

- An evaluator's name in Phoenix is its function name.
- Without `examples`, a case's `input` becomes `{"input": case["input"]}`, its `expected` is the
  expected output, and every other key is metadata.
- `setup` runs before the experiment and receives the `--set` values. Use it to start tracing
  and apply project options; what it returns is saved in `manifest.json`.

## Multi-turn grading: `evalkit.per_turn.per_turn(grader, pass_name=None)`

Wraps a single-turn grader to grade every turn of a conversation. Shapes it expects:

```
input:    {"turns": ["user message 1", "user message 2", ...]}
expected: {"turns": [expected_1, expected_2, ...]}
output:   {"turns": [{"answer": "agent reply 1", ...}, ...]}
```

Each turn's grader gets `{"input": message, "history": [earlier user/assistant messages]}`.

## Output: `exp_results/<suite>-<name>/`

| File | Written by | Contents |
|---|---|---|
| `manifest.json` | `run`, `fetch` | experiment ID and URL, dataset, repetitions, evaluators, settings, setup metadata, `snapshot_id` |
| `results.json` | `run`, `fetch` | one row per case and repetition: input, expected, output or error, trace ID, evaluations |
| `failures.json` | `run`, `failures` | summary counts, then each failing run with its reasons, `consistent`/`flaky`, and spans |
| `error_analysis.json` | `run`, `analyze` | one issue per root cause (step `T<turn>-S<n>`, span, node, what went wrong), categories, failed analysis calls |
| `error_report.md` | `run`, `analyze` | categories by count, each with its issues |

`failures.json` and `error_report.md` start with the experiment's accuracy: runs and cases that
passed, and per evaluator the pass rate and mean score. `run` prints it too.

A run fails when its task errored, an evaluator errored, or any evaluator scored below 1.
A score of `None` ("not checked") is not a failure.

## Error analysis

One LLM call per failing case finds root causes in the first failing repetition's trace; one more
call groups them into categories, reusing the suite's previous categories so counts compare
between runs. Issues the grouping leaves out are listed as `uncategorized`.

## Versions (snapshots)

`run` scans the agent first. The snapshot ID is a hash of the files in `[tool.evalkit.agent]`
(uncommitted changes included) and each prompt's final text from `[tool.evalkit.prompts]`: the
same content always gives the same ID, and any change gives a new one. A run on unchanged
content reuses the existing snapshot.

Prompts are versioned in Phoenix by the scanner: evalkit imports each listed prompt (so it can
be built any way: f-strings, joined strings, text read from a file, a function) and, for a new
snapshot, pushes every prompt whose text differs from the newest version of `<prefix>-<name>`
as a new version described "evalkit snapshot <id>". The agent runs on its own prompts; no
registry or push step is needed.

- Git stores the files as a commit under `refs/evalkit/<id>`, outside every branch: not in
  `git log` or `git branch`, not pushed by default (`git push origin 'refs/evalkit/*'` shares
  them). Your index, branches and history are not touched.
- `<snapshots>/<id>/snapshot.json`: files by kind with their git blob IDs, prompt versions, the
  branch and commit it was taken on, and `runs` (folder, suite, experiment ID).
- The run's `manifest.json` has `snapshot_id`.
- `scan` and `run` print the agent's components, read from the files without running them, and
  a new snapshot saves them as `components`: each graph node with the state fields it reads and
  writes, the state fields, `@tool` functions, pydantic schemas and prompts. Keys built at
  runtime (such as `f"{name}_result"`) and state handled in other files don't show.

```
python -m evalkit diff a1b2c3d4e5f6 d4e5f6a1b2c3   # file and prompt changes between two versions
python -m evalkit diff a1b2c3d4e5f6                # from that version to the current files and prompts
python -m evalkit restore a1b2c3d4e5f6             # write its files back (scans the current state first)
```

`diff` shows file lines, then each changed prompt's final text. `restore` brings prompt files
back with the rest and doesn't delete files added after the snapshot (it lists them). Plain git works too:
`git diff refs/evalkit/<id1> refs/evalkit/<id2>`.
