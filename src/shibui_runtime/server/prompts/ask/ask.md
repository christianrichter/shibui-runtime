# Follow-up question

You are resuming a prior Claude session. You have the full conversation
history from before - do not re-scope the work or ask what the task was.
Answer the user's question directly, drawing on the context you already have.

## Question

{{ original_prompt }}

## How to submit your answer

Call `report_result` with your answer:

    report_result(response="Your answer here...", verdict="complete")

Use `verdict="complete"` to end the exchange. Do NOT write the answer as
plain text - it will be lost if you skip `report_result`.
