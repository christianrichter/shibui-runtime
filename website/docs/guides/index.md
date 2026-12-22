# Guides

The guides follow the two stages of a factory's life. A deployment sets it up: it installs the factory and gives it
its workspaces, what it works on, and its own playbooks, the kinds of work it does. Then people work with it: they
give it tasks, answer and approve them, and follow what happens. Everything else is fixed by the factory itself: the
guards, the way a job starts, the operator and the record ([Concepts](../concepts/index.md),
[Architecture](../architecture.md)).

## Setting up a factory

| Guide | What it covers | Through |
|---|---|---|
| [Installation](../#start) | The chart's values and Secrets | Helm |
| [Setting up a workspace](workspace.md) | Repos, read-only repos, MCP servers, rules | `kubectl apply` of a `Workspace` |
| [Writing a playbook](playbook.md) | A kind of work: its jobs, limits, approvals, prompts and result schemas | `kubectl apply` of a `Playbook` |

The setup guides walk through the repository's examples, `examples/workspaces/example.yaml` and
`examples/playbooks/summarize/`, which the factory's tests check as it reads them.

## Working with it

| Guide | What it covers | Through |
|---|---|---|
| [Writing a task](task.md) | A task's text and files | `srt submit`, a Linear issue, a `PlaybookRun` |
| [Working from Linear](linear.md) | Starting, answering, approving and stopping a task from an issue | The Linear app |
| [Operating the factory](operating.md) | Following tasks and jobs, their records, costs and failures, and cancelling | `srt`, `kubectl`, k9s |

Every guide links the specs on GitHub that hold the exact rules.
