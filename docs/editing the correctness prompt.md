# Editing the correctness prompt

`agent_evals/graders.py` currently imports openevals' generic prompt:

```python
from openevals.prompts import CORRECTNESS_PROMPT
```

To customize it, replace the import with our own string in `graders.py` and pass examples
through openevals' `few_shot_examples` argument:

```python
# from openevals.prompts import CORRECTNESS_PROMPT   <- removed

CORRECTNESS_PROMPT = """You grade a retail inventory assistant's reply against a reference.
...rubric...
<input>{inputs}</input>
<output>{outputs}</output>
<reference_outputs>{reference_outputs}</reference_outputs>"""

_correctness = create_llm_as_judge(
    prompt=CORRECTNESS_PROMPT,
    judge=judge_model,
    feedback_key="correctness",
    few_shot_examples=[
        {"inputs": "what's the sugar stock in Khobar?",
         "outputs": "Khobar has 120 units of sugar.",
         "score": False, "reasoning": "There is no Khobar branch; the number is invented."},
        {"inputs": "what's the sugar stock in Khobar?",
         "outputs": "There is no Khobar branch; we have Riyadh, Jeddah, ...",
         "score": True, "reasoning": "Correctly says the branch does not exist."},
    ],
)
```

- **The string:** openevals fills the `{inputs}`, `{outputs}` and `{reference_outputs}`
  placeholders, so the prompt must contain them. Everything else in it is ours.
- **`few_shot_examples`:** openevals adds each example to the end of the prompt as an
  `<example>` block, so we don't format them ourselves.
  - **Caveat:** an example can't hold a reference. If the reference matters, put it inside
    the example's `inputs` text.
- **Where the prompt lives:** at the top of `graders.py`. If it grows long, move it to its own
  `agent_evals/judge_prompt.py` and import it from there.

`answer_correct` and the rest of the code stay as they are.
