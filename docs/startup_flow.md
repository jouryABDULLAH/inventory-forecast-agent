# evalkit: first-time setup

What a first-time user does. Steps marked 🔜 are what list items 1 and 3 would remove.

## Step 1 – Write your cases (one JSON file per suite)

Each case has an `id`, an `input` and an `expected`:

- **`input`**: whatever your agent needs to run the case.
- **`expected`**: whatever your graders will check, as a JSON object (`{"answer": …}`,
  `{"label": "refund"}`…). `input` is a JSON object too: Phoenix stores both that way.
- **Any other key** (`category`, `source`…) is **metadata** automatically. You don't define
  metadata separately; it's just labels for filtering and reports.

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

For multi-turn, wrap a single-turn grader with `per_turn(answer_correct)` to grade every
message.

## Step 4 – Register it 🔜 *(item 3: moves to `pyproject.toml`)*

Today that's a `SUITES` dict in a Python module:

```python
SUITES = {"regression": {"dataset": "cases.json", "task": task, "evaluators": [answer_correct]}}
```

plus `[tool.evalkit]` in `pyproject.toml`: `suites`, `prefix`, `entry`, `snapshots`.

## Step 5 – Turn on tracing 🔜 *(item 1: evalkit does it)*

Today you write a `setup()` that sends your agent's traces to Phoenix.

## Step 6 – Run

```
python -m evalkit run regression
```

That gives you results, failures, an error report and a versioned snapshot.

So **what you must think about is only steps 1–3**: what goes in, what you expect, and how to
judge it. Steps 4–5 are wiring that the list removes.
