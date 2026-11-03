---
description: A question about a repo, answered read-only on Sonnet 5.5; a reply continues the conversation.
first: answer
templates: [answer]
limits:
  max_jobs: 20
  max_cost_usd: 10
---
# question

A task of this playbook is a conversation about one repo: Christian asks, an `answer` job reads the repo and answers,
and each reply of his is answered in the same session.

- After an `answer` job finished: `complete`, with a one-line summary of the answer.
- After a reply from Christian: `start_job answer`, with no notes.
- After a failed or lost job: `fail`, with its failure reason and detail as the reason.
- Anything else (an approval, a rejection): `ask_user` what he wants answered.
