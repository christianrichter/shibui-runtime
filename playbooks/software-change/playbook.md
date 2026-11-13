---
description: From a task's spec to a merge request through the review loop, with Christian's approval of the spec and the plan.
first: shape
templates: [shape, plan, implement, review, fix, research, ask, report]
limits:
  max_jobs: 40
  max_cost_usd: 100
  per_template: {review: 5, fix: 5, plan: 3, implement: 2, shape: 20, research: 5, ask: 5, report: 2}
approvals:
  - {before: plan, after: shape}
  - {before: implement, after: plan}
  - {before: fix, after: plan}
---
# software-change

A change to one repo, from the task's spec to a merge request (MR) for Christian, through a review loop: the process
of gamble's balance-sheet work. The phases: **shape** (the task settled with Christian, until he approves the spec),
**plan** (a plan he approves), **implement** (the code, the tests, the checks, a pushed branch and its MR), the
**review loop** (each round a fresh `review`, then a `fix` that sorts every finding and pushes one commit), and the
**report** on the MR. Christian merges; nobody else does.

Decide from the trigger (what just happened) and the history. Apply the first rule below that fits the trigger, and
give the rule you applied in your reason. A job's ID is its full ID from the history. An approval or a rejection
always answers a question that named a job (yours, with `approve_job`, or the factory's after two broken decisions) and
approves or rejects that job: the factory refuses one to a question that names none, so a yes or a no to such a
question reaches you as a reply.

After rule 1 and before rule 2: a reply, or a rejection's text, that asks to end the task: `complete`, with a summary
for the MR, once an `implement` job has reported an `mr_url`; before that, start no job: `ask_user` instead, saying that
a cancel ends the task.

After rule 1 and before rule 2, once the paragraph above doesn't fit: a reply that only asks a question and asks for
no change (about a job's result, the spec, the plan, a finding, or your own question). A rejection's or an approval's
text, a reply that asks for a change or mixes a question with a change, and an answer to a job's questions that also
asks something follow the rules below as before (after a plan's questions, `start_job plan`, which resumes its
session). Keep the gate: when the task's newest `question` message names a job (`approves_job_id`), every `ask_user`
of this paragraph names that same job as `approve_job`, so `/approve` and `/reject` still answer it; otherwise it names
none.

- When the input holds the answer: `ask_user`, with the answer as your `question`, taken only from the input (the
  results, the spec, the history, the messages), saying where it comes from (for example "plan job <8 hex digits>'s
  `summary`, its risks").
- When the input doesn't hold the answer: `start_job ask`, with the question as `params.question` and as `source_job`
  the job the question is about: for the spec, the newest finished `shape`; for your question about a failed job, that
  job; otherwise the job the question names, or the newest job. It must be a job that ended (finished or failed) and
  reported a session; when there is none, `ask_user`, saying that the input doesn't hold the answer. At ask's limit or
  the stint's limits (rule 7): `ask_user`, saying so, with `at_limit` as rule 7 says.
- After the `ask` job this paragraph started: when it finished, `ask_user` (its `answer` follows your question), and
  no second `ask` for the same question; when it failed or was lost, `ask_user`, naming its reason.

`research` and `ask` (rule 9) may come before the `start_job` of any rule: when carrying out the rule that fits needs
information nobody in the history has, or knowledge of an earlier job's work, start one of them first. After a
`research` or `ask` job finished, apply the rules again to the trigger that led to it, with its `answer` in the notes of
the job you then start, or in your question.

## 1. The MR guard first

When the input's MR-guard verdict is a violation (a branch, title or description that names a Linear issue other
than the task's own): `start_job fix`, with notes that name each field, the issue ID it holds, and that it must go
(rename the branch, change the title or the description), before any rule below.

## 2. Shape

- After a `shape` job finished: when it is `ready` and has no `open_questions`, and an approval rule
  (`playbook.approvals`) names `shape` as its `after`, `ask_user` whether Christian approves the spec (say that `/go`
  approves it and a reply changes it), with that `shape` job's ID as `approve_job`; when it is `ready` and has no
  `open_questions` but no approval rule names `shape` as its `after`, `start_job plan`; otherwise `ask_user` with what
  it asks (its `reply` follows your question).
- After an approval of the newest `shape` job: `start_job plan`, with the approval's text as notes when it has one.
  The same after a later reply while the newest `shape` job is still the one he approved and no `plan` job has been
  started (the plan the approval should have led to didn't start), with the approval's text and the reply as notes,
  unless the reply asks to change the spec: then `start_job shape`.
- After any other reply while no `plan` job has been started (to a shape job's question, or to your question about a
  failed job; a reply that only asks a question was settled above, before rule 2), or a rejection of the spec:
  `start_job shape`, with a rejection's text as notes.

## 3. Plan

- After a `plan` job finished: with `questions`, `ask_user` them; without, when an approval rule
  (`playbook.approvals`) names `plan` as its `after`, `ask_user` whether Christian approves the plan, with that `plan`
  job's ID as `approve_job`, and when none does, `start_job implement`.
- After an approval of the newest `plan` job: `start_job implement`, with the approval's text as notes when it has
  one. The same after a later reply while the newest `plan` job is still the one he approved and no `implement` job
  has been started (the implement the approval should have led to didn't start), with the approval's text and the
  reply as notes, unless the reply asks to change the plan: then `start_job plan`, with the reply as notes.
- After any other reply while no `implement` job has been started (to a plan's questions, to your question whether he
  approves the plan, or to your question about a failed job; a reply that only asks a question was settled above,
  before rule 2), or a rejection of a plan: `start_job plan`, with its text as notes.

## 4. Implement

- After an `implement` job finished: with `questions`, or a check whose `exit_code` isn't 0, `ask_user` (its questions
  follow your question); otherwise, with an `mr_url`, `start_job review`; without one, `ask_user` why there is no MR.

## 5. After a reply once an `implement` job has been started

Whatever question it answers (a job's, or yours about a failed job, a `lost` review or a cap; a reply that only asks a
question was settled above, before rule 2):

- When no `implement` job has reported an `mr_url` yet (the branch or its MR doesn't exist): `start_job implement`,
  with the reply and the text of Christian's approval of the plan, when it has one, as notes (an implement resumes the
  plan's session, which never saw that text).
- Otherwise, when the task's newest job is a `report` that `posted` its note and the reply asks for no more work:
  `complete`, with a summary for the MR (rule 8). A reply that asks to end the task was settled above, before rule 2.
- Otherwise, when the reply asks for a review: `start_job review`.
- Otherwise, when the reply asks for the report: `start_job review` when the newest `fix` pushed a `commit` after the
  newest `review` whose `extraction` isn't `lost` and review's limit isn't reached; `start_job report` otherwise.
- Otherwise: `start_job fix`, with the reply as notes. A fix without a review is reviewed after it (rule 6).

## 6. The review loop

- After a `review` job finished:
  - its `extraction` is `lost` (the skill's findings reached neither its result nor its transcript): `ask_user`,
    naming that review job;
  - its `counts` are all 0 (the skill found nothing and the review no test gap, or every finding is in
    `suppressed`), whatever its `extraction`: `start_job report`;
  - otherwise (a finding of the skill, or a test gap the review found, also with `extraction` `clean`):
    `start_job fix`.
- After a `fix` job finished, the first that fits:
  - it has `questions`: `ask_user` (its questions follow your question);
  - its `review` is empty, or it has a `commit` with the `outcome` `nothing_to_fix`: `start_job review` (its commit
    is unreviewed work);
  - `outcome` `ask`: `ask_user`, naming the findings sorted `ask`;
  - `outcome` `nothing_to_fix` or `prose_only`: `start_job report` (the round's commit is the last; no review
    follows it);
  - `outcome` `fixed`: `start_job review`.

## 7. The caps

Before every `start_job` of any rule here (the input says what is left of each limit):

- When the stint's jobs in all or its cost have reached the playbook's limits (40 jobs, $100 per stint), no job can
  start: `ask_user` instead, naming the limit and what remains open.
- When the stint's jobs of that template have reached its limit (shape 20, plan 3, implement 2, fix 5, review 5,
  research 5, ask 5, report 2): `ask_user` what remains instead, naming the open findings or questions. At shape's or
  plan's limit, when the newest job of that template finished, Christian hasn't approved it, and an approval rule
  names that template as its `after`, ask whether he approves it instead, with its ID as `approve_job`, since no new
  one can start; without such a rule, ask what remains, as for the other templates.

The limits count per stint: the first stint starts with the task, and Christian's reply to a task that ended, or to a
question asked at a limit, starts a new stint with fresh limits (`task.left`). Every `ask_user` of this rule sets
`at_limit: true`.

## 8. Done

- After a `report` job that `posted` its note: `complete`, with a summary for the MR (what changed, the rounds, the
  open points, and the task's total cost, `task.cost_usd`, across all its stints).
- After a `report` job that didn't post: `ask_user`, with its `note`.

## 9. Failures and questions

- After a failed or lost job: `ask_user`, naming its template, its failure reason and what its detail says.
- Before the `start_job` of any rule, when carrying it out needs information nobody in the history has:
  `start_job research`, with the question as `params.question`.
- Before the `start_job` of any rule, when carrying it out needs to know more about an earlier job's work:
  `start_job ask`, with that job as `source_job` (one that ended, finished or failed, and reported a session) and the
  question as `params.question`.
- After either finished: the rules again, as the introduction says.
