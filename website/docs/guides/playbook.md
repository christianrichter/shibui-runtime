# Writing a playbook

A playbook is a kind of work, written as a folder of text. It has two readers. The orchestrator's code reads the front
matter and enforces it: which jobs exist, which one starts, the limits and the approvals. The router reads the prose
and follows it: which job comes next, when to ask a person, and when the task is done. A deployment adds its own
playbooks beside the built-in ones, without changing the factory's code.

## The folder

A playbook's folder is named like the playbook, in lower-case letters, digits and dashes, and holds:

- `playbook.md`: the playbook's front matter and its prose;
- for each template, `<template>.md`, the template's front matter and its prompt, and `<template>.schema.json`, the
  JSON Schema of the job's result.

Any other file refuses the playbook; a file whose name starts with a dot is left out. The repository's example,
`examples/playbooks/summarize/`, has one template, `summary`:

```markdown title="playbook.md"
---
first: summary
templates: [summary]
limits:
  max_jobs: 3
  max_cost_usd: 2
---
# summarize

An example workspace's own playbook: one read-only job summarizes the repo in a few lines.

- After a `summary` job finished: `complete`, with its summary as the reason.
- After a failed or lost job: `fail`, with its failure reason and detail as the reason.
- Anything else (a reply, an approval): `ask_user` what the user wants.
```

```markdown title="summary.md"
---
description: Summarizes the repo in a few lines, read-only.
phase: summary
session: new
retry: fresh
effort: low
tools:
  disallowed_tools: [Edit, Write, NotebookEdit]
limits:
  timeout_s: 900
  max_turns: 30
router_fields: [summary]
---
Read the README and the top-level layout of {{ task.repo }}, then return a `summary` of what the repo does, in at most
five lines.
```

```json title="summary.schema.json"
{
  "type": "object",
  "properties": {"summary": {"type": "string", "description": "What the repo does, in at most five lines."}},
  "required": ["summary"],
  "additionalProperties": false
}
```

## How the orchestrator uses it

**When it is applied,** the orchestrator loads the files and checks all of them before it uses any: each front matter
against the keys below, the templates that `first`, `approvals`, the limits and the sessions name, each schema as a JSON
Schema of an object, the fields that `router_fields` and the other field keys name against that schema, and each
prompt as a Jinja2 template. A valid playbook is recorded as a new version; a broken one changes nothing.

**After each event,** a finished, failed or lost job, a reply, an approval or a rejection, the router gets:

- the playbook's prose, and each template with its `description`, its `params` and its session;
- the limits, the approvals, and what is left of each limit in the current stint;
- the task, the history of its jobs, its messages and the earlier decisions. Of a job's result the router sees the
  `router_fields`, and the newest job's whole result;
- the event that triggered the decision.

It answers with one action: `start_job` with a template, its `params` and notes; `ask_user` with a question;
`complete`; or `fail`.

**Before anything happens,** guards in code check the pick, in order: the template is one of `templates`; its `params`
match the template's `params` schema; a fork names an ended job with a session; the stint's limits leave room for it;
every approval the template needs is given; and the job renders. Completing a task also passes the merge-request guard
over the result's `mr_fields`. A pick that breaks a guard is refused with the reason, and the router decides again
knowing it; when its picks keep breaking the guards, the task stops and asks a person.

**To start the job,** the orchestrator renders the template's prompt and `ref`, picks the session (new, resumed or
forked), and writes the job's spec: its model, effort, tools and limits from the front matter, the result schema, and
the job's part of the workspace. The job returns its result in that schema.

**After the job,** the task's phase becomes the template's `phase`, and its result serves the keys that name fields:
the router sees its `router_fields`, a question shows its `user_field`, and its `spec_field` becomes the task's spec. A
job that ended without an outcome is retried as `retry` says.

## The front matter

### `playbook.md`

| Key | Required | What it does |
|---|---|---|
| `first` | Yes | The template a new task starts with |
| `templates` | Yes | The templates the router may start, each named once |
| `limits` | No | Per stint: `max_jobs` (jobs in all), `max_cost_usd` (the cost, the router's calls included) and `per_template` (the jobs of one template). Each reply to a task starts a new stint |
| `approvals` | No | A list of `{before, after}`: a job of `before` starts only once a person approved the newest job of `after` |
| `task_template` | No | `true` for a playbook whose task brings its own job template, as the built-in `job` does |

### `<template>.md`

| Key | Required | What it does |
|---|---|---|
| `description` | Yes | One line, which the router reads |
| `phase` | Yes | The task's phase while this template's job is the newest |
| `session` | Yes | `new`; `{resume: [<template>, …]}`, the newest session of those templates; or `{fork: chosen}`, a branch of an ended job's session that the router names |
| `retry` | Yes | What happens to a lost job: `none`, `fresh` (a new session) or `resume` |
| `limits` | Yes | `timeout_s`, required, and optionally `max_turns` and `max_budget_usd` |
| `ref` | No | The ref the job starts from, a Jinja2 template like the prompt; the task's ref by default |
| `model`, `effort` | No | The job's model and effort; the image's defaults without them |
| `tools` | No | `permission_mode`, `allowed_tools` and `disallowed_tools`; `mcp_servers`, from the workspace's catalog; `credentials: false` for a job without the forge's tokens and the deployment's other credentials |
| `params` | No | The JSON Schema of what the router fills in when it starts this template |
| `router_fields` | No | The result's fields the router keeps seeing once a later job exists |
| `user_field` | No | The result's field shown as it is with the question, when the task waits after this job |
| `mr_fields` | No | The result's fields the merge-request guard checks |
| `spec_field` | No | The result's field that becomes the task's spec |

**No other key is taken.** An unknown key, a misspelt one among them, or a value of the wrong type refuses the whole
playbook, with the file and the key in the reason, so a typo can't silently do nothing. YAML comments are fine. A note
for people belongs in a comment; a note for the router belongs in the prose or in a template's `description`.

The full rules for each key:
[the playbooks' spec](https://github.com/christianrichter/shibui-runtime/blob/master/docs/specs/playbooks.md).

## What a prompt can use

A prompt and a `ref` are Jinja2 templates, rendered in a sandbox with:

| Name | What it holds |
|---|---|
| `task` | `id`, `short` (its first eight characters), `repo`, `ref`, `playbook`, `spec`, `phase`, `forge` (GitHub or GitLab) and `linear_issue` |
| `messages` | The task's messages, oldest first: each one's `kind`, `text`, `source`, `approved` and the job it approves |
| `jobs` | The task's jobs, oldest first: each one's `template`, `state`, `attempt`, `result`, failure, sessions and cost |
| `finished` | The newest finished job of each template, by the template's name |
| `job` | This job's `id`, its `session_id`, whether it `resumed` a session, and its `project_dir` |
| `params` | What the router filled in for this job, as the template's `params` schema describes it |

Values go in as they are: a message's text is never rendered as a template itself.

## Applying and trying it

A deployment keeps its playbooks in `playbooks/<name>/`, beside its workspaces. `srt conf check` checks the folder as
the factory reads it, and `srt playbook render` turns a playbook's folder into a `Playbook` resource:

```bash
srt conf check conf/
srt playbook render conf/playbooks/summarize | kubectl -n factory apply --server-side -f -
kubectl -n factory get pb
```

`kubectl get pb` shows whether each playbook is `Ready` and the version in use. A valid version decides from each
task's next decision on, without a restart; a broken one shows `Ready` false with the reason, and the version before it
stays in use. Each task and each job records the version it ran with.

A playbook's prose can be tried on past tasks before it is applied: `srt replay` makes their decisions again with the
playbooks of a folder, and shows where the router would now decide differently. It calls the router again, so it costs
a little:

```bash
srt replay <task id> --playbooks conf/playbooks
```

The built-in playbooks are `Playbook` resources too, which the Helm chart installs. A `Playbook` with a built-in's name
takes its place like any other version, but since the chart manages the built-in ones, a deployment changes a built-in
playbook by copying it under a new name.
