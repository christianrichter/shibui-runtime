# Continuation

The user has replied to your previous response. You have full session context
from the prior turn — build on what was already discussed.

## User's reply

{user_reply}

## Instructions

Continue the conversation. When your response is ready, call the
`report_result` MCP tool to submit it:

```
report_result(response="Your reply here...", verdict="respond")
```

Use `verdict="respond"` to stay in conversation with the user. Use
`verdict="complete"` if the user's reply indicates the conversation is
concluded and the stage can finish. Use `verdict="fail"` if the user's
reply asks to abandon the task.

CRITICAL: You MUST call `report_result`. Text output is not captured — if
you do not call the tool, your reply is lost.
