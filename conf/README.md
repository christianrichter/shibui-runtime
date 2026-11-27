# conf

The workspace's files, laid out as the factory reads them: `repos.toml` (the repos a job can target, their context
repos and their MCP servers), `mcp-servers.json` (the MCP catalog), `workspace.md` (the workspace's rules, which follow
the factory's own workspace file), `playbooks/` (the workspace's own playbooks, which the factory loads beside its
built-in ones, [docs/specs/playbooks.md](../docs/specs/playbooks.md) R1) and `docs/` (their specs). The image copies
this directory to `/opt/factory/conf/` ([docs/specs/worker.md](../docs/specs/worker.md) D29, R23, R31).

`uv run srt conf check conf/` checks the files as the factory reads them
([docs/specs/clients.md](../docs/specs/clients.md) R2), and [examples/conf/](../examples/conf/README.md) documents
their format.

The directory leaves runtime in a later step; then only how the files arrive changes, not the code.
