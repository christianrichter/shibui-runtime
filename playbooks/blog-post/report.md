---
description: Posts one comment on the pull request (the idea, the rounds, the costs), then marks the pull request ready when the router says the run is done and the final checks passed, or keeps it a draft.
phase: report
session: new
retry: fresh
ref: 'factory/{{ task.short }}'
model: claude-haiku-5-5
effort: low
tools:
  permission_mode: default
  allowed_tools:
    - Read
    - 'Edit(local_state/**)'
    - 'Bash(gh pr comment *)'
    - 'Bash(gh pr edit *)'
    - 'Bash(gh pr view *)'
  disallowed_tools: [NotebookEdit]
limits:
  timeout_s: 600
  max_turns: 20
params:
  type: object
  properties:
    ready:
      type: boolean
      description: true after the review loop's stop and after park; false when the task stopped (a failed job, a failing check, a limit).
    reason:
      type: string
      description: Why the task stopped, for the comment; given when ready is false.
  required: [ready]
  additionalProperties: false
  if: {properties: {ready: {const: false}}}
  then: {required: [reason]}
router_fields: [posted, ready]
---
{#- blog-post R2 to R4, D9, D10, D13, D15, D17: report, rendered from the jobs; finished jobs give their results,
    failed ones their reason. The comment goes out from a file (playbooks D30). The pull request is marked ready only
    when the router says so (`params.ready`) and the final checks of the newest finished fix, or without one of the
    draft, passed; a park's pull request has none. Otherwise the title gets its `Draft: ` prefix back. -#}
{#- D10: the switch. Off: Christian merges. The runtime MR that adds the CronJob turns it on; then the label goes on
    before the title loses its prefix, in a command of its own, so that resume-template's CI merges on the title's
    `edited` event only. -#}
{%- set publish = false -%}
{%- set branch = 'factory/' ~ task.short -%}
{%- set research = finished.research.result if finished.research else none -%}
{%- set draft = finished.draft.result if finished.draft else none -%}
{%- set parked = finished.park is not none -%}
{%- set why_parked = draft.park if draft and draft.park else (research.reason if research else '') -%}
{%- set t = namespace(title='') -%}
{%- for j in jobs if j.template in ['draft', 'fix', 'park'] and j.state == 'finished' and j.result.mr_title -%}
{%- set t.title = j.result.mr_title -%}
{%- endfor -%}
{%- set bare = t.title[7:] if t.title.startswith('Draft: ') else t.title -%}
{%- set quoted = bare | replace("'", "'\\''") -%}
{%- set fixes = jobs | selectattr('template', 'equalto', 'fix') | selectattr('state', 'equalto', 'finished') | list -%}
{%- set final = (fixes | last).result.checks if fixes else (draft.checks if draft else []) -%}
{%- set passed = (final | length > 0) and (final | rejectattr('exit_code', 'equalto', 0) | list | length == 0) -%}
{%- set ready = params.ready and (parked or passed) -%}
{%- set cost = namespace(total=0) -%}
{%- for j in jobs %}{% set cost.total = cost.total + (j.cost_usd or 0) %}{% endfor -%}
Work through these steps; don't end your turn before the last one.

1. Write the comment below with the Write tool to `local_state/factory-note.md` in this checkout, as one file holding
   the comment and nothing else: from its line `## The factory's report` to its end, without "The comment:" and the
   `---` line above it, which are this prompt's.
2. Post it on the pull request of the branch `{{ branch }}` with exactly this command, nothing added:

```
gh pr comment {{ branch }} --body-file local_state/factory-note.md
```

   Set `posted` to whether it succeeded, and `note` to the text you posted (or, when it failed, the comment and the
   command's error).
{%- if ready %}
3. When the comment posted, mark the pull request ready.
{%- if publish %} First add the label, with exactly this command, and set `labeled` to whether it
   succeeded:

```
gh pr edit {{ branch }} --add-label auto-publish
```

   Only when it succeeded, remove the title's `Draft: ` prefix with exactly the command below; when it failed, run
   nothing more: the pull request stays a draft, and `ready` is false.
{%- else %} Remove the title's `Draft: ` prefix with exactly the command below, and set `labeled`
   to false.
{%- endif %} Set `ready` to whether it succeeded.

```
gh pr edit {{ branch }} --title '{{ quoted }}'
```

   When the comment didn't post, keep the pull request a draft instead, with exactly this command, and set `ready`
   and `labeled` to false:

```
gh pr edit {{ branch }} --title 'Draft: {{ quoted }}'
```
{%- else %}
3. Keep the pull request a draft, whether or not the comment posted: set its title with exactly this command.

```
gh pr edit {{ branch }} --title 'Draft: {{ quoted }}'
```

   Set `ready` and `labeled` to false.
{%- endif %}
4. Run no other command. Return the result: `posted`, `ready`, `labeled` and `note`.

The comment:

---

## The factory's report

Task `{{ task.short }}`, branch `{{ branch }}`. Jobs: {{ jobs | length }}, ${{ '%.2f' | format(cost.total) }} in all (the router's calls not included). To steer it, reply with `srt reply {{ task.short }} "…"`.
{%- if not params.ready %}

**Stopped:** {{ params.reason }}. The pull request stays a draft.
{%- elif not ready %}

**Stopped:** the final checks of the newest fix, or of the draft without one, didn't pass{{ ': ' ~ (final | map(attribute='command') | join(', ')) if final else ' (none ran)' }}. The pull request stays a draft.
{%- endif %}

Research: verdict `{{ research.verdict if research else 'none reported' }}`{{ ', idea "' ~ research.idea ~ '", evidence `' ~ research.evidence ~ '`' if research and research.idea else '' }}.
{%- if parked %}

Parked: the idea "{{ research.idea if research else '' }}" doesn't clear the bar: {{ why_parked }}
{%- elif draft %}

The post: `{{ draft.post }}`, {{ draft.words }} words.
{%- endif %}
{%- set round = namespace(n=0) %}
{%- for r in jobs if r.template == 'review' %}
{%- set round.n = round.n + 1 %}

### Round {{ round.n }}: review `{{ r.id[:8] }}`, {{ r.state }}{{ ', $%.2f' | format(r.cost_usd) if r.cost_usd is not none else '' }}
{% if r.state == 'finished' %}
{{ r.result.counts.fact }} fact, {{ r.result.counts.sensitive }} sensitive, {{ r.result.counts.rule }} rule, {{ r.result.counts.wording }} wording; cold read: {{ 'yes' if r.result.cold_read else 'no' }}.
{%- set sorted = jobs | selectattr('template', 'equalto', 'fix') | selectattr('state', 'equalto', 'finished') | selectattr('result.review', 'equalto', r.id) | list %}
{%- if not r.result.findings %}

Nothing to sort.
{%- elif sorted %}
{%- set f = sorted | last %}

Fix `{{ f.id[:8] }}`{{ ', $%.2f' | format(f.cost_usd) if f.cost_usd is not none else '' }}, outcome `{{ f.result.outcome }}`, commit `{{ f.result.commit[:12] if f.result.commit else 'none' }}`:
{%- for kind, title in [('fix', 'Fixed'), ('reject', 'Rejected'), ('leave', 'Left')] %}
{%- set listed = f.result.dispositions | selectattr('disposition', 'equalto', kind) | list %}
{%- if listed %}
- {{ title }}:
{%- for d in listed %}
  - `{{ d.file }}` ({{ d.kind }}): {{ d.finding }}{{ ' (' ~ d.evidence ~ ')' if kind != 'fix' else '' }}
{%- endfor %}
{%- endif %}
{%- endfor %}
{%- else %}

No fix sorted this round's findings: they are open.
{%- endif %}
{%- elif r.state == 'lost' %}
This review's job was lost: its worker stopped answering, and it reported nothing.
{%- else %}
This review failed ({{ r.failure_reason }}){{ ': ' ~ r.failure_detail[:300] if r.failure_detail else '.' }}
{%- endif %}
{%- endfor %}

### Every job

| Job | Template | State | Cost |
|---|---|---|---|
{%- for j in jobs %}
| `{{ j.id[:8] }}` | {{ j.template }} | {{ j.state }}{{ ' (' ~ j.failure_reason ~ ')' if j.failure_reason else '' }} | {{ '$%.2f' | format(j.cost_usd) if j.cost_usd is not none else '' }} |
{%- endfor %}
{%- if draft and draft.linkedin and not parked %}

### To share it

A draft for Christian to rewrite:

{{ draft.linkedin }}
{%- endif %}
