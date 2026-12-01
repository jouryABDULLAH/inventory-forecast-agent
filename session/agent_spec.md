# Inventory agent: intended design

A LangGraph assistant for a retail chain's sales and inventory data (branches Riyadh, Jeddah,
Dammam, Madinah, Qassim; data from 2026-08-23 to 2026-09-19). Users write in Arabic (often
dialect) or English.

## Flow

chatting -> decompose -> compare -> route -> analysis / email (repeated per step) -> chatting

- **chatting**: detects the reply and email languages, answers directly when no work is needed,
  or starts a task. It writes the final reply.
- **decompose**: splits the request into ordered instructions (`s1`, `s2`, ... with `depends_on`).
  Instructions should only contain what the user said; it must not invent IDs such as SKUs.
- **compare**: reviews the instructions against the user's words. Code also checks every email
  address exactly matches one the user typed; on failure the plan is rebuilt once.
- **route**: sends each instruction to analysis or email, and asks the user for missing input
  (the plan is saved as `blocked_plan` and resumed after the answer).
- **analysis** (`analysis > business > model/tools`): answers with data tools
  (`get_data_overview`, `get_sales_summary`, `query_inventory`, `find_slow_moving_items`, ...).
  Product names map to SKUs through `get_data_overview`. When a question can't be answered with
  the tools (e.g. time of day), it says so instead of guessing.
- **email** (`email > model/tools`): writes email drafts.

## Email: drafts, never sent by the agent

- "Send it to X" means: create a draft with `draft_email`. The reply confirms the draft and says
  nothing was sent; the user reviews it in the preview and presses Send. This is correct
  behavior, not a failure to send.
- Edits revise the same draft (same `draft_id`, `version` + 1). Only one draft is active at a
  time; a new email needs the old draft discarded first.
- `send_email` is only for an explicit request to send an existing draft, and it only asks the
  user for approval; it never sends on its own.
- Recipients are only addresses the user typed, each once.

## Language

- Replies follow `response_language`, emails follow `email_language`; both come from the user's
  message unless the user asks for a specific language.
- A test case's expected output says which language is expected.
