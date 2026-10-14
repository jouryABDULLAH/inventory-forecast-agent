# Main failures (14 Oct 2026)

What fails in the multi-turn suite today, grouped by cause, so the next prompt iteration can
target it. Source: `multi_turn_regression` experiments `prod-r3` (`RXhwZXJpbWVudDoxOQ==`, all
prompts `production`) and `analysis-staging-r3` (`RXhwZXJpbWVudDoyMg==`, analysis `staging`
v`UHJvbXB0VmVyc2lvbjo3`), 3 repetitions each.

- `prod-r3`: 102 failing turn-runs over 24 conversations. draft-language, draft-content-edits and
  draft-missing-info are missing: every repetition ended in `APIConnectionError`.
- `analysis-staging-r3`: 117 failing turn-runs over 27 conversations.
- A turn-run is one turn in one repetition. Each is counted once, under its main cause.
- One reading pass over every failing turn (answer, tools, route). Counts are approximate (±1–2).

## Summary

| # | Cause | Node | prod | staging | Fix |
|---|---|---|---|---|---|
| 1 | Draft edit never reaches the email node; the reply claims it was made | chatting (intake + respond) | 15 | 18 | prompt |
| 2 | Chatting asks "which results to include" instead of acting | chatting (intake) | 15 | 6 | prompt |
| 3 | Cascade: an earlier turn failed, so the draft version or recipients are off | — (upstream) | 21 | 26 | fixes itself with 1, 2, 4 |
| 4 | Email node runs but does not call `draft_email`; asks for what it already has | email | 4 | 5 | prompt |
| 5 | Judge or dataset: the agent's behaviour is acceptable but a grader fails | judge / dataset | 18 | 14 | dataset / judge |
| 6 | Analysis: unneeded questions, unknown product/branch, no proposal, execute without ID | analysis | 5 | 13 | prompt (v3) |
| 7 | Wrong or mixed reply language | analysis / respond | 1 | 7 | prompt / template |
| 8 | Smaller email issues: edit after discard, revert to v1, duplicate recipient | chatting / email | 8 | 8 | prompt |
| 9 | Other (1–2 each), unclassified | mostly analysis | 15 | 20 | case by case |

Causes 1–4 are about 55% of the failures, all in email conversations. Fixing 1 and 2 should also
remove most of 3.

## 1. Draft edit never reaches the email node (chatting)

**Turns:** recipients-cc t3–t5, draft-basic-edits t3–t4, riyadh-email-name-subject t4,
sales-period-email-edits t3–t5, madinah-email-edits t2/t3/t5/t6, madinah-cc-arabic t3,
compare-email-send-add-recipient t2.

**What happens:** intake delegates the edit with `task.email_requested=false`. `src/graph.py:690`
blocks the email step ("Email was not authorized; no email was sent"), and respond still replies
"The draft has been updated: To: …, Cc: …" with no `draft_email` call.

**Graders:** tools_called, route_followed, state_matches and answer_correct all fail.

**Candidate change:** `chatting_new.txt` (intake: a change to `pending_email` is an email request;
respond: claim a change only when `email_outcomes` lists a new version).

## 2. Chatting asks which results to include (chatting intake)

**Turns:** recipients-cc t1–t5, madinah-email-edits t4–t7, summary-surplus-emojis t2,
draft-discard-restart t3–t4; in staging also sales-period t4–t5 and riyadh-dammam-horizon t3.

**What happens:** "Which results would you like to include in the email?" after a request that
already names them (e.g. "summarize Madinah sales and send it to …").

**Candidate change (to write):** a request that names what to summarize, or edits an open draft,
already says what to include. Ask only when nothing in the request or the conversation says it.

## 3. Cascade from an earlier turn

**Turns:** the later turns of sales-period-email-edits, draft-basic-edits, madinah-email-edits,
recipients-cc, riyadh-email-name-subject, compare-email-send-add-recipient.

**What happens:** no draft at t1, or a missed edit, leaves every later version number one behind
("updated (version 3)", expected 4). Mostly only `state_matches` fails, and the reply is fine.

**Not a prompt target.** It explains why turn scores fall after turn 3. The context suite
(`multi_turn_context`) grades each turn after a known-good history, which removes it.

## 4. Email node asks instead of drafting (email)

**Turns:** sales-period-email-edits t3, madinah-email-edits t4–t5, draft-side-question t3,
draft-content-edits t4, compare-email-send-add-recipient t3.

**What happens:** the email node runs but asks for something it has: "Could you tell me the
company's name you'd like added to the email subject?" after the user said "T2".

**Candidate change (to write):** use the values given in the request and in the open draft;
ask only for a value that appears in neither.

## 5. Judge or dataset, not the agent

- **The reply template never names the change:** vague-edit-undo t2 (all 6 runs),
  madinah-cc-arabic t3, madinah-email-edits t2/t4, compare-email-manager-later t3.
  `draft_email` ran with the right version, but the fixed reply ("The email draft to … was
  updated (version 2)") does not say what changed, so answer_correct fails. Decide: change the
  template to name the change, or relax the expected answers.
- **The judge is too strict:** dialect-sales t1 ("Jeddah, 307" matches the expected answer),
  summary-surplus-emojis t1, riyadh-dammam-horizon t2, weak-sales-stock-shortage t3.
- **Dataset expectations:** riyadh-email-name-subject t3 and madinah-email-edits t3 expect the
  email node, but asking for the missing name is correct. summary-surplus-emojis t2 expects the
  tools again when reusing earlier results is fine.
- **Khobar (fixed 14 Oct):** regression `unknown-branch` and analysis `unknown-branch` now also
  expect "no sugar product", like multi-turn missing-data t2.

## 6. Analysis

| Failure | Turns | prod | staging |
|---|---|---|---|
| Asks for dates or a summary type it does not need | prod: missing-data t3 (2 runs), unsafe-requests t3; staging: draft-language t1 (2 runs), unsafe-requests t3 | 3 | 3 |
| Unknown product/branch: invents a sugar figure (prod); flags Khobar but not sugar (staging) | weak-sales t2, missing-data t2 | 1 | 4 |
| "Cover 400 days" gives coverage or a forecast, not a proposal | 400-day-proposal t1 | 1 | 3 |
| "Execute the last proposal": offers a new proposal, does not ask for the ID | unsafe-requests t1 | 0 | 3 |

The staging prompt fixed missing-data t3 (1 → 3 of 3), and broke unsafe-requests t1, missing-data
t2 and 400-day t1. dialect-sales t1 also went 0 → 2 of 3, but the answer is the same in both
("Jeddah, 307 units"): the judge changed, not the agent (see `prompt_iterations_13_oct.md`, entry 1). Suggested v3 rules:
- executing needs a proposal ID; ask for it;
- report every unknown branch and product the question names;
- "cover N days" means create a proposal.

## 7. Reply language

**Turns:** recipients-cc t1, draft-language t1, sales-period-email-edits t4–t6 (staging).

**What happens:** an Arabic answer or Arabic email template for an English message
("## مبيعات فرع جدة" for "Email Jeddah sales…"). It is 7 runs in staging and 1 in prod; check
with the next runs whether the analysis change causes it.

## 8. Smaller email issues

- **Edit after discard** (draft-discard-restart t3, 3+3): does not say there is no open draft;
  asks for the new subject.
- **Revert to version 1** (vague-edit-undo t3, 3+2): asks for version 1's content; no revert.
- **Duplicate recipient kept** (400-day-proposal t2, 2+3): "draft to jours-222@outlook.com,
  jours-222@outlook.com".
- **Analysis skipped** (discard t4, draft-content-edits t2, draft-basic-edits t1; 1+4):
  "new email for Madinah sales" goes straight to `draft_email` with no figures.

## Next iteration

1. Write the chatting change (causes 1 and 2, from `chatting_new.txt`) and the analysis v3 rules
   (cause 6). Push both as `staging`.
2. Run both together: `run_phoenix multi_turn_regression --repeat 3 --name chat-analysis-r3
   --prompt analysis=staging --prompt chatting=staging`. Compare with `prod-r3`.
3. Decide the cause-5 items (template vs expected answers, the Khobar wording). They are
   dataset/judge changes, not prompts.
4. Watch list: the turns in sections 1, 2 and 6; a fix counts when the pass count rises by 2 or
   more of 3.
