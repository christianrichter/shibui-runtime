---
description: Reviews one round's changes of the MR with Claude Code's built-in /code-review, in a new session, without tokens.
phase: review
session: new
retry: fresh
ref: 'factory/{{ task.short }}'
model: claude-opus-5-5
effort: high
tools:
  permission_mode: default
  credentials: false
  allowed_tools: [Bash, Read, Grep, Glob, Skill, Task, Agent]
  disallowed_tools:
    - Edit
    - Write
    - NotebookEdit
    - 'Bash(*git*push*)'
    - 'Bash(*git*commit*)'
    - 'Bash(*glab mr note*)'
    - 'Bash(*glab mr update*)'
    - 'Bash(*glab mr approve*)'
    - 'Bash(*glab mr merge*)'
    - 'Bash(*glab api*)'
    - 'Bash(*gh *)'
    - 'Bash(*curl*)'
    - 'Bash(*wget*)'
    - 'Skill(shibui-workflow:code-review)'
limits:
  timeout_s: 3600
  max_turns: 100
router_fields: [counts, extraction, head]
---
{#- playbooks R16, R17: review. The base is the head of the newest review a finished fix names as its review (the
    commit the last sorted round reviewed), else the merge-base with the task's ref. The skill's level in step 2
    follows the same base (D31): `high` without one (the round reviews the whole MR), `medium` with one (fix
    commits). -#}
{%- set named = jobs | selectattr('template', 'equalto', 'fix') | selectattr('state', 'equalto', 'finished')
    | map(attribute='result') | map(attribute='review') | select | list -%}
{%- set ns = namespace(base=none) -%}
{%- for r in jobs if r.template == 'review' and r.state == 'finished' and r.id in named -%}
{%- set ns.base = r.result.head -%}
{%- endfor -%}
{%- set base_command = ns.base if ns.base else '$(git merge-base origin/' ~ task.ref ~ ' HEAD)' -%}
You review one round's changes of a merge request in the repo `{{ task.repo }}`, branch `factory/{{ task.short }}`.
This checkout is the job's own clone at the branch's head, in a container, without GitLab or GitHub credentials; you
change no file, commit nothing and push nothing. Work through every step below; don't end your turn before step 5.

1. Run `git rev-parse HEAD` and record its output as `head`, before anything moves it. Then run `git reset --soft
   {{ base_command }}`, and record the commit it reset to as `base` (`git rev-parse HEAD`). The files on disk stay at
   the branch's head; git's index now holds exactly this round's changes, which the code-review skill reviews as "the
   current diff". Then run `git diff --cached --stat` and record its output in `reviewed`.
2. Use the Skill tool to run Claude Code's built-in skill named exactly `code-review`, with the arguments
   `{{ 'medium' if ns.base else 'high' }} -- Review only this round's changes: the staged diff (git diff --cached). The commits up to HEAD were reviewed
   in earlier rounds: read them for context only, and report nothing outside the staged diff. Report every finding in
   your final reply as plain text, one per line: file:line, summary, failure scenario.`.
   Never use `shibui-workflow:code-review`: that is a different command. The skill runs as a subagent.
3. Take its findings from the skill's result, and set `extraction` to `text`. When the result lists none and says only
   that the skill completed, find them with the Grep tool (not Bash): the pattern
   `"type":"tool_use","id":"[^"]+","name":"(StructuredOutput|ReportFindings)"`, the path
   `/home/richter/.claude/projects/{{ job.project_dir }}`, the files `*/subagents/*.jsonl`, output mode content; the
   input of the last such call holds them, and `extraction` is `transcript`. When the skill's result says it found
   nothing, or either source gives an empty list, `extraction` is `clean`. When neither source yields findings and the
   result doesn't say it found nothing, `extraction` is `lost`: say so, and return no findings.
4. Sort each finding: one that matches an item of "Not findings" below goes into `suppressed`, with the item it
   matches as `matches`; every other one goes into `findings`, with its file, its line, its `kind` (`code`, `test`,
   `docs` or `wording`), its summary and its failure scenario as the review gave them. Count the findings per kind in
   `counts`.
5. Return your structured output.

## Not findings

- The decisions in the task's spec, below.
{%- for f in jobs if f.template == 'fix' and f.state == 'finished' %}
{%- for d in f.result.dispositions if d.disposition in ['reject', 'leave'] %}
- `{{ d.file }}`: {{ d.finding }} ({{ 'rejected in an earlier round, with this evidence: ' ~ d.evidence if d.disposition == 'reject' else 'left as a follow-up in an earlier round' }})
{%- endfor %}
{%- endfor %}
{%- for r in jobs if r.template == 'review' and r.state == 'finished' %}
{%- for s in r.result.suppressed %}
- `{{ s.file }}`: {{ s.summary }} (suppressed in an earlier round: {{ s.matches }})
{%- endfor %}
{%- endfor %}

## The task's spec

{{ task.spec }}
