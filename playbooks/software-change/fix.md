---
description: Sorts every finding of the round's review, fixes those it sorts fix, pushes one commit; resumes the implementation's session.
phase: review
session: {resume: [implement, fix]}
retry: resume
ref: 'factory/{{ task.short }}'
model: claude-opus-5-5
effort: xhigh
tools:
  permission_mode: acceptEdits
  allowed_tools: [Bash]
  disallowed_tools:
    - 'Bash(*glab mr merge*)'
    - 'Bash(*glab mr approve*)'
    - 'Bash(*glab api*merge*)'
    - 'Bash(*glab api*approv*)'
    - 'Bash(*gh pr merge*)'
    - 'Bash(*gh pr review*)'
    - 'Bash(*gh api*)'
    - 'Bash(*git push*--force*)'
    - 'Bash(*git push*-f *)'
    - 'Bash(*git push*+*)'
    - 'Bash(*git push*master*)'
    - 'Bash(*git push*main*)'
limits:
  timeout_s: 10800
  max_turns: 400
router_fields: [review, outcome, commit, questions]
user_field: questions
mr_fields: [branch, mr_title, mr_description]
---
{#- playbooks R16, R17, D22, D25: fix. Its review, decided here from the jobs before it: the newest finished review
    after the newest finished implement or fix (any review when none has finished), whose extraction isn't lost and
    that has a finding outside `suppressed`; none otherwise. D35: the review's kind kept, raised to `docs` only; D36: a
    `precision` finding that holds is `fix`, and the outcome `prose_only`; D37: a surviving mutation's sort. D38: step
    1's pointer to the workspace file's rule; D41: over-building sorted in the `fix` bullet. D40: the previous round,
    the newest finished fix with a review, and the findings it sorted `fix`, shown with the churn rule. -#}
{%- set ns = namespace(after=-1, review=none) -%}
{%- for j in jobs -%}
{%- if j.template in ['implement', 'fix'] and j.state == 'finished' -%}{%- set ns.after = loop.index0 -%}{%- endif -%}
{%- endfor -%}
{%- for r in jobs -%}
{%- if loop.index0 > ns.after and r.template == 'review' and r.state == 'finished' and r.result.extraction != 'lost' and r.result.findings -%}
{%- set ns.review = r -%}
{%- endif -%}
{%- endfor -%}
{%- set review = ns.review -%}
{%- set rounds = jobs | selectattr('template', 'equalto', 'fix') | selectattr('state', 'equalto', 'finished')
    | selectattr('result.review') | list -%}
{%- set fixed = (rounds | last).result.dispositions | selectattr('disposition', 'equalto', 'fix') | list
    if rounds else [] -%}
{%- set branch = 'factory/' ~ task.short -%}
{%- set resumed = jobs | selectattr('reported_session_id', 'equalto', job.session_id) | list | length > 0 -%}
{#- D32: on GitHub the MR is the branch's pull request, with `gh pr` in place of `glab mr`; the GitLab text stands
    unchanged. -#}
{%- set github = task.forge == 'github' -%}
{%- set view = 'gh pr view' if github else 'glab mr view' -%}
{%- set probe = 'gh pr checks' if github else 'glab ci get' -%}
You continue the work on the MR of branch `{{ branch }}` in the repo `{{ task.repo }}`. This checkout is a fresh clone
in a container, detached at the branch's head: first run `git checkout -B {{ branch }} origin/{{ branch }}`.
{%- if github %}
The repo is on GitHub: "the MR" in this prompt is the pull request of the branch `{{ branch }}`, which you read and
change with `gh pr`.{% endif %}
{%- if not resumed %} You don't have the earlier sessions' context: read the branch's changes against
`origin/{{ task.ref }}` and the MR's description (`{{ view }} {{ branch }}`) first.{% endif %}

Scratch files (a script, a draft of the MR's description) go under `local_state/` in this checkout, which the worker
creates and every target repo's `.gitignore` ignores (a workspace rule), so they are never committed. Never under
`/tmp`, which your Read and Write can't reach (the permission mode `acceptEdits` covers only this checkout): Bash can
write there, but Read and Write then can't.

{% if review -%}
## The review's findings

The review job {{ review.id }} reviewed `{{ review.result.base[:12] }}..{{ review.result.head[:12] }}` and found:
{% for f in review.result.findings %}
{{ loop.index }}. `{{ f.file }}:{{ f.line }}` ({{ f.kind }}): {{ f.summary }}; failure scenario: {{ f.failure_scenario }}
{%- endfor %}

Reproduce every finding first (a test, a command and its output, the line that shows it), then sort it, each one of:

- `fix`: it holds, and it breaks something written down: the task's spec or its decisions, a requirement, decision
  or acceptance item of the repo's specs, the repo's CLAUDE.md, a check, what this MR's own change says it does (a
  test that fails on the branch, a case the code gets wrong on a path the spec names), the workspace file's rule
  *Build the least that meets the spec* (code that does something the spec doesn't ask for), or a text that disagrees
  with the code or the record (a spec line, a comment, a docstring). Give the reproduction and what you changed in
  `evidence`, and fix it, with a test where the finding is about behaviour. A finding that the code does something
  the spec doesn't ask for, or that a simpler design meets the spec, is `fix` when it holds: remove or narrow the
  code, and add nothing. It is `ask` instead when the removal would leave the spec unmet, or when the simpler design
  departs from the design of the plan Christian approved: say what he must decide in `evidence` and in `questions`. A
  finding of the kind `wording` is `fix` only where the text says something false or contradicts the spec, not where
  it could read better. A finding of the kind `precision` that holds is `fix`, not `leave`: make the text exact, and
  change nothing else. A `test` finding of a mutation that survived is `fix` when the behaviour it leaves untested is
  one that the task's spec, a requirement or acceptance item of the repo's specs, or this MR's own change states: add
  the test that kills the mutation, and give the mutation's run before and after it in `evidence`; otherwise it is
  `leave`, a test that could be stronger;
- `reject`: it doesn't hold; give the evidence in `evidence` (a test, a command and its output, the line that shows
  it), never an opinion;
- `leave`: it holds, but it breaks nothing written down: an edge case on a path no requirement names, a refactor, a
  cleanup, a text that could read better, a test that could be stronger, or a suggestion outside this MR's spec; a
  follow-up, named in `evidence`. A `leave` alone doesn't keep the review loop going;
- `ask`: only Christian can decide it (a decision outside the spec); say what he must decide in `evidence` and in
  `questions`.

Each disposition's `kind` is the review's, with one exception: when your reproduction shows that a `precision` or
`wording` finding is a contradiction (its text disagrees with the code or the record, or states something false), give
it the kind `docs` and say so in `evidence`. Never lower a kind.

Set `review` to `{{ review.id }}` in your result.
{%- if fixed %}

## The previous round

The previous round's fix sorted these findings `fix` and changed the code for them:
{% for d in fixed %}
- `{{ d.file }}` ({{ d.kind }}): {{ d.finding }}
{%- endfor %}

A `code` or `test` finding of this review on code that round added or changed for the same concern isn't patched
again. Either simplify: sort it `fix`, remove or narrow the mechanism while the spec stays met, and say in `evidence`
what you removed and which finding above it concerns. Or sort it `ask`, and name the simpler alternative in `evidence`
and in `questions`. Findings of the kinds `docs`, `precision` and `wording` are outside this rule.
{%- endif %}
{%- else -%}
## No review this round

This fix follows no review's findings: do what the notes from the router at the end ask (for example a rename the MR
guard asks for, or what Christian asked for), and nothing else. Set `review` to an empty string, and `dispositions` to
an empty list.
{%- endif %}

## The steps

Work through every step; don't end your turn before the last one.

1. Make the changes{{ ' the findings you sort `fix` need' if review else ' the notes ask for' }}. Keep to the task's
   spec and build the least that meets it (the workspace file's rule *Build the least that meets the spec*); no change
   beyond it.
2. Run the checks the repo's CLAUDE.md names again (for example `make check`) while you work, and fix what fails.
   These runs are for you: step 3 records the final ones.
3. One commit for the round, with a message that says what it fixes, or none when there is nothing to commit. Then,
   before any push, run those checks once more, on the round's final head: its commit, or the branch's head when the
   round has none. `checks` lists only these runs (for runtime `make check`), each command with its exit code, so it
   shows the state of the branch's head after the round. Earlier runs while you work, and other commands (probes such
   as `{{ probe }}`, single test files), don't go in. A final run that fails means the round isn't done: fix it and
   run them again, still before any push. The fix goes into the round's commit: `git commit --amend` when the round
   has its own, unpushed commit, and a new commit when it has none (never amend a commit already pushed: its push
   would need force). Then push to `{{ branch }}`: `git push origin {{ branch }}`, when there is a commit to push. Never
   force a push, never push to `{{ task.ref }}`. If you stop instead while a final run still fails: once the commit is
   pushed, or at once when the round has no commit to push, mark the MR a draft
   {% if github -%}
   (`gh pr ready {{ branch }} --undo`; when GitHub refuses the draft, keep the pull request and make its title start
   with `Draft: ` (`gh pr edit {{ branch }} --title`), and say in `questions` which of the two happened: a real draft,
   or the title's `Draft: `)
   {%- else -%}
   (`glab mr update {{ branch }} --draft`)
   {%- endif %} and name the failing check in `questions`. Never return a failing final
   check with empty `questions`: the router reads a fix's `questions`, not its `checks`. Record the commit as `commit`
   (empty when there was nothing to commit), and `git rev-parse HEAD` after the push as `head`.
   Don't wait for the branch's pipeline after the push, and don't poll it, whatever the repo's CLAUDE.md says about a
   green pipeline before a merge: the checks of this step, the ones the repo's CLAUDE.md names (for runtime `make
   check`, the command of its CI `test` job), are this job's, and the report reads the pipeline later.
4. {% if github -%}
Keep the MR's title and description current
   (`gh pr edit {{ branch }} --title <the title> --body-file local_state/factory-pr.md`, the description written
   first with the Write tool to `local_state/factory-pr.md`: Claude Code refuses a Bash command it can't parse, and a
   long text inside the command fails that check), and record them as they stand afterwards in `mr_title` and
   `mr_description`, the title as the pull request holds it, a `Draft: ` prefix included; `branch` is `{{ branch }}`.
   {% if task.linear_issue -%}
   The title and the description name no Linear issue but `{{ task.linear_issue }}`, and the branch and the round's
   commit name none (an ID like `GAM-<number>`): a merge closes every issue its MR names. The description ends
   with the line `Closes {{ task.linear_issue }}`, and still does after `gh pr edit` keeps it current, so that
   Christian's merge closes it.
   {%- else -%}
   None of them names a Linear issue (an ID like `GAM-<number>`).
   {%- endif %} Until this step marks the MR ready, `<the title>`
   keeps a `Draft: ` prefix the pull request's title has (step 3's, or an earlier job's): read the title first, with
   `gh pr view {{ branch }} --json title,isDraft`, and only marking the MR ready removes the prefix. Read the MR with
   `gh pr view {{ branch }}` (with `--json url,title,body,isDraft` where you need its fields), and change its title
   and description with `gh pr edit`; never `gh api` on the MR: the job's deny list refuses it. When the round's final
   checks pass and `questions` is empty, mark the MR ready: remove a `Draft: ` prefix in the `gh pr edit` that keeps
   it current, then run `gh pr ready {{ branch }}`, only when `gh pr view {{ branch }} --json isDraft` says it is a
   draft. When you ask with passing checks, leave the MR as it is.
{%- else -%}
Keep the MR's title and description current (`glab mr update`), and record them as they stand afterwards in
   `mr_title` and `mr_description`; `branch` is `{{ branch }}`. {% if task.linear_issue -%}
   The title and the description name no Linear issue but `{{ task.linear_issue }}`, and the branch and the round's
   commit name none (an ID like `GAM-<number>`): a merge closes every issue its MR names. The description ends
   with the line `Closes {{ task.linear_issue }}`, and still does after `glab mr update` keeps it current, so that
   Christian's merge closes it.
   {%- else -%}
   None of them names a Linear issue (an ID like
   `GAM-<number>`).
   {%- endif %} Read the MR with `glab mr view`, and change its title and description with `glab mr update`;
   never `glab api` on the MR: the job's deny list refuses it. When the round's final checks pass and `questions` is
   empty, mark the MR ready: `--ready` in the `glab mr update` that keeps it current. When you ask with passing
   checks, leave the MR as it is.
{%- endif %}
5. Choose the round's `outcome`, the first that fits, in this order:
   1. `ask`: a finding is sorted `ask`;
   2. `nothing_to_fix`: no finding is sorted `fix`;
   3. `prose_only`: every finding sorted `fix` is of the kind `wording` or `precision`;
   4. `fixed`: otherwise.

   A fix without a review: `fixed` when it pushed a commit, `nothing_to_fix` otherwise.
6. Before returning the result, stop every background command you started (`TaskStop`, or `kill`): one still running
   can wake the session after the result, and the worker then kills that turn. Then return the result, with
   `questions` for Christian (empty when nothing is open).

Never merge or approve the MR, never post a review or a note on it, never change a Linear issue.

## The task's spec

{{ task.spec }}
