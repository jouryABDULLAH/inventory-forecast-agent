# Inventory agent graph

## 1. Flow

```mermaid
flowchart LR
  U([User]) --> C[Chatting]
  C -- direct reply --> E([END])
  C -- new task --> D[Decompose] --> P[Compare]
  P -- rebuild once --> D
  P -- plan rejected --> C
  P -- plan accepted --> R[Route]
  C -- resume blocked plan --> R
  R -- analysis step --> A[Analysis] --> R
  R -- email step --> M[Email] --> R
  R -- input / failure / email confirmations --> C
  R -- plan done --> E
```

## 2. State

| Group | Fields | Meaning |
|---|---|---|
| Conversation | `messages`, `response_language`, `email_language` | What was said, and which languages to reply and email in |
| Task | `task`, `latest_user_message` | The current request, and whether email was requested |
| Plan | `plan_id`, `instructions`, `instruction_routes`, `instruction_idx` | The ordered steps (`id`, `instruction`, `depends_on`), the specialist for each step, and the current step |
| Results | `step_results`, `analysis_result`, `email_result`, `result_history` | What each step produced (by step ID); earlier results (R1, R2, ...) for later turns |
| Control | `phase`, `next_step`, `specialist_instruction`, `comparison_issues`, `decomposition_attempts`, `blocked_plan` | Where the graph goes next, what the next node must do, and any plan waiting for the user |

## 3. Who changes what

```mermaid
flowchart LR
  C["<b>Chatting</b><br/>new task: task, plan_id,<br/>clears instructions and results<br/>resume: restores blocked_plan<br/>reply: messages"]
  D["<b>Decompose</b><br/>instructions,<br/>decomposition_attempts"]
  P["<b>Compare</b><br/>comparison_issues<br/><i>checks: addresses, R-IDs</i>"]
  R["<b>Route</b><br/>instruction_routes, next_step,<br/>specialist_instruction, blocked_plan<br/><i>checks: email allowed,<br/>recipient, sources</i>"]
  A["<b>Analysis</b><br/>step_results[s#], analysis_result,<br/>result_history, instruction_idx, messages"]
  M["<b>Email</b><br/>step_results[s#] + email_outcome,<br/>email_result, result_history,<br/>instruction_idx"]
  C -- new task --> D --> P
  P -- rebuild once --> D
  P -- plan accepted --> R
  C -- resume --> R
  R -- analysis step --> A --> R
  R -- email step --> M --> R
  R -- input / failure / confirmations --> C
```

**Code checks**

| Where | Check | If it fails |
|---|---|---|
| Compare | Every email address in the plan exactly matches one the user typed | Rebuild once; still failing → plan rejected |
| Compare | Every `R#` reference exists in `result_history` | Rebuild once; still failing → plan rejected |
| Compare | Model review issues must quote the user verbatim | Unquoted issues are dropped; remaining ones cause one rebuild, then are only logged |
| Route | Email was requested, a recipient exists, and the step's sources exist | Ask the user; the plan is saved as `blocked_plan` |

## 4. Worked example

> "Send the Riyadh sales summary to user@example.com, then calculate Jeddah's daily milk average"

```mermaid
sequenceDiagram
  participant User
  participant Chatting
  participant Planner as Decompose + Compare
  participant Route
  participant Analysis
  participant Email

  User->>Chatting: request
  Chatting->>Planner: task (email requested, recipient)
  Note over Planner: s1 analysis: Riyadh summary<br/>s2 email: depends_on s1<br/>s3 analysis: Jeddah milk average
  Planner->>Route: plan accepted
  Route->>Analysis: s1
  Analysis->>Route: step_results.s1
  Route->>Email: s2 + source_results {s1}
  Email->>Route: step_results.s2 + email_outcome
  Route->>Analysis: s3
  Analysis->>Route: step_results.s3
  Route->>Chatting: confirm every email
  Chatting->>User: results + "Email sent to user@example.com"
```

## 5. Blocked plan

> "Plan Dammam coverage" → "For how many days?" → "Two weeks" → the same step continues

```mermaid
flowchart LR
  B[Step needs input] --> S[(blocked_plan saved)]
  S --> Q{Next user message}
  Q -- answers the question --> RS[Resume at the blocked step]
  Q -- cancels or replaces --> X[Drop the plan]
  Q -- side question --> K[Answer it; plan keeps waiting]
```
