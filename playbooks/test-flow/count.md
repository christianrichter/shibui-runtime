---
description: Counts the files directly in docs/specs/ (not in its subdirectories) and names them.
phase: count
session: new
retry: fresh
model: claude-haiku-5-5
effort: low
tools:
  disallowed_tools: [Edit, Write, NotebookEdit]
  allowed_tools: ['Bash(git log *)', 'Bash(git show *)', 'Bash(git diff *)', 'Bash(ls *)']
limits:
  timeout_s: 600
  max_turns: 20
router_fields: [files, names]
---
Count the files directly in `docs/specs/` of this repo, not those in its subdirectories, and name each one. Use
`ls -p docs/specs/` or the Glob tool. Return the number as `files` and their names, sorted, as `names`.
