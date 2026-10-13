# Multi-turn baseline `baseline-1judge`: analysis (13 Oct 2026)

Experiment `baseline-1judge` on `inventory-multi_turn_regression-15e6a407` (the current
`multi_turn_regression_dataset.json`), 1 repetition, 27 conversations, 100 turns, 0 task errors.
One judge (qwen3.8-27b). `expected.tools` accepts either sales tool; recipients are compared as
lists. Report: `python -m agent_evals.report_phoenix multi_turn_regression --name baseline-1judge`.

**Headline:** 41% of conversations passed every grader (11/27); 66% of turns did (66/100). Most
turns after a conversation's first failure still pass.

## Read the numbers with care

- **The agent is not stable between runs.** Against `baseline-3judges-retry`, the deterministic
  graders (same rules) changed on 16/100 turns: 10 fail→pass, 6 pass→fail. For example,
  draft-language t1 now drafts correctly, recipients-cc t2 now fails to add the address, and
  400-day t1 calls `calculate_stock_coverage` instead of creating a proposal. One repetition
  cannot tell a change from noise: compare with `--repeat 3` or more.
- **qwen matched the old three-judge majority on 77% of turns**, but the agent's outputs differed
  between the runs, so this is drift, not judge accuracy.

## Agent failures

1. **Draft edits not made, or the draft forgotten (about 12 turns in 7 conversations).** The
   message is routed to `chatting` and `draft_email` never runs. Either the reply claims the edit
   (basic-edits t4, recipients-cc t3–t5, madinah-email-edits t3), or it says there is no draft
   ("I don't have an email draft to edit": madinah-email-edits t4–t6, vague-edit-undo t3,
   discard-restart t3–t4). `chatting` evidently does not see `pending_email`. The biggest fix.
2. **Clarifying instead of answering:** asks for dates where the full range applies
   (missing-data t3), asks for "the exact date" for "today" (unsupported-time t3), invents a
   missing "safety stock" field (weak-sales t3).
3. **Reply language (3 turns):** Arabic replies to English messages (recipients-cc t1,
   sales-period t4–t5). The fixed draft confirmation follows the conversation's language, not
   the latest message.
4. **Other:** 400-day: no proposal, the recipient saved twice (now caught by `state_matches`),
   invented causes. slow-moving t2: a draft created before the horizon was answered.

## Grader problems

- **`answer_correct` false negatives (about 6 turns):**
  - summary-surplus t1: fails the horizon question the expected answer requires.
  - draft-language t1: fails an Arabic reply although the expected answer says "replies in
    Arabic" (it confused the reply's language with the email's).
  - dialect-sales t1: fails a correct answer for omitting the full product name.
  - madinah-cc-arabic t3, madinah-email-edits t2, vague-edit-undo t2: fails correct standard
    confirmations because it cannot see the draft.
- **`answer_correct` false positives:** passes replies that claim edits never made
  (basic-edits t4, recipients-cc t3); only the deterministic graders catch them.
- **The judge cannot see tool results** and sometimes calls real figures invented
  (slow-moving t2, riyadh-dammam t3).
- **`requests_completed` (0.33):** still fails conversations for not sending, although the agent
  is designed to wait for approval. Not usable as is.
- **`knowledge_retained` (0.81):** its failures mostly match real forgetting (discard-restart,
  vague-edit-undo, madinah-email-edits); useful.

## Next steps

1. Fix routing for draft edits and give `chatting` the saved draft (most email failures).
2. Give the judge the saved draft: in `answer_correct` or a `draft_correct` grader (removes both
   judge errors above).
3. Rewrite or drop `requests_completed`.
4. Run comparisons with `--repeat 3`.

See also `docs/regression_baseline_known_issues_13_oct.md`.
