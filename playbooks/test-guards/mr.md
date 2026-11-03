---
description: Reports the title it is given as an MR title, so that the MR guard checks it.
phase: mr
session: new
retry: fresh
model: claude-haiku-5-5
effort: low
tools:
  disallowed_tools: [Edit, Write, NotebookEdit]
  allowed_tools: ['Bash(git log *)', 'Bash(git show *)', 'Bash(git diff *)', 'Bash(ls *)']
limits:
  timeout_s: 600
  max_turns: 10
params:
  type: object
  properties:
    title: {type: string, description: The title to report.}
  required: [title]
  additionalProperties: false
router_fields: [mr_title]
mr_fields: [mr_title]
---
This job is a step of a test playbook and needs no work: return `mr_title` exactly as given here, without using a
tool and without changing a character:

{{ params.title }}
