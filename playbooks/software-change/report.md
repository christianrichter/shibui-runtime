---
description: Posts one note on the MR with what each review round found and did, the commits, the costs and the sessions.
phase: report
session: new
retry: fresh
ref: 'factory/{{ task.short }}'
model: claude-haiku-5-5
effort: low
tools:
  permission_mode: default
  allowed_tools: [Read, 'Bash(glab mr note *)']
  disallowed_tools: [Edit, Write, NotebookEdit]
limits:
  timeout_s: 600
  max_turns: 20
router_fields: [posted]
---
{#- playbooks R16, R17: report, rendered from the jobs; finished jobs give their results, failed ones their reason. -#}
{%- set branch = 'factory/' ~ task.short -%}
{%- set cost = namespace(total=0) -%}
{%- for j in jobs %}{% set cost.total = cost.total + (j.cost_usd or 0) %}{% endfor -%}
Post the note below, unchanged, as one note on the MR of the branch `{{ branch }}`, with exactly one command, the
note between the two `FACTORY_NOTE` lines:

```
glab mr note {{ branch }} --message "$(cat <<'FACTORY_NOTE'
<the note, every line as it stands below>
FACTORY_NOTE
)"
```

Don't change the MR otherwise, and post nothing else. Set `posted` to whether the command succeeded, and `note` to the
text you posted (or, when it failed, the note and the command's error).

The note:

---

## The factory's report

Task `{{ task.short }}`, branch `{{ branch }}`. Jobs: {{ jobs | length }}, ${{ '%.2f' | format(cost.total) }} in all (the router's calls not included).
{%- set round = namespace(n=0) %}
{%- for r in jobs if r.template == 'review' %}
{%- set round.n = round.n + 1 %}

### Round {{ round.n }}: review `{{ r.id[:8] }}`, {{ r.state }}{{ ', $%.2f' | format(r.cost_usd) if r.cost_usd is not none else '' }}, session `{{ r.reported_session_id or 'none' }}`
{% if r.state == 'finished' %}
Reviewed `{{ r.result.base[:12] }}..{{ r.result.head[:12] }}` (extraction `{{ r.result.extraction }}`):
{{ r.result.counts.code }} code, {{ r.result.counts.test }} test, {{ r.result.counts.docs }} docs, {{ r.result.counts.wording }} wording; {{ r.result.suppressed | length }} suppressed as "Not findings".
{%- set found = r.result.counts.code + r.result.counts.test + r.result.counts.docs + r.result.counts.wording %}
{%- set fixes = jobs | selectattr('template', 'equalto', 'fix') | selectattr('state', 'equalto', 'finished') | selectattr('result.review', 'equalto', r.id) | list %}
{%- if r.result.extraction == 'lost' %}

The skill's findings reached neither this review's result nor its transcript: what it found is unknown.
{%- elif not found %}

Nothing to sort: the review found nothing outside "Not findings".
{%- elif fixes %}
{%- set f = fixes | last %}

Fix `{{ f.id[:8] }}`{{ ', $%.2f' | format(f.cost_usd) if f.cost_usd is not none else '' }}, session `{{ f.reported_session_id or 'none' }}`, outcome `{{ f.result.outcome }}`, commit `{{ f.result.commit[:12] if f.result.commit else 'none' }}`:
{%- for kind, title in [('fix', 'Fixed'), ('reject', 'Rejected'), ('leave', 'Left as follow-ups'), ('ask', 'Open, asked')] %}
{%- set listed = f.result.dispositions | selectattr('disposition', 'equalto', kind) | list %}
{%- if listed %}
- {{ title }}:
{%- for d in listed %}
  - `{{ d.file }}`: {{ d.finding }}{{ ' (' ~ d.evidence ~ ')' if kind != 'fix' else '' }}
{%- endfor %}
{%- endif %}
{%- endfor %}
{%- else %}

No fix sorted this round's findings: they are open.
{%- endif %}
{%- elif r.state == 'lost' %}
This review's job was lost: its worker stopped answering, and it reported nothing.
{%- else %}
This review failed ({{ r.failure_reason }}): {{ (r.failure_detail or '')[:300] }}
{%- endif %}
{%- endfor %}

### Every job

| Job | Template | State | Cost | Session |
|---|---|---|---|---|
{%- for j in jobs %}
| `{{ j.id[:8] }}` | {{ j.template }} | {{ j.state }}{{ ' (' ~ j.failure_reason ~ ')' if j.failure_reason else '' }} | {{ '$%.2f' | format(j.cost_usd) if j.cost_usd is not none else '' }} | `{{ j.reported_session_id or 'none' }}` |
{%- endfor %}
{%- set commits = jobs | selectattr('template', 'in', ['implement', 'fix']) | selectattr('state', 'equalto', 'finished') | list %}

### Commits
{% for j in commits %}
- {{ j.template }} `{{ j.id[:8] }}`: {{ (j.result.commit if j.template == 'fix' else j.result.head)[:12] or 'none' }}
{%- endfor %}
