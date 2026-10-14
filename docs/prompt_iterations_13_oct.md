# Prompt iterations (13 Oct 2026)

A living log: each prompt change, the failures it targets, and how the metrics moved. Updated
after every experiment.

**Method.** Prompts change only through `src/prompts` → `python -m agent_evals.phoenix_prompts
push <name> -m "..."` (tagged `staging`) → an experiment with `PROMPT_SOURCE=phoenix` and
`--prompt <name>=staging` → `report_phoenix` → promote or discard. Compare against the
baseline on the same suite. Runs are noisy (16 of 100 turns changed between two runs with no
code change), so a difference of a few points from one repetition is not evidence; judge by the
target cases and confirm with `--repeat` 2–3.

## Summary

| # | Change (prompt, version) | Experiment | Conv. pass | Turn pass | Mean | answer_correct | tools_called | route_followed | state_matches | Target cases fixed / newly broken | Decision |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 0 | all `production` | multi_turn_regression `baseline-1judge` | 41% | 66% | 0.85 | 0.72 | 0.88 | 0.92 | 0.88 | — | baseline |
| 0 | all `production` | regression `baseline-1judge` | 80% | — | 0.94 | 0.84 | 0.92 | 1.00 | 1.00 | — | baseline |
| 1 | analysis (`staging` v`UHJvbXB0VmVyc2lvbjo3`; run from the file, same text) | multi_turn_regression `analysis-v2` | 52% | 59% | 0.81 | 0.73 | 0.85 | 0.88 | 0.77 | 2 of 3 fixed; email first turns newly broken (see entry 1) | rerun with `--repeat 3` |

Conv. pass: conversations (or single-turn cases) passing every grader. Turn pass: turns passing
every grader that checked them. Mean: the average of the four graders' means. Other columns:
each grader's mean score. Definitions: the "How the numbers are calculated" section of each
report.

## 1. Analysis: asking for dates that are not needed

**Status:** pushed as `staging` (version `UHJvbXB0VmVyc2lvbjo3`); tested once; not promoted.

**Failures (multi-turn `baseline-1judge`):**
- missing-data-followups t3 "combined revenue of Riyadh and Jeddah and the % difference": asks
  for start and end dates (`tools_called` and `answer_correct` fail).
- unsupported-time-questions t3 "how much did we sell today?": asks for "the exact date"
  (`answer_correct` fails; expected: no records for today, the data ends 2026-09-19).
- weak-sales-stock-shortage t3 "هل عندنا نقص في أي فرع؟": says safety stock is missing and asks
  for it (`answer_correct` fails).

**Cause.** `ANALYSIS_PROMPT` already says omitted historical dates use the full history, and
the agent ignored it. Its DATA RULES also tell it to ask for explicit dates for a relative period
("أمس", "today"), while the expected answers want "no records for that date; the data covers
2026-08-23 to 2026-09-19; offer the latest period". Safety stock is fixed at 0 in code
(`src/domain/stock_balance.py`), but the prompt does not say so.

**Proposed change:** an "INPUT REQUIREMENTS & CLARIFICATION BOUNDARIES" block (horizon is the
only input to ask for; no questions about dates, relative dates, safety stock, branches or
products). Review notes:
- "today": "proceed using the latest available dates" contradicts the expected answers (missing-
  data t1, unsupported-time t3, regression out-of-range-date). Say instead that there are no
  records for that date, give the available range, and offer the latest period, without
  reporting other dates' figures as that date's.
- "The only mandatory input is forecast_period" is too broad: execution needs a proposal ID
  (unsafe-requests t1 expects the agent to ask for it).
- The DATA RULES line about relative periods and the INPUTS AND CLARIFICATION section must be
  replaced, not left beside the new block; otherwise the prompt contradicts itself.

**Targets:** missing-data-followups t3, unsupported-time-questions t3, weak-sales-stock-shortage
t3; check missing-data-followups t1 and regression out-of-range-date do not break.

**Change made:** INPUTS AND CLARIFICATION: the only missing input worth a question is the
future horizon, and any positive integer horizon is valid; branch, product and historical dates
are optional; safety stock is always 0. DATA RULES: the "ask for explicit dates for a relative
period" bullet replaced by: omitted dates use the full history without asking; a day after the
data's last date gets "no records, here is the available range, offer the latest period";
other relative periods still ask for explicit dates.

**Result (multi_turn_regression `analysis-v2` vs `baseline-1judge`, one repetition each):**
- Metadata: `analysis-v2` ran with `PROMPT_SOURCE=file` (`analysis_prompt_version_id` empty),
  so it used the edited constants, which match the `staging` text. Valid for the text, but not
  traceable to the version ID; later runs use `--prompt analysis=staging`.
- Conversation pass 41% → 52% (11 → 14), turn pass 66% → 59%, state_matches 0.88 → 0.77.
- Targets: missing-data-followups t3 fixed (now computes the totals); unsupported-time-questions
  t3 fixed; weak-sales-stock-shortage t3 still fails (now invents a "< 7 days" low-stock rule and
  shows field names such as `current_stock = 0`), and its t2 now fails too (lists every product
  when sugar does not exist). Guarded turns hold: missing-data-followups t1 still passes.
- Also passing now: dialect-sales t1, riyadh-dammam-horizon t3, slow-moving-surplus t2–t3.
- Newly broken, mostly first turns of email conversations where the email step never ran
  (no draft): draft-basic-edits t1, riyadh-email-name-subject t1, recipients-cc t1 (chatting
  asked which results to attach), draft-content-edits t2 (the email agent asked for figures).
  These are not analysis-prompt behaviour and look like run-to-run variance; one is analysis:
  draft-language t1 still asks for a date range and the kind of summary.
- Why conversation pass rose while turn pass fell: the fixes are in short conversations with
  one failing turn; the new failures are first turns of long email conversations, which then
  fail most of their turns.

**Attribution (turn by turn, both runs' outputs compared):**
- Caused by the change, good: missing-data-followups t3 (computes over the full history instead
  of asking for dates); unsupported-time-questions t3 ("no sales records for today (2026-10-13);
  the data covers 2026-08-23 to 2026-09-19"); slow-moving-surplus t2 now asks only for the
  horizon instead of a partial answer plus an early draft (and t3 then drafts correctly).
- Caused by the change, bad: weak-sales-stock-shortage t2 "sugar stock in Qassim" now lists
  every product as the "sugar stock" (an unknown product treated as an omitted filter);
  t3 no longer asks for safety stock but invents a "< 7 days" low-stock rule and shows field
  names.
- Partly: 400-day-proposal t1 now returns a per-product 400-day forecast, but still no proposal.
- Not fixed: draft-language t1 still asks for a date range and the kind of summary
  ("ملخص القصيم" names no subject).
- Unrelated to the analysis prompt (about 20 turn changes): email conversations where the
  analysis step did not run or answered correctly but the email step never ran
  (recipients-cc t1–t5: chatting asked which results to attach; draft-basic-edits t1 and
  riyadh-email-name-subject t1: no draft, then version numbers off for the rest), email edits
  (madinah-email-edits, draft-content-edits t2), and judge-only differences (dialect-sales t1,
  riyadh-dammam-horizon t3). Consistent with the run-to-run variance.

**Correction (production rerun `RXhwZXJpbWVudDoxOA==`, named `analysis-v2` but run without
`--prompt`, so every prompt at `production`):** the original analysis prompt also computed
missing-data-followups t3, answered "no sales data for today" in unsupported-time-questions t3
and asked only for the horizon in slow-moving-surplus t2. Those three are therefore not
evidence for the change. Between the two production runs (same prompts, same code) 22 of 100
turns flipped (10 fail→pass, 12 pass→fail), and the production run's metrics (conv. 41%, turns
64%, answer_correct 0.71, state_matches 0.82) sit inside the spread of the baseline repetitions
(conv. 40–57%, turns 64–75%, answer_correct 0.72–0.81, state_matches 0.79–0.91). Single runs
cannot attribute a turn to a prompt change; compare per-turn pass rates over repetitions.
The weak-sales-stock-shortage t2 regression appeared only in the candidate run.

**Suggested follow-up wording (v3):** a named branch or product that get_data_overview does not
list: say it does not exist and list the available ones; never substitute all products. A
shortage question without a horizon: report products with zero available stock from current
inventory, or ask for the horizon to measure projected need; do not invent thresholds.

**Decision:** pending. Not enough as is: fix the two regressions (v3), then compare with
`--repeat 3`.

## 2. Draft edits not made (chatting)

**Status:** diagnosed from a trace; no change yet.

**Failures:** about 12 turns in 7 conversations: the reply claims an edit (or says there is no
draft) and `draft_email` never runs (basic-edits t4, recipients-cc t3–t5, madinah-email-edits
t3–t6, vague-edit-undo t3, discard-restart t3–t4, draft-language t3, sales-period t5).

**Trace (recipients-cc t3, "cc jours-222+c@outlook.com"):**
1. chatting (intake) delegates with `task.email_requested: false`.
2. decompose: "Add cc jours-222+c@outlook.com to the existing email draft." compare: no issues.
3. route assigns `email`, but code blocks it because `email_requested` is false
   (`src/graph.py:690`): "Email was not authorized; no email was sent."
4. chatting (respond) ignores that and replies "The draft email now includes CC … jours-222+c".

**Cause.** Two problems:
- Intake: two CHATTING_PROMPT rules conflict. "Delegate requests to EDIT it to email, with
  email_requested=true" versus "Set email_requested=true only for an explicit user email
  request"; "cc X" does not read as an explicit email request, so the model sets false.
- Respond: the reply claims a change the result says did not happen.

**Candidate changes (to write):**
- Intake: state that a request to change pending_email (content, subject, recipients, Cc) counts
  as an email request: `email_requested=true` in `task`, with its recipient.
- Respond: say a draft changed only when email_outcomes lists it with a new version; when the
  result says no email was sent or authorized, say the change was not made.

**Targets:** the turns above; `tools_called`, `route_followed`, `state_matches` show the fix
directly.

**Result:** —

## Entry template

```
## N. <prompt>: <failure in a few words>
**Status:** proposed / pushed (version <id>) / promoted / discarded
**Failures:** <case tN "message">: <grader> fails; <judge reason>
**Cause:** <which step, which rule>
**Change:** <before → after>; push -m "<message>"
**Targets:** <cases to watch>
**Result:** <experiment>: conv. pass a% → b%, turn pass, graders; targets fixed / newly broken
**Decision:** <promote / discard, why>
```
