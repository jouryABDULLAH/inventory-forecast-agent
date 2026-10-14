# Analysis prompt: before and after (14 Oct 2026)

**Issue: the analysis agent asked for dates it did not need.** Baseline: `multi_turn_regression`
`prod-r3` (`RXhwZXJpbWVudDoxOQ==`), every prompt at `production`, 3 repetitions.

- **missing-data-followups t3**, "combined revenue of Riyadh and Jeddah and the % difference":
  passed 1 of 3 runs. In the other two the agent called no tool and asked for dates:
  > Please provide a start date and an end date (YYYY‑MM‑DD) within the available range (23 Aug
  > 2026 to 19 Sep 2026) so I can calculate the combined revenue for Riyadh and Jeddah and the
  > percentage difference.

  Expected: the full history (Riyadh 92,211.35 SAR, Jeddah 80,568.05 SAR, combined 172,779.40
  SAR) and the % difference. `tools_called` and `answer_correct` fail.
- **Cause:** the prompt says omitted dates use the full history, but its DATA RULES also told the
  agent to ask for explicit dates for relative periods, and listed no inputs it should never ask
  for.

**Fix: the prompt.** `ANALYSIS_PROMPT` (`src/prompts/analysis_prompt.py`), pushed as `staging`
version `UHJvbXB0VmVyc2lvbjo3`:

```diff
 INPUTS AND CLARIFICATION
+- The only missing input worth a clarification question is that future horizon. Any
+  positive integer horizon is valid (such as 14, 60, or 400 days): pass it directly to the
+  tool.
+- Branch, product, and historical dates are optional. Safety stock is always 0; never ask
+  for it or call it missing.

 DATA RULES
-- Omitted historical dates use the full available history, not a default future horizon.
-- For a relative historical period ("last week", "آخر 14 يوم", "أمس", "هذا الشهر"), ask for
-  explicit start and end dates as a clarification question, and mention the available data
-  range from get_data_overview.
+- Omitted historical dates: use the full available history without asking, and state the
+  period used.
+- A day after the data's last date ("today", "أمس", "اليوم"): say there are no sales records
+  for it, give the available range from get_data_overview, and offer the latest available
+  period. Never present another period's figures as that day's.
+- Another relative period ("last week", "آخر 14 يوم", "هذا الشهر"): ask for explicit start
+  and end dates, and mention the available range.
```

**Reran the baseline and the experiment with the staged analysis prompt.**
- Baseline: `prod-r3` (`RXhwZXJpbWVudDoxOQ==`).
- Candidate: `analysis-staging-r3` (`RXhwZXJpbWVudDoyMg==`), `--prompt analysis=staging`; the
  other prompts stay at `production`.
- Same dataset, 3 repetitions each. The runs' metadata record each prompt's tag and version.

```
PROMPT_SOURCE=phoenix python -m agent_evals.run_phoenix multi_turn_regression --repeat 3 --name prod-r3
PROMPT_SOURCE=phoenix python -m agent_evals.run_phoenix multi_turn_regression --repeat 3 --name analysis-staging-r3 --prompt analysis=staging
```

**Inspect results and failing cases.**

Analysis failing cases improved:
- **missing-data-followups t3: 1 of 3 → 3 of 3.** Every run now computes over the full history
  without asking:
  > Revenue Summary (2026‑08‑23 to 2026‑09‑19) | Riyadh 92,211.35 | Jeddah 80,568.05 |
  > Combined 172,779.40 … percentage difference

  Tools now called: `get_sales_summary` for each branch (before: none in 2 of 3 runs).
- **unsupported-time-questions t3, "how much did we sell today?"** passes in 2 of 3 runs both
  before and after. The passing answers now follow the new rule word for word:
  > There are no sales records for today (2026‑10‑13). The available data covers 2026‑08‑23 to
  > 2026‑09‑19. Let me know if you'd like a summary for the most recent available date…

Other issues (motivation for the chatting prompt change):
> 102 failing turn-runs over 24 conversations in the baseline. Most are in email conversations:
> a draft edit never reaches the email step while the reply says it was made (15), chatting
> asks "which results to include" instead of acting (15), and later turns inherit an earlier
> failure (21). Details: `docs/main_failures_14_oct.md`.

*One issue with this run:* draft-language, draft-content-edits and draft-missing-info are
missing from the baseline. Every repetition ended in `APIConnectionError` (the model gateway),
so the baseline covers 24 of 27 conversations.
