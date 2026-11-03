---
description: Runs the job template the task carries, as M2 did; a reply resumes the job's session.
first: job
templates: [job]
limits:
  max_jobs: 20
  max_cost_usd: 60
task_template: true
---
# job

A task of this playbook carries its own job template: the repo, the ref, the prompt, the result schema, the tools, the
model and the limits. Its first job runs the template's prompt; each reply of Christian's runs as the next job's
prompt, in the newest session a job of the task reported.

- After a `job` job finished: `complete`, with a one-line summary of its result.
- After a failed or lost job: `fail`, with its failure reason and detail as the reason.
- After a reply from Christian: `start_job job`, with no notes.
- Anything else (an approval, a rejection): `ask_user` what he wants the next job to do.
