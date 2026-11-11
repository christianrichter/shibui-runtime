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
  allowed_tools:
    - Read
    - 'Edit(local_state/**)'
    - 'Bash(glab mr note *)'
    - 'Bash(glab ci get *)'
    - 'Bash(gh pr comment *)'
    - 'Bash(gh pr view *)'
  disallowed_tools: [NotebookEdit]
limits:
  timeout_s: 600
  max_turns: 20
router_fields: [posted]
---
{#- playbooks R16, R17: report, rendered from the jobs; finished jobs give their results, failed ones their reason. The
    pipeline is read once, for the head of the newest finished implement or fix, without waiting; without one, not at
    all (D19). The note is written to a file in `local_state/` and posted from that file, not inside the command (D30).
    On GitHub (D32) the pipeline is the head's checks, read with `gh pr view`, and the note a `gh pr comment`; the
    GitLab text stands unchanged. D36: the counts line names the five kinds; a review result from before them, without
    `counts.precision`, renders 0. -#}
{%- set branch = 'factory/' ~ task.short -%}
{%- set github = task.forge == 'github' -%}
{%- set poster = 'gh pr comment' if github else 'glab mr note create' -%}
{%- set posting = (poster ~ ' ' ~ branch ~ ' --body-file local_state/factory-note.md') if github
    else (poster ~ ' ' ~ branch ~ ' < local_state/factory-note.md') -%}
{%- set cost = namespace(total=0) -%}
{%- for j in jobs %}{% set cost.total = cost.total + (j.cost_usd or 0) %}{% endfor -%}
{%- set commits = jobs | selectattr('template', 'in', ['implement', 'fix']) | selectattr('state', 'equalto', 'finished') | list -%}
{%- set head = (commits | last).result.head if commits else '' -%}
{%- if head -%}
Work through these steps; don't end your turn before the last one.

1. Read the pipeline of the MR's head, commit `{{ head }}`, once, with exactly this command: no second call, and no
   waiting for it.
{% if github %}
   ```
   gh pr view {{ branch }} --json headRefOid,statusCheckRollup
   ```

   Then set `pipeline`, and the text that replaces the token `FACTORY_PIPELINE` in the note below, by the first case
   that fits:
   - `headRefOid` is `{{ head }}` and `statusCheckRollup` is empty, or `headRefOid` is
     another commit: `pipeline` is `none`, and the text `none for commit {{ head[:12] }}`;
   - `headRefOid` is `{{ head }}`, with checks: `pipeline` is `failure` when any check
     failed, `success` when all passed, otherwise `pending`, and the text `<pipeline>, commit {{ head[:12] }}`;
   - any other error: `pipeline` is the error, and the text `not read: <the error's first line>`.

   What passed and what failed, for each entry of `statusCheckRollup`:
   - an entry with a `conclusion` (a check run) passed on `SUCCESS`, `NEUTRAL` or `SKIPPED`, and failed on `FAILURE`,
     `TIMED_OUT`, `CANCELLED`, `ACTION_REQUIRED` or `STARTUP_FAILURE`;
   - an entry with a `state` (a status context) passed on `SUCCESS`, and failed on `FAILURE` or `ERROR`;
   - anything else, a check run without a conclusion yet included, is pending.
{%- else %}
   ```
   glab ci get --branch {{ branch }} --output json
   ```

   Then set `pipeline`, and the text that replaces the token `FACTORY_PIPELINE` in the note below, by the first case
   that fits:
   - the JSON's `sha` is `{{ head }}`: `pipeline` is its `status`, and the text
     `<status>, pipeline <id>, commit {{ head[:12] }}`;
   - the command says no pipeline was found, or the JSON's `sha` is another commit: `pipeline` is `none`, and the text
     `none for commit {{ head[:12] }}`;
   - any other error: `pipeline` is the error, and the text `not read: <the error's first line>` (glab's `ERROR`
     heading left out).
{%- endif %}
2. Post the note below, unchanged but for that one token, as one note on the MR of the branch `{{ branch }}`. First,
   with that token replaced as step 1 says, write it with the Write tool to `local_state/factory-note.md` in this
   checkout, as one file holding the note and nothing else: from its line `## The factory's report` to its end,
   without "The note:" and the `---` line above it, which are this prompt's. The worker creates `local_state/` in
   every clone. Then post that file with exactly the one command below, with nothing added to it. Claude Code refuses
   a Bash command it can't parse, and a note inside the command fails that check once it is long.
   Don't change the MR otherwise, and post nothing else. Set `posted` to whether `{{ poster }}` succeeded,
   `note` to the text you posted (or, when it failed, the note and the command's error), and `pipeline` as step 1
   says. This is the last step: the command and the note below are its own.
{%- else -%}
Post the note below, unchanged, as one note on the MR of the branch `{{ branch }}`. First write it with the Write tool
to `local_state/factory-note.md` in this checkout, as one file holding the note and nothing else: from its line
`## The factory's report` to its end, without "The note:" and the `---` line above it, which are this prompt's. The
worker creates `local_state/` in every clone. Then post that file with exactly the one command below, with nothing
added to it. Claude Code refuses a Bash command it can't parse, and a note inside the command fails that check once
it is long.
{%- endif %}

```
{{ posting }}
```
{%- if not head %}

Don't change the MR otherwise, and post nothing else. Set `posted` to whether `{{ poster }}` succeeded, and
`note` to the text you posted (or, when it failed, the note and the command's error). Set `pipeline` to `none`, and run
no other command: no implement or fix job reported a head, so there is no pipeline to read.
{%- endif %}

The note:

---

## The factory's report

Task `{{ task.short }}`, branch `{{ branch }}`. Jobs: {{ jobs | length }}, ${{ '%.2f' | format(cost.total) }} in all (the router's calls not included).
{%- if head %}

Pipeline: FACTORY_PIPELINE
{%- else %}

Pipeline: not read, since no implement or fix job reported a head.
{%- endif %}
{%- set round = namespace(n=0) %}
{%- for r in jobs if r.template == 'review' %}
{%- set round.n = round.n + 1 %}

### Round {{ round.n }}: review `{{ r.id[:8] }}`, {{ r.state }}{{ ', $%.2f' | format(r.cost_usd) if r.cost_usd is not none else '' }}, session `{{ r.reported_session_id or 'none' }}`
{% if r.state == 'finished' %}
Reviewed `{{ r.result.base[:12] }}..{{ r.result.head[:12] }}` (extraction `{{ r.result.extraction }}`):
{{ r.result.counts.code }} code, {{ r.result.counts.test }} test, {{ r.result.counts.docs }} docs, {{ r.result.counts.precision | default(0) }} precision, {{ r.result.counts.wording }} wording; {{ r.result.suppressed | length }} suppressed as "Not findings".
{%- set found = r.result.counts.code + r.result.counts.test + r.result.counts.docs + (r.result.counts.precision | default(0)) + r.result.counts.wording %}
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

### Commits
{% for j in commits %}
- {{ j.template }} `{{ j.id[:8] }}`: {{ (j.result.commit if j.template == 'fix' else j.result.head)[:12] or 'none' }}
{%- endfor %}
