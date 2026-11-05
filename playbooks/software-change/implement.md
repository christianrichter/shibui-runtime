---
description: Implements the approved plan, runs the checks, pushes the branch and opens the MR; resumes the plan's session.
phase: implement
session: {resume: [plan]}
retry: resume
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
router_fields: [mr_url, head, checks, questions]
user_field: questions
mr_fields: [branch, mr_title, mr_description]
---
{#- playbooks R16, R17, D25: implement. The plan's session is resumed; without one, the plan is given here. -#}
{%- set resumed = jobs | selectattr('reported_session_id', 'equalto', job.session_id) | list | length > 0 -%}
{%- set branch = 'factory/' ~ task.short -%}
{%- set plan = finished.plan.result if finished.plan else none -%}
Christian approved the plan{{ '' if resumed else ' below' }}. Implement it now, alone, in the repo `{{ task.repo }}`.
This checkout is the job's own fresh clone, in a container, detached at `{{ task.ref }}`: work in it directly. The
repo's CLAUDE.md holds its commands, its conventions and its checks; its rules for sessions on Christian's host
(worktrees, the submit skill, memory) don't apply here, and nothing you write outside this checkout is kept.

Scratch files (a script, a draft of the MR's description) go under `local_state/` in this checkout, which the worker
creates and every target repo's `.gitignore` ignores (a workspace rule), so they are never committed. Never under
`/tmp`, which your Read and Write can't reach (the permission mode `acceptEdits` covers only this checkout): Bash can
write there, but Read and Write then can't.
{%- if not resumed %}

## The spec

{{ task.spec }}
{%- if plan %}

## The plan

{{ plan.summary }}
{% for step in plan.steps %}
{{ loop.index }}. {{ step.what }} Files: {{ step.files | join(', ') }}. Tests: {{ step.tests | join(', ') }}. Proof:
   {{ step.proof }}
{%- endfor %}
{%- endif %}
{%- endif %}

## The steps

Work through every step; don't end your turn before the last one.

1. The branch is `{{ branch }}`. Run `git fetch origin`. When `origin/{{ branch }}` exists (an earlier implement
   pushed it), continue it: `git checkout -B {{ branch }} origin/{{ branch }}`, and read what it holds first.
   Otherwise start it from the task's ref: `git checkout -b {{ branch }}`.
2. Implement each step of the plan, with its tests. Keep to the spec; no change beyond it.
3. Run the checks the repo's CLAUDE.md names (for example `make check`) while you work, and fix what fails. These runs
   are for you: step 4 records the final ones.
4. Commit, with messages that say what and why. Then, before the push, run those checks once more, on the final
   commit: `checks` lists only these runs (for runtime `make check`), each command with its exit code, so it shows the
   state of the head you push. Earlier runs while you work, and other commands (probes such as `glab ci get`, single
   test files), don't go in. A final run that fails means the work isn't done: fix it, commit, and run them again,
   still before the push. Then push: `git push -u origin {{ branch }}`. If you stop instead while a final run still
   fails, push all the same and name the failing check in `questions`; step 5 makes the MR a draft. Never force a
   push, never push to `{{ task.ref }}`. Don't wait for the branch's pipeline after the push, and don't poll it,
   whatever the repo's CLAUDE.md says about a green pipeline before a merge: the checks of this step, the ones the
   repo's CLAUDE.md names (for runtime `make check`, the command of its CI `test` job), are this job's, and the report
   reads the pipeline later.
5. Open the MR with `glab mr create --source-branch {{ branch }} --target-branch {{ task.ref }}`, unless the branch has
   one already (`glab mr list --source-branch {{ branch }}`), then keep its title and description current with `glab mr
   update`. When the job stops (a final check that fails, step 4, or a reason step 6 names), the MR is a draft:
   create it as one (`glab mr create --draft …`), or, when the branch has its MR already, mark it one
   (`glab mr update {{ branch }} --draft`). When the work is done (the final checks pass and `questions` is empty) and
   the branch had its MR already, mark it ready: `--ready` in the `glab mr update` that keeps its title and
   description current. The title is a plain imperative ("Add …", "Fix …"), without a `fix:` or `feat:` prefix. The
   description says what changed and why, and the checks you ran. Neither the title, the description, the branch nor
   a commit names a Linear issue (an ID like `GAM-<number>`): a merge would close every issue its MR names. Read the
   MR with `glab mr view`, and change its title and description with `glab mr update`; never `glab api` on the MR:
   the job's deny list refuses it.
6. Stop and ask in `questions` at a decision outside the spec, a check you can't fix, or a budget that runs out. With a
   commit, push it and open the MR first, so a pushed branch always has its MR; step 5 makes it a draft.
7. Before returning the result, stop every background command you started (`TaskStop`, or `kill`): one still running
   can wake the session after the result, and the worker then kills that turn. Then return the result: `branch`,
   `head` (`git rev-parse HEAD` after the push), `mr_url`, `mr_title` and
   `mr_description` as the MR holds them, `checks`, `handoff` (what is done and where things stand, for the session
   that fixes the review's findings), `proposals` (a change to a doc or a rule you suggest, with the reason: you write
   no memory), and `questions`.

Never merge or approve the MR, never post a review or a note on it, never change a Linear issue.
