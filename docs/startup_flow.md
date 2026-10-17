# evalkit: first-time setup

What a first-time user does. Steps marked ✅ are done by evalkit for you.

Start with `python -m evalkit init`: it creates `<evals>/task.py` and `datasets/example.json` to
fill in, adds `[tool.evalkit]`, finds the entry file and runs `python -m evalkit doctor`, which
checks git, `GROQ_API_KEY`, Phoenix (offering to start it), the entry, `task.py` and the datasets.

## Step 1 – Write your cases (one JSON file per suite)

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

## Step 2 – Write the task: one function that runs your agent on one case

```python
def task(input):
    reply = my_agent.invoke(input["message"])
    return {"answer": reply}          # whatever your graders need to see
```

For multi-turn, play `input["turns"]` in one conversation and return
`{"turns": [output per message]}`.

## Step 3 – Write graders: functions that score the output against `expected`

```python
def answer_correct(output, expected):
    return float(expected["answer"].lower() in output["answer"].lower())   # 1 = pass
```

For multi-turn, write graders for one message: evalkit grades every message with them by
itself (`per_turn`).

Or start with evalkit's built-in graders, which work for any agent: `correctness` and
`hallucination` (Phoenix's LLM judges against `expected["answer"]`) and `tools_called` (against
`expected["tools"]`, with the task returning `output["tools"]`): `from evalkit.graders import …`.

## Step 4 – Put the files where evalkit looks ✅ *(no registering)*

```
evals/
  task.py              # task(): runs your agent on one case
  datasets/
    regression.json    # every file here is a suite, named after the file
```

That's it: `python -m evalkit run regression` runs `task()` on `regression.json` with the
built-in graders (`correctness`, `tools_called`) and says so. To use your own graders, a different
task for one suite, or another folder, add settings in `pyproject.toml` (see the evalkit README,
Suites).

## Step 5 – Turn on tracing ✅ *(evalkit does it)*

Done: `run` turns on tracing to Phoenix for every installed framework instrumentor
(LangChain, OpenAI, Anthropic, LlamaIndex…). A project that sets up its own tracing sets
`tracing = false` in `[tool.evalkit]`, so spans aren't recorded twice. Phoenix is the only supported trace
backend: error analysis reads the spans from Phoenix, so traces sent only to another backend
(LangSmith, Langfuse…) leave it nothing to read.

## Step 6 – Run

```
python -m evalkit run regression
```

That gives you results, failures, an error report and a versioned snapshot.

The first run also finds the agent's entry file (the file that builds it) and asks you to confirm
it before writing `entry` to `[tool.evalkit]`; see "Entry detection" in the evalkit README.

So **what you must think about is only steps 1–3**: what goes in, what you expect, and how to
judge it. Steps 4 and 5 need nothing from you.
