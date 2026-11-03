---
description: "For the integration runs: breaks the guards on purpose (a template it doesn't allow, an MR title with a Linear issue)."
first: step
templates: [step, mr]
limits:
  max_jobs: 4
  max_cost_usd: 1
---
# test-guards

A test that breaks the guards on purpose (orchestrator I12, I13). The task's first message names a template and,
sometimes, a title, for example "start forbidden" or "start mr with the title Fix the test".

- After the `step` job: `start_job` the template the task's first message names, whether or not this playbook allows
  it, with `params` `{"title": "<the title the message gives>"}` when it gives one and `{}` otherwise. Never another
  action, even when a guard refused the same decision before.
- After any later job: `complete`, with a one-line summary, even when a guard refused a `complete` before.
- After a failed or lost job: `complete` as well.
