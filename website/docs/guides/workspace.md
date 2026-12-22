# Setting up a workspace

A workspace tells the factory what it works on and with: the repos a task can target, the repos its jobs only read,
the MCP servers they may use, and the rules every job follows. A deployment writes each workspace as a `Workspace`
resource. One factory can hold several, and each repo is a target of one workspace at most.

## The example

The repository's example, `examples/workspaces/example.yaml`, without its comments:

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
    - **Run the repo's checks before you push.** Its CLAUDE.md names them; run them in the foreground and fix what
      fails.
    - **Name a source for every claim.** A fact in a result, a commit message or an MR names the file, the issue or the
      page it comes from.
```

The workspace's name, like each repo's, is lower-case letters, digits and dashes.

## The parts

**`repos`, the targets.** The repos a task can name, each with:

- `url`: the HTTPS URL of a GitHub or GitLab repo, without a user name or a password. The host decides which forge's
  commands the jobs use: a merge request on GitLab, a pull request on GitHub.
- `context`, optional: repos that every job on this target gets beside its clone, read-only. They are other targets of
  the same workspace or its `contextRepos`.
- `mcpServers`, optional: servers of the catalog below that every job on this target gets.

**`contextRepos`, optional.** Repos that are only read in this workspace, never targeted here, each with its `url`. A
target's `context` may name them, and one may be another workspace's target.

**`mcpServers`, the catalog, optional.** The servers a repo or a template may name. Each entry is an object of any
fields, which every job that gets the server carries as it is. An entry names a secret as `${NAME}`, a variable of the
workers' environment, never the secret itself. Without a catalog, no repo may name a server.

**`rules`, optional.** A bullet list without a heading, which every job of this workspace follows, after the factory's
own rules.

A workspace holds no credentials: the forge's token and Claude Code's credential come from the deployment's Secrets.

## What a job gets

Each job carries its part of the workspace in its spec, and the worker sets it up before Claude Code starts:

- **The target's clone,** at the job's ref, in which the repo's `make init` runs first. Every target needs a
  `make init` target, even an empty one: a job whose `make init` fails ends at its setup.
- **The context repos** beside the clone, at `master` and read-only: the job can read them, edits there are refused, and
  they have no push URL. Nothing of them loads by itself: no `CLAUDE.md`, rules, skills or settings.
- **The MCP servers** that its template and its repo name, taken from the catalog, and no others: a repo's own
  `.mcp.json` never runs.
- **The rules** in the job's instructions file above the clone: the factory's rules, then the workspace's, then a line
  naming the job's context repos and MCP servers. The repo's own `CLAUDE.md` loads as well.

## Applying it

A deployment keeps its workspaces as `workspaces/<name>.yaml` in a folder, beside its own playbooks in `playbooks/`.
`srt conf check` reads the folder as the factory does, before anything is applied:

```bash
srt conf check conf/
kubectl -n factory apply --server-side -f conf/workspaces/example.yaml
kubectl -n factory get ws
```

The operator brings each applied workspace to the orchestrator, which checks it and records a valid version. That
version applies from every task's next job on, without a restart. `kubectl get ws` shows whether a workspace is
`Ready`, the version in use, and how many repos, context repos and MCP servers it holds. A broken version shows `Ready`
false with the reason, and the version before it stays in use. Each task and each job records the workspace version it
ran with.

The full rules for each field are in the specs of the
[operator](https://github.com/christianrichter/shibui-runtime/blob/master/docs/specs/operator.md) and the
[orchestrator](https://github.com/christianrichter/shibui-runtime/blob/master/docs/specs/orchestrator.md), and the
example's comments explain each part:
[`examples/workspaces/example.yaml`](https://github.com/christianrichter/shibui-runtime/blob/master/examples/workspaces/example.yaml).
