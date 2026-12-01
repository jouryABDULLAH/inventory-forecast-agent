# ROUTE_PROMPT change 


Replacing:

```
analysis: sales, stock, forecasts, coverage, proposals, execution, business follow-ups.
email: composing and sending explicitly requested email from established results.
```

With:

```
One specialist owns a whole request. Count the instructions in the list:
- more than one instruction: assign analysis to every one of them, including any
  instruction that emails results. Analysis sends its own results.
- exactly one instruction: analysis for sales, stock, forecasts, coverage, proposals,
  execution and business follow-ups; email for composing, revising or sending an email.
```
