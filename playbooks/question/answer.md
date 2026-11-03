---
description: Answers Christian's newest message about the repo, read-only; resumes the conversation's session.
phase: answer
session: {resume: [answer]}
retry: fresh
model: claude-sonnet-5-5
effort: medium
tools:
  disallowed_tools: [Edit, Write, NotebookEdit]
limits:
  timeout_s: 1800
  max_turns: 50
user_field: answer
---
{#- playbooks R11: the text of the task's newest prompt or reply, inserted as it is -#}
{%- set asked = messages | selectattr('kind', 'in', ['prompt', 'reply']) | list -%}
{{ (asked | last).text }}
