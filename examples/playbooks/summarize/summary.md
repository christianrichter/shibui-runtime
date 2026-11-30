---
description: Summarizes the repo in a few lines, read-only.
phase: summary
session: new
retry: fresh
effort: low
tools:
  disallowed_tools: [Edit, Write, NotebookEdit]
limits:
  timeout_s: 900
  max_turns: 30
router_fields: [summary]
---
Read the README and the top-level layout of {{ task.repo }}, then return a `summary` of what the repo does, in at most
five lines.
