# conf

The workspace's files, laid out as the factory reads them: `repos.toml` (the repos a job can target, their context
repos and their MCP servers), `mcp-servers.json` (the MCP catalog) and `workspace.md` (the workspace's rules, which
follow the factory's own workspace file). The image copies this directory to `/home/richter/factory/conf/`
([docs/specs/worker.md](../docs/specs/worker.md) D29, R23, R31).

The directory leaves runtime in a later step; then only how the files arrive changes, not the code.
