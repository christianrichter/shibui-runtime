# Guides

The factory is shaped from outside by two kinds of input. A deployment provides its workspaces and its own playbooks:
what the factory works on, and the kinds of work it does. A person provides tasks, and the replies, approvals and
cancels that steer them. Everything else is fixed by the factory itself: the guards, the way a job starts, the
operator and the record ([Concepts](../concepts/index.md), [Architecture](../architecture.md)).

| Who | Provides | How it reaches the factory | Guide |
|---|---|---|---|
| A deployment | Its values and Secrets | The Helm chart | [Installation](../#start) |
| A deployment | Its workspaces: repos, read-only repos, MCP servers, rules | `kubectl apply` of a `Workspace` | [Setting up a workspace](workspace.md) |
| A deployment | Its own playbooks: front matter, prose, prompts, result schemas | `kubectl apply` of a `Playbook` | [Writing a playbook](playbook.md) |
| A person | A task: its text and files | `srt submit`, a Linear issue, a `PlaybookRun` | [Tasks and messages](../concepts/runs.md) |
| A person | Replies, approvals and rejections, cancels | `srt`, the agent chat in Linear, a `RunMessage` | [Tasks and messages](../concepts/runs.md#messages) |

The guides walk through the repository's examples, `examples/workspaces/example.yaml` and
`examples/playbooks/summarize/`, which the factory's tests check as it reads them. The exact rules of every field are in
the specs on GitHub, which each guide links.
