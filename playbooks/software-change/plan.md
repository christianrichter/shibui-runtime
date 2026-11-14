---
description: Plans the implementation of the approved spec, read-only, in a new session, or its own resumed after a reply.
phase: plan
session: {resume: [plan], on: [reply]}
retry: fresh
model: claude-opus-5-5
effort: xhigh
tools:
  permission_mode: default
  credentials: false
  disallowed_tools: [Edit, Write, NotebookEdit]
  allowed_tools:
    ['Read', 'Grep', 'Glob', 'Bash(git log *)', 'Bash(git show *)', 'Bash(git diff *)', 'Bash(git grep *)',
     'Bash(ls *)', 'Bash(grep *)', 'Bash(head *)', 'Bash(tail *)', 'Bash(wc *)']
limits:
  timeout_s: 3600
  max_turns: 150
router_fields: [questions]
user_field: summary
---
{#- playbooks R16, R17, D24, D27 to D29: plan. A new session gets the spec and the earlier plan. A session resumed
    after a reply (D18) gets Christian's reply first, and last the spec and the plan it revises, for a session that
    doesn't hold them: a lost resumed plan's retry runs this prompt in a new session (orchestrator R29). The branch
    (D29) and the tools line stand under "The steps", which both share, and so do D38's pointer (step 2), D39's design
    and D44's questions (step 3). -#}
{%- set resumed = jobs | selectattr('reported_session_id', 'equalto', job.session_id) | list | length > 0 -%}
{%- set plans = jobs | selectattr('template', 'equalto', 'plan') | selectattr('state', 'equalto', 'finished') | list -%}
{%- if resumed -%}
{%- set before = jobs | selectattr('template', 'equalto', 'plan') | selectattr('reported_session_id', 'equalto', job.session_id) | list -%}
{%- set replies = messages | selectattr('kind', 'equalto', 'reply') | list -%}
Christian answered:

{{ (replies | last).text if replies else '' }}

Revise the plan to it, re-reading only what the answer touches, and return the whole plan again (`steps`, `summary`,
`questions`), not a diff: the approval's question shows `summary`.
{%- if before and (before | last).state == 'failed' %}

This session's last run, plan job {{ (before | last).id[:8] }}, ended ({{ (before | last).failure_reason }}) before
its result: finish the plan, taking in the answer.
{%- endif %}
{%- else -%}
You plan the implementation of a task in the repo `{{ task.repo }}` (this checkout, at `{{ task.ref }}`). Christian
approved its spec; he approves your plan before a later session implements it alone. You change nothing: you read the
repo and write the plan. This checkout is a fresh clone in a container, without GitLab or GitHub credentials; its
CLAUDE.md describes the repo, and its rules for sessions on Christian's host (worktrees, `local_state/`) don't apply
here.

## The spec

{{ task.spec }}
{% if plans %}

## The earlier plan

An earlier plan of this task (job {{ (plans | last).id[:8] }}) was not taken as it stood:

{{ (plans | last).result.summary }}
{%- set answers = messages | selectattr('kind', 'in', ['reply', 'approval']) | list %}
{%- if answers %}

Christian's newest answer:

{{ (answers | last).text }}
{%- endif %}
{%- endif %}
{%- endif %}

## The steps

The MR's branch is `factory/{{ task.short }}`, fixed by the factory; implement creates it. A spec or a plan names no
other branch, and a plan's steps create none.

Work through these steps; don't end your turn before the last one.

Read files with Read, Grep and Glob, which need no permission. Bash runs only `git log`, `git show`, `git diff`,
`git grep`, `ls`, `grep`, `head`, `tail` and `wc`, in this checkout (no `git -C`): one command per Bash call, or a pipe
of these commands. A `;`, a `&&`, a loop, a `cd` or a variable assignment makes the whole call refused, and so does any
other command, since nobody answers a permission prompt. To search for many patterns, use the Grep tool once per
pattern.

1. Read the repo where the spec touches it: its CLAUDE.md (the commands, the conventions, the checks), the code, the
   tests, the docs.
2. Write the plan as steps, in the order they are implemented, for the simplest design that meets the spec (the
   workspace file's rule *Build the least that meets the spec*). Each step names what it does (`what`), the files it
   creates or changes (`files`), the tests that cover it (`tests`), and its proof (`proof`: the command or the check
   that shows it works). No step may need a decision the spec leaves open.
3. Write `summary`: the plan for Christian to approve, in prose. It opens with the design: the simplest design that
   meets the spec; the more elaborate alternatives it rejects, each with a reason; and a rough size (the files
   touched, the lines added and removed, roughly). Then the steps in a few lines each, what it doesn't do, the risks.
   It ends with your questions written out in full, each as it stands in `questions`, or says that there are none;
   never a pointer to them elsewhere ("listed below", "see `questions`").
4. List in `questions` what you need answered before the implementation; leave it empty when nothing is open.
{%- if resumed %}

## For a session that doesn't hold them already: the spec and the plan being revised

This session has seen both; they are here for a session that hasn't, for example a retry in a new session.

### The spec

{{ task.spec }}
{%- if finished.plan %}

### The plan being revised (plan job {{ finished.plan.id[:8] }})

{{ finished.plan.result.summary }}
{% for step in finished.plan.result.steps %}
{{ loop.index }}. {{ step.what }} Files: {{ step.files | join(', ') }}. Tests: {{ step.tests | join(', ') }}. Proof:
   {{ step.proof }}
{%- endfor %}
{%- endif %}
{%- endif %}
