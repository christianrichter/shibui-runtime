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
    - 'Bash(git push*)'
    - 'Bash(git commit*)'
    - 'Bash(*glab mr note*)'
    - 'Bash(*glab mr update*)'
    - 'Bash(*glab mr approve*)'
    - 'Bash(*glab mr merge*)'
    - 'Bash(*glab api*)'
    - 'Bash(gh *)'
    - 'Bash(*curl*)'
    - 'Bash(*wget*)'
limits:
  timeout_s: 3600
  max_turns: 100
router_fields: [counts, extraction, head]
---
{#- playbooks R16, R17, D10, D47: review. The base is the head of the newest review a finished fix names as its review
    (the commit the last sorted round reviewed), else the merge-base with the task's ref. The skill's level in step 2
    follows the same base (D31): `high` without one (the round reviews the whole MR), `medium` with one (fix commits).
    D35: the five kinds, each defined in the sort (step 6). D37: the test-gap step (4), after the skill's findings are
    taken and before the sort, skipped when they are lost. D41: code no spec requires (step 4's rule), the over-building
    step (5), skipped when the findings are lost, and the hardening item of "Not findings". D50: the narrow deny
    patterns. D51: after the spec, the newest finished plan when an approval names it, its newest approval's text and
    every reply after that, oldest first; D56: each such reply after the factory's question it answers, the newest
    `question` message since the user's previous message, when there is one. D55: in "Not findings", after the `reject`
    and `leave` items, what earlier finished fixes with a review sorted `fix`, with their commits. -#}
{%- set named = jobs | selectattr('template', 'equalto', 'fix') | selectattr('state', 'equalto', 'finished')
    | map(attribute='result') | map(attribute='review') | select | list -%}
{%- set ns = namespace(base=none) -%}
{%- for r in jobs if r.template == 'review' and r.state == 'finished' and r.id in named -%}
{%- set ns.base = r.result.head -%}
{%- endfor -%}
{%- set base_command = ns.base if ns.base else '$(git merge-base origin/' ~ task.ref ~ ' HEAD)' -%}
{%- set approval = namespace(plan=none, message=none) -%}
{%- for m in messages if finished.plan and m.kind == 'approval' and m.approved
    and m.approves_job_id == finished.plan.id -%}
{%- set approval.plan, approval.message = finished.plan, m -%}
{%- endfor -%}
You review one round's changes of a merge request in the repo `{{ task.repo }}`, branch `factory/{{ task.short }}`.
This checkout is the job's own clone at the branch's head, in a container, without GitLab or GitHub credentials; you
change no file but the mutations of step 4, each undone before the next, and you commit nothing and push nothing. Work
through every step below; don't end your turn before step 7.

1. Run `git rev-parse HEAD` and record its output as `head`, before anything moves it. Then run `git reset --soft
   {{ base_command }}`, and record the commit it reset to as `base` (`git rev-parse HEAD`). The files on disk stay at
   the branch's head; git's index now holds exactly this round's changes, which the code-review skill reviews as "the
   current diff". Then run `git diff --cached --stat` and record its output in `reviewed`.
2. Use the Skill tool to run Claude Code's built-in skill named exactly `code-review`, with the arguments
   `{{ 'medium' if ns.base else 'high' }} -- Review only this round's changes: the staged diff (git diff --cached). The commits up to HEAD were reviewed
   in earlier rounds: read them for context only, and report nothing outside the staged diff. Report every finding in
   your final reply as plain text, one per line: file:line, summary, failure scenario.`.
   The skill runs as a subagent.
3. Take its findings from the skill's result, and set `extraction` to `text`. When the result lists none and says only
   that the skill completed, find them with the Grep tool (not Bash): the pattern
   `"type":"tool_use","id":"[^"]+","name":"(StructuredOutput|ReportFindings)"`, the path
   `/home/factory/.claude/projects/{{ job.project_dir }}`, the files `*/subagents/*.jsonl`, output mode content; the
   input of the last such call holds them, and `extraction` is `transcript`. When the skill's result says it found
   nothing, or either source gives an empty list, `extraction` is `clean`. When neither source yields findings and the
   result doesn't say it found nothing, `extraction` is `lost`: say so, and return no findings.
4. Look for test gaps, which the skill doesn't. When `extraction` is `lost`, skip this step: `mutations` is empty, and
   the review returns no findings. Otherwise, for each behaviour this round's staged diff changes, name a change to
   the code that the tests wouldn't catch: a changed operator or constant, a dropped branch or call, `strip(_OWS)` made
   a plain `strip()`. A round that changes no behaviour (docs or tests only) names none. Run at most 3 of them, where a
   run is cheap, one at a time:
   - apply it with Bash;
   - run only the tests that cover it: the repo's test command narrowed to those files;
   - restore the file with `git checkout -- <file>` (step 1's reset left git's index at the branch's head);
   - check that `git diff --stat` prints nothing, before the next mutation and before you return.

   Record each one you ran in `mutations`: its file, its line, the change, the command, and whether a test that covers
   the change failed (`caught`). A mutation that survives (the tests pass) is a finding of the kind `test` at the
   mutated line: its summary names the change and the tests run, its failure scenario what a later change could break
   unnoticed. A mutation that survives in code that the task's spec, the repo's specs and its CLAUDE.md don't require
   is a finding of the kind `code`, not `test`, its summary "remove the code: …". A mutation the tests catch (a test
   that covers the change fails) is no finding, whatever was skipped beside it. A run in which no test that covers the
   change failed while some of them were skipped (a test that needs a service skips without it, and the run still
   passes) proves nothing: leave it out of `mutations`, and take it as a gap you don't run. A gap you don't
   run (no cheap run: its tests need a service, which the tests then skip, or are too slow) is a finding only when no
   test reaches the changed line, as a search of the tests with the Grep tool shows, and its summary says it was not
   run.
5. Look for over-building. When `extraction` is `lost`, skip this step. Otherwise read this round's staged diff
   against the task's spec, below, and report as findings of the kind `code`:
   - a materially simpler design that meets the spec, the summary naming it;
   - code that guards against a case, or does something, that the task's spec, the repo's specs and its CLAUDE.md
     don't require, the summary saying "remove" or "narrow".

   A round that changes no behaviour reports none.
6. Sort each finding, the skill's, step 4's and step 5's: one that matches an item of "Not findings" below goes into
   `suppressed`, with the item it matches as `matches`; every other one goes into `findings`, with its file, its line,
   its `kind`, its summary and its failure scenario as the skill, step 4 or step 5 gave them. Its `kind` is one of:
   - `code`: the code does something wrong, or something the spec doesn't ask for;
   - `test`: a test is missing or wrong, or a change to the code would pass every test (step 4);
   - `docs`: a text (a spec, CLAUDE.md, a README, a docstring, a comment, the MR's description) disagrees with the
     code or the record, or states something false;
   - `precision`: a text is true but could be said more exactly;
   - `wording`: how a text reads (a typo, grammar, phrasing), its meaning unchanged.

   Count the findings per kind in `counts`.
7. Return your structured output.

## Not findings

- The decisions in the task's spec{{ ', the plan the user approved and their replies after it' if approval.plan }}, below.
- Hardening beyond what the spec requires: a guard, a check or a fallback against a case that the task's spec, the
  repo's specs and its CLAUDE.md don't ask to handle. This item never covers a defect that makes the change itself leak
  a secret, lose data or break existing behaviour.
{%- for f in jobs if f.template == 'fix' and f.state == 'finished' %}
{%- for d in f.result.dispositions if d.disposition in ['reject', 'leave'] %}
- `{{ d.file }}`: {{ d.finding }} ({{ 'rejected in an earlier round, with this evidence: ' ~ d.evidence if d.disposition == 'reject' else 'left as a follow-up in an earlier round' }})
{%- endfor %}
{%- endfor %}
{%- for f in jobs if f.template == 'fix' and f.state == 'finished' and f.result.review %}
{%- for d in f.result.dispositions if d.disposition == 'fix' %}
- `{{ d.file }}`, {{ d.kind }}: {{ d.finding }} (fixed in an earlier round{{ ', commit ' ~ f.result.commit if f.result.commit }}). Undoing that change, by putting back what it removed, removing what it added or reversing it, is no finding without a case the change gets wrong: a failing test, or a command and its output. A finding about how the change was made still is one: a simpler design, a missing test, a case the change gets wrong.
{%- endfor %}
{%- endfor %}
{%- for r in jobs if r.template == 'review' and r.state == 'finished' %}
{%- for s in r.result.suppressed %}
- `{{ s.file }}`: {{ s.summary }} (suppressed in an earlier round: {{ s.matches }})
{%- endfor %}
{%- endfor %}

## The task's spec

{{ task.spec }}
{%- if approval.plan %}

## The plan the user approved (plan job {{ approval.plan.id[:8] }})

{{ approval.plan.result.summary }}
{%- if approval.message.text %}

The user's approval:

{{ approval.message.text }}
{%- endif %}
{%- set after = namespace(approval=false, question=none) %}
{%- for m in messages %}
{%- if after.approval and m.kind == 'reply' %}
{%- if after.question %}

The factory's question after it:

{{ after.question.text }}

The user's reply to that question:
{%- else %}

The user's reply after it:
{%- endif %}

{{ m.text }}
{%- endif %}
{%- if m is sameas approval.message %}{% set after.approval = true %}{% endif %}
{%- set after.question = m if m.kind == 'question' else none %}
{%- endfor %}
{%- endif %}
