# An example workspace

A workspace's files, laid out as the factory reads them ([docs/specs/worker.md](../../docs/specs/worker.md) D29). The
repos, the server and the playbook here are made up. Nothing in the factory reads this directory, and the image doesn't
copy it; a deployment mounts its own workspace where the factory finds it (below).

## The files

- `repos.toml`: the repos a job can target, one table per repo with its `url`, an optional `context` (other repos of
  the file that a job there gets beside its clone, read-only, at master) and an optional `mcp_servers` (servers of the
  catalog that every job there gets); worker D29 to D31.
- `mcp-servers.json`: the MCP catalog, `{"mcpServers": {<name>: <server>}}`, the servers a repo may name (worker D15,
  D31). It may be left out when no repo names a server.
- `workspace.md`: the workspace's rules, a bullet list without a heading, which the worker writes into every job's
  workspace file after the factory's own rules (worker R31, D35).
- `playbooks/`: the workspace's own playbooks, optional, which the factory loads beside its built-in ones; a workspace
  doesn't override a built-in playbook ([docs/specs/playbooks.md](../../docs/specs/playbooks.md) R1, R5). Here one
  playbook, `summarize`, of one template, `summary`.

Any other file, a README or the playbooks' specs, is the workspace's own: the factory ignores it.

## Where the factory finds it

The factory reads the directory that `FACTORY_CONF_DIR` names, or else `/opt/factory/conf/`, where a deployment mounts
it.

## Checking it

```bash
uv run srt conf check examples/conf/
```

`srt conf check <dir> [--playbooks <dir>]` checks the files as the factory reads them
([docs/specs/clients.md](../../docs/specs/clients.md) R2):

- `repos.toml` is there and parses, has at least one repo, a `url` for each, every `context` entry is a repo of the
  file and none names its own repo; each name is one the contracts take, and each URL's host is GitHub's or GitLab's;
- every MCP server a repo names is in `mcp-servers.json`'s `mcpServers`;
- `workspace.md` is a bullet list without a heading;
- each folder of `playbooks/` passes the playbooks' checks and has no built-in playbook's name (the built-in playbooks
  from `--playbooks`, default the checkout's `playbooks/`).

It prints one line per failure, `<file>: <check>`, and exits 11 when any check fails, 0 when every check passes. It
doesn't call the API and needs no token.
