# Continuation

The user has replied to your previous response. You have full session context
from the prior turn — build on what was already discussed.

## User's reply

{{ user_reply }}

## Instructions

Continue the conversation. When ready, call `report_result`:

    report_result(response="Your reply here...", verdict="respond")

Use `verdict="respond"` to stay in conversation, `verdict="complete"` to end
the exchange, or `verdict="fail"` to abandon.
