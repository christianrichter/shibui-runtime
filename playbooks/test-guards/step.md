---
description: A first step that does nothing but report that it is done.
phase: step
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
router_fields: [done]
---
This job is a step of a test playbook and needs no work: return `done` true right away, without using a tool.
