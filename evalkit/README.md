# evalkit

Runs an eval suite as a Phoenix experiment and saves what was run and what failed. The project
owns its datasets, tasks and graders; evalkit only knows Phoenix.

```
python -m evalkit ui [--port 8765]
python -m evalkit phoenix start|stop
python -m evalkit run [suite] [--reps N] [--name NAME] [--dry-run N] [--cases ID,...] [--graders NAME,...] [--set KEY=VALUE ...]
python -m evalkit fetch <experiment-id>
python -m evalkit grade <experiment-id or run folder> [--graders NAME,...]
python -m evalkit check [suite ...]
python -m evalkit add-case [trace-id ...] --suite SUITE [--session ID] [--failures FOLDER [--cases ID,...]] [--project NAME]
python -m evalkit failures <run folder>
python -m evalkit analyze <run folder>
python -m evalkit scan
python -m evalkit history [--limit N]
python -m evalkit diff <snapshot> [<snapshot>] [--files]
python -m evalkit restore <snapshot> [--prompts]
python -m evalkit promote <snapshot> [--prompt NAME ...] [--tag TAG]
python -m evalkit pull [NAME ...] [--tag TAG]
```

Each command can also be run as `evalkit ...` (e.g. `evalkit run`), the command the package
installs; both run the same evalkit from the current environment.

A `<snapshot>` is a snapshot ID, `latest`, `latest~N` (N snapshots before the newest) or the ID
of an experiment that ran on it.

`run` does the eval run, then failure extraction, then error analysis. `--graders` runs only
those of the suite's graders (without it, all of them).

## The web UI: `ui`

```
python -m evalkit ui            # http://127.0.0.1:8765, this machine only
```

- **Runs**: every run with *cases passed* (every repetition of the case passed) and *attempts*
  (each repetition counted on its own); **New run** with the suite, name, repetitions, dry run,
  case IDs, which graders, and the suite's setup settings. A run's page shows each grader's
  score, the failures grouped by the error analysis' issues, each case's input, expected, output
  and verdicts, the full error report, and: add the failing cases you pick to a suite, re-grade
  with the graders you pick, redo failures and analysis.
- **Compare**: two runs' scores side by side and `diff` between their snapshots.
- **Cases**: each suite's cases with `check`'s problems; **Needs review** lists the cases made
  from traces: correct `expected`, then **Approve** (the mark goes) or **Discard** (the case goes).
  Nothing is written unless the file still passes `check`.
- **Versions**: cases passed per snapshot, the snapshots with their runs, **Diff**, **Restore**
  (all files or prompts only), each prompt's latest vs production version with **Promote** and
  **Pull**, and **Scan now**.
- On every screen: doctor's checks (with **Start Phoenix** when a local Phoenix is down) and, when
  the project's files were added, removed or moved, the entry question (it is asked there before
  a run or scan starts).

Buttons run the same command as the terminal (`python -m evalkit ...`) in the background, one at
a time, with its output shown live; steps that change files or Phoenix ask first.

## Install

evalkit is the package `agent-evalkit` (the folder `evalkit/`, with its own `pyproject.toml`; the
import and the command are `evalkit`). Python 3.11+.

```
pip install path/to/evalkit          # or: uv add path/to/evalkit
pip install -e path/to/evalkit       # editable: edits to evalkit apply without reinstalling
```

This repo installs it editable (`[tool.uv.sources]` in the root `pyproject.toml`). Tracing the
agent also needs the OpenInference instrumentor of its framework, e.g.
`openinference-instrumentation-langchain`; `doctor` names the ones missing.

Run a local Phoenix server from its own environment (`uv tool install arize-phoenix` or
`pipx install arize-phoenix`, then `phoenix serve`; or its Docker image), not from the agent's: installed next to evalkit, every evalkit command loads the
whole server (slow and about 350 MB more), and `doctor` flags it.

## Getting started

```
python -m evalkit init      # creates <evals>/task.py, datasets/example.json and [tool.evalkit]; finds the entry; runs doctor
python -m evalkit doctor    # checks git, GROQ_API_KEY and the model, Phoenix (offers to start it), entry, tracing, task.py, datasets
python -m evalkit phoenix start   # starts a local Phoenix (runs in the background, log in <snapshots>/phoenix.log)
python -m evalkit phoenix stop    # stops the Phoenix evalkit started; one started another way is left running
```

`init` never overwrites: existing files and an existing `[tool.evalkit]` stay as they are. `doctor`
reads `.env` and the environment and prints which variables are missing; it never writes them.
For a local Phoenix, only `GROQ_API_KEY` is needed; Phoenix Cloud also needs `PHOENIX_API_KEY` and
`PHOENIX_COLLECTOR_ENDPOINT`. Traces go to the Phoenix project `PHOENIX_PROJECT_NAME`, else `prefix`.

Optional: describe the agent's intended design (its purpose, tools, routing, what it must never
do) in `<evals>/agent_spec.md`; error analysis compares failures against it.

What a first-time user does. Steps marked ✅ are done by evalkit for you.

### Step 1 – Write your cases (one JSON file per suite)

Each case has an `id`, an `input` and an `expected`:

- **`input`**: whatever your agent needs to run the case.
- **`expected`**: whatever your graders will check, as a JSON object (`{"answer": …}`,
  `{"label": "refund"}`…). `input` is a JSON object too: Phoenix stores both that way.
- **Any other key** (`category`, `source`…) is **metadata** automatically. You don't define
  metadata separately; it's just labels for filtering and reports.

`python -m evalkit check` tells you what's wrong in a file, case by case (`run` checks first
too).

Decide per file whether it's single- or multi-turn:

- **Single-turn:** one message, one reply. `"input": {"message": "كم مبيعات الرياض؟"}`
- **Multi-turn:** several messages in one conversation.
  `"input": {"turns": ["hi", "summarize Riyadh", "send it"]}` and
  `"expected": {"turns": [one expectation per message]}`.

### Step 2 – Write the task: one function that runs your agent on one case

```python
def task(input):
    reply = my_agent.invoke(input["message"])
    return {"answer": reply}          # whatever your graders need to see
```

For multi-turn, play `input["turns"]` in one conversation and return
`{"turns": [output per message]}`.

### Step 3 – Write graders: functions that score the output against `expected`

```python
def answer_correct(output, expected):
    return float(expected["answer"].lower() in output["answer"].lower())   # 1 = pass
```

For multi-turn, write graders for one message: evalkit grades every message with them by
itself (`per_turn`).

Or start with evalkit's built-in graders, which work for any agent: `correctness` and
`hallucination` (Phoenix's LLM judges against `expected["answer"]`) and `tools_called` (against
`expected["tools"]`, with the task returning `output["tools"]`): `from evalkit.graders import …`.

### Step 4 – Put the files where evalkit looks ✅ *(no registering)*

```
evals/
  task.py              # task(): runs your agent on one case
  datasets/
    regression.json    # every file here is a suite, named after the file
```

That's it: `python -m evalkit run regression` runs `task()` on `regression.json` with the
built-in graders (`correctness`, `tools_called`) and says so. To use your own graders, a different
task for one suite, or another folder, add settings in `pyproject.toml` (see Suites).

### Step 5 – Turn on tracing ✅ *(evalkit does it)*

Done: `run` turns on tracing to Phoenix for every installed framework instrumentor
(LangChain, OpenAI, Anthropic, LlamaIndex…). A project that sets up its own tracing sets
`tracing = false` in `[tool.evalkit]`, so spans aren't recorded twice. Phoenix is the only supported trace
backend: error analysis reads the spans from Phoenix, so traces sent only to another backend
(LangSmith, Langfuse…) leave it nothing to read.

### Step 6 – Run

```
python -m evalkit run regression
```

That gives you results, failures, an error report and a versioned snapshot.

The first run also finds the agent's entry file (the file that builds it) and asks you to confirm
it before writing `entry` to `[tool.evalkit]`; see "Entry detection" in the evalkit README.

So **what you must think about is only steps 1–3**: what goes in, what you expect, and how to
judge it. Steps 4 and 5 need nothing from you.

The same steps are in `docs/startup_flow.md`.

## Project configuration (`pyproject.toml`)

```toml
[tool.evalkit]
evals = "evals"                 # folder: task.py and datasets/<suite>.json (default "evals")
graders = ["correctness", "my_evals.graders:route_followed"]   # every suite's graders (default: built-in correctness, tools_called)
setup = "my_evals.task:setup"   # optional: (settings) -> dict for the manifest, before each run
default = "regression"          # suite used when none is given
prefix = "inventory"            # Phoenix dataset names <prefix>-<suite>-<content hash> and the trace project (default: [project] name, else the folder)
model = "minimaxai/minimax-m2.7"       # Groq model for error analysis, entry detection and the built-in judges (GROQ_API_KEY; default openai/gpt-oss-120b)
snapshots = "agent_evals/artifacts/snapshots"  # where snapshot.json files go
commit_snapshots = false        # true: commit snapshots to share them (default: kept out of git)
tracing = true                  # false: the project sends its own traces to Phoenix
entry = "src/graph.py"          # the file the agent starts from (entry detection suggests it)
detect_with_llm = true          # false: entry detection without the LLM review

# optional overrides
roots = ["src"]                 # extra import roots (when code imports "prompts.x" for src/prompts/x.py)
include = ["src/plugins/*.py"]  # files to add (their imports are followed too)
exclude = ["src/service/*"]     # files to drop
ignore_prompts = ["system"]     # detected prompts to skip

[tool.evalkit.prompts]          # add a prompt, or rename a detected one: name = "module:attribute"
email = "src.prompts.email_prompt:EMAILING_PROMPT"
```

## Entry detection: `detect`

`entry` is the file the agent starts from; scan collects it and everything it imports. evalkit
suggests it, and writes it to `[tool.evalkit]` once you pick it (with tomlkit, keeping your
comments).

- **When:** the first `scan` or `run`, and again whenever a file or folder is added, removed or
  moved (content edits never trigger it). `python -m evalkit detect` runs it on demand.
- **Deterministic pass:** the graph `langgraph.json` names (with several, the one importing the
  others); else, following imports from `<evals>/task.py`, the nearest file that builds an agent
  (`StateGraph`, `create_agent`, `create_react_agent`, `Agent`, `Crew`, `.compile()`…); with
  no framework, the nearest file that uses a model client (`OpenAI()`, `ChatOpenAI`,
  `init_chat_model`…); when `task.py` reaches none, any project file outside tests that builds
  an agent.
- **LLM review** (`model` on Groq, off with `detect_with_llm = false`): agrees or suggests another
  entry, and suggests `exclude`s. Only excludes matching a file the entry brings in are shown, and
  never the entry itself. It gets file names and the first 100 lines of candidate files; nothing
  git ignores, no `.env` and no key or token file is sent.
- **Answer:** `1`/`2` picks, `n` keeps the current entry; excludes get their own `[Y/n]`. With a
  `src/` layout, `roots = ["src"]` is added with the entry. The answer is kept in
  `<snapshots>/detection.json` until the structure changes again.
- **No terminal** (CI, piped input): it prints the suggestion and keeps the current entry, or stops
  with the lines to add when there is none. `detect --accept 1` picks without asking.

## Suites

Every `<evals>/datasets/<name>.json` is the suite `<name>`, run with `task()` from
`<evals>/task.py`. Only a suite that differs needs settings:

```toml
[tool.evalkit.suites.analysis]
task = "my_evals.task:analysis_task"          # instead of <evals>/task.py:task
graders = ["correctness", "my_evals.graders:route_followed"]   # instead of [tool.evalkit] graders
conversation_graders = ["my_evals.graders:retained"]           # multi-turn: grade the whole conversation
timeout = 3600                                # seconds per task (default 600)
```

- A grader is a built-in name (`correctness`, `hallucination`, `tools_called`) or
  `"module:function"`. A grader's name in Phoenix is its function name.
- A suite with no graders listed (none for the suite, none in `[tool.evalkit]`) runs the built-in
  `correctness` and `tools_called`, and `run` prints that; list your own to replace them.
- **Multi-turn is detected**: when a suite's cases have `input.turns`, every grader is wrapped
  with `per_turn` (results `<grader>` and `<grader>_pass`). `conversation_graders` get the whole
  conversation as it is.
- A task takes `input` (and `metadata` if it wants the case's other keys) and returns the output
  dict the graders read.
- `<evals>/agent_spec.md`, if there, is the agent's intended design for error analysis.
- Cases follow the schema in Getting started: `input` and `expected` (JSON objects) go to Phoenix
  as they are, and every other key (`id` included) is metadata. A case that breaks it stops the
  run with its `id`.
- `setup` runs before the experiment and receives the `--set` values; what it returns is saved in
  `manifest.json`. Tracing is started by evalkit (see `tracing`).

## Checking cases: `check`

`check` validates the suites' case files (all, or the ones named) and lists every problem with
its case id; `run` does the same first and stops on an error, before anything reaches Phoenix.

- Errors: the file isn't JSON or has no `cases`; a case isn't an object, has no `id` or shares
  it; `input` or `expected` isn't a JSON object; `input.turns` isn't a list of messages or
  `expected.turns` doesn't have one entry per message; a file mixes single- and multi-turn cases.
- Warnings: cases a built-in grader of the suite will mark "not checked" (no `expected.answer`
  for `correctness`, no `expected.tools` for `tools_called`…).
- For editors: point a case file at `evalkit/case.schema.json` (e.g. `"$schema": "…"` at the top
  of the file, or your editor's JSON schema setting) to get the same basic rules while typing.

## Adding cases: `add-case`

```
python -m evalkit add-case 4f1c… 9a2b… --suite regression        # one case per trace
python -m evalkit add-case --session sess-123 --suite chat        # one multi-turn case per session
python -m evalkit add-case --failures exp_results/capability-x --suite regression   # a run's failing cases
```

- From a trace: `input.message` is the last user message in the root span's input (earlier
  messages become `input.history`), `expected.answer` the last assistant message of its output,
  `expected.tools` the tools its TOOL spans ran, in order. Common message shapes are read:
  `[role, text]`, `{"role", "content"}`, `{"type", "content"}`, `{"type", "data": {"content"}}`,
  plain text.
- From a session (Phoenix `session.id`): the session's traces, oldest first, become one case with
  `input.turns` and `expected.turns`.
- These are drafts: `expected` is what the agent did, so the case gets `"needs_review": true`
  (with the trace or session id and project). Correct `expected`, then remove the mark; `check`
  warns about every case still marked.
- `--failures` copies a run's failing cases as they are (input, expected, metadata), e.g. to
  keep a capability failure as a regression case; `--cases a,b` copies only those of them.
- Adding cases changes the suite's file, so its next run uses a new Phoenix dataset (the name
  holds the file's hash): earlier runs stay, but Phoenix only compares runs on one dataset.
- The cases go to `<evals>/datasets/<suite>.json` (made if missing); a case whose id is there is
  skipped. Traces are read from `--project`, else `PHOENIX_PROJECT_NAME`, else `default`.
- A project whose traces hold something else sets `[tool.evalkit] from_trace = "module:function"`:
  it gets the root span and all the trace's spans and returns `{"input": ..., "expected": ...}`.
- Cases from traces only have `expected.answer` (and `tools`), so give their suite graders that
  read only those, e.g. `graders = ["correctness", "tools_called"]`.

## Replaying stored responses: `task = "replay"`

Grade responses the agent already gave, without running it:

```toml
[tool.evalkit.suites.production_review]
task = "replay"
graders = ["correctness", "tools_called"]
```

- A case's response is its own `"output"` (e.g. exported from logs:
  `{"id": …, "input": …, "expected": …, "output": {"answer": "…"}}`); else its Phoenix trace
  (`trace_id` and `project`, as `add-case` writes them), read like `add-case` reads it; a session
  case (`trace_ids`) gets one output per turn.
- Error analysis reads the **original** traces' spans for a replay run (the run's manifest says
  `"replay": true`), not the replay's own trace. A case with only a stored output has no trace,
  so its analysis has just the output and the grader reasons.

## Built-in graders: `evalkit.graders`

```toml
[tool.evalkit.suites.regression]
graders = ["correctness", "hallucination", "tools_called", "my_evals.graders:route_followed"]
```

| Grader | Checks | Needs in `expected` | 1 means |
|---|---|---|---|
| `correctness` | Phoenix's QA judge: the answer is correct against the reference | `answer` | correct |
| `hallucination` | Phoenix's hallucination judge: the answer is supported by the reference | `context`, else `answer` | factual |
| `tools_called` | every expected tool is in the task's `output["tools"]`; a list item means any one of those tools | `tools` | none missing |

- The question is `input["message"]` (else the whole input as JSON), the answer
  `output["answer"]` (else the whole output). A case without the needed `expected` key is "not
  checked".
- `correctness` and `hallucination` use the prompts of Phoenix's classic judges (the QA and
  hallucination templates of arize-phoenix-evals 2.x) as arize-phoenix-evals 3.x classifiers,
  which ask for a JSON label and explanation, so the judge model must support tool calling or
  structured output. The judge is `[tool.evalkit] model` on Groq with `GROQ_API_KEY`, the same as
  error analysis.
- `tools_called` needs the task to return the tools it called as `output["tools"]`.
- All three work with `per_turn` for multi-turn suites. Your own graders sit next to them.

## Multi-turn grading: `evalkit.per_turn.per_turn(grader, pass_name=None)`

evalkit applies it by itself to every grader of a multi-turn suite. It wraps a single-turn
grader to grade every turn of a conversation. Shapes it expects:

```
input:    {"turns": ["user message 1", "user message 2", ...]}
expected: {"turns": [expected_1, expected_2, ...]}
output:   {"turns": [{"answer": "agent reply 1", ...}, ...]}
```

Each turn's grader gets `{"message": the turn's user message, "history": [earlier user/assistant messages]}`.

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

Only the suite's current graders count. Scores an experiment still holds from graders the suite
no longer has (renamed or removed) are left out of accuracy and failures, listed under
`summary.not_in_suite`, and printed as "not counted".

## Re-grading: `grade`

`grade` runs the suite's current graders (or only `--graders`) again on an experiment's stored
outputs: the agent doesn't run, so only LLM-judge graders cost anything. Use it after fixing or
adding a grader. Failure extraction and error analysis follow, as after `run`.

- Give a run folder or an experiment ID; an experiment with no folder yet is fetched into one.
- Phoenix replaces a grader's earlier score with the new one, so the folder's `results.json` is
  kept first as `results.before-grade-<time>.json`, and `manifest.json` logs each re-grade under
  `graded` (when, which graders).
- A dry run can't be re-graded: Phoenix stores nothing for it.
- To grade responses you already have (from traces) without an experiment, use `run` with a task
  that returns the stored response: that makes a new experiment.

## Error analysis

One LLM call per failing case finds root causes in the first failing repetition's trace; one more
call groups them into categories, reusing the suite's previous categories so counts compare
between runs. Issues the grouping leaves out are listed as `uncategorized`.

## Versions (snapshots)

`run` scans the agent first. Every scan detects the agent fresh, by reading the code (no LLM,
nothing runs):

- **Files**: `entry` and every project file it imports, directly or not. An import is a project
  file when it maps to a `.py` file from the project folder (or a `roots` folder) outside the
  Python installation and its environment; libraries are skipped.
- **Kinds**, from content: `nodes` (calls `add_node`), `tools` (`@tool`), `schemas` (pydantic
  `BaseModel`), `prompts` (defines one), else `other`. A file can have several.
- **Prompts**: module-level names ending in `_PROMPT` (`CHATTING_PROMPT` is `chatting`), and
  module-level names, `module.NAME` attributes or project functions passed as a system prompt
  (`system_prompt=`, `prompt=`, `SystemMessage(...)`, `("system", ...)`,
  `{"role": "system", "content": ...}`), wherever they are defined (star imports included). A
  local variable or a literal passed there is listed as **unversioned** with its `file:line`; to
  version it, move it to a module-level name or add its function in `[tool.evalkit.prompts]`.
  Something detected that isn't a prompt goes in `ignore_prompts`.

A local variable passed as a system prompt is followed to its value when the function assigns it
exactly once (`text = await build_prompt()` then `system_prompt=text`); a parameter or a
variable assigned in several places stays unversioned.

A prompt's **version content** is its final text: a string, or a function without arguments
(sync or async) that returns one. evalkit imports and runs it, so it can be built any way, even
read from a file. If running it fails (a missing env var, a server down, or an async function
while an event loop is already running), the scan warns and versions its code instead. Anything
else is versioned as its source, never run: a function or lambda that takes arguments, or a
value that isn't a string (such as a prompt template object). The source is the definition, the
same-file names it uses, and the project names it imports from other files (and theirs), each
part under `# <file>`; the rendered text sent at runtime is in the traces.

**Keep prompt functions pure.** A function without arguments runs on every scan (and every
`run`, which scans first), so whatever else it does happens each time: an LLM call costs money,
a fetch from a service uses a request, a log line or database row looks like agent activity. And
if it returns different text each time (an LLM writing it, a timestamp, randomness), every scan
makes a new Phoenix version and a new snapshot. Generate or fetch the prompt somewhere else,
store it as a string or a file, and let the prompt function only return it. A new snapshot warns
when a prompt's content changed though the files are the same as in an earlier snapshot.

A new snapshot warns when a prompt looks renamed (a new name with the same `module:attribute` or
the same content as a name that is gone) or `prefix` changed: both start a new Phoenix history.
The rename warning says how to keep the old name.

The snapshot ID is a hash of the files (uncommitted changes included) and each prompt's version
content: the same content always gives the same ID, and any change gives a new one. A run on
unchanged content reuses the existing snapshot. A new snapshot reuses a prompt's version when its
content matches the newest version of `<prefix>-<name>` or one an earlier snapshot used (so
pulling back an old version doesn't duplicate it); otherwise it pushes a new version described
"evalkit snapshot <id>". It also tags `production` on a prompt that has no production version yet (logged in
`promotions.json`). The agent runs on its own prompts; no registry or push step is needed.

- Git stores the files as a commit under `refs/evalkit/<id>`, outside every branch: not in
  `git log` or `git branch`, not pushed by default (`git push origin 'refs/evalkit/*'` shares
  them). Your index, branches and history are not touched.
- `<snapshots>/<id>/snapshot.json`: files by kind with their git blob IDs, prompt versions and
  their numbers, each prompt's `module:attribute` and content hash, the prefix, the branch and
  commit it was taken on, and `runs` (folder, suite, experiment ID).
- By default the snapshots folder keeps itself out of git (evalkit writes a `.gitignore` with `*`
  in it), so snapshots stay on your machine. With `commit_snapshots = true` in `[tool.evalkit]`
  evalkit removes that file so you can commit the folder; teammates also need the files it
  points to: `git push origin 'refs/evalkit/*'`, and on their side
  `git fetch origin 'refs/evalkit/*:refs/evalkit/*'`. The scan prints this, and warns if your
  own `.gitignore` still ignores the folder.
- The run's `manifest.json` has `snapshot_id`.
- `scan` and `run` print the agent's components, read from the files without running them, and
  a new snapshot saves them as `components`: each graph node with the state fields it reads and
  writes, the state fields, `@tool` functions, pydantic schemas and prompts. Keys built at
  runtime (such as `f"{name}_result"`) and state handled in other files don't show.

- The experiment's metadata in Phoenix has `snapshot_id` too.

```
python -m evalkit history                   # production versions, snapshots with their runs, promotions
python -m evalkit diff latest~1 latest      # changes between two versions
python -m evalkit diff a1b2c3d4e5f6         # from that version to the current files and prompts
python -m evalkit restore a1b2c3d4e5f6      # write its files back (scans the current state first)
python -m evalkit restore latest~2 --prompts  # only the prompt files
```

`diff` shows the lines of every file except those defining a prompt, then each changed prompt's
version content; `--files` shows the raw diff of every file. `restore` doesn't delete files
added after the snapshot (it lists them). Plain git works too:
`git diff refs/evalkit/<id1> refs/evalkit/<id2>`.

## Prompt versions: promote and pull

Your local files are the source of truth: the agent always runs on them. Phoenix keeps every
version, numbered v1, v2, ... per prompt. A version no snapshot used before gets the next number
whose `vN` tag is free in Phoenix; the scan tags it on the version (next to `production`) and
stores it in `snapshot.json`. A `vN` tag made by hand is skipped, never moved, so numbers can
have gaps.

```
python -m evalkit promote 8cb13e79ed35 --prompt chatting   # tag chatting's version from that snapshot "production"
python -m evalkit promote latest                           # tag every prompt of the newest snapshot
python -m evalkit pull chatting                            # write back chatting's production definition
python -m evalkit pull                                     # every prompt's production version
```

- `promote` only changes Phoenix. A tag sits on one version per prompt, so it moves from the old
  version; the version's other tags stay. Each move is logged in `<snapshots>/promotions.json`.
  It then says whether the prompts carrying the tag match an evaluated snapshot, or warns that
  this combination was never evaluated.
- `pull` finds the snapshot that first used the tagged version and, from that snapshot's file,
  writes back only the prompt's definition (every statement assigning it, e.g. `=` then `+=`)
  and the same-file names it uses; the rest of the file, including other prompts, stays as it
  is. Then it scans, and warns if the prompt still differs from the tagged version (code it uses
  from another file changed since; pull doesn't overwrite shared code in other files, `restore`
  brings back a whole snapshot) or if another prompt changed too (it shares a same-file helper
  with the pulled one; keeping prompts separate is up to you). A version made outside evalkit
  (in the Phoenix UI) is in no snapshot and can't be pulled. A prompt that is no longer in the
  code can't be pulled either; pull names the last snapshot that had it and the `restore` or
  `git restore` command that brings it back. Commit the pulled file yourself.
