---
description: Marks the MR ready, unless the newest implement or fix failed or its final checks did, and posts one note on the MR with what each review round found and did, the commits, the costs and the sessions.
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
    - 'Bash(glab mr update * --ready)'
    - 'Bash(gh pr ready *)'
  disallowed_tools: [NotebookEdit]
limits:
  timeout_s: 600
  max_turns: 20
router_fields: [posted]
---
{#- playbooks R21, R22, D12, D19, D30, D32, D36, D47, D52, D54, D62, D63: small-change's report, rendered from the
    jobs. D63: a finished round with findings that no finished fix names lists each finding, its file, its kind and its
    summary, as open. The rest as software-change's report: finished jobs give
    their results, failed ones their reason. The pipeline is read once, for the head of the newest finished implement
    or fix, without waiting; without one, not at all (D19). The note is written to a file in `local_state/` and posted
    from that file, not inside the command (D30). On GitHub (D32) the pipeline is the head's checks, read with `gh pr
    view`, and the note a `gh pr comment`. D36: the counts line names the five kinds; a review result from before them,
    without `counts.precision`, renders 0. D52: a finished round's `suppressed` entries follow its counts line. D54:
    the note's `MR:` line, the first case that fits; only in the last does a step mark the MR ready. linear D29: the
    result's `ready`, true only when the ready command ran and succeeded, which the Linear adapter reads. D62: after
    the `MR:` line, the `proposals` of every finished implement, one line each, the tokens escaped; none, no section.
    D64: every other text a job wrote that the note shows goes through `oneline` too. -#}
{%- set branch = 'factory/' ~ task.short -%}
{%- set github = task.forge == 'github' -%}
{%- set poster = 'gh pr comment' if github else 'glab mr note create' -%}
{%- set posting = (poster ~ ' ' ~ branch ~ ' --body-file local_state/factory-note.md') if github
    else (poster ~ ' ' ~ branch ~ ' < local_state/factory-note.md') -%}
{%- set marking = ('gh pr ready ' ~ branch) if github else ('glab mr update ' ~ branch ~ ' --ready') -%}
{%- set cost = namespace(total=0) -%}
{%- for j in jobs %}{% set cost.total = cost.total + (j.cost_usd or 0) %}{% endfor -%}
{%- set made = jobs | selectattr('template', 'in', ['implement', 'fix']) | list -%}
{%- set commits = made | selectattr('state', 'equalto', 'finished') | list -%}
{%- set head = (commits | last).result.head if commits else '' -%}
{%- set newest = (made | last) if made else none -%}
{%- set failing = (commits | last).result.checks | rejectattr('exit_code', 'equalto', 0) | list if commits else [] -%}
{%- set suggested = commits | selectattr('template', 'equalto', 'implement')
    | map(attribute='result.proposals', default=[]) | sum(start=[]) -%}
{%- macro oneline(text) %}{{ text.split() | join(' ') | replace('FACTORY_PIPELINE', 'FACTORY\\_PIPELINE') | replace('FACTORY_MR', 'FACTORY\\_MR') }}{% endmacro -%}
{%- set ready = false -%}
{%- if newest and newest.state != 'finished' -%}
{%- set mr = 'not marked ready: ' ~ newest.template ~ ' ' ~ newest.id[:8] ~ ' ' ~ newest.state -%}
{%- elif not head -%}
{%- set mr = 'not marked ready: no implement or fix job reported a head' -%}
{%- elif failing -%}
{%- set checked = namespace(commands=[]) -%}
{%- for c in failing %}{% set checked.commands = checked.commands + [oneline(c.command)] %}{% endfor -%}
{%- set mr = 'not marked ready: the final checks of ' ~ newest.template ~ ' ' ~ newest.id[:8] ~ ' failed: `'
    ~ (checked.commands | join('`, `')) ~ '`' -%}
{%- else -%}
{%- set mr, ready = 'FACTORY_MR', true -%}
{%- endif -%}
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
{%- if ready %}
2. Mark the MR ready with exactly this command, once, with nothing added to it:

```
{{ marking }}
```

   Then set the text that replaces the token `FACTORY_MR` in the note below: `marked ready` when it succeeded;
   when it failed, `not marked ready: the ready command failed: <the error's first line>`, and the MR stays a draft.
{%- endif %}
{{ 3 if ready else 2 }}. Post the note below, unchanged but for {{ 'its tokens' if ready else 'that one token' }}, as
   one note on the MR of the branch `{{ branch }}`. First, with {{ 'them replaced as steps 1 and 2 say' if ready
   else 'that token replaced as step 1 says' }}, write it with the Write tool to `local_state/factory-note.md` in this
   checkout, as one file holding the note and nothing else: from its line `## The factory's report` to its end,
   without "The note:" and the `---` line above it, which are this prompt's. Then post that file with exactly the one
   command below, with nothing added to it.
   Don't change the MR {{ 'beyond step 2' if ready else 'otherwise' }}, and post nothing else. Set `posted` to whether
   `{{ poster }}` succeeded, `note` to the text you posted (or, when it failed, the note and the command's error),
   `pipeline` as step 1 says, and `ready` to {{ 'whether the ready command of step 2 succeeded' if ready else 'false' }}.
   This is the last step: the command and the note below are its own.
{%- else -%}
Post the note below, unchanged, as one note on the MR of the branch `{{ branch }}`. First write it with the Write tool
to `local_state/factory-note.md` in this checkout, as one file holding the note and nothing else: from its line
`## The factory's report` to its end, without "The note:" and the `---` line above it, which are this prompt's. Then
post that file with exactly the one command below, with nothing added to it.
{%- endif %}

```
{{ posting }}
```
{%- if not head %}

Don't change the MR otherwise, and post nothing else. Set `posted` to whether `{{ poster }}` succeeded, and
`note` to the text you posted (or, when it failed, the note and the command's error). Set `pipeline` to `none` and
`ready` to false, and run no other command: no implement or fix job reported a head, so there is no pipeline to read.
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

MR: {{ mr }}
{%- if suggested %}

### Suggestions
{% for p in suggested %}
- {{ oneline(p.proposal) }} (reason: {{ oneline(p.reason) }})
{%- endfor %}
{%- endif %}
{%- set round = namespace(n=0) %}
{%- for r in jobs if r.template == 'review' %}
{%- set round.n = round.n + 1 %}

### Round {{ round.n }}: review `{{ r.id[:8] }}`, {{ r.state }}{{ ', $%.2f' | format(r.cost_usd) if r.cost_usd is not none else '' }}, session `{{ r.reported_session_id or 'none' }}`
{% if r.state == 'finished' %}
Reviewed `{{ r.result.base[:12] }}..{{ r.result.head[:12] }}` (extraction `{{ r.result.extraction }}`):
{{ r.result.counts.code }} code, {{ r.result.counts.test }} test, {{ r.result.counts.docs }} docs, {{ r.result.counts.precision | default(0) }} precision, {{ r.result.counts.wording }} wording; {{ r.result.suppressed | length }} suppressed as "Not findings".
{%- if r.result.suppressed %}

Set aside as "Not findings":
{%- for s in r.result.suppressed %}
- `{{ oneline(s.file) }}`: {{ oneline(s.summary) }} (matches {{ oneline(s.matches) }})
{%- endfor %}
{%- endif %}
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
  - `{{ oneline(d.file) }}`: {{ oneline(d.finding) }}{{ ' (' ~ oneline(d.evidence) ~ ')' if kind != 'fix' else '' }}
{%- endfor %}
{%- endif %}
{%- endfor %}
{%- else %}

No fix sorted this round's findings, so they are open: no job fixes them by itself, and a reply does.
{%- for f in r.result.findings %}
- `{{ oneline(f.file) }}` ({{ f.kind }}): {{ oneline(f.summary) }}
{%- endfor %}
{%- endif %}
{%- elif r.state == 'lost' %}
This review's job was lost: its worker stopped answering, and it reported nothing.
{%- else %}
This review failed ({{ r.failure_reason }}): {{ oneline((r.failure_detail or '')[:300]) }}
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
