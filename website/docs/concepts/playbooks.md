# Playbooks and templates

A playbook is a kind of work, written as a folder of text: which jobs exist, in which order they run, what they may
cost, and which approvals they need. The orchestrator's code names no playbook, so a new kind of work is a new folder,
not new code.

## A playbook

A playbook's folder holds `playbook.md` and, for each of its templates, a prompt and a result schema.

`playbook.md` has two parts:

- **Front matter, which code enforces:** the templates, the one a task starts with, the limits on jobs and cost, and
  the approvals.
- **Prose, which the router follows:** the rules for what comes next after each event, when to ask a person, and when
  the task is done.

```yaml
---
first: shape
templates: [shape, plan, implement, review, fix, research, ask, report]
limits:
  max_jobs: …
  max_cost_usd: …
  per_template: {review: …, fix: …, …}
approvals:
  - {before: plan, after: shape}
  - {before: implement, after: plan}
  - {before: fix, after: plan}
---
# software-change

A change to one repo, from the task's spec to a merge request (MR) for the user, through a review loop.
…
```

The limits count per stint: each reply to a task starts a new stint with fresh limits, and an approval doesn't. When a
limit is reached, the task stops and asks.

## Templates

A template is one kind of job, such as `shape`, `plan` or `review`. Its front matter sets:

- the model and the effort;
- the tools: which are allowed and which denied, and whether the job gets the forge's credentials;
- the session: a new one, the continuation of an earlier template's, or a fork of an earlier job's
  ([Jobs](jobs.md#sessions));
- what happens to a job that was lost: no retry, a fresh one, or one that resumes its session;
- the time and turn limits;
- which fields of the result the router sees.

The rest of the file is the prompt, rendered with what the task needs from earlier jobs. Beside it,
`<template>.schema.json` is the shape of the job's result, which Claude Code returns as structured output.

## The router and the guards

After each event (a job ended, a person replied, approved or rejected), the router, a small model, reads the
playbook's prose, the event and the task's history, and picks one action:

- `start_job`: a job of one of the playbook's templates, with notes for it;
- `ask_user`: a question for a person, and the task waits;
- `complete`: the task is done;
- `fail`: the task has failed.

Guards in code check every pick before it is carried out. The router picks the next step, and the code decides what
that step may be: it can't skip a gate, change a template's model, tools or session, or go past a limit. A pick that
breaks a guard is refused, and when the picks keep breaking them, the task stops and asks a person.

Each decision is recorded with its trigger, the action, the reason and the guards' verdict. `srt show` prints them in
the task's timeline, and `srt replay` makes a past task's decisions again with changed playbooks, to show how the
router would decide now.

## Gates

An approval in the front matter is a gate: a job of the `before` template starts only after a person approved the
newest job of the `after` template. In `software-change`, `plan` waits for an approved spec, and `implement` and `fix`
wait for an approved plan. A rejection with a reason runs the earlier step again.

## The built-in playbooks

| Playbook | What it does | Gates |
|---|---|---|
| `question` | The default: a read-only answer from the repo; each reply asks a follow-up in the same session | None |
| `job` | A task that brings its own job template, with any of a template's fields | None |
| `software-change` | A spec, a plan, the code on its own branch, a merge request, review and fix rounds, and a report on the merge request | The spec and the plan |
| `small-change` | For a task whose text already says exactly what to change: the code and its merge request, a review, at most one fix, a review of that fix, and the report | None: the review of the merge request is the gate |

## A workspace's own playbooks

A deployment adds its own playbooks as `Playbook` resources:

```bash
srt playbook render playbooks/<name> | kubectl -n factory apply --server-side -f -
kubectl -n factory get pb
```

The orchestrator checks each playbook when it is applied and records a valid version, which decides from each task's
next decision on, without a restart. A broken version shows `Ready` false, and the version before it stays in use.
Each task and each job records the version it ran with. A built-in playbook is changed by copying it under a new name.

The front matter's keys, what a prompt can use, and how a playbook is tried on past tasks:
[Writing a playbook](../guides/playbook.md).
