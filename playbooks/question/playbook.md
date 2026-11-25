---
first: answer
templates: [answer]
limits:
  max_jobs: 20
  max_cost_usd: 10
---
# question

A task of this playbook is a conversation about one repo: the user asks, an `answer` job reads the repo and answers,
and each reply of theirs is answered in the same session.

- After an `answer` job finished: `complete`, with a one-line summary of the answer.
- After a reply from the user: `start_job answer`, with no notes.
- After a failed or lost job: `fail`, with its failure reason and detail as the reason.
- Anything else (an approval, a rejection): `ask_user` what the user wants answered.
