---
description: Checks the approved count against docs/specs/ once more.
phase: confirm
session: new
retry: none
model: claude-haiku-5-5
effort: low
tools:
  disallowed_tools: [Edit, Write, NotebookEdit]
  allowed_tools: ['Bash(git log *)', 'Bash(git show *)', 'Bash(git diff *)', 'Bash(ls *)']
limits:
  timeout_s: 600
  max_turns: 20
router_fields: [ok]
---
{%- set count = finished.count.result -%}
An earlier job counted {{ count.files }} files directly in `docs/specs/` of this repo: {{ count.names | join(', ') }}.
Christian approved that count. List `docs/specs/` once more (`ls -p docs/specs/` or the Glob tool, not its
subdirectories) and return `ok` true if the count and the names match, false otherwise.
