# Temporary solutions (to revisit after the UI)

## Graders for suites made from traces

**Problem.** `[tool.evalkit] graders` applies to every suite that doesn't list its own. This
project's graders read `expected.route`, `expected.state` and `expected.tools` directly, so they
raise `KeyError` (recorded as a grader error, counted as a failure) on cases made with
`add-case` from traces or sessions: those cases only have `expected.answer` (plus `tools` when
tools ran), because a trace doesn't say which route or state was right.

**Temporary fix in place (applied without discussing it first).** Each trace-made suite got its
own graders in `pyproject.toml`:

```toml
[tool.evalkit.suites.from_traces]
graders = ["agent_evals.graders:answer_correct", "tools_called"]
```

(also `from_sessions`, `replay_check`, `replay_session`). The `add-case` section of
`evalkit/README.md` tells users to do the same.

**Why it's not a real solution.** Editing `pyproject.toml` for every dataset made from traces
doesn't scale. To decide later, e.g.: graders that skip cases missing the keys they read; a
default grader list for trace-made cases; or graders declared per case or per dataset file.
