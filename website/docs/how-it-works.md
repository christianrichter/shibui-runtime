# How it works

One real task, followed from a Linear issue to a merged pull request. GAM-503 asked for a `--repo` filter on
`srt tasks`, and ran on December 22, 2026, with the `software-change` playbook on the factory's own repo. Every
screenshot below is from that task; its result is
[pull request #86](https://github.com/christianrichter/shibui-runtime/pull/86).

From the delegation to a pull request ready for review took about 35 minutes, about 16 of them waiting for the two
approvals. The five jobs and the router's decisions cost $5.23 in all.

## 1. The task is a Linear issue

[![The Linear issue GAM-503 with its task, decisions and changes](images/how-it-works/issue.webp)](images/how-it-works/issue.webp)

The issue holds the whole task: what has to change, the decisions already made, what is out of scope, the bar the change
must meet, and when to stop and ask. A job has no memory and no chat history of its own, so everything it needs is in
the text. The label `repo:runtime` names the repo.

## 2. Delegating it starts the task

[![The issue's Assign menu, with the factory's agent under Agents](images/how-it-works/delegate.webp)](images/how-it-works/delegate.webp)

Assigning the issue to the factory's agent starts the task. The Linear adapter asks the factory's API for a new task,
the API creates its `PlaybookRun`, and the issue moves to In Progress. From then on, the issue's agent session carries
the task: a status line per job, the questions and the approvals.

[![The agent session: the task received, and shape running](images/how-it-works/shape-running.webp)](images/how-it-works/shape-running.webp)

## 3. shape writes the spec, and waits for approval

The first job, `shape`, reads the issue and the code it touches and writes the spec. It may ask questions in the
chat; this time the issue left none open.

`software-change` plans nothing before the spec is approved. The router asks for the approval, the task waits, and the
chat offers Approve, Reject and Stop. A rejection with a reason would run `shape` again.

[![The spec's end in the agent chat, with Approve, Reject and Stop](images/how-it-works/gate-spec.webp)](images/how-it-works/gate-spec.webp)

The approval reaches the factory as a `RunMessage`, and the next job starts.

[![The approval in the chat, and the plan job queued](images/how-it-works/spec-approved.webp)](images/how-it-works/spec-approved.webp)

## 4. plan, and the second approval

The `plan` job plans the change against the approved spec: the design and the alternatives it rejected, the steps,
the tests, and the risks. Its plan waits for approval as the spec did. After this approval the task runs on its own to
the end.

[![The plan's risks and questions, and the request for approval](images/how-it-works/gate-plan.webp)](images/how-it-works/gate-plan.webp)

## 5. implement, then review

`implement` writes the code on its own branch, runs the repo's checks and opens the pull request as a draft. It
continues the plan's session, so the code is written by the session that planned it.

A `review` job then reviews the round's changes in a fresh session, with no memory of the code's making. This review
found nothing, so no `fix` job ran. With findings, `fix` would sort each one (fix, reject, leave or ask), push one
commit, and the next round's review would look at that commit.

[![implement finished, and review running](images/how-it-works/review-running.webp)](images/how-it-works/review-running.webp)

## 6. The report marks the pull request ready

The `report` job notes the rounds, the costs and the pipeline on the pull request and marks it ready for review. With
that, the factory's task is done: the chat sums it up, and the issue moves to In Review.

[![The task's summary in the agent chat](images/how-it-works/task-finished.webp)](images/how-it-works/task-finished.webp)

[![The factory's report on the pull request on GitHub](images/how-it-works/pr-report.webp)](images/how-it-works/pr-report.webp)

[![The issue in In Review, with the pull request under Diffs](images/how-it-works/issue-in-review.webp)](images/how-it-works/issue-in-review.webp)

## 7. A person reviews and merges

The factory never merges. The pull request can be reviewed in Linear, next to its issue: here the spec's line for
`srt tasks` and the API's new parameter change together.

[![The pull request's diff in Linear](images/how-it-works/diff.webp)](images/how-it-works/diff.webp)

A person turned on auto-merge, which merged the pull request once its checks passed. Its description ends with
`Closes GAM-503`, so the merge moved the issue to Done.

[![Auto merge turned on for the pull request in Linear](images/how-it-works/auto-merge.webp)](images/how-it-works/auto-merge.webp)

[![The issue in Done](images/how-it-works/issue-done.webp)](images/how-it-works/issue-done.webp)

So a task has two ends. The factory's task ends when the pull request is ready for review; the issue ends when a
person merges it.

## What the cluster saw

The task was a `PlaybookRun`, each approval a `RunMessage`, and each job a `FactoryJob` with a pod of its own:

```console
$ kubectl -n factory get pbr 2ce6da29-a33d-4b13-912a-77eb0af66017
NAME                                   AGE   PLAYBOOK          REPO      COST         PHASE   STEP
2ce6da29-a33d-4b13-912a-77eb0af66017   51m   software-change   runtime   5.23129593   Done    report

$ kubectl -n factory get rmsg -l shibui-runtime.crichter.io/run=2ce6da29-a33d-4b13-912a-77eb0af66017
NAME                                   AGE   RUN                                    TYPE       PHASE
e0fd73f0-e0e8-4d1a-a118-eee1f5323e02   29m   2ce6da29-a33d-4b13-912a-77eb0af66017   approval   Accepted
ec5ffd36-5688-4746-816e-104b3982a8a8   48m   2ce6da29-a33d-4b13-912a-77eb0af66017   approval   Accepted

$ kubectl -n factory get fj -l shibui-runtime.crichter.io/run=2ce6da29-a33d-4b13-912a-77eb0af66017 \
    --sort-by=.metadata.creationTimestamp \
    -o custom-columns=NAME:.metadata.name,SESSION:.spec.job.session.mode,PHASE:.status.phase
NAME                                      SESSION   PHASE
9d074b44-d7df-4222-98ff-1fa4b90bf322-a1   new       Succeeded
10cb9f45-62f1-492c-aa89-a7f9b264389b-a1   new       Succeeded
a8d27aa5-968f-43e4-afe9-7ee4a98def52-a1   resume    Succeeded
b9c74c02-a4d8-468c-bbc6-2227ff34f9df-a1   new       Succeeded
9276a66c-d8e8-4175-89af-65acb5460c3f-a1   new       Succeeded
```

The five jobs are `shape`, `plan`, `implement`, `review` and `report`, in that order, and the `-a1` in each name is the
job's first attempt: none had to be retried. `implement` resumed the plan's session, and the review started a new one.

## Every decision has a reason

After each job, the router picked the next step from the playbook's rules and gave its reason. `srt show` prints them
in the task's timeline; four of them, shortened:

```console
$ srt show 2ce6da29
…
decision (call 1) at 10:03:11: ask_user -> question
  reason: Rule 4: the shape job 9d074b44 finished as ready with no open_questions, and the approval rule
  (before plan, after shape) names shape, so the user must approve the spec before plan starts. …
…
decision (call 1) at 10:34:01: start_job review -> job b9c74c02
  reason: Rule 6 (implement): the implement job a8d27aa5 finished with an mr_url (PR #86), no questions, and
  all checks exited 0, so start review. …
…
decision (call 1) at 10:36:00: start_job report -> job 9276a66c
  reason: Rule 8 (review loop): review job b9c74c02 finished with extraction "clean", all counts at 0, no
  findings and nothing suppressed, so the review found nothing and no fix is needed; start report. …
decision (call 1) at 10:36:31: complete
  reason: Rule 9 (Done): the report job 9276a66c finished with posted: true, so the task is complete. …
```

## The result

Once merged, the change was deployed, and the new option lists the task that built it:

```console
$ srt tasks --repo runtime --limit 3
2ce6da29  done       runtime      49m ago  $5.2313
67ea943c  done       runtime      12h ago  $2.3737
96cb9a88  done       runtime      12h ago  $10.4650
```

## The same without Linear

The same task starts from the command line, or with `kubectl apply` of a `PlaybookRun`
([Tasks and messages](concepts/runs.md#starting-a-task)), and the approvals arrive the same way:

```bash
srt submit runtime "<the task's text>" --playbook software-change
srt follow <task id>
srt approve <task id>
```

How such a text is written, and the Linear side in full: [Writing a task](guides/task.md) and
[Working from Linear](guides/linear.md).
