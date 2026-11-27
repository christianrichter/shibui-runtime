---
first: summary
templates: [summary]
limits:
  max_jobs: 3
  max_cost_usd: 2
---
# summarize

An example workspace's own playbook: one read-only job summarizes the repo in a few lines.

- After a `summary` job finished: `complete`, with its summary as the reason.
- After a failed or lost job: `fail`, with its failure reason and detail as the reason.
- Anything else (a reply, an approval): `ask_user` what the user wants.
