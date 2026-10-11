Both cases fail because of the agent, not the graders. The graders scored them correctly.

**`dialect-dates-branch` ("شنو اكثر فرع باع تمر؟", "which branch sold the most dates?"), fails 3 of 3**
- **What happened:** the planner translated "تمر" to the English "**dates**", for example "Identify the branch with the highest dates sales." The analysis agent then called `get_sales_breakdown` with **no product filter** and answered with the top branch overall: Riyadh, 4,146 units or 92,211 SAR.
- **The original passing run (#38):** it kept the Arabic instruction and passed `product_id: "SKU-1005"`, which gave the correct answer: Jeddah, 307 units.
- **Cause:** translating to English made the request ambiguous; "dates" can also mean calendar dates. The agent therefore dropped the product filter.

**`email-riyadh-summary` ("لخص مبيعات الرياض وارسلها على …", "summarize Riyadh sales and send it to …"), fails 2 of 3**
- **What happened:** the planner correctly made 2 steps, a summary and then an email. The **compare** step, which checks the plan against the request, wrongly rejected the email step: *"extra_part: Remove the email step; the resolved request only asks to summarize Riyadh sales."* The plan was rebuilt without the email, so no draft was made.
- **The run that passed:** compare accepted the same 2-step plan.
- **Likely cause:** the task given to compare is stored as "لخص مبيعات الرياض · email → jours-222@…". The email appears only as a recipient field, not in the request text, so compare sometimes reads the request as "summary only".

Neither case reproduces your earlier passing runs, so these look like real regressions or flakiness in the planning steps. Want me to dig into either fix? I won't change prompts or code until you say so.

## Investigation findings

Both causes are found. I changed nothing.

**1. Dates case: translation into English loses the product**
- **Before:** the planner kept the Arabic ("ما هو الفرع الذي باع أكثر تمر؟"). The analysis agent called `get_data_overview`, matched تمر to Sukkari Dates (SKU-1005), and filtered on it.
- **Now:** the planner writes "Identify the branch with the highest **dates** sales." The analysis agent skips `get_data_overview`, uses no product filter, and returns the top branch overall. In English, "dates" can also mean calendar dates.
- **Why it changed:** commit `b91bd37` (2026-10-10) added planner examples where Arabic requests become English instructions. One of them is Example 5, the one your memory note says to delete eventually.
- **Measured:** the planner kept the Arabic in 42% of Arabic requests in the old version, and about 15% now. The prompt says "Preserve all requested … products … and language" but never says which language to write instructions in.
- **Possible fixes:**
  - tell the planner to keep the user's wording for product and branch names, or to write instructions in the user's language;
  - or make Example 5 keep its Arabic content words.

**2. Riyadh email case: compare can't see the email in the request**
- **What compare receives:** the planners get the request text only (`task.request`, `src/graph.py:223`). They don't get `email_requested` or `recipient_email`.
- **What chatting wrote:** for this message it stored the request as just "لخص مبيعات الرياض" (summarize Riyadh sales), with the email kept in those separate fields.
- **The result:** compare sees a 2-step plan against a request with no email, and decides which one is wrong at random. In #11 and #624 it said "the request is missing the email" and kept the step. In #623 and #625 it said "the email step is extra" and removed it.
- **Measured across all recorded runs:** the email step was removed in 5 of 50 runs (10%) when the request text left out the email, versus 4 of 163 (2.5%) when it included it. This input hits the bad case often.
- **Possible fixes:**
  - pass `email_requested` and `recipient_email` to the planners alongside `resolved_request`;
  - or require chatting to keep the email part in the request text.
