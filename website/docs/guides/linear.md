# Working from Linear

With the Linear adapter, a Linear issue is a task. The issue holds the task's text, its agent session in Linear carries
the conversation with the factory, and the factory reports back on the issue. The adapter is the one part of the
factory with Linear's credentials: it turns what a person does in Linear into calls to the factory's API, the same
calls `srt` makes, and posts what the factory does back to Linear.

## What a deployment sets up

The adapter is optional, and runs when the deployment's values enable it. It needs:

- **A Linear app,** installed once in the Linear workspace by an admin, which shows up among Linear's agents. Its
  webhook calls `/hooks/linear` at the deployment's public URL.
- **Its owner,** the one Linear user whose work the factory takes. A request from anyone else gets a short note in the
  chat and starts nothing.
- **The labels:** a `repo:<name>` label for each target repo, and a `playbook:<name>` label for each playbook to choose
  by label, such as `playbook:small-change`. Each is a label of its own, outside any label group: Linear names a label
  in a group by its own name alone, so a label `web-app` in a group `repo` names no repo.
- **The team's keys** in the deployment's values, so that the merge-request guard knows which IDs are Linear issues
  ([Writing a task](task.md#what-makes-a-text-work)).
- **A started state named In Review** in the team's workflow, for the end of a task.

The steps, with the app's settings and the Secret that holds its credentials:
[the adapter's setup](https://github.com/christianrichter/shibui-runtime/blob/master/docs/RUNTIME.md#the-linear-adapters-setup).

## Starting a task

A task starts when the owner delegates an issue to the factory's app, in the issue's Assign menu under Agents, or
mentions the app in a comment on the issue. A mention counts when it is picked from the editor's list; a typed name
stays plain text. The comment's text after the mention goes into the task's text as the request.

[![The issue's Assign menu, with the factory's agent under Agents](../images/how-it-works/delegate.webp)](../images/how-it-works/delegate.webp)

- **The text** is the issue's title and description, and the files uploaded into the description go with it
  ([Writing a task](task.md)).
- **The repo** comes from the issue's `repo:<name>` label. Without one, the chat asks which repo, with a button for
  each, and the task starts once one is picked.
- **The playbook** comes from a `playbook:<name>` label, and is `software-change` without one. With two, nothing
  starts, and the chat asks to leave one and send the request again.
- **One task at a time:** while an issue's task is unfinished, a second delegation or mention starts nothing, and the
  chat links the session that runs it.

The chat answers at once, and the issue moves to the team's first started state when it was in triage, in the
backlog or not yet started.

[![The agent session: the task received, and shape running](../images/how-it-works/shape-running.webp)](../images/how-it-works/shape-running.webp)

## Following it

The issue and its agent session show the task as it goes:

- **In the chat,** a line for the job that runs, and a line for each job that ended, with its state and cost.
- **On the issue,** each finished job's result as a comment that ends with a link to the chat. The spec and the plan
  are read in the chat first, with their question, and become comments once approved.
- **In the session's header,** the merge request, once `implement` has opened it.
- **At the end,** the task's summary with its merge request, "Stopped." after a stop, or the reason a task failed.

[![The task's summary in the agent chat](../images/how-it-works/task-finished.webp)](../images/how-it-works/task-finished.webp)

## Answering and approving

The factory's questions come in the agent chat, and the answers go there too: the adapter reads only the agent
session, never the issue's comments. A file uploaded into the chat goes with the reply.

A question that asks for an approval, such as the spec's before the plan, comes with three buttons: Approve, Reject and
Stop. Each puts its command into the reply box, where text can follow it, and the same commands can be typed:

| In the chat | Button | What it does |
|---|---|---|
| `/approve`, optionally followed by text | Approve | Approves the job the question names; the text goes to the next job as notes |
| `/reject`, optionally followed by text | Reject | Rejects it; the same phase runs again, with the text as the reason |
| `/stop` | Stop | Cancels the task, as Linear's Stop session does: the running job stops |
| `/new` followed by a request | | Starts a new task on the issue (below) |
| Any other text | | A reply: an answer, or new instructions, which the router reads |

A reply while a job runs gets a short note and is dropped: the factory takes a reply while the task waits for one,
or once it has ended.

[![The spec's end in the agent chat, with Approve, Reject and Stop](../images/how-it-works/gate-spec.webp)](../images/how-it-works/gate-spec.webp)

## The issue's states

The adapter moves an issue to two states, and to no others:

- **the team's first started state** when a task starts, if the issue wasn't started yet;
- **In Review** when a task ends whose report marked the merge request ready for review. A later reply leaves it
  there.

It never moves an issue to Done. The merge request's description ends with `Closes` and the issue's ID, so
Linear's integration with GitHub or GitLab closes the issue at the merge.

[![The issue in In Review, with the pull request under Diffs](../images/how-it-works/issue-in-review.webp)](../images/how-it-works/issue-in-review.webp)

## After the end

A task that ended done or failed goes on with a reply in the same session, on its branch and its merge request, while
the issue is open and the task's `PlaybookRun` is still on the cluster
([Tasks and messages](../concepts/runs.md#a-tasks-life)). After that, the factory refuses the reply.

A new task on the issue, from `master` with its own branch and merge request, starts with `/new` and a request, and
also with a reply once the issue is closed or after a stop. Its text holds the request, the issue's title and
description, the earlier task's spec and the issue's merge requests, so it can build on them. The playbook label is
read again for it; the repo is the earlier task's.

The same messages reach a task from the command line, with `srt reply`, `srt approve`, `srt reject` and `srt cancel`,
or as `RunMessage` resources ([Tasks and messages](../concepts/runs.md#messages)). The adapter's full rules are in
[its spec](https://github.com/christianrichter/shibui-runtime/blob/master/docs/specs/linear.md).
