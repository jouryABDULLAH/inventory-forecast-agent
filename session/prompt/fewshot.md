# ROUTE_PROMPT fix 



```
EXAMPLES
Instructions: ["Summarize Riyadh sales.", "Email the Riyadh sales summary to jours-222@outlook.com."]
Routes: ["analysis", "email"]
Why: the summary is business analysis; sending it is email, whoever produced the content.

Instructions: ["Summarize Jeddah sales.", "Email the Jeddah sales summary to jours-222@outlook.com.", "Report the top product in Jeddah."]
Routes: ["analysis", "email", "analysis"]
Why: each step gets its own specialist, in the user's order.

Instructions: ["Revise the open email draft: change the subject to "Weekly sales"."]
Routes: ["email"]
Why: the draft already exists; no analysis is involved.
```
