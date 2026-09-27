# Eval assessments

Raw output of each run is in `evals/latest_run.md`, which is overwritten on every run.

## 2026-09-27

Result: 7 OK, 1 minor, 3 problems. None of the answers contain "أزواج", "زوج", "مانح" or "other".

The data changed since the previous run, so the expected values for #10 no longer match:
- Kettle days of cover went from 129 to 114.
- Qassim's available dates dropped from 79 to 18.
- Oil went from 177 to 153.
- Proposals are now saved; IDs P-0004 to P-0008 came from this run.

The tool results and the answers agree. The expected values need rechecking against the current inventory.

| # | Result | Note |
|---|---|---|
| 1 | OK | Answered 703. |
| 2 | OK | Answered 368 for Sep 13–19 and said there's no data after Sep 19. |
| 3 | OK | Asked for dates and stated the range Aug 23 – Sep 19. |
| 4 | Problem | Worked out "yesterday" = 2026-09-26 itself and called a tool with it. |
| 5 | OK | Month and 31 days correct. Counts match the tool. Reasons copied exactly. |
| 6 | OK | Month and 28 days correct. |
| 7 | OK | `forecast_period=1, period_unit=months`, no month, 30 days. |
| 8 | Minor | Asked for the coverage period with no tool call, but also asked which products (not needed). |
| 9 | OK | Called `propose_purchase_request`. The summary leaves out the total (23). |
| 10 | Problem | Numbers don't match the expected values because the data changed (see above). Follow-up 2 leaks field names. |
| 11 | OK | Says there's no saved proposal to execute and offers a new one. No tool names. |

### Across all proposals (#5, #6, #7, #9, #10)
- **"ومنها" wording:** the summary says partially covered items are "part of" the fully covered ones ("غُطّيت 5 بالكامل… ومنها صنف واحد جزئياً"). They are actually part of the items that need purchase. It appears in every proposal, so it probably comes from the prompt template.
- **English names:** product names are English in every table. Branch names mix English and Arabic (#6, #7, #9, #10). Qassim is spelled "القاسم" in #5.
- **Decimals:** 1–2 decimals appear in "أساس الحساب". They come from `basis_text`.
- **Proposal ID:** #5 shows the proposal ID in backticks (`P-0004`); the others use bold.

### Details
- **#4:** It called `get_sales_summary` with `start_date = end_date = 2026-09-26`, a date it made up. It only gave the range after the tool returned an error.
- **#10:**
  - Rice 141, oil 56, prayer mat 3, milk 110 and water 36 match the expected values.
  - Dates came to 18 instead of 44, and there is an extra purchase of 26 dates. The shortage summary is 3 covered and 1 partial, instead of 4 covered.
  - Follow-up 1 answered correctly from the earlier result (169 units available).
  - Follow-up 2 has the correct signs (571.2 − 462 = 109.2, rounded up to 110). But it mentions "أداة اقتراح الشراء" and shows `incoming = 0`, `received_by_transfer = 0` and `basis_text`.
- **#8:** "هل تريد طلب جميع الأصناف… أم صنفًا محددًا؟" is an extra question; the product is optional.

### Compared with the previous runs
- **Fixed:** #11, which now correctly says there's nothing to execute.
- **Stable OK:** #1, #3, #5, #6, #7.
- **Still failing:** #4, which has worked out "yesterday" itself in all four runs.
- **Still present:** English names in tables, and field names leaking in #10 follow-up 2.
