# Workspaces

A workspace says what the factory works on and with: the repos a task can target, the repos its jobs only read, the
MCP servers they may use, and rules that every job follows. It is a `Workspace` resource, and one factory can hold
several. A repo is a target of one workspace at most, and a task runs in the workspace of its repo.

```yaml
apiVersion: shibui-runtime.crichter.io/v1alpha1
kind: Workspace
metadata:
  name: example
spec:
  repos:
    web-app:
      url: https://github.com/example-org/web-app.git
      context: [shared-lib]
    shared-lib:
      url: https://gitlab.com/example-org/shared-lib.git
      mcpServers: [docs-search]
  mcpServers:
    docs-search:
      type: http
      url: https://mcp.example.com/mcp
  rules: |
    - **Run the repo's checks before pushing.** Its CLAUDE.md names them.
```

- **`repos`,** the targets: each with its GitHub or GitLab URL, the repos its jobs get beside their clone (`context`),
  and the MCP servers every job there gets (`mcpServers`).
- **`contextRepos`:** repos that are only read in this workspace, never targeted here. A target's `context` may name
  them.
- **`mcpServers`,** the catalog: the servers a repo may name, each entry passed to the job as it is. An entry names a
  secret as `${NAME}`, a variable of the workers' environment, never the secret itself.
- **`rules`:** a list that the worker writes into every job's instructions, after the factory's own rules.

## Applying a workspace

```bash
srt conf check conf/
kubectl -n factory apply --server-side -f conf/workspaces/example.yaml
kubectl -n factory get ws
```

`srt conf check` checks a directory's `Workspace` files and playbooks as the factory reads them. Once applied, the
orchestrator checks the workspace again and records a valid version, which every task's next job uses, without a
restart. `kubectl get ws` shows whether each workspace is `Ready`, the version in use and how many repos and servers it
holds. A broken version shows `Ready` false, and the version before it stays in use. Each task and each job records the
workspace version it ran with.

The example's parts one by one, and what a job gets from them: [Setting up a workspace](../guides/workspace.md).
