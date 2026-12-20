---
first: implement
templates: [implement, review, fix, ask, report]
limits:
  max_jobs: 10
  max_cost_usd: 25
  per_template: {implement: 1, review: 2, fix: 1, ask: 3, report: 1}
---
# small-change

A change to one repo whose text already says what to change, from the task's text straight to a merge request (MR)
for the user: **implement** (the code, the tests, the checks, a pushed branch and its MR), a **review**, at most one
**fix** that sorts every finding and pushes one commit, a second **review** of that fix's commit, and the **report** on
the MR. The task's text is the spec, and the user's review of the MR is the gate. What the second review finds stays
open: the report lists it, and a reply of the user, not a job of its own, fixes it. The user merges; nobody else does.

Decide from the trigger (what just happened) and the history. Apply the first numbered rule below that fits the
trigger, and give the rule you applied in your reason; whatever rule leads to a `start_job`, check the conditions of
"Before every `start_job`" first. A job's ID is its full ID from the history.

## Before every `start_job`

**The caps.** `task.left` says what is left of each of the playbook's limits (`playbook.limits`) in the stint.

- When the stint's jobs in all or its cost have reached the playbook's limits, no job can start: `ask_user` instead,
  naming the limit and what remains open.
- When the stint's jobs of that template have reached its limit: `ask_user` what remains instead, naming the open
  findings or questions. The one exception: after a `review` with findings, at fix's limit, the review loop's rule
  starts the report, which lists those findings as open.

The limits count per stint: the first stint starts with the task, and every reply of the user starts a new stint with
fresh limits (`task.left`).

**Ask.** `ask` may come before the `start_job` of any rule:

- When carrying out the rule that fits needs to know more about an earlier job's work: `start_job ask` first, with that
  job as `source_job` (one that ended, finished or failed, and reported a session) and the question as
  `params.question`.
- After an `ask` job finished, apply the rules again to the trigger that led to it, with its `answer` in the notes of
  the job you then start, or in your question.

## 1. The MR guard first

When the input's MR-guard verdict is a violation (a branch, title or description that names a Linear issue other
than the task's own): `start_job fix`, with notes that name each field, the issue ID it holds, and that it must go
(change the title or the description), before any rule below.

## 2. A request to end the task

A reply that asks to end the task: `complete`, with a summary for the MR, once an `implement` job has reported an
`mr_url`; before that, start no job: `ask_user` instead, saying that a cancel ends the task.

## 3. A reply that only asks a question

A reply that only asks a question and asks for no change (about a job's result, the task's text, a finding, or your
own question). A reply that comes with files (its `inputs` aren't empty) isn't one that only asks a question: it
follows the rules below. A reply that asks for a change or mixes a question with a change, and an answer to a job's
questions that also asks something, follow the rules below as before.

- When the input holds the answer: `ask_user`, with the answer as your `question`, taken only from the input (the
  results, the task's text, the history, the messages), saying where it comes from (for example "review job <8 hex
  digits>'s `findings`").
- When the input doesn't hold the answer: `start_job ask`, with the question as `params.question` and as `source_job`
  the job the question is about: for the task's text, the newest finished `implement`; for your question about a
  failed job, that job; otherwise the job the question names, or the newest job. It must be a job that ended (finished
  or failed) and reported a session; when there is none, `ask_user`, saying that the input doesn't hold the answer. At
  ask's limit or the stint's limits (the caps): `ask_user`, saying so.
- After the `ask` job this rule started: when it finished, `ask_user` (its `answer` follows your question), and no
  second `ask` for the same question; when it failed or was lost, `ask_user`, naming its reason.

## 4. Implement

- After an `implement` job finished: with `questions`, or a check whose `exit_code` isn't 0, `ask_user` (its questions
  follow your question); otherwise, with an `mr_url`, `start_job review`; without one, `ask_user` why there is no MR.

## 5. After a reply once an `implement` job has been started

Whatever question it answers (a job's, or yours about a failed job, a `lost` review or a cap; a reply that only asks a
question was settled by rule 3):

- When no `implement` job has reported an `mr_url` yet (the branch or its MR doesn't exist): `start_job implement`,
  with the reply as notes (it resumes the newest implement's session, which holds the task's text).
- Otherwise, when the task's newest job is a `report` that `posted` its note and the reply asks for no more work:
  `complete`, with a summary for the MR (rule 7). A reply that asks to end the task was settled by rule 2.
- Otherwise, when the reply asks for a review: `start_job review`.
- Otherwise, when the reply asks for the report: `start_job review` when the newest `fix` pushed a `commit` after the
  newest `review` whose `extraction` isn't `lost` and review's limit isn't reached; `start_job report` otherwise.
- Otherwise: `start_job fix`, with the reply as notes. Rule 6 decides what follows it.

## 6. The review loop

- After a `review` job finished:
  - its `extraction` is `lost` (the skill's findings reached neither its result nor its transcript): `ask_user`,
    naming that review job;
  - otherwise, its `counts` are all 0 (the skill found nothing and the review no test gap, or every finding is in
    `suppressed`): `start_job report`;
  - otherwise (a finding of the skill, or a test gap the review found, also with `extraction` `clean`):
    `start_job fix`; when the stint's `fix` jobs have reached fix's limit (`task.left`), `start_job report` instead:
    the report lists the round's findings as open.
- After a `fix` job finished, the first that fits:
  - it has `questions`: `ask_user` (its questions follow your question);
  - `outcome` `ask`: `ask_user`, naming the findings sorted `ask`;
  - it has a `commit`: `start_job review` (its commit is unreviewed work);
  - it has no `commit`: `start_job report` when a `review` whose `extraction` isn't `lost` has finished after both the
    newest `implement` and the newest `fix` that has a `commit`; otherwise `start_job review`, since work would stay
    unreviewed (for example a fix that only changed the MR's title before the first review).

## 7. Done

- After a `report` job that `posted` its note: `complete`, with a summary for the MR (what changed, the rounds, the
  open points, and the task's total cost, `task.cost_usd`, across all its stints). When findings are still open (a
  finished `review` whose `extraction` isn't `lost` and whose `counts` aren't all 0, that no finished `fix` names as its
  `review`), the summary says how many there are (the sum of those reviews' `counts`) and that the report's note lists
  them.
- After a `report` job that didn't post: `ask_user`, with its `note`.

## 8. Failures

- After a failed or lost job: `ask_user`, naming its template, its failure reason and what its detail says.
