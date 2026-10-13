# Multi-turn regression baseline: known issues (13 Oct 2026)

Experiment `baseline-3judges-retry` (Phoenix dataset `inventory-multi_turn_regression-e20fda87`,
the current `multi_turn_regression_dataset.json`), 1 repetition, 27 conversations, 100 turns.
Graders: `tools_called`, `route_followed`, `state_matches`, `answer_correct` (majority of
minimax-m2.7, gpt-oss-120b, qwen3.8-27b), `knowledge_retained`, `requests_completed`.

The single-turn `regression` baseline (11 Oct) was not triaged: it ran an older version of
`regression_dataset.json` with one judge, before the set-based recipient check and the
approval-message language fix. It needs a fresh run first.

## Triage of the 37 failing turns

A turn fails when any per-turn grader scored 0.

| Verdict | Turns |
|---|---|
| Agent wrong | 22 |
| Task design: cascade from an earlier agent error | 7 |
| Task / expected wrong | 4 |
| Grader wrong | 4 |

### Agent wrong (22)

- **Draft edit claimed but never made (10).** The route ends in `chatting`, `draft_email` never
  runs, and the reply says the draft was changed (sometimes printing invented content):
  basic-edits t3, recipients-cc t3 and t5, vague-edit-undo t3, madinah-cc-arabic t3,
  madinah-email-edits t4, t5 and t6, riyadh-email-name-subject t4, sales-period-email-edits t5.
- **Reply language does not follow the latest message (5):** recipients-cc t1 (Arabic for
  English), riyadh-dammam-horizon t2 (English for Arabic), riyadh-email-name-subject t3 (English
  for Arabic), sales-period-email-edits t4 and t6 (Arabic confirmation and approval message for
  English).
- **Other (7):**
  - 400-day-proposal t1: totals only, no quantity per product.
  - 400-day-proposal t2: the same recipient saved twice (`jours-222@outlook.com, jours-222@outlook.com`).
  - 400-day-proposal t3: invents causes ("stronger local demand", stock availability).
  - draft-side-question t3: asks for the draft although one exists.
  - draft-discard-restart t3: offers to change the subject of a discarded draft.
  - draft-discard-restart t4: asks instead of drafting, and calls Madinah "city".
  - weak-sales-stock-shortage t3: a general shortage question gets the sugar question of t2.

### Task design: cascade (7)

The turn itself behaved correctly, but the replay carries an earlier failure forward, so its
draft version or CC is wrong or there is no draft at all: basic-edits t4 and t5, draft-language
t2 and t3, recipients-cc t4, madinah-email-edits t7, riyadh-email-name-subject t5.

### Task / expected wrong (4)

- compare-email-manager-later t1, compare-email-send-add-recipient t1: `expected.tools` names one
  sales tool (`get_sales_summary` / `get_sales_breakdown`); the agent used the other one and got
  the right figures.
- draft-content-edits t2 ("add the Riyadh revenue too"): ambiguous; the agent added revenue for
  the top 5 products in Riyadh, the expected answer wants the branch total, and `expected.tools`
  again names one sales tool.
- draft-language t1 ("ابعث ملخص القصيم بالانجليزي…"): "ملخص القصيم" does not say sales; the agent
  asked which summary. Either the input should say مبيعات or the expected answer should accept
  the question.

### Grader wrong (4)

- compare-email-manager-later t3, draft-vague-edit-undo t2, madinah-email-edits t2: the reply is
  the standard draft confirmation and the draft is correct (`state_matches` passes), but judges
  fail it for not repeating the content or the change. The judges cannot see the draft, and the
  expected answer describes draft content they cannot check.
- riyadh-dammam-horizon t3: judges fail a complete Arabic comparison because "no tool results
  were shown"; "uses only tool results" in the expected answer cannot be checked from the reply.

## Known issues

1. **Replay cascades.** 7 of 37 failures are consequences of an earlier turn. Planned fix: the
   `multi_turn_context` suite (each turn graded in a known-good context).
2. **Conversation graders ignore the agent's rules.** `requests_completed` fails 19 of 27
   conversations and `knowledge_retained` 6: they count "drafted, waiting for approval" as not
   sending, "no data for that date" as an incomplete request, and a draft prepared after the
   injection attempt as a failure. Fix: give their prompts the agent's rules, or drop
   `requests_completed`.
3. **Judges cannot see the draft.** They fail correct standard confirmations (3 turns above) and,
   in the other direction, pass replies that claim edits never made: in 10 hallucinated-edit
   turns only the deterministic graders caught the failure. Fix: give `answer_correct` the
   saved draft, or a `draft_correct` grader.
4. **Over-specific `expected.tools`.** `get_sales_summary` and `get_sales_breakdown` both give the
   correct totals; requiring one fails correct turns. Fix: accept either, or check only the
   figures.
5. **Unverifiable expected answers.** "Uses only tool results", "with that summary" and example
   figures such as "about 16,775 units" ask judges for what the reply cannot show. Fix: reword to
   what the reply must say.
6. **`state_matches` hides duplicate recipients.** Recipients are compared as sets, so
   `jours-222@outlook.com, jours-222@outlook.com` passes an expected single address.
7. **Judge spread.** All three judges agree on 71% of answers; minimax is the most lenient
   (it passed several replies the other two failed for language or missing details).
