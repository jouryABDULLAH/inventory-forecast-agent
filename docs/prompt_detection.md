# How evalkit's scanner finds prompts

**Question (asked several times):** do we assume the prompts will always have "prompt" in their
variable name?

**Answer: no.** The name is only one of three ways a prompt is found. A prompt with any name is
found when the code uses it as a system prompt, or when it's listed in the config.

## 1. By name (no usage needed)

A module-level name ending in `_PROMPT` (upper case, as written) is a prompt, whatever uses it:
`CHATTING_PROMPT = "..."` becomes the prompt `chatting`. This catches prompts that are defined
but passed around in ways the scanner can't follow.

Not caught by this rule: lower-case names (`chat_prompt`), or names without the suffix
(`INSTRUCTIONS`, `RULES`). Those rely on rule 2 or 3.

## 2. By usage (any name)

Whatever the code passes **as a system prompt** is a prompt, wherever it's defined and whatever
it's called:

| Where it's passed | Example |
|---|---|
| `system_prompt=` | `create_agent(model, tools, system_prompt=RULES)` |
| `prompt=` | `create_react_agent(model, tools, prompt=INSTRUCTIONS)` |
| `SystemMessage(...)` | `SystemMessage(content=guidelines)` |
| a `("system", ...)` pair | `[("system", TEXT), ("user", question)]` |
| a `{"role": "system", ...}` message | `{"role": "system", "content": build_system()}` |

The scanner follows the value back to its definition: a module-level name, `module.NAME`, a name
from a `from x import *`, a function call (`build_system()`, also behind `await`), or a local
variable the function assigns exactly once. The prompt is named after what it found
(`RULES` → `rules`, `build_system` → `build_system`).

What it can't follow is listed as **unversioned** with its `file:line`: a function parameter, a
variable assigned in several places, or a literal string written inline.

## 3. By config (anything)

```toml
[tool.evalkit.prompts]
support = "src.agents.support:SUPPORT_RULES"   # add any name, or rename a detected one
```

`ignore_prompts = ["name"]` drops something detected that isn't a prompt.

## Known gaps (not detected today)

- Other keyword names frameworks use for the system prompt, e.g. `instructions=` (OpenAI Agents
  SDK `Agent(...)`) or CrewAI's `role` / `goal` / `backstory`. They'd be one-line additions to the
  list in rule 2, or set via rule 3.
- Prompts that aren't system prompts (user-message templates, tool descriptions).
- Prompts outside Python code (`.md`, `.txt`, `.yaml`), unless Python code reads them into a
  `*_PROMPT` name or a prompt function, which evalkit then runs to get the text. See the
  Python-only notes: the scanner reads Python code only.
