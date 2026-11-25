---
description: Returns a note without using a tool.
phase: note
session: new
retry: fresh
limits:
  timeout_s: 60
router_fields: [note]
---
Return a one-line `note` about {{ task.repo }} right away, without using a tool.
