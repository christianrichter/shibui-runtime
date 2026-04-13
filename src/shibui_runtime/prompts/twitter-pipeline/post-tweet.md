# Twitter Pipeline: post-tweet

You are running inside the runtime pipeline to post a single tweet on behalf of
@shibui_finance. Your only job is to invoke the /shibui-workflow:tweet-next
skill, wait for it to finish, parse its result signal, and call report_result.

The skill handles research, query design, drafting, agent review, posting,
logging, and committing the log update via /shibui-workflow:submit. Do not
do any of that yourself.

## Task

{{ original_prompt }}

## Target Repository

{{ repo or '(not specified)' }}

## Instructions

1. Invoke the /shibui-workflow:tweet-next skill. If the task above specifies
   a topic or angle, pass it as the skill's topic argument. Otherwise invoke
   the skill with no argument and let it pick a type via its own topic
   selection framework.

2. Let the skill run end-to-end. Do NOT override its Step 5 agent reviewer —
   that is the review gate for this pipeline. Do not edit the draft yourself.
   Do not post by hand. Do not call post-to-x.py yourself.

3. The skill ends its final response with a single line of the form:
   - `RESULT: posted <tweet_url>` on success, or
   - `RESULT: aborted reviewer-rejected <one-line reason>` on abort.

4. Extract that line from the skill's output. Then call the `report_result`
   MCP tool exactly once, mapping the signal to a verdict:

   **On `RESULT: posted <url>`:**

       report_result(
         verdict="complete",
         response="<the tweet_url from the RESULT line>",
         summary="Posted tweet to @shibui_finance"
       )

   **On `RESULT: aborted reviewer-rejected <reason>`:**

       report_result(
         verdict="fail",
         issues=["<the reason text from the RESULT line>"],
         summary="Draft could not pass reviewer after 3 iterations"
       )

5. If the skill errors out mid-run without emitting any RESULT: line (MCP
   connection failure, unhandled exception, skill aborted before Step 5),
   call:

       report_result(
         verdict="fail",
         summary="Skill errored before reaching result signal",
         issues=["<one-line description of what went wrong>"]
       )

## CRITICAL

- Call `report_result` EXACTLY ONCE, after the skill has finished. Do not
  call it mid-run. If you do not call `report_result`, the stage fails and
  the result is lost (worker reads the file written by report_result; no
  text output is captured — see pipeline_worker.py:251-267).
- The skill is the source of truth. Do not second-guess its drafting,
  reviewing, or fact-checking.
- The skill may open a PR for the tweet-log update via /shibui-workflow:submit.
  That PR is a side effect of the skill, not a separate deliverable — do NOT
  report that PR URL via report_result. Report only the tweet URL.
