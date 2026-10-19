# evalkit features

Package `agent-evalkit`, command `evalkit` (or `python -m evalkit`). Runs on Phoenix.

## Setup
- `init`: creates `evals/task.py`, `evals/datasets/example.json`, `[tool.evalkit]`; finds the entry; runs doctor
- `doctor`: checks git, `GROQ_API_KEY`, the model, Phoenix (offers to start it), entry, tracing packages, `task.py`, datasets; flags the Phoenix server installed next to evalkit
- `phoenix start|stop`: starts a local Phoenix in the background; stops only the one evalkit started
- `detect`: finds the agent's entry file (deterministic, then an LLM review); suggests excludes; reruns when files are added, removed or moved
- Settings in `pyproject.toml` `[tool.evalkit]`, all optional except `entry`

## Cases
- One JSON file per suite: `evals/datasets/<suite>.json`
- Single-turn and multi-turn cases
- `check`: validates the cases' files (also a JSON schema for editors)
- `add-case`: makes cases from Phoenix traces, a session, or a run's failing cases (marked "needs review")

## Running
- `run`: runs a suite as a Phoenix experiment
  - `--reps`, `--name`, `--dry-run N`, `--cases`, `--graders`, `--set` (suite setup)
- Tracing turned on automatically (OpenInference instrumentors)
- Suites: own graders, setup, agent spec, `task = "replay"` (stored responses)
- `fetch`: saves an experiment already in Phoenix as a run folder

## Grading
- Built-in graders: `correctness`, `hallucination` (LLM judges), `tools_called`
- Custom graders: plain functions
- `per_turn`: grades multi-turn cases turn by turn
- `grade`: re-grades stored outputs without running the agent

## Results and analysis
- Run folder `exp_results/<suite>-<name>/`: manifest, results, failures, error analysis, error report
- Scores: cases passed and attempts passed, per grader
- `failures`: extracts failing runs with their spans
- `analyze`: error analysis per failing case (step in the trace) grouped into categories, reused across runs

## Versions
- `scan`: snapshots the agent's files (nodes, tools, schemas, prompts); pushes changed prompts to Phoenix
- `history`: snapshots, their runs, production versions, promotions
- `diff`: changes between two snapshots, or to the current files
- `restore`: writes a snapshot's files back (or prompts only)
- `promote`: tags a snapshot's prompt versions in Phoenix (default `production`)
- `pull`: writes the tagged prompt versions back to the files

## Web UI (`ui`)
- Runs: list, new run, run page (scores, failures by issue, cases, report), add cases, re-grade
- Compare: two runs side by side, with their snapshots' diff
- Cases: per suite, check's problems, Needs review (approve or discard)
- Versions: cases passed per snapshot, diff, restore, promote, pull, scan
- Every screen: doctor's status, Start/Stop Phoenix, entry question, live job panel
