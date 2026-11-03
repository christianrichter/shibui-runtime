---
description: "For the integration runs: count the spec files, ask Christian to approve the count, then confirm it."
first: count
templates: [count, confirm]
limits:
  max_jobs: 6
  max_cost_usd: 1
approvals:
  - {before: confirm, after: count}
---
# test-flow

A test of the router, the approvals and the retry (orchestrator I11, I14, I15). The task starts with a `count` job.

- After a `count` job finished: `ask_user` whether Christian approves its count, naming the files it counted, with
  that `count` job's ID as `approve_job`.
- After Christian's approval: `start_job confirm`.
- After his rejection: `fail`, with his text as the reason.
- After a `confirm` job finished: `complete`, with the count and whether it was confirmed as the summary.
- After a failed or lost job: `fail`, with its failure reason as the reason.
- After a reply that is neither an approval nor a rejection: `ask_user` again for the approval of the newest `count`
  job, naming it as `approve_job`.
