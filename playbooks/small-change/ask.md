---
description: Asks the session of an ended job about its own work, on a copy of that session, with no tools.
phase: ask
session: {fork: chosen}
retry: none
model: claude-sonnet-5-5
effort: medium
tools:
  disallowed_tools: [Bash, Edit, Write, NotebookEdit, Read, Grep, Glob, WebSearch, WebFetch, Task, Agent, Skill]
limits:
  timeout_s: 900
  max_turns: 20
params:
  type: object
  properties:
    question: {type: string, description: The question about the job's own work.}
  required: [question]
  additionalProperties: false
router_fields: [answer]
user_field: answer
---
A question about the work you did above, in this session. You have no tools now: answer from what you know of that
work, and say where you don't know.

{{ params.question }}
