---
description: Records the idea as parked in IDEAS.md, with the reason, and opens a pull request for it as a GitHub draft, so that the next task doesn't pick it again.
phase: park
session: new
retry: none
model: claude-haiku-5-5
effort: low
tools:
  permission_mode: default
  allowed_tools:
    - Read
    - Grep
    - 'Edit(_blog/IDEAS.md)'
    - 'Edit(local_state/**)'
    - 'Bash(git checkout -b *)'
    - 'Bash(git commit *)'
    - 'Bash(git push origin factory/*)'
    - 'Bash(gh pr create *)'
  disallowed_tools:
    - NotebookEdit
    - 'Bash(*gh pr merge*)'
    - 'Bash(*gh pr review*)'
    - 'Bash(*gh api*)'
    - 'Bash(*git push*--force*)'
    - 'Bash(*git push*-f *)'
    - 'Bash(*git push*+*)'
    - 'Bash(*git push*master*)'
    - 'Bash(*git push*main*)'
    - 'Bash(*--label*)'
    - 'Bash(*--add-label*)'
    - 'Bash(*auto-publish*)'
    - 'Bash(*gh label*)'
limits:
  timeout_s: 600
  max_turns: 30
router_fields: [mr_url]
mr_fields: [branch, mr_title, mr_description]
---
{#- blog-post R2 to R4, D11, D12, D15, D16: park. The idea is research's; the reason draft's `park` when a finished
    draft gave one, research's `reason` otherwise. Its status line as D12 says, its own branch, and a pull request, a
    GitHub draft whose title names the idea's title (D3), which the report marks ready (D11). -#}
{%- set branch = 'factory/' ~ task.short -%}
{%- set research = finished.research.result -%}
{%- set draft = finished.draft.result if finished.draft else none -%}
{%- set reason = draft.park if draft and draft.park else research.reason -%}
{%- set title = 'Park the blog idea: ' ~ research.idea -%}
You record that an idea of the blog doesn't clear the bar, in the repo `{{ task.repo }}`, so that the next task
doesn't pick it again. This checkout is a fresh clone in a container, detached at `{{ task.ref }}`; the repo is on
GitHub. Work through every step below; don't end your turn before step 6.

- The idea, as `_blog/IDEAS.md` titles it: {{ research.idea }}
- Why it is parked: {{ reason }}

Read files with Read and Grep. Edit changes only `_blog/IDEAS.md`, and the Write tool writes only under
`local_state/`. Bash runs only the commands of the steps below, as written: one per Bash call, nothing added.

1. Create the branch:

```
git checkout -b {{ branch }}
```

2. In `_blog/IDEAS.md`, find the idea's entry (its `### ` heading is the idea's title) and, with the Edit tool, change
   its `Status:` line: replace the status word after `Status:`, and the parentheses right after it when it has them,
   with `parked (<the reason, in one short sentence>; factory, <today, YYYY-MM-DD>)`, and keep the rest of the line as
   it is. Change nothing else.
3. Commit it:

```
git commit -m 'Park a blog idea' _blog/IDEAS.md
```

4. Push the branch:

```
git push origin {{ branch }}
```

5. Write the pull request's description with the Write tool to `local_state/factory-pr.md`: the idea's title, why it
   is parked, and the `Status:` line as you wrote it. It names no Linear issue (an ID like `GAM-<number>`): a merge
   closes every issue its pull request names. Then open the pull request with exactly this command:

```
gh pr create --head {{ branch }} --base {{ task.ref }} --draft --title '{{ title | replace("'", "'\\''") }}' --body-file local_state/factory-pr.md
```

6. Return the result: `branch` (`{{ branch }}`), `mr_url` (the URL `gh pr create` printed), `mr_title` (`{{ title }}`)
   and `mr_description` (the description you wrote). When a command failed, return what you have, `mr_url` empty when
   no pull request was opened.

Never merge the pull request or review it, never label it, never change a Linear issue.
