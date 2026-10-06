# Delivery language

The workflow resolves `response_language` and `email_language` at intake. Short
replies such as an address or quantity should retain the previous language.
Explicit email-language requests can differ from the chat language. Approval
resumes retain the checkpointed languages instead of detecting again.

`src/agents/translation.py` checks/translates final analysis and chatting text.
The displayed translation is appended to conversation messages; original analysis
and tool results remain stored separately. Email subject/body are checked by
`EmailLanguageMiddleware` before the send tool runs. A failed check prevents sending.

The default is the existing business model. To select a different model, name one the
LiteLLM gateway routes (for example `groq/<Groq model ID>`):

```dotenv
AGENT_TRANSLATOR_MODEL=groq/<Groq model ID>
```

The translator uses the same `ChatGroq` client, gateway and key as the business model.
Restart the app after changing configuration. Compare translation fidelity and latency
on the same Arabic/English reports before switching models.

Each new turn adds a language-resolution call; each delivered text adds a language
check/translation call. Email adds checks for both subject and body. No tool-calling
agent or extra business-tool loop is used for translation.

Checks preserve exact numeric tokens, IDs, addresses, code spans, URLs, arithmetic
signs and table pipe structure. These do not prove semantic equivalence or correct
language. Product/branch names and action status preservation are also instructed
in the prompt; evaluate those explicitly with real model outputs. Fixed dashboard
labels, progress strings and approval-card labels are not translated by this layer.
