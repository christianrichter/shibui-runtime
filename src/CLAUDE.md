# The factory's package

The package `src/shibui_runtime/factory/`. Each package's spec names its modules in its **Code** line, and each
module's docstring cites the requirements it builds.

```
contracts.py               The messages, S3 keys (contracts.md), the shapes and limits the parts share;
                           schemas.py: `make schemas`
repos.py                   The repos a job can target, their context repos and their MCP servers (worker D29 to D31),
                           from the workspace's repos.toml, read through REPO_URLS, REPO_CONTEXT and REPO_MCP_SERVERS
                           (the worker for a job whose spec has no `workspace`, worker R43; the orchestrator and the
                           render for a repo no `Workspace` has, orchestrator D60); a repo's forge and clone path,
                           git's credential helper
proc.py, redact.py         A command in its own process group (the worker's setup, the router's call); the secrets'
                           redaction (worker R19)
storage.py                 S3 (worker R2, R12, R20; inputs R6, R13; api R26), shared with the API
api_models.py              The API's request and response models; the Linear adapter reads its answers with them
checks.py                  The checks of the API's requests, shared with the orchestrator's run call (orchestrator
                           D46): POST /tasks's, a reply's, an approval's, a cancel's, the files'; a CheckError; the
                           check of the repo is the caller's (api R34's, orchestrator R70's), with the targets of a
                           workspace's spec and the refusal both share
api_client.py              The API's HTTP and SSE client: srt, the Linear adapter
workspaces.py              orchestrator R65: a workspace's check and its version, which the orchestrator's workspace
                           call and start, testing.py's Story and srt conf check share (clients D23); it reads no
                           database and no file
worker/                    worker.md: one job per container, the image's entrypoint
sidecar/                   worker.md D49: the result sidecar of each worker's pod, which patches the job's JobResult;
                           the standard library and httpx, and nothing of the factory
store/                     store.md: migrations/NNNN_<name>.sql (the tables' one home; applied files never change)
api/                       api.md
orchestrator/, router/     orchestrator.md; router/: the router's call, its frame, the guards, the attempt
playbooks/                 playbooks.md: loading, checking, rendering; template.py: a task's job template
client/                    clients.md: srt
linear/                    linear.md: the Linear adapter, with its own record (record/)
envfile.py                 Claude Code's credential, the token or the API key, exactly one, from .env.docker or the
                           worker's environment (orchestrator R40, worker R2, clients R12)
testing.py                 playbooks.md R19: what a workspace playbook's tests need (Story, the rows and the clock, the
                           checks, RESTATED); it imports only contracts, playbooks, store and workspaces, and no
                           pytest
```

The packages `api/`, `orchestrator/`, `worker/`, `sidecar/`, `linear/` and `client/` are leaves that nothing imports;
what two parts share lives in a flat module of `factory/`, and `contracts.py` may be imported everywhere. The table of
which module may import which has its one home in `tests/test_factory_imports.py`, which checks it. Nothing in the
package imports `testing.py`: it is for the tests of a playbook, runtime's and a workspace's (no row of the table lists
it).
