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
{#- playbooks R16, R17, D38, D45, D47 to D49: implement. The plan's session is resumed; without one, the plan is given
    here. On GitHub (D32) the MR is the branch's pull request, with `gh pr` in place of `glab mr`; a draft is a title
    that starts with `Draft: `, on both forges (D48); the final checks run in the foreground (D49). -#}
{%- set resumed = job.resumed -%}
{%- set branch = 'factory/' ~ task.short -%}
{%- set plan = finished.plan.result if finished.plan else none -%}
{%- set github = task.forge == 'github' -%}
{%- if github -%}
{%- set probe = 'gh pr checks' -%}
{%- set create = 'gh pr create --head ' ~ branch ~ ' --base ' ~ task.ref ~ ' --body-file local_state/factory-pr.md' -%}
{%- set find = 'gh pr list --head ' ~ branch ~ ' --json url,title' -%}
{%- set update = 'gh pr edit ' ~ branch ~ ' --body-file local_state/factory-pr.md' -%}
{%- set view, edit, api = 'gh pr view ' ~ branch, 'gh pr edit', 'gh api' -%}
{%- else -%}
{%- set probe = 'glab ci get' -%}
{%- set create = 'glab mr create --source-branch ' ~ branch ~ ' --target-branch ' ~ task.ref -%}
{%- set find = 'glab mr list --source-branch ' ~ branch -%}
{%- set update = 'glab mr update ' ~ branch -%}
{%- set view, edit, api = 'glab mr view ' ~ branch, 'glab mr update', 'glab api' -%}
{%- endif -%}
Christian approved the plan{{ '' if resumed else ' below' }}. Implement it now, alone, in the repo `{{ task.repo }}`.
This checkout is the job's own fresh clone, in a container, detached at `{{ task.ref }}`. The repo's CLAUDE.md holds
its commands, its conventions and its checks.
{%- if github %}
The repo is on GitHub: "the MR" in this prompt is the pull request of the branch `{{ branch }}`, which you open, read
and change with `gh pr`.{% endif %}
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
2. Implement each step of the plan, with its tests. Keep to the spec and build the least that meets it (the workspace
   file's rule *Build the least that meets the spec*); no change beyond it.
3. Run the checks the repo's CLAUDE.md names (for example `make check`) while you work, and fix what fails. These runs
   are for you: step 4 records the final ones.
4. Commit, with messages that say what and why. Then, before the push, run those checks once more, on the final
   commit: `checks` lists only these runs, each command with its exit code, so it shows the state of the head you
   push. Earlier runs while you work, and other commands (probes such as `{{ probe }}`, single
   test files), don't go in. A final run that fails means the work isn't done: fix it, commit, and run them again,
   still before the push. Run these final checks in the foreground, with a Bash timeout long enough for them (at most
   10 minutes), never with `run_in_background` or a Monitor: in a job, ending the turn while a command runs in the
   background makes Claude Code demand its result at once, so the check never finishes. Then push:
   `git push -u origin {{ branch }}`. If you stop instead while a final run still fails, push all the same and name
   the failing check in `questions`; step 5 makes the MR a draft. Never force a push, never push to `{{ task.ref }}`.
   Don't wait for the branch's pipeline after the push, and don't poll it, whatever the repo's CLAUDE.md says about a
   green pipeline before a merge: the checks of this step, the ones the
   repo's CLAUDE.md names, are this job's, and the report reads the pipeline later.
5. Open the MR with `{{ create }} --title <the title>`, unless the branch has one already (`{{ find }}`, which shows
   its title), then keep its title and description current with `{{ update }} --title <the title>`.
{%- if github %} Before each of these commands, write the description with the Write tool to
   `local_state/factory-pr.md`.{% endif %} The title is a plain imperative ("Add …", "Fix …"), without a `fix:` or
   `feat:` prefix. The description says what changed and why, and the checks you ran. When the job stops (a final
   check that fails, step 4, or a reason step 6 names), the MR is a draft: its title starts with `Draft: `. Create it
   with that title (`--title 'Draft: <the title>'`), or, when the branch has its MR already, change its title to one
   (`{{ edit }} {{ branch }} --title 'Draft: <the title>'`). Until this step marks the MR ready, `<the title>` keeps a
   `Draft: ` prefix the MR's title has (an earlier job's, which `{{ find }}` shows, or this job's own). When the work
   is done (the final checks pass and `questions` is empty) and the branch had its MR already, mark it ready: remove
   the `Draft: ` prefix in the `{{ edit }}` that keeps its title and description current. `mr_title` is the title as
   the MR holds it, a `Draft: ` prefix included. {% if task.linear_issue -%}
   The title and the description name no Linear issue but `{{ task.linear_issue }}`, and the branch and the commits
   name none (an ID like `GAM-<number>`): a merge closes every issue its MR names. The description ends with the
   line `Closes {{ task.linear_issue }}`, so that Christian's merge closes it.
   {%- else -%}
   Neither the title, the description, the branch nor a commit names a Linear issue (an ID like `GAM-<number>`): a
   merge would close every issue its MR names.
   {%- endif %} Read the MR with `{{ view }}`, and change its title and description with `{{ edit }}`; never `{{ api }}`
   on the MR: the job's deny list refuses it.
6. Stop and ask in `questions` at a decision outside the spec, a check you can't fix, or a budget that runs out. With a
   commit, push it and open the MR first, so a pushed branch always has its MR; step 5 makes it a draft.
7. Before returning the result, stop every background command you started (`TaskStop`, or `kill`): one still running
   can wake the session after the result, and the worker then kills that turn. Then return the result: `branch`,
   `head` (`git rev-parse HEAD` after the push), `mr_url`, `mr_title` and
   `mr_description` as the MR holds them, `checks`, `handoff` (what is done and where things stand, for the session
   that fixes the review's findings), `proposals` (a change to a doc or a rule you suggest, with the reason: you write
   no memory), and `questions`.

Never merge or approve the MR, never post a review or a note on it, never change a Linear issue.
