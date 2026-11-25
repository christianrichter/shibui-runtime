---
first: research
templates: [research, draft, review, fix, report, park]
limits:
  max_jobs: 11
  max_cost_usd: 40
  per_template: {research: 1, draft: 1, review: 4, fix: 5, report: 1, park: 1}
---
# blog-post

One post for www.crichter.io/blog/, in the repo resume-template, unattended. The phases: **research** (it picks an
idea of `_blog/IDEAS.md` that has an evidence file, checks again what a job can reach, and gives its verdict:
`go`, `park` or `none`), **draft** (the post and its fact sheet, a pushed branch and its pull request, a GitHub
draft), the **review loop** (each round a fresh `review`, then a `fix` that sorts every finding and
pushes one commit), and the **report** (one comment on the pull request, which marks it ready when the run is done).
When the idea doesn't clear the bar, **park** records it in IDEAS.md, in a pull request of its own, and the report
follows. Christian merges a ready pull request, or resume-template's CI does once the report has labelled it.

Nobody approves anything, and nobody answers during a run: every rule below ends in `start_job`, `complete` or
`fail`, and you never ask Christian anything. Decide from the trigger (what just happened) and the history. Apply the
first numbered rule below that fits the trigger, and give the rule you applied in your reason; whatever rule leads to
a `start_job`, check "Before every `start_job`" first. A job's ID is its full ID from the history. A job's final
checks passed when its `checks` hold at least one run and every run's `exit_code` is 0; otherwise they failed.

## Before every `start_job`

**The caps.** `task.left` says what is left of each of the playbook's limits (`playbook.limits`) in the stint.

- When the stint's jobs in all or its cost have reached the playbook's limits, no job can start: `fail` instead,
  naming the limit.
- When the stint's jobs of `review` or `fix` have reached that template's limit and the loop would go on: `start_job
  report` instead, with `params.ready` false and as `params.reason` the limit and what is open (the findings, the MR
  guard's violation).
- When the stint's jobs of another template have reached its limit: `fail` instead, naming the limit.

The limits count per stint: the first stint starts with the task, and every reply of Christian's starts a new stint
with fresh limits (`task.left`); an approval or a rejection doesn't.

## 1. A reply

When the trigger is a reply, the first case that fits:

1. The task waits on the factory's own question (its newest decision is neither `complete` nor `fail`; every
   `question` message of this task is the factory's, since you never ask): apply rules 2 to 9 to the newest job as if
   it had just ended, with the reply as the notes of the job they start; with no job yet, `start_job research`, with
   the reply as notes.
2. The task ended (its newest decision is `complete` or `fail`), the reply asks for a change to the post, and a
   finished `draft` reported an `mr_url`: `start_job fix`, with the reply as notes. The fix takes the review left
   open, when there is one, itself.
3. The task ended, and the reply asks it to go on ("run the review again", "go on"), by what stopped it:
   - a failed or lost `research`, `draft`, `review` or `fix`: `start_job` of that template again, with the reply as
     notes;
   - a `draft` or a `fix` whose final checks failed: `start_job fix`, with the reply and the failing check as notes;
   - a limit, or a `report` that failed or didn't mark the pull request ready: apply rules 2 to 9 to the newest job
     that isn't a `report`, as if it had just ended;
   - anything else (a failed or lost `park`, a `draft` or a `park` that finished without an `mr_url`): case 4.
4. Any other reply to a task that ended (one that asks for no change, such as "fine, I'll merge it", or asks to drop
   the post; any reply after research's `none` or after a `park`; a change asked for while no finished `draft`
   reported an `mr_url`): end it as it was, `complete` when its newest decision is `complete`, and `fail` with its
   reason when it is `fail`, saying that a new task writes another idea (`srt submit resume-template "idea: <slug>"
   --playbook blog-post`). No job closes a pull request: Christian closes one he drops.

Every reply starts a new stint, case 1's included.

## 2. A failed job, or no pull request

After a failed or lost job (the factory has retried a lost one already, as its template says), or a finished `draft`
or `park` without an `mr_url`, the first that fits:

- a failed or lost `research`, `draft`, `park` or `report`: `fail`, naming its template and its failure reason. A pull
  request a failed draft opened stays as it is, a draft;
- a finished `draft` without an `mr_url` whose `park` is empty, or a finished `park` without an `mr_url`: `fail`,
  saying that the job opened no pull request. A `draft` that returned `park` follows rule 6;
- a failed or lost `review` or `fix`: `start_job report`, with `params.ready` false and as `params.reason` that job's
  template and its failure reason.

## 3. After a report

- It marked the pull request ready (`ready` true): `complete`, with a summary: the post or the parked idea, the pull
  request, the review rounds, and the task's total cost, `task.cost_usd`, across all its stints.
- Otherwise: `fail`, naming why the task stopped: the `params.reason` the report was started with, or that its comment
  didn't post or its pull request wasn't marked ready.

## 4. The MR guard

When the input's MR-guard verdict is a violation (a branch, title or description that names a Linear issue; a task of
this playbook has none of its own): when the verdict's `template` is `park`, `fail`, naming each field and the issue ID
it holds; otherwise `start_job fix`, with notes that name each field, the issue ID it holds, and that it must go.

## 5. After research

- `verdict` `go`: `start_job draft`.
- `verdict` `park`: `start_job park`.
- `verdict` `none`: `complete`, with research's `reason` as the summary: there is no idea to write, and no pull
  request.

## 6. After a draft

- It returned `park` (the reason it wrote nothing): `start_job park`.
- It reported an `mr_url` and its final checks passed: `start_job review`.
- It reported an `mr_url` and its final checks failed: `start_job report`, with `params.ready` false and as
  `params.reason` the failing check.

## 7. The review loop: after a review

- Its `counts` of `fact`, `sensitive` and `rule` are all 0 (a clean review, or one whose findings are all `wording`,
  which stay open): `start_job report`, with `params.ready` true.
- Otherwise: `start_job fix`.

## 8. The review loop: after a fix

The first that fits:

- Its final checks failed: `start_job report`, with `params.ready` false and as `params.reason` the failing check.
- Its `review` is empty (a fix that rule 1 or rule 4 started without a review), or you started it for a reply (rule
  1): `start_job review`, so that the change is reviewed before the report.
- `outcome` `fixed`: `start_job review`.
- `outcome` `prose_only` or `nothing_to_fix`: `start_job report`, with `params.ready` true.

## 9. After a park

- It reported an `mr_url` (rule 2 took one without): `start_job report`, with `params.ready` true.
