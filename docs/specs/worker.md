# Worker

- **Milestone:** M1; M3 (a cancel stops a running job, the workspace rules); M5 (the worker as a k8s Job); M7 (the job
  from a file the operator mounts, exit 5); M8 (the outcome as the termination message, the ready and alive files);
  M8b (the result handed to the pod's sidecar, which writes it into the job's `JobResult`); M9 (the stop on SIGTERM,
  and from its cleanup no cancel through the status events); M10 (D29's workspace playbooks as `Playbook` resources);
  M11 (the live output as log lines, and no broker); M12 (the job's part of its `Workspace` in its spec, D54).
- **Status:** its row in [README.md](README.md) ("The specs").
- **Code:** `src/shibui_runtime/factory/worker/`, and modules it shares in `src/shibui_runtime/factory/`: `repos.py`
  (until M12's cleanup the conf directory, and the target repos, their context repos and their MCP servers from its
  `repos.toml`, D29 to D31; the clone paths, the forge, git's credential helper), `proc.py` (a setup command in its own
  process group, D19; shared with the router's call), `redact.py` (R19's redaction), `envfile.py` (R2's check of Claude
  Code's credential, shared with the orchestrator and `srt replay`) and `storage.py` (S3, shared with the API,
  [inputs](inputs.md) R6 and [api](api.md) R26). From M8b the result sidecar, `src/shibui_runtime/factory/sidecar/`
  (D49). Contracts: [contracts.md](contracts.md).

## The task

The worker runs one job spec in one container and exits. It reads the spec from its job file, checks out the repo,
restores the session it continues, runs Claude Code headless with the job's result schema, logs what happens, uploads
the session and the job's files to S3, from M8b hands a finished job's result to its pod's sidecar, which writes it into
the job's `JobResult`, and writes its outcome as its container's termination message (M8). It keeps
nothing: no mounts but its job file and, until M12's cleanup, the workspace's files (R24), no memory, no database. The
[operator](operator.md) starts it and delivers the job (D42), and its log shows what it does (R42). From M9 it stops on
SIGTERM, which a cancel sends it when the operator deletes its `FactoryJob` (D50); from M11 it reaches no broker (D52);
from M12 its job's spec carries its part of its workspace: the repo's URL, the context repos, the MCP servers' entries
and the rules (D54).

## Decisions

- **D1** The worker wraps the Claude Code CLI (`claude -p`), not the Agent SDK (Christian, Nov 1 2026).
- **D2** The result comes through `--json-schema`; the `report_result` MCP server is not used (Christian, Nov 1 2026).
- **D3** The session ID is set from outside (Christian, Nov 1 2026).
- **D4** Sessions and artifacts live in AWS S3, eu-central-1 (Christian, Nov 1 2026).
- **D5** No mounts, no Claude Code memory, no database access (Christian, Nov 1 2026; DESIGN.md principle 6).
- **D6** Replaced by D42 (M7, Dec 7 2026): the job comes as a file, and there is no message to acknowledge.
- **D7** The repo sits under the factory's own root, `/home/factory/work/<repo>` (Christian, Nov 25 2026): the factory
  and the host are separate setups. It replaces the host's layout, chosen so that a pulled session would open on the
  host with `claude -r`; a job's paths needn't match the host's, as a target repo showed: its jobs ran at another path
  than its host checkout, and its blog-post tasks worked (Nov 23 2026).
- **D8** Claude Code's config directory is the container's own `~/.claude`: one container runs one job, so it is per job
  already. `CLAUDE_CONFIG_DIR` would only matter for a worker that runs several jobs (proposed with this spec;
  Christian, Nov 2 2026).
- **D9** No pre-cloned repos for the factory worker: each job clones its own repo only, so the factory needs no private
  code in the image, the clones can't go stale, and nothing is rebuilt when a target repo changes (Christian, Nov 2
  2026). Each job makes a full clone of its own repo, and of its context repos (D30), where a job with
  credentials made partial ones: one clone mode for these clones instead of two, and as fast as a partial clone or
  faster for all eight targets, 0.6 to 2.9 seconds against 1.0 to 4.0, each repo's median (Christian, Nov 15 2026).
  Its cache part, `make init` from a uv package cache built into the image, is replaced by D28 (Nov 13 2026).
  D30 adds the repo's context repos, cloned at master beside it, read-only (Nov 13 2026).
- **D10** Replaced by D42 (M7, Dec 7 2026): the operator starts a worker at a time for each `FactoryJob`.
- **D11** The factory worker is the image's entrypoint, and nothing runs before it: no reset of other repos, no `make
  init` but the job's (R9), no shared `local_state`, no plugin install at the start (D26) (from the spec check;
  Christian, Nov 2 2026).
- **D12** No workspace rules but the factory's: a job loads its repo's CLAUDE.md and the factory's workspace file
  (D21), never the host's workspace file, which is written for sessions on the host (`local_state`, worktrees, `.local`
  credentials) and would contradict the factory (Christian, Nov 2 2026). What the factory's file holds: D35.
- **D13** Replaced by D26 (Nov 6 2026); D11 keeps that no plugin is installed when a container starts.
- **D14** A target repo's hooks don't run in a job. They are conveniences for interactive sessions (a
  SessionEnd hook that commits and pushes to master, for one), and the factory has its own guards (from the spec
  check; Christian, Nov 2 2026).
- **D15** A job gets only the MCP servers its tool policy names, from the workspace's catalog
  (`mcp-servers.json`, D29; from M12 its `Workspace`'s `mcpServers`, whose entries the job's spec carries, D54); a
  repo's `.mcp.json` is ignored (from the spec check; Christian, Nov 2 2026). The render adds the servers of the job's
  repo to that policy, and the catalog's rules are D31's (Nov 13 2026).
- **D16** Effort is set per job (`effort`, passed as `--effort`). Without it the image's setting holds, today `max`
  with thinking always on (`docker/settings.json`) (from the spec check; Christian, Nov 2 2026).
- **D17** The S3 bucket and the workers' AWS identity were created by hand for M1, with one-off AWS CLI commands that
  aren't versioned; nothing in this repo creates or changes them. Later a small Terraform project in the deployment's
  infrastructure manages the factory's cloud resources, importing these (Christian, Nov 2 2026).
- **D18** Claude Code and the job's setup commands (`git`, and `make init`, which runs the repo's code at the job's ref)
  don't get the worker's own credentials in their environment: it is the worker's without every `AWS_*` and
  `FACTORY_*` variable, so nothing in a job picks them up by itself (an `aws` call, an SDK that reads `AWS_*`). It
  is no boundary: the job's commands run as the worker's user, so a tool that reads the
  worker's `/proc/<pid>/environ` gets them, and with them could overwrite objects in the bucket (DESIGN.md
  "Security"). That risk is accepted for
  now; running the job's commands as a second user would close it. `GITHUB_TOKEN` and `GITLAB_TOKEN` stay, for `gh` and
  `glab` (taken while implementing, by the implementing session, Nov 2 2026; extended to the setup commands, and the
  risk accepted by Christian, the same day). The setup commands get neither `CLAUDE_CODE_OAUTH_TOKEN` nor
  `ANTHROPIC_API_KEY`, with credentials and without, while Claude Code gets the one given (R3, R15) (Christian, Nov 15
  2026; the API key: Christian, Dec 1 2026).
- **D19** Each setup command (`git`, `make init`) has a limit of 15 minutes; a hanging one would keep its job alive on
  its alive file (R37) until its Job's deadline ([operator](operator.md) D9). At the limit it is killed with what it
  started (it runs in its own process group), and the job fails with `setup`. A command's exit ends it even while a
  process it started holds its output; that process is killed with the group after 10 seconds, and the output is read
  for up to 10 seconds more; one that left the group is left behind (taken while implementing, by the implementing
  session, Nov 2 2026).
- **D20** Replaced by D50 (M9's cleanup, D51): a cancel reaches the worker as SIGTERM, which stops the job without an
  outcome; the worker listens for no status event.
- **D21** (M3) The workspace rules reach a job as a file the worker writes above the repo,
  `/home/factory/work/CLAUDE.md`, for every job: the image's factory workspace file, then the workspace's rules
  (D35), then the lines naming the job's context repos and MCP servers (R31)
  (Christian, Nov 3 2026, the file's making proposed with this spec the same day; the context and MCP lines from D30
  and D31, Nov 13 2026; for every job, and without the host's shared rules file, from D35, Nov 18 2026; the
  workspace's rules from D35, Christian, Nov 24 2026).
- **D22** (M3) A job whose tool policy says `credentials: false` runs without the GitLab and GitHub tokens: Claude Code
  gets neither in its environment, and git finds no token: the global config holds none (D32), and the environment lacks
  both (R32). A deny list holds against the commands it names, not against a job with Bash and a token (a `curl` to
  GitLab's API merges as well as `glab mr merge`), and the review job runs any Bash on untrusted diffs and needs no
  token (Christian, Nov 3 2026; [contracts](contracts.md) D9). Accepted (Christian, Nov 3 2026): `.env.docker`'s other
  secrets, its X API keys (`X_CONSUMER_KEY`, `X_CONSUMER_SECRET`, `X_BEARER_TOKEN`, `X_ACCESS_TOKEN`,
  `X_ACCESS_TOKEN_SECRET`) and its email server's password (`MCP_EMAIL_SERVER_PASSWORD`), which nothing in the factory
  reads, aren't dropped and reach every job, the review job included.
- **D23** Removed (M9's cleanup, D51): the worker declares no status queue.
- **D24** The worker creates `local_state/` in every clone, as an empty directory, so a job's scratch files have their
  place ([playbooks](playbooks.md) D47) (Christian, Nov 5 2026). Every target repo's `.gitignore` lists `local_state`;
  the worker doesn't check it; [RUNTIME.md](../RUNTIME.md)'s "Adding a target repo" asks for it. D11's "no shared
  `local_state`" means the host's shared one, which stays absent: an empty directory per clone doesn't contradict it.
- **D25** A job reaches the rest of the factory only with credentials no job gets (Christian, Nov 5 2026; on k8s, Nov 9
  2026; from M11 there is no broker, [contracts](contracts.md) D33): the API asks for a token ([api](api.md) D16), and
  Postgres for a password ([store](store.md) R23). Approvals come only through the API.
  - Jobs running at once share a node's bridge, and a job is root through the image's `sudo`. With `NET_RAW` it could
    spoof ARP on that bridge and read or forge another pod's plaintext traffic, so the worker drops it ([k8s](k8s.md)
    R4). The drop stays though a worker's own plaintext AMQP, its first reason, went with M11 (Christian, Dec 17
    2026): it costs nothing. Accepted: one job can reach a port another has open, while no job serves anything.
  - Accepted, with no firewall: a job reaches every pod and Service of the cluster, the LAN, the tailnet and the host's
    ports open on all interfaces ([k8s](k8s.md) D1, R17).
- **D26** The image installs no plugin (Christian, Nov 6 2026). A private plugin left it, with the Dockerfile's step
  that added its marketplace and installed it: no playbook uses it, its skill list misled a review, and its skills
  assume the host's checkout, so they can't run in a job. The Claude Code step's `claude plugin marketplace add` of the
  two public marketplaces, `anthropics/claude-plugins-official` and `anthropics/knowledge-work-plugins`, stays: it
  installs nothing. Replaces D13. D11's "no plugin install at the start" still holds. Since Nov 13 2026 the plugin's
  repo is a target repo (R9): a job clones it like any other, and the image holds no clone of it (R23).
- **D27** The factory's workspace file holds the principle *Build the least that meets the spec* (Christian, Nov 11
  2026), its text in `docker/workspace.md` (R31), so every job of every playbook reads it from one place;
  software-change's plan, implement and fix point to it by its title ([playbooks](playbooks.md) D38). The worker
  writes the file for every job (R31), so no prompt carries a copy. It stays in `docker/workspace.md` when the
  workspace's rules move to the workspace's own file, its `workspace.md` (D35), since those prompts point to it by its
  title (Christian, Nov 24 2026).
- **D28** The image holds no uv cache, and a job's `make init` downloads its dependencies from PyPI (Christian, Nov 13
  2026). This replaces D9's cache part. The cache was for a factory on a laptop with an unreliable connection; the
  cluster is on a steady line, where a `uv sync` without a cache takes seconds (on the host: five target repos, runtime
  among them, from 1.6 s to 8.0 s, the slowest with 710 MB; Nov 13 2026). So the build needs no secret and clones no
  repo (R23). Accepted: a PyPI outage fails a job's setup (reason `setup`), and the router asks Christian
  about the failed job. Every target repo keeps its `make init`, which the worker runs in every job's clone (R9).
- **D29** The repos a job can target are in one file, the workspace's `repos.toml`, one table per repo with its URL,
  which every component reads through the factory's `repos.py`: the worker (R9, R33), the API, the orchestrator and the
  Linear adapter (Christian, Nov 13 2026): the list stood in code, the Dockerfile, tests, specs and docs; the specs and
  docs point to the file. Adding a repo: `docs/RUNTIME.md`, "Adding a target repo". A table's optional `context` key
  lists its context repos (D30), read through `REPO_CONTEXT`, and its optional `mcp_servers` key its MCP servers (D31),
  read through `REPO_MCP_SERVERS`.
  - (M12) Until M12's cleanup ([contracts](contracts.md) D37): from M12 a deployment's workspace is a `Workspace`
    resource ([operator](operator.md) D37), and a factory may have several. The orchestrator checks and records each
    ([orchestrator](orchestrator.md) D56), and the file, the conf directory and everything this item says about them
    serve only a repo that no `Workspace` has as a target, whole, never mixed with a `Workspace`'s
    ([orchestrator](orchestrator.md) D60). A job of a repo a `Workspace` has carries its part of it in its spec and
    reads none of the conf directory's files (D54). The cleanup takes the file's reading out of `repos.py` and every
    component (Christian, Dec 20 2026). Why: a workspace's change then needs no deploy of the chart and restarts no
    pod.
  - The conf directory (Christian, Nov 24 2026): the workspace's files, `repos.toml`, the MCP catalog `mcp-servers.json`
    (D15) and the workspace's rules `workspace.md` (D35), laid out as the factory reads them, in the format
    `examples/values.yaml` documents, and its own playbooks, `playbooks/` ([playbooks](playbooks.md) R1; Christian, Nov
    25 2026). `repos.py`'s `CONF_DIR` is `/opt/factory/conf/`, or `FACTORY_CONF_DIR` when set, which the tests set, and
    which `srt replay` also reads on the host for the workspace's playbooks ([clients](clients.md) R12): the image, the
    chart and the env files don't set it. The package ships no `repos.toml`, `docker/` holds no catalog, and the image
    holds no workspace (R23): a deployment's workspace is its `Workspace`s and, until M12's cleanup, its values'
    `workspace` ([k8s](k8s.md) D35), and its playbooks are `Playbook` resources ([playbooks](playbooks.md) D61).
  - On k8s the files arrive through the chart ([k8s](k8s.md) D34, [k8s](k8s.md) D35): its ConfigMap `factory-conf`,
    rendered from the values' `workspace`, gives `repos.toml` to the API, the orchestrator and the Linear adapter, and
    `repos.toml`, `mcp-servers.json` and `workspace.md` to every worker, mounted file by file at their paths under
    `/opt/factory/conf/`. The image holds nothing beneath them, so `/opt/factory/conf/` in a pod holds only what is
    mounted, and a workspace's playbooks in the API and the orchestrator are those the orchestrator records from
    `Playbook` resources ([playbooks](playbooks.md) D61).
  - `repos.py` loads `CONF_DIR`'s `repos.toml` once, on first use (`repo_maps`), and serves `REPO_URLS`, `REPO_CONTEXT`
    and `REPO_MCP_SERVERS` from it: the API imports the names, so it loads the file at its import and a broken one
    fails its start; the orchestrator reaches it at its first use, a task's check of its repo
    ([orchestrator](orchestrator.md) R70) or a render, which reads the map when it renders, so a broken one fails there
    (accepted); the worker reads it in a job's setup; `srt` never reads it, so it works on the host without a
    workspace, and from M12's step 3 the Linear adapter neither ([linear](linear.md) D33).
  - Without a workspace, the services stop at start (Christian, Nov 25 2026): a missing file gave a traceback
    at import, or the orchestrator's failure at its first render. `repos.py`'s `missing_workspace_file` gives the one
    line `<path> is missing: FACTORY_CONF_DIR names the workspace's directory (default /opt/factory/conf)`. The API's
    and the orchestrator's `__main__.py` (until M12's step 3 the Linear adapter's too) call it before they import their
    `main`, and without `CONF_DIR`'s `repos.toml` end with that line on stderr and exit 1, no traceback; the
    orchestrator now stops at start, not at its first render. The worker reads the repo maps in a job's setup, not at
    import: a missing `repos.toml`, `workspace.md` (R31), or MCP catalog for a job that names servers (R14) fails the
    job with `setup` and that line as the detail, and a broken `repos.toml` fails the setup too; its configuration
    check (R2) doesn't read them. Nothing else is checked at start: a broken `repos.toml` still fails the API at import.
    From M12's step 3 ([contracts](contracts.md) D36) the Linear adapter reads no `repos.toml` and its start doesn't
    ask for it ([linear](linear.md) D33); a job with the spec's `workspace` reads none of the three files (D54).
  - `srt conf check <dir>` ([clients](clients.md) R2) checks a workspace's files, and `srt conf check --values <file>
    <dir>` the workspace of a values file for the chart; a deployment can run it on its own values. runtime's tests
    run it with `--values` on `examples/values.yaml`, an example values file that documents the format, with its
    playbook under `examples/`, which nothing in the factory reads and the image doesn't copy. (M12) From M12's step 2
    it also checks each `Workspace` file of `<dir>/workspaces/`, `examples/workspaces/example.yaml` among them
    ([clients](clients.md) D23).
  - The factory's tests run against a fixture workspace with made-up repos (`tests/fixtures/factory/conf/`, through
    `FACTORY_CONF_DIR`), and compute their expectations from its file.
- **D30** Each target repo has a static list of context repos, its table's `context` key in the workspace's `repos.toml`
  (D29; from M12 its repo's `context` in its `Workspace`, [operator](operator.md) D37), and every job gets its repo's
  context repos beside its clone, read-only, at master's commit when the job starts (R33) (Christian, Nov 13 2026): a
  job cloned one repo and could read no other, which blocked cross-repo work and research.
  - Each name in a list is another repo of the file; (M12) in a `Workspace`, another of its targets or one of its
    `contextRepos`, repos that are read there and are no target there ([orchestrator](orchestrator.md) R65), whose
    names and URLs the job's spec carries (D54). A list isn't chosen per task, per Linear label or per playbook:
    changing one means changing the file or the `Workspace`, which reaches the next job; a running job keeps its
    spec's. Nothing is pinned per task.
  - Read-only in three ways (R14, R33): the context repos reach Claude Code as `permissions.additionalDirectories` in
    the job's `--settings` JSON, which lets it read them; the same JSON denies `Edit` under each; and each clone's push
    URL is a path under `/dev/null`, so `git push` fails at once and locally.
  - Not `--add-dir`: it loads an added directory's `.claude/skills/`, `.claude/commands/`, `.claude/agents/` and its
    settings' `enabledPlugins` (Claude Code's docs, and I12 on 2.1.316), while `additionalDirectories` grants file
    access only and loads none of the directory's configuration (Christian, Nov 13 2026), even with
    `CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD=1`; a job that reads a context repo's CLAUDE.md with Read sees a plain
    file.
  - It is no sandbox: implement and fix hold tokens and Bash, and a deny rule holds against Claude Code's file tools and
    the file commands and redirections it recognizes in Bash, not against a script that writes files itself, nor against
    a commit in a context repo, which only the push URL keeps in the container. It keeps a job from changing another
    repo by accident.
  - Accepted: shape, plan and research can't run `git -C` on a context repo's history, since their tool policies allow
    no such command (a follow-up for the playbooks).
- **D31** Each target repo has a static list of MCP servers from the catalog (D15), its table's `mcp_servers` key in
  the workspace's `repos.toml` (D29; from M12 its repo's `mcpServers` in its `Workspace`, whose own `mcpServers` is the
  catalog, [operator](operator.md) D37), and every job of that repo gets them: the render merges them into the job
  spec's tool policy (R34, [playbooks](playbooks.md) D43) (Christian, Nov 13 2026): no template named `docs-search`, so
  no job could query it.
  - A list isn't chosen per task or per template beyond what the templates already name: changing one means changing
    the file or the `Workspace`, reviewed in the workspace's repo. Each name is a key of the catalog's `mcpServers`.
  - The catalog's rules (Christian, Nov 13 2026): remote HTTP servers only, no local commands (`npx`, `uvx`), which
    would run fetched code with the job's tokens; no server that needs an interactive login (such as Linear's) or acts
    outward (such as email); adding a server is a change to the workspace's `mcp-servers.json`, or from M12 to its
    `Workspace`'s `mcpServers`, reviewed there too ([RUNTIME.md](../RUNTIME.md), "The MCP catalog"). Nothing checks an
    entry's content: the rules are for whoever changes the catalog. A repo's own `.mcp.json` stays ignored (D15): it
    serves interactive sessions, and a job's branch could change it.
  - (M12) An entry names a secret as `${NAME}`, a header's value as `Bearer ${NAME}` for one, never the secret itself,
    which would stand in the `Workspace`, in the record and in every `FactoryJob`'s spec (D54,
    [store](store.md) R42). `NAME` is a variable of the workers' environment, a key of `factory-env-docker`
    ([k8s](k8s.md) R9), but not one starting with `AWS_` or `FACTORY_`, which D18 keeps from Claude Code, nor
    `ANTHROPIC_API_KEY` or `CLAUDE_CODE_OAUTH_TOKEN`, Claude Code's credential, which no server gets (the one given
    reaches Claude Code, D18), nor `GITHUB_TOKEN` or `GITLAB_TOKEN`, which a job without credentials lacks (R32). Claude
    Code fills it in from its environment when it reads `--mcp-config` (R14), and sends the text `${NAME}` as it is when
    the variable is missing (Claude Code 2.1.353, checked Dec 20 2026: the job ran on, the server listed as `failed` in
    its `init` event), so a server that asks for the secret refuses it, and the job runs without that server's tools. A
    name ends in `_TOKEN`, `_KEY`, `_SECRET` or `_PASSWORD`, so that R19 keeps its value, of at least 8 characters, out
    of what the worker writes. Every job gets the variable, as it gets D22's other secrets. Nothing checks an entry for
    a secret written out (Christian, Dec 20 2026). Why: from M12 the catalog is the record's and every job's spec's, no
    longer a file mounted into the workers alone.
  - A server's tools work in a headless job only with the allow rule `mcp__<name>`, which allows every tool of the
    server; without it, every call is refused (Claude Code 2.1.316). So the render adds `mcp__<name>` for each of the
    repo's servers ([playbooks](playbooks.md) D43).
- **D32** Git gets the GitHub and GitLab tokens through credential helpers that read them from git's environment, not
  from URLs in the global config that hold them (Christian, Nov 13 2026): the URLs
  `url.https://x-access-token:<token>@github.com/.insteadOf` and `url.https://oauth2:<token>@gitlab.com/.insteadOf` put
  a token into `git remote -v`, `git config -l` and git's own error messages, and from there into an uploaded transcript
  (D33). Checked by Christian on Nov 14 2026 in the image (git 2.43.0, `/bin/sh` dash): no token in the config, in `git
  remote -v` or in any output, and without the tokens a private GitLab repo fails at once, with no prompt.
  - R4's entries, in R4's order, built by `credential_helper` in `repos.py`: an empty `credential.helper` comes first,
    since git reads helpers in the files' order and an empty value clears every helper read before it, so after the
    per-forge helpers it would clear them too; the rewrite of `git@github.com:` to `https://github.com/` holds no token,
    so an SSH-style URL goes through the helper too.
  - What runs with the tokens in its environment authenticates: the worker's setup git commands (R9), and with
    credentials `make init` and Claude Code's tools (R15, D18). A job without credentials has neither (R32), and the
    helpers answer an empty password.
- **D33** Before it uploads a job's session (R20), the worker replaces each of R19's secrets with `***` in the
  transcript and in every file of the session's directory (Christian, Nov 13 2026): R19 redacted only
  `stream.jsonl` and `stderr.log`, while the transcript holds a tool's output in full (D32's leak). Each file goes
  through a byte-exact round trip (R20), so every file is treated alike and none is guessed to be binary; a file whose
  read or write fails isn't uploaded (proposed in shaping): a failed redaction must not send a token to S3.
  - Only the job's own session: a fork's source is neither redacted nor uploaded. A later job that resumes the session
    restores the redacted copy, which resumes (`claude -p --resume`), and gets its tokens through its environment.
  - Every artifact is redacted too (R20; Christian, Nov 15 2026). The structured output reaches Postgres from the
    redacted `result.json` (D48).
  - R19's list of secrets holds, besides the two tokens and Claude Code's credential, every credential-named variable
    of the worker's environment (Christian, Dec 18 2026). Why: `.env.docker`'s other secrets reach every job (D22),
    and went unmasked into the pod's log, the transcript and the artifacts, as when a job runs `env`.
- **D34** Every live line is redacted before it is written (Christian, Nov 15 2026, for the job events; for the live
  lines, Christian, Dec 17 2026): a tool's output in a `tool_result`, from `env` or an error message, can hold a token,
  and the log is read by people and, in a failed worker's tail, by the record (D53).
  - One place does it, the live log (`worker/live.py`, which takes the worker's one redactor, of R19's list of
    secrets): each secret becomes `***` in each text of a block. Only then are a tool's input and result cut at 2,000
    characters (`PREVIEW_CHARS`, R42), so a cut never leaves part of a secret. The parser (R16) hands the live log
    whole blocks.
  - (M11) A secret is redacted whole, since each block comes whole: the gap the job events accepted until M11, a
    secret that two consecutive deltas carried in pieces, went with the deltas. `stream.jsonl`'s redaction (R20) still
    handles that case there.
- **D35** The factory's workspace file, `docker/workspace.md`, and the workspace's rules, the workspace's
  `workspace.md` (D29; from M12 its `Workspace`'s `rules`, which the job's spec carries, D54), hold every rule a job of
  any repo follows that no target repo owns, R31 lists them (Christian, Nov 18 2026).
  - The split (Christian, Nov 24 2026): `docker/workspace.md` holds what holds for every job of the factory, whatever
    the workspace, and names no workspace's repo and no person; the workspace's rules hold the workspace's own, this
    workspace's habits and Shibui's lines, which live in a deployment's `Workspace`, as its `rules` (until M12's
    cleanup, for a repo no `Workspace` has, in its values, as `workspace.rules`), while the factory's file stays with
    the factory. (M12) A factory may have several workspaces, and a job gets its own workspace's rules alone, the
    workspace whose target its repo is ([orchestrator](orchestrator.md) R70).
  - A rule about one subject (a repo's workflow, SQL, content) lives in the repo that owns it, which a job reads in its
    clone or, when its repo has that one as a context repo, beside it (D30).
  - This replaces the host's shared rules file that the factory's file inlined at a commit the orchestrator pinned per
    task (D21, [orchestrator](orchestrator.md) D20): each file now serves one kind of session, these the factory's jobs
    and the host's workspace file the interactive sessions on the host; nothing is pinned per task.
- **D36** Every job's clone of its own repo leaves out the repo's Claude Code configuration, through a non-cone sparse
  checkout (R35; Christian, Nov 17 2026); D37 replaced its list and its patterns (Nov 19 2026). Claude Code
  uses a repo's `env` block, helper commands such as `apiKeyHelper`, and a project skill's hooks and `allowed-tools`
  even in a folder that was never trusted, and with 2.1.325 and the worker's flags (R14) a repo's `env` reached the
  session, so an implement job's branch, which review, fix and report check out next, could carry one such as
  `ANTHROPIC_BASE_URL`.
  - A task that must change a path D37's patterns leave out isn't a factory task: Christian makes such changes by hand.
    On git 2.43.0: `git add <path>` on such a path refuses it, with a non-zero exit; a file a job writes at such a path
    committed at the ref, `git add -A` and `git commit -a` skip silently, with exit 0; at such a path not committed at
    the ref, `git add -A` stages everything else, then exits 1 with the sparse-checkout warning. Nothing more is built
    for this case.
  - The flags stay: `disableAllHooks` (D14) and `--strict-mcp-config` (D15), and R14 is unchanged. The context repos
    keep their full checkout: nothing of them loads (D30).
- **D37** In the job's clone, every `.claude/` folder, at any depth, keeps only `rules/` and `CLAUDE.md`; a symlink
  named `.claude`, at any depth, and the root `.mcp.json` are left out too, by R35's patterns, whose one home in code is
  `SPARSE_PATTERNS` in `worker/repo.py` (Christian, Nov 19 2026). They replace D36's list and its patterns,
  which a nested `sub/.claude/skills/`, a symlink at `.claude/skills` and a `.claude` that is itself a symlink got
  around (checked Nov 19 2026); a denylist also lets through anything a later Claude Code version reads from `.claude/`.
  D38 added two patterns at their end (Nov 19 2026).
  - `rules/` and `CLAUDE.md` are the instruction files Claude Code loads from a `.claude/` folder, the same ones R10
    checks above the repo. A symlink at or under `.claude/rules`, or at `.claude/CLAUDE.md`, is kept: rules and
    CLAUDE.md are content the job is meant to read.
  - A symlink named `.claude` is a single index entry: `!**/.claude` drops it and no pattern adds it back, so it is
    dropped whole, with any rules behind it.
  - No check runs after the checkout, and nothing fails the job: the clone drops these paths and the job continues, as
    with D36.
  - Claude Code's Edit and Write tools refuse a job's edits under `.claude/` as a "sensitive file"; allow rules for
    those paths in `--allowedTools` don't lift the refusal, only `--permission-mode auto` does (checked on a file under
    `.claude/rules/` in three `job` tasks, Dec 7 2026, Claude Code 2.1.316, `acceptEdits`). The factory doesn't lift the
    guard, and a job doesn't edit files under `.claude/`: a change to a rule, or to a `.claude/CLAUDE.md`, goes into the
    MR's description, for Christian or a host session to push onto its branch (Christian, Dec 6 2026). A job edits a
    `CLAUDE.md` file outside `.claude/` like any other file. `git add -A` stages changes and new files under
    `.claude/rules/` and `CLAUDE.md` files, nested ones included. Anything else written under a `.claude/` folder
    behaves as D36 describes.
- **D38** Every `.claude/` folder nested anywhere below a `.claude/<folder>/` stays out of the job's clone, its `rules/`
  and `CLAUDE.md` included: D37's patterns get two more at their end, `!**/.claude/*/**/.claude/rules` and
  `!**/.claude/*/**/.claude/CLAUDE.md` (R35; Christian, Nov 19 2026). D37's add-backs match at any depth, so
  they brought back a `.claude/rules/` or `.claude/CLAUDE.md` nested inside a folder D37 leaves out, and with Claude
  Code 2.1.328 such a file under `.claude/commands/` or `.claude/agents/` was listed as a command or a subagent. Git
  decides a file by the deepest folder of its path that a pattern matches, and among the patterns that match that folder
  the last one wins: hence the two patterns at that depth, and last.
  - A `.claude/` folder nested inside `.claude/rules/` is left out too, for example
    `.claude/rules/deep/.claude/rules/x.md`: no repo has one, and this keeps the patterns simple.
  - A file a job writes under such a nested folder behaves as D36 describes.
- **D39** The image holds Ruby 3.4 from the Launchpad PPA `ppa:mubiinc/ruby`, with bundler and Ruby's headers, and no
  gems (R23; Christian, Nov 22 2026): a target repo's jobs run `make init` (`bundle install`) and check a change with
  `bundle exec jekyll build`, and 3.4 is the minor version its site builds with; Ubuntu 24.04's own Ruby is 3.2.
  - The Dockerfile installs the package `ruby3.4`, named by its minor version and not an exact build: the PPA publishes
    only its newest build, so a pin of an exact build would break the build at its next upload. The package holds
    `ruby`, `bundle` and `gem` in `/usr/bin`, so the image adds no links, and Ruby's headers under
    `/usr/include/ruby-3.4.0`, since the PPA has no headers package (checked Nov 22 2026): the site's gems with native
    extensions compile against them, with the image's `build-essential`.
  - After the install, the build fails with a message unless `ruby -v` starts with `ruby 3.4.`, `bundle -v` runs and
    `ruby.h` exists under `RbConfig::CONFIG["rubyhdrdir"]`, as it checks glab's version.
  - The PPA is added as the GitHub CLI repo is, in the Dockerfile's first `RUN`. Its signing key comes
    with `curl -fsSL` from `https://keyserver.ubuntu.com/pks/lookup?op=get&search=0x<fingerprint>`, and the build fails
    unless `gpg --show-keys --with-colons` finds exactly one primary key in it, with that fingerprint; `gpg --dearmor`
    writes it to `/etc/apt/keyrings/mubiinc-ruby.gpg`, made readable with `chmod go+r`, which the source line `deb
    [signed-by=/etc/apt/keyrings/mubiinc-ruby.gpg] https://ppa.launchpadcontent.net/mubiinc/ruby/ubuntu noble main`
    names. The fingerprint is pinned in one place, the build argument `RUBY_PPA_FINGERPRINT`, as Launchpad's API gives
    it (`signing_key_fingerprint`). No `add-apt-repository` and no `gpg --recv-keys`.
  - The image holds no gem and no gem cache: a job's `make init` installs its repo's gems into its clone, as D28's jobs
    install their Python dependencies.
- **D40** The name and e-mail every job's commits are authored with are a deployment's settings, the chart's values
  `git.name` and `git.email`, passed to the worker as `FACTORY_GIT_NAME` and `FACTORY_GIT_EMAIL`, which it writes as
  R4's entries 5 and 6, in R4's order (Christian, Dec 2 2026). Why: R4 fixed one identity in the code, the same in
  every deployment, whose e-mail named the first deployment's company's domain, and runtime is being open-sourced.
  - The default is `Claude` and `claude@localhost`: it works without a setting and names no real domain. A deployment
    sets its own, for example a bot account's address, so that its forge links the commits to that account.
  - The default lives in the worker's configuration (`Config.from_env` in `worker/config.py`): an unset or empty
    variable takes it, as `AWS_REGION` does. The chart's `git.name` and `git.email` are empty by
    default, and the workers' Job template renders each variable only when its value is set ([k8s](k8s.md) R4, D35),
    so with the default values it renders neither.
- **D41** The worker and the API reach S3 with the credentials of boto3's default chain: keys in the environment, EKS's
  web identity (IRSA) or EKS Pod Identity. Of the S3 variables, both require only `FACTORY_S3_BUCKET` (Christian, Dec 2
  2026). With `FACTORY_AWS_ROLE_ARN` set and not empty, `storage.s3_client` assumes that role with STS `AssumeRole`,
  with the chain's credentials, and builds the S3 client on the temporary credentials, which refresh themselves before
  they expire; empty or unset, the client is the chain's, as before (Christian, Dec 2 2026). Why: a deployment can keep
  the bucket's permissions on a role, reached on a local cluster from a key that can do nothing but assume it, and on
  EKS from the pods' ServiceAccount ([k8s](k8s.md) D35); a job runs for hours, longer than the role's credentials last.
  The factory names its own variable since boto3 reads `AWS_ROLE_ARN` only beside `AWS_WEB_IDENTITY_TOKEN_FILE`, and
  takes keys in the environment before any other source.
  - The assume is lazy: building the client calls neither S3 nor STS. The first request assumes the role, and a
    request within botocore's refresh window, 15 minutes before the expiry (botocore 1.43.123), assumes it again. A
    role that can't be assumed fails that request with STS's error, and no credentials at all with
    `NoCredentialsError`, the role then not tried: either fails R2's `HeadBucket`, and the API's first put or read
    answers 503 ([inputs](inputs.md) R2) (proposed in shaping).
  - The assume's parameters are fixed: `RoleSessionName` `factory`; no `DurationSeconds`, so the role's default of one
    hour applies (role chaining allows no more); no `ExternalId` and no session policy; STS in the S3 client's region,
    `AWS_REGION`. No other variable (proposed in shaping).
  - D18's rule keeps `FACTORY_AWS_ROLE_ARN`, and the `AWS_*` variables EKS adds, out of a job's environment. A job can
    still read the worker's credentials, as D18 accepts: its environment, and on EKS the mounted AWS token and Pod
    Identity's agent; on a local cluster the minimal key can assume the role. So a job holds the same bucket access as
    before; the key itself carries none, and the role holds the policy (proposed in shaping). Temporary credentials per
    job stay [k8s](k8s.md)'s "Not in scope".
  - The refresh uses botocore's public names only: the classes `botocore.credentials` exports without a leading
    underscore (`AssumeRoleCredentialFetcher`, `DeferredRefreshableCredentials`, `CredentialProvider`,
    `CredentialResolver`) and the public methods of `botocore.session.Session` and `boto3.Session`, though boto3's
    documentation describes none of them; no name or attribute with a leading underscore, and no temporary AWS config
    file with a profile (confirmed in shaping, Dec 3 2026).
- **D42** (M7) The worker reads its job from a file, `FACTORY_JOB_FILE`, which the operator mounts from the
  `FactoryJob`'s ConfigMap ([operator](operator.md) R8, R9), instead of taking a message from `factory.jobs.<pool>`: so
  it acknowledges and requeues nothing, and a worker that ends before it began the job gets a new pod from the operator
  ([operator](operator.md) D7) where the broker gave its message to the next worker (Christian, Dec 5 and 6 2026; it
  replaces D6 and D10).
- **D43** Removed (M8's cleanup, [contracts](contracts.md) D20): no exits 4 and 5 (R22).
- **D44** The image holds a JDK 25, Eclipse Temurin's (R23; Christian, Dec 7 2026). Why: the factory builds the
  operator ([operator](operator.md) D16, R21), and its jobs compile it and run `./gradlew check`.
  - The JDK is Temurin's Linux x64 tarball, `OpenJDK25U-jdk_x64_linux_hotspot_<version>_<build>.tar.gz`, from the
    GitHub releases of `adoptium/temurin25-binaries`, x64 only as helm's and glab's downloads are. Its SHA-256 is the
    one the release's `.sha256.txt` for that tarball gives.
  - Two build arguments pin it: `JDK_VERSION`, Temurin's version with its build (for example `25.0.5.1+2`), and
    `JDK_SHA256`; an upgrade changes both, and CI's job `operator`'s `JDK_VERSION` and `JDK_SHA256` with them, which
    are the same ([k8s](k8s.md) D37), and `operator/Dockerfile`'s `TEMURIN_VERSION`, the same version with its `+`
    written `_`, the tag of the operator image's JDK ([operator](operator.md) R21). The download URL is made from
    `JDK_VERSION` (`jdk-<version>%2B<build>` in the tag, `<version>_<build>` in the file name), so the version is set
    in one place. The download is checked with `sha256sum -c` before it is unpacked, and the tarball is removed in the
    same `RUN`.
  - After the unpack, the build fails with a message unless `java -version` names exactly `Temurin-<JDK_VERSION>` and
    `javac -version` runs, as it checks helm's and glab's versions.
  - It is unpacked to `/opt/java/openjdk`, a path without the version, so an upgrade keeps `JAVA_HOME`. `JAVA_HOME` is
    that path and `$JAVA_HOME/bin` is put at the front of `PATH`, both set before `USER factory`, so they hold for the
    image's user; the later `ENV PATH` puts only `/home/factory/.local/bin` before it. A job gets both, since D18
    removes neither from its environment.
  - No Gradle in the image: the operator's Gradle wrapper downloads its pinned distribution in each job
    ([operator](operator.md) R21).
  - Not from apt: no apt repository and no signing key.
- **D45** (M8) The worker writes its outcome, a `JobOutcome` ([contracts](contracts.md) D18, D19), as its container's
  termination message, after its uploads, and the structured result stays only in its `result.json` in S3 (R36;
  Christian, Dec 8 2026), and from M8b's step 2 in its `JobResult` too (D48). Why: the operator reads it from the pod's
  status, which no other job can write, and a message keeps 4,096 bytes, less than a result needs (`result.json` had a
  median of 18 KB and a maximum of 84 KB in a deployment's bucket, Dec 6 2026). A job runs as the worker's user and can
  write the file too; the worker's write at its end replaces what the file holds, so only a worker that dies before it
  leaves a job's own text there. Accepted: such a text, when it is an outcome ([contracts](contracts.md) D19), is the
  job's own outcome, made up by the job.
- **D46** (M8) Two files, which the probes of the chart's worker template check ([k8s](k8s.md) R4, D41): the alive
  file, which the worker touches from its start every 60 seconds from a task of its event loop, so that a
  worker whose loop is blocked stops touching it and the liveness probe ends it (R37); and the ready file, written
  once the worker has read and validated its job, the job's start for the operator (R38) (Christian, Dec 8 2026;
  without the wait for a status subscription from M9's cleanup, D51). Why: the probe replaces the heartbeats and the
  lease; the ready file keeps what `started` meant, a worker past its configuration check (R2), which a start at the
  container's start wouldn't be.
- **D47** Replaced by D48 (M8b's cleanup, Dec 10 2026).
- **D48** (M8b) The worker hands a `finished` job's `result.json` to its pod's sidecar (D49), which writes it into
  the job's `JobResult` ([operator](operator.md) D24), after its uploads and before its outcome, and waits for the
  sidecar's answer, at most 630 seconds; an answer that isn't an acknowledgment of its bytes, no answer, or a
  `result.json` above 512 KiB makes the job `failed` with the reason `upload` ([contracts](contracts.md) D21), its
  `detail` saying which (R39). It hands over into the directory its template shares with the sidecar
  (`FACTORY_RESULT_DIR`, [k8s](k8s.md) R4), which R2 requires: a worker without it exits with 3 and reads no job
  (Christian, Dec 18 2026). It replaces D47, under which a failed
  upload of `result.json` to S3 failed a `finished`: such an upload is a warning on a `finished`, as any other file's
  (R20) (Christian, Dec 10 2026); artifacts the worker couldn't write still fail it, as they have since M8, so that the
  worker keeps writing them in one step (R20; from the spec check, Dec 10 2026). Why: the record takes the result from
  the operator's end report, not from S3 ([orchestrator](orchestrator.md) D44), and S3 stays the archive; 512 KiB is six
  times the largest `result.json` in a deployment's bucket (84 KB, Dec 6 2026), and keeps a `JobResult` below the
  limit of the API server's store on one write (1.5 MiB, etcd's default request limit; which store a deployment's
  microk8s uses, and its limit, not checked): the object holds the text as a JSON string, whose escapes of quotes,
  backslashes and line breaks at most double it, and with the object's other fields (about a kilobyte, not measured)
  only a text of which about a quarter or more are `<`, `>` or `&` could pass the limit, if the API server writes them
  as six-byte escapes, as Go's JSON encoder does by default (not checked); the 630 seconds cover the sidecar's 600 of
  tries (R40) and its last try's 10. Christian raised the wait from 90 and the sidecar's tries from 60 on Dec 18 2026:
  against refused connections the last try started at 47 seconds, so a short outage of the API server failed a job
  with `upload` after hours of work.
- **D49** (M8b) The result sidecar: a native sidecar of the worker's pod ([k8s](k8s.md) D42), `python3 -m
  shibui_runtime.factory.sidecar` from the workers' image, the only container of the pod that mounts its
  ServiceAccount's token. It waits for the worker's `result.json` in the directory they share, writes it into the
  `JobResult` its pod's `factoryjob` label names with one merge patch, and answers the worker with an acknowledgment or
  the API's refusal (R40) (Christian, Dec 9 and 10 2026). Why: the operator can't read a file in a pod, and the token
  stays out of job code's reach in another container, which runs as another user and shares no process namespace with
  the worker's ([k8s](k8s.md) D42).
- **D50** (M9) On SIGTERM the worker stops its job as at its limit and ends without an outcome: a setup command that
  runs is killed, a run is stopped as R18 stops it, the session and the artifacts are uploaded as after any run (R20),
  and the termination file is left empty, so that the pod's status holds no outcome; a job whose run had ended, or had
  given a valid result, before the SIGTERM finishes as usual, its handover (R39) and its outcome (R36) included (R41).
  What the pod's grace period, 60 seconds ([k8s](k8s.md) D44), leaves undone, the kubelet's SIGKILL cuts (Christian,
  Dec 10 2026). Why: from M9 a cancel deletes its run's `FactoryJob`s ([operator](operator.md) R30), so SIGTERM is how
  a cancel reaches the worker; it also comes at the Job's deadline, with a node's drain or with a pod deleted by hand,
  which the worker can't tell apart, while the operator's report can (`Deleted`, `DeadlineExceeded` or an exit,
  [operator](operator.md) R15, R15b), and the orchestrator records the job from it, `cancelled` for a cancelled task's
  ([orchestrator](orchestrator.md) R55); an outcome of the worker's own would make a drained job `failed`, where it is
  lost and retried ([orchestrator](orchestrator.md) R44). The uploaded session lets a drained job's retry with
  `resume` continue it, where until M9 it found no session to restore ([orchestrator](orchestrator.md) D42). It
  replaces Python's default for SIGTERM, which ended the worker at once, without its uploads.
- **D51** (M9) At M9's cleanup the worker no longer subscribes to its task's status events: R30 and D23 go, D20's
  cancel is D50's SIGTERM alone, and the ready file is written once the job is read and validated (R38), without
  D46's wait for the subscription (Christian, Dec 10 2026). Why: from the cleanup the orchestrator publishes no status
  event ([contracts](contracts.md) D29) and no longer repeats `cancelled` at a job's start
  ([orchestrator](orchestrator.md) D48, D49), since a cancel deletes the worker's `FactoryJob` whether it has started
  or not ([operator](operator.md) R30); the workers' broker account then kept only its write of job events, until M11
  took it (D52).
- **D52** (M11) The worker logs its live output as lines of its own log, one per complete block, and publishes no job
  event (R42; Christian, Dec 17 2026). Why: from M11 there is no broker ([contracts](contracts.md) D33), and
  `kubectl logs` and k9s read a pod's log with nothing more to run; a whole block is one readable line where deltas
  were fragments, and Claude Code already writes each block whole, an `assistant` line of its own beside the deltas
  that R14's `--include-partial-messages` adds, which stay for `stream.jsonl` (R20). Replaces R16's job events.
- **D53** (M11) Accepted (Christian, Dec 17 2026): a worker that ends without its outcome (R22's 143, the kubelet's
  SIGKILL, the OOM killer, a crash) leaves its log's tail as its container's terminated message (the template's
  `FallbackToLogsOnError`, [k8s](k8s.md) R4; [operator](operator.md) R5), which the orchestrator keeps as the job's
  `failure_detail` ([orchestrator](orchestrator.md) R44), where the router reads it; from M11 that tail can hold live
  lines (R42). Why: the lines are redacted (R19, D34) and written before the worker's own last line (R42), so a worker
  that gets to write its last line ends the tail with it; after a SIGKILL or the OOM killer the tail ends with what
  was written last, redacted all the same; and what the job did last is useful there. The tail reaches the record only
  when the operator takes the pod's terminated message: not after a deleted `FactoryJob`, whose end is
  [operator](operator.md) R15b's text; not after a pod deleted by hand, by a drain or at its Job's deadline
  ([operator](operator.md) D9), which the operator no longer finds; and not after the liveness probe's kill, whose
  message is its marker ([k8s](k8s.md) R4, [operator](operator.md) R15's `Hung`). Not taken: the operator dropping the
  live lines from the message.
- **D54** (M12) A job's spec carries its part of its workspace, the contracts' `workspace` ([contracts](contracts.md)
  R25): the workspace's name and version, the repo's URL, its context repos with their URLs, the catalog entries of the
  servers its `tools.mcp_servers` names, and the workspace's rules, which the orchestrator writes at the render
  ([orchestrator](orchestrator.md) D59; [playbooks](playbooks.md) D65). The worker takes all of it from the spec (R43)
  and reads none of the conf directory's files for such a job. A retry has attempt 1's, since its spec is attempt 1's
  ([orchestrator](orchestrator.md) R29), and a change of the `Workspace` reaches the next job, never a running one
  (Christian, Dec 20 2026). Until M12's cleanup a job without the field, one of a repo the mounted files serve
  ([orchestrator](orchestrator.md) D60) or one rendered before M12's step 2, takes them from the conf directory as
  before (D29); after the cleanup such a job fails with `setup` (R43). Why: a worker needs no mounted file, so a
  workspace's change needs no deploy and restarts no pod, and a running job ends with what it started with; it costs
  a few KB of a spec's 256 KiB ([api](api.md) D22): a deployment's rules were 2.2 KB on Dec 20 2026.

## Requirements

### Start

- **R1** The configuration comes from the environment: `FACTORY_JOB_FILE` (R5, D42),
  `FACTORY_S3_BUCKET`, `AWS_REGION` (default `eu-central-1`), the AWS credentials as boto3's default chain finds them
  and `FACTORY_AWS_ROLE_ARN`, the role to assume with them, optional (D41), `GITHUB_TOKEN`, `GITLAB_TOKEN`, Claude Code's credential (exactly one of `CLAUDE_CODE_OAUTH_TOKEN` and
  `ANTHROPIC_API_KEY`, an empty value counting as unset),
  `FACTORY_STOP_GRACE_S` (default 30), `FACTORY_GIT_NAME` (default `Claude`) and
  `FACTORY_GIT_EMAIL` (default `claude@localhost`), an empty value of these two counting as unset (D40); from M8b
  `FACTORY_RESULT_DIR`, the directory the worker shares with its sidecar (R39, [k8s](k8s.md) R4), required from Dec 18
  2026 (Christian). The worker's name is its host name, on k8s the pod's name, which the record keeps as the job's
  `worker` ([k8s](k8s.md) D11). (M11) The worker reads no `AMQP_URL`; one still set is ignored. (Christian, Dec 18
  2026) Nor does it read `FACTORY_HEARTBEAT_S` or `FACTORY_WORKER_NAME`: either still set, whatever it holds, is
  ignored.
- **R2** Before it reads its job, the worker checks that every required variable is set and not empty
  (`FACTORY_RESULT_DIR` among them, though not the directory itself, R39), and exactly one of
  `CLAUDE_CODE_OAUTH_TOKEN` and `ANTHROPIC_API_KEY` (both or neither fail the check, the message naming both and never a
  value), and that the S3 bucket answers (a `HeadBucket`, which proves the AWS credentials however they are provided),
  then that `claude --version` answers and that R4's git config is written (until M11 also that the broker answered,
  [contracts](contracts.md) D33). A failure exits with 3 and reads no job.
- **R3** The environment Claude Code runs in holds the credential given (R1) and not the other variable, even one the
  worker's environment holds empty; the worker's own credentials are removed from it (D18).
- **R4** Git gets credentials for github.com and gitlab.com from `GITHUB_TOKEN` and `GITLAB_TOKEN` in its environment,
  through credential helpers (D32). The worker writes these entries to the container's global git config (never to a
  repo's `.git/config`), in this order, each with `git config --global --replace-all`, so a second run leaves one value
  of each:
  1. `credential.helper` empty;
  2. `credential.https://github.com.helper` =
     `!f() { echo username=x-access-token; echo "password=$GITHUB_TOKEN"; }; f`;
  3. `credential.https://gitlab.com.helper` =
     `!f() { echo username=oauth2; echo "password=$GITLAB_TOKEN"; }; f`;
  4. `url.https://github.com/.insteadOf` = `git@github.com:`;
  5. `user.name` = R1's `FACTORY_GIT_NAME` (D40);
  6. `user.email` = R1's `FACTORY_GIT_EMAIL` (D40).

  The global config holds no token. A failing command's output is redacted (R19), and the worker exits with 3 (R2).
- **R5** (M7, D42) The worker reads its job from `FACTORY_JOB_FILE`, one JSON object. A file that is missing or can't
  be read fails R2's check: exit 3.
- **R6** A job file that doesn't validate as a job spec (the contracts' `ClaudeJob`, its `version` and its kind): the
  worker logs the validation's errors and exits with 2, and runs nothing.
- **R7** Removed (M8's cleanup, [contracts](contracts.md) D20): no `started`; the ready file (R38) and the operator's
  start report ([operator](operator.md) R17a).
- **R8** Removed (M8's cleanup, [contracts](contracts.md) D20): no heartbeats; the alive file (R37).

### Prepare

- **R9** The repo (D9): a full clone, `git clone --no-checkout <url> /home/factory/work/<repo>`, with the URL
  from the spec's `workspace` (R43, D54), or until M12's cleanup, for a job without it, from the workspace's
  `repos.toml` (`REPO_URLS` in the factory's `repos.py`, D29). Full as D9 decides, and since a
  job without credentials (R32) diffs once its remote can't be reached: a blob-less clone fetches older file versions
  from the remote when a diff needs them, and that fetch fails once the credentials are gone. In the job's repo, R35's
  sparse checkout follows the clone. The ref resolves as `origin/<ref>` (a branch) if that exists, otherwise as `<ref>`
  (a tag or a commit), each tried with `git rev-parse --verify --end-of-options <candidate>^{commit}`; then `git
  checkout --detach <commit>` and `make init`, which downloads its dependencies (D28). Besides the job's repo, only its
  context repos are cloned, without `make init` (R33). A repo the map doesn't hold (a job without `workspace`), a
  failing clone, a ref that doesn't
  resolve, or a failing `make init`: `failed` with reason `setup`. Every git command of the setup (this clone, R35's
  sparse checkout, its `rev-parse` and its checkout, R33's clones and push-URL command) runs in the setup environment
  (D18), which holds both tokens (R1), and authenticates through R4's helpers (D32). A directory already at that path
  is removed first (the image holds none, R23). D24: after the checkout succeeds, the worker makes
  `<clone>/local_state` a plain directory, in its own code and not as a setup command. A directory already there (the
  checkout brought one) is kept as it is; a symlink at the path, even a broken one or one to a directory (its target
  lies outside the clone, where `acceptEdits` doesn't reach), anything else that isn't a directory (a file, a FIFO), or
  a failing `mkdir`: `failed` with reason `setup`.

  The preparation runs in this order (`prepare` in `worker/job.py`):
  1. the clone, R35's sparse checkout and the checkout (above);
  2. `local_state/` (D24, above);
  3. the context repos (R33);
  4. the workspace file (R31);
  5. R10's check;
  6. `make init`;
  7. the MCP config (R14), when the tool policy names servers;
  8. the restore (R12), for `resume` and `fork`;
  9. the task's inputs and their manifest, for a spec with inputs ([inputs](inputs.md) R13, R14).
- **R35** The job's clone without its repo's Claude Code configuration (D37, D38): right after R9's clone of the job's
  repo, before its `rev-parse` and its checkout, the worker runs `git sparse-checkout set --no-cone '/*' '!/.mcp.json'
  '!**/.claude' '**/.claude/rules' '**/.claude/CLAUDE.md' '!**/.claude/*/**/.claude/rules'
  '!**/.claude/*/**/.claude/CLAUDE.md'` in the clone, in the setup environment (D18). The checkout then writes every
  tracked file, the repo's CLAUDE.md files and every `.claude/rules/` included, except the following, which it never
  writes: in every `.claude/` folder, at any depth, everything but `rules/` and `CLAUDE.md`; a `.claude/` folder nested
  anywhere below a `.claude/<folder>/`; a symlink named `.claude`, at any depth; the root `.mcp.json`. The history
  keeps them: `git show HEAD:<path>` shows one, and a commit leaves them as they are at the ref. A failing command fails
  the job with `setup`, its output redacted (R19), and no checkout follows. A context repo gets no sparse checkout; R33
  is otherwise unchanged.
- **R10** No workspace rules but the factory's (D12, D21): above the repo, a job loads only the file R31 writes,
  `/home/factory/work/CLAUDE.md`, and the image holds none. The worker checks it: a `CLAUDE.md`,
  `CLAUDE.local.md`, `.claude/CLAUDE.md` or a file under `.claude/rules/` in any directory above the repo, but the file
  R31 wrote, fails the job with `setup`. Claude Code loads each of them from there (checked on 2.1.316).
- **R11** The prompt is the spec's `prompt`. A `prompt_key` a stored spec still holds is ignored
  ([contracts](contracts.md) R9).
- **R12** For `resume` and `fork`, the source session is restored: `sessions/<source>.jsonl`, and every object under
  `sessions/<source>/`, downloaded to `~/.claude/projects/<project_dir_name(repo path)>/`. A missing transcript:
  `failed` with reason `session_restore`; any other storage error of the restore: `failed` with reason `setup`, since
  the orchestrator passes over a session found missing ([orchestrator](orchestrator.md) R8, R8a). That is enough for
  a resume in a fresh container (O2); the directory holds what the session made, such as its subagents' transcripts
  (`<id>/subagents/`, I6b).
- **R13** The artifact `context.json` records the repo, the ref and the commit it resolved to, the Claude Code version
  and the worker's name, and `context`, a map from each context repo's name to the commit it was checked out at (R33),
  `{}` when there are none; and `inputs`, the names of the spec's inputs ([inputs](inputs.md) R14).

### Run

- **R14** The command is `claude -p --output-format stream-json --verbose --include-partial-messages --json-schema
  <result_schema as JSON> --permission-mode <mode> --strict-mcp-config`, plus:
  - for `new`: `--session-id <session_id>`; for `resume`: `--resume <source>`; for `fork`: `--resume <source>
    --fork-session`, and `--session-id <session_id>` when the spec gives one, which the copy then carries (O3);
  - `--allowedTools` and `--disallowedTools` when their lists aren't empty; `--max-turns`, `--max-budget-usd`,
    `--model` and `--effort` when set;
  - `--mcp-config <file>` with exactly the servers the tool policy names, when it names any, taken from the spec's
    `workspace.mcp_servers` (R43, D54), or until M12's cleanup, for a job without it, from the workspace's catalog,
    `/opt/factory/conf/mcp-servers.json` (D29). A name that isn't there: `failed` with reason `setup`. Each entry is
    written as it is, a `${NAME}` in it left to Claude Code (D31). `--strict-mcp-config` keeps a repo's `.mcp.json`
    out, even when the repo's settings enable its servers (O8);
  - `--settings '{"disableAllHooks": true}'`, which keeps the repo's hooks from running, SessionEnd included, while
    its CLAUDE.md still loads (D14, O7). When the job sets `effort`, the same JSON also carries `"env":
    {"CLAUDE_CODE_EFFORT_LEVEL": "<effort>"}` (D16): the image's settings set that variable to `max`, and it outranks
    `--effort` and the process's environment, while the flag settings' `env` outranks the image's (checked on
    2.1.316). When
    the job's repo has context repos (R33, D30), the same JSON also carries `"permissions": {"additionalDirectories":
    ["<path>", …], "deny": ["Edit(/<path>/**)", …]}`, one entry of each per context repo in its list's order, `<path>`
    its `/home/factory/work/<name>` (so the rule starts with `Edit(//`, an absolute path). Without context repos
    the JSON is as above, byte for byte. The context repos never come as `--add-dir` (D30).

  The prompt goes on stdin, never into the arguments: an option that takes a list swallows a prompt that follows it.
  The worker's log line holds the whole command, `--output-format stream-json` included, and not the prompt.
- **R15** Claude Code runs in the repo's directory with `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`, `DISABLE_AUTOUPDATER=1`
  and the credential given (R1, R3).
- **R16** Each line on stdout is one JSON event. A line that isn't JSON, or is longer than 10 MB, is skipped, logged,
  and named in the outcome's warnings or detail (R36). From the `assistant` and `user` events the worker writes R42's
  live lines (M11; until M11 it published job events, D52); the `system`/`init` event is R17's, the `result` event
  R19's.
- **R17** The session ID in the stream's `system`/`init` event must be the expected one (`new`, `resume`, and `fork`
  with a given ID); a different one fails the job with `claude_error`, since nobody could find that session. For a
  `fork` without a given ID, the init event's ID is the job's session, and it must differ from the source's (a fork
  never writes to its source, R20); without an init event such a fork has no session of its own and fails with
  `claude_error`. On a mismatch the worker stops the run as at the limit (R18).
- **R18** The wall-clock limit is `limits.timeout_s` from the start of the run. At the limit the worker stops the run:
  SIGINT, which ends the turn (Claude Code aborts a running tool, writes a `result` event, `error_during_execution`,
  and exits 0 within a second, O5), then SIGTERM after `FACTORY_STOP_GRACE_S` and SIGKILL after the same again, for a
  `claude` that doesn't exit. The stopped session resumes in a later job (O6). SIGINT and SIGTERM go to the `claude`
  process; SIGKILL goes to its process group, which ends the tools it started too. A tool that still holds Claude Code's stdout or stderr after it exited gets `FACTORY_STOP_GRACE_S`,
  then that SIGKILL; one that left the group is left behind, and the worker goes on.

### End

- **R19** The outcome comes from the run's last `result` event that is a `success` with a `structured_output` valid
  against `result_schema`, whatever `result` events came after it (a background command's end starts another turn,
  whose `result` event has none, [playbooks](playbooks.md) D20); without such an event, from the last `result` event;
  whatever the exit code:
  - subtype `success` with a `structured_output` that is valid against `result_schema`: `finished`, even if it came
    after the limit;
  - otherwise, if the worker stopped the run at the limit (R18): `failed`, `timeout`;
  - `success` with a `structured_output` that isn't valid: `failed`, `invalid_result`;
  - `success` without `structured_output`, or `error_max_structured_output_retries`: `failed`, `no_structured_output`
    (a schema the model can't satisfy ends with `success` and no `structured_output`, O1);
  - `error_max_turns`: `failed`, `max_turns`; `error_max_budget_usd`: `failed`, `max_budget`;
  - `error_during_execution`, an unknown subtype, or no `result` event: `failed`, `claude_error`.

  After a `result` event the worker waits up to `FACTORY_STOP_GRACE_S` for Claude Code to exit, then kills it; that
  doesn't change the outcome. `detail` carries the subtype, the exit code, the result's text (its first 500 characters)
  whenever the job fails, a `success` included (the text says why there's no valid result, O1), and the last 2,000
  characters of stderr; a `failed` that R20 or R39 makes of a `finished` carries theirs instead. `finished`
  carries the `num_turns` and `duration_ms` (as seconds) of the event its outcome comes from, and the last `result`
  event's `total_cost_usd` when there is one, as `failed` does ([contracts](contracts.md) D10), its `structured_output`
  staying in `result.json` (R20, D45); `failed` carries the last `result` event's `total_cost_usd` when there is one,
  and the job's session ID when its transcript exists. For a resume or a fork, `total_cost_usd` is the session's
  running total, its earlier runs included. Both carry the run's own cost as `own_cost_usd` ([contracts](contracts.md)
  D14; [orchestrator](orchestrator.md) R18, D30): the `costUSD` of each model in each `result` event's
  `model_usage_since_last_result`, summed over every `result` event of the run (a run can have more than one, as when a
  background command ends after the turn); none when no `result` event carried that field. The worker's secrets are
  the GitHub and GitLab tokens and Claude Code's credential (the token or the API key, R1), whatever their length, and
  the value of every variable of its environment at its start (the one R1's configuration is read from) whose name
  ends in `_TOKEN`, `_KEY`, `_SECRET` or `_PASSWORD` and whose value has at least 8 characters. Each is replaced by
  `***`, a value given twice once, and a longer one before a shorter one it contains, so that it is masked whole, in
  `detail`, the warnings, every artifact (`prompt.md`, `context.json`, `result.json`, `stderr.log`, `stream.jsonl`,
  R20) and every live line (R42, D34), before a text is cut, and in the uploaded session (R20, D33).
- **R20** Uploads, after a failure too: the job's own session (`session_id`, or for a `fork` the init event's ID),
  meaning its transcript and its directory when they exist, and never the source session; and the artifacts `prompt.md`,
  `context.json`, `result.json` (the `result` event R19's outcome comes from), `stderr.log` and `stream.jsonl`, each
  redacted (R19, D33): `prompt.md`, `context.json` and `result.json` as they are written. `stream.jsonl` is Claude
  Code's stdout as the worker read it, line by line, each line redacted (R19), its newest whole lines within 5 MB; a
  line R16 skips as too long isn't in it. `stderr.log` keeps at least the last 5 MB of stderr: each time it passes 6 MB
  it is cut back to the last 5 MB, and it is never cut at the end (`process.py`, `STDERR_KEEP`, `STDERR_SLACK`). A
  token that a content block's deltas carry in pieces, one per line, is redacted too: its piece in the first line
  becomes `***`, the others are emptied, before the oldest lines are cut. The transcript isn't the stream (it has no
  partial deltas and no `result` event), so this is what a stream fixture or a debugging session needs. Each upload is
  tried three times. One that still fails becomes a warning on `finished`, or part of `detail` on `failed`; it doesn't
  turn a finished job into a failed one, `result.json`'s included (D48). The worker writes the artifacts in one step:
  a write that fails leaves the rest unwritten and none of them uploaded, and makes a `finished` `failed` with the
  reason `upload`, its `detail` `writing the artifacts: <error>` and then the warnings (D48); on a `failed` it is part
  of `detail`. Just before each file of the session is uploaded
  (the transcript, then each file under its directory), the worker redacts it in place (D33): R19's secrets become
  `***`, through a UTF-8 round trip with `surrogateescape`, and the file is written back only when it changed. A file
  whose read or write fails isn't uploaded, and `redacting <path>: <error>` becomes a warning on `finished`, or part of
  `detail` on `failed`, as a failed upload does; the rest of the session is uploaded.
- **R21** Removed (M8's cleanup, [contracts](contracts.md) D20): no final message; the outcome (R36) is the job's end.
- **R22** Exit codes:

  | Code | Meaning |
  |---|---|
  | 0 | the outcome is `finished` (R36) |
  | 1 | the outcome is `failed` (R36) |
  | 2 | the job file didn't validate (R6); the job didn't run |
  | 3 | the configuration check failed, or the job file is missing (R2, R5); no job was read |
  | 143 | (M9) a SIGTERM stopped the job before its outcome (R41); it wrote none |

  Kubernetes never retries the Job. A new pod after 3 is the operator's
  ([operator](operator.md) R11), and a retry of a job the orchestrator's.

### Image and deployment

- **R23** The image pins the Claude Code version (a build argument), sets `DISABLE_AUTOUPDATER=1`, installs no plugin
  (D26), and holds no workspace: none of a workspace's files (`repos.toml`, the MCP catalog `mcp-servers.json`, the
  workspace's rules `workspace.md`, its own playbooks, [playbooks](playbooks.md) R1) is in it, the Dockerfile copies
  no `conf` and `.dockerignore` has no `!conf`; until M12's cleanup a deployment mounts its own at
  `/opt/factory/conf/` (D29; Christian, Nov 25 2026), and from M12 a job's spec carries its part of its `Workspace`
  (D54). It installs the package's dependencies at `uv.lock`'s versions, the ones CI tested (`uv
  export --frozen --no-dev`, with their hashes, then the package with `--no-deps`; `uv.lock` is in `.dockerignore`'s
  allowlist; Christian, Nov 15 2026). It
  holds no uv cache, every `uv` call with `--no-cache`, and the build clones no repo and reads no secret (D28). It
  holds Ruby 3.4 from `ppa:mubiinc/ruby`, the package `ruby3.4` with bundler and Ruby's headers in it, and no gems
  (D39). It holds a JDK 25, Eclipse Temurin's release tarball, pinned by its version and SHA-256 in build arguments and
  checked against the SHA-256, at `/opt/java/openjdk` with `JAVA_HOME` set and `java` on `PATH` (D44). The image's
  entrypoint is the factory worker (D11); it holds no clone of a target repo. M3: it also holds the factory's workspace
  file (`docker/workspace.md`) at `/opt/factory/workspace.md` (R31), which is in `.dockerignore`'s allowlist; from
  Dec 18 2026 it holds no playbooks, which reach a deployment as `Playbook`s ([playbooks](playbooks.md) R1). The
  image's user `factory` has `/bin/bash` as login shell, so a job's Bash tool runs bash, and the image installs no zsh
  (Christian, Nov 16 2026): zsh's defaults broke commands the model writes as bash, with zsh errors in 31 of
  328 jobs (Nov 16 2026).
- **R24** A worker is a Job from [k8s](k8s.md) R4's template, which the operator fills and creates
  ([operator](operator.md) R9): the runtime image with the entrypoint `python3 -m shibui_runtime.factory.worker` (D11)
  after `tini --`, and its container mounts no volume but, until M12's cleanup, the workspace's files ([k8s](k8s.md)
  D34), the job file's ConfigMap and, from M8b, the directory it shares with its sidecar (R39). Its
  environment is `.env.docker` (the Secret `factory-env-docker`, [k8s](k8s.md) R9) plus the R1 variables
  `FACTORY_JOB_FILE` (the operator's) and `AWS_REGION=eu-central-1`, and `FACTORY_GIT_NAME` and
  `FACTORY_GIT_EMAIL` from the chart's `git.name` and
  `git.email`, each only when set (D40, [k8s](k8s.md) D35). It drops `NET_RAW` (D25). From M8 its container has the
  template's liveness and readiness probes (D46). From M8b its pod has the result sidecar (D49), and its environment
  `FACTORY_RESULT_DIR` (R39).
- **R25** The worker never connects to Postgres: its environment has no `DATABASE_URL`.

### The S3 bucket and the workers' identity

- **R27** Removed (Nov 15 2026); the bucket's settings: [RUNTIME.md](../RUNTIME.md), "The S3 bucket and the
  workers' identity".
- **R28** The workers' identity, an IAM user, or the role when one is assumed or given (D41), may list the bucket and
  get and put its objects, nothing else, and the worker deletes nothing. With a role, a user whose key assumes it may
  do nothing but `sts:AssumeRole` that role, and the role holds these permissions. Its setup:
  [RUNTIME.md](../RUNTIME.md), "The S3 bucket and the workers' identity".
- **R29** Removed (Nov 15 2026); who creates and changes the bucket and the identity: D17 and
  [RUNTIME.md](../RUNTIME.md), "The S3 bucket and the workers' identity".

### M3: the workspace file

- **R30** Removed (M9's cleanup, D51): the worker subscribes to no status event; a cancel reaches it as SIGTERM (R41).
- **R31** The workspace file (D21, D35): for every job, as step 4 of R9's order, the worker writes
  `/home/factory/work/CLAUDE.md`: the image's `/opt/factory/workspace.md` (`docker/workspace.md`, what
  holds for every job of the factory, [playbooks](playbooks.md) D47: a fresh clone at its path (D7), worked in
  directly, another repo named in the repo's docs at the path the context repos' line gives when it is a context repo
  and absent otherwise, the instructions for interactive sessions that don't apply, the worker creating `local_state/`
  in the clone (R9, D24), empty but for the task's inputs, and the manifest that lists them ([inputs](inputs.md) R15),
  and a job's scratch files going there, never under `/tmp`, a long text passed to its command by a file there, an
  escape typed into Edit or Write reaching the file as its character, a read-only job writing nothing, no memory, the
  result through the schema, proposals instead of memory writes, nobody answering questions during the job, and the
  principle *Build the least that meets the spec*, D27), its trailing white space cut and one newline added; then the
  workspace's rules (D35; a deployment's hold, for one, the rules of sessions on Christian's host that don't apply, the
  host's `local_state/` and `.local/` absent, `uv run <tool>`, a pipeline's exit code, the `pgrep -f` pitfall, claims
  verified before the result states them, and where another rule goes): the spec's `workspace.rules` (R43, D54), or
  until M12's cleanup, for a job without it, `/opt/factory/conf/workspace.md` (the workspace's `workspace.md`, D29),
  their trailing white space cut and one newline added. The factory's file
  says that the context repos' line comes after the workspace's rules. When the job has context repos (R33), one line
  follows the workspace's rules: ``- **Context repos, read-only.** Beside the repo, at master's commit when the job
  started: `<name>` (`/home/factory/work/<name>`), …. Read their code, docs and history; don't change them: edits there
  are denied and they have no push URL.``, the repos in their list's order; without them the file is as above. When
  the spec's `tools.mcp_servers` isn't empty (R34, D31), one more line follows the workspace's rules, right after the
  context repos' line when there is one: ``- **MCP servers.** This job has `<name>`, …. Start every `user_prompt` you
  pass to a tool of theirs with `factory <8 hex>: `, so the server's logs tell the factory's queries apart.``, the
  servers in the spec's order and `<8 hex>` the first 8 hex digits of the spec's `task_id`; without servers the file is
  as above. The worker reads both files, or for a job with `workspace` the image's alone, before it writes anything:
  an image file or a workspace's rules file that can't be read (the detail naming the file), or a file that can't be
  written, fails the job with `setup`, before `make init`.
- **R32** A job without credentials (D22): when the spec's `tools.credentials` is `false`, the worker makes R9's steps 1
  to 5 with the credentials (R9's setup environment), then runs `make init` and the rest of the preparation, whose
  environment, like Claude Code's (R15, D18), lacks `GITLAB_TOKEN` and `GITHUB_TOKEN`: the branch under review runs its
  Makefile without them, and R4's helpers answer an empty password (D32). That environment also lacks
  `CLAUDE_CODE_OAUTH_TOKEN` and `ANTHROPIC_API_KEY`, as every job's setup does (D18), while Claude Code gets the one
  given (R3, R15). `context.json` records `credentials: false`.

### The context repos

- **R33** The context repos (D30): the spec's `workspace.context`, each with its name and URL (R43, D54), or until
  M12's cleanup, for a job without `workspace`, the repo map's `context` list of the job's repo (`REPO_CONTEXT`, empty
  for a table without the key), the URLs the map's; the workspace's `repos.toml` fails at its first use (D29) when an
  entry is no repo of the file or names its own repo, the message naming the repo and the entry. As step 3 of R9's
  order, so with the credentials, which the private ones need, the worker takes each context repo in its list's order,
  one after another:
  - R9's clone of it at `/home/factory/work/<name>`, from its URL, and the checkout of the commit
    `origin/master` resolves to when the job starts (R9's `rev-parse`, ref `master`);
  - `git remote set-url --push origin /dev/null/context-repo-read-only` in the clone, in the setup environment (D18).

  A context repo gets no `make init`, no `local_state/` and no other ref. A failing clone, a `master` that resolves to
  no commit, a failing checkout or a failing push-URL command fails the job with `setup`, its detail starting with
  `context repo <name>: ` and naming the command, the secrets redacted (R19). R10's check is unchanged: the context
  repos are siblings of the job's repo, not above it. Claude Code gets them through its flag settings (R14), and the
  workspace file names them (R31); `context.json` records their commits (R13).

### The MCP servers

- **R34** The MCP servers (D31): each repo's `mcpServers` list in its `Workspace` ([operator](operator.md) D37), in the
  list's order, which the orchestrator's check asks to name servers of the `Workspace`'s catalog
  ([orchestrator](orchestrator.md) R65); or until M12's cleanup, for a repo no `Workspace` has, the repo map's
  `mcp_servers` list of each repo (`REPO_MCP_SERVERS`, in the list's order, empty for a table without the key), read
  without a check against the catalog (the workspace's other file, D29). The render reads it
  ([playbooks](playbooks.md) R8, D43, D65) and merges it into every job spec of that repo, in `tools.mcp_servers` and,
  as `mcp__<name>`, in `tools.allowed_tools`; from M12 it also writes the catalog entries of every server the merged
  `tools.mcp_servers` names into the spec's `workspace.mcp_servers`, and a server the catalog lacks fails the render
  ([orchestrator](orchestrator.md) D59). The worker reads only the spec's `tools.mcp_servers`: R14's `--mcp-config` and
  its refusal of a name it can't find are unchanged, and the workspace file names them (R31). A job without servers gets
  the same command line and settings JSON as before, and the workspace file without the servers' line.

### Sessions on the host

- **R26** Removed (Nov 15 2026); `srt session pull` is [clients](clients.md) R2's.

### M8: the outcome and the probes

- **R36** The outcome (D45): after the uploads (R20) and, from M8b, the handover (R39), the worker writes R19's
  outcome to `/dev/termination-log` as a
  `JobOutcome` ([contracts](contracts.md) D19), replacing what the file holds, with its Claude Code version (R13's) and,
  for a `finished`, `result_sha256`, the SHA-256 of `result.json`'s bytes as the worker wrote them (R20), also when
  their upload failed (D48). When its JSON in UTF-8 is longer
  than 3,072 bytes, the worker cuts `detail` in its middle, keeping its start and its end and marking the cut with
  ` […] `, and then, if it still doesn't fit, drops warnings from the last, until it fits. A write that fails is logged,
  and the exit code stays R22's; the operator then finds no outcome ([operator](operator.md) R17). A worker that exits
  with 2 or 3 (R22) writes none, and one that exits with 143 empties the file (R41).
- **R37** The alive file (D46): from its start, before R2's check, until it exits, the worker touches
  `/tmp/factory-alive` every 60 seconds, from a task of its event loop. A touch that fails is logged, and
  the next one is tried at the next interval.
- **R38** The ready file (D46, D51): once it has read and validated its job (R5, R6), and before the preparation (R9),
  the worker creates `/tmp/factory-ready`, an empty file. It never removes it.

### M8b: the result's handover

- **R39** The handover (D48): when R19's outcome is still a `finished` after the uploads (R20), before the outcome
  (R36), the worker takes `result.json`'s bytes as it wrote them (R20), and, `<dir>` being `FACTORY_RESULT_DIR` (R1):
  - when they are more than 524,288, the outcome is `failed`, with the reason `upload` and the `detail`
    `result.json is <n> bytes, above 524288`;
  - otherwise it writes them to `<dir>/result.json`, through a file of another name in the same directory and a rename,
    so that the sidecar never reads a part of it, and waits for `<dir>/ack` or `<dir>/error`, looking every 100
    milliseconds, at most 630 seconds:
    - an `ack` that is a JSON object whose `sha256` is the SHA-256 of the bytes it wrote: the outcome stays the
      `finished`, with that `result_sha256` (R36);
    - an `ack` with another `sha256` or none, an `error`, or neither within the 630 seconds: the outcome is `failed`,
      with the reason `upload` and a `detail` that names the cause, with the text of `error` when there is one.

  A `failed` it makes so carries the run's session ID, costs and warnings, as any `failed` after a run (R19). A write
  into the directory that fails is such a `failed` too, its `detail` naming the error. For a `failed`, the worker hands
  nothing over.
- **R40** The sidecar (D49): `python3 -m shibui_runtime.factory.sidecar` after `tini --`, configured by
  `FACTORY_RESULT_DIR` and `FACTORY_RESULT_NAME` (the `JobResult`'s name, from its pod's label
  `shibui-runtime.crichter.io/factoryjob`, [k8s](k8s.md) R4), both required: a missing or empty one exits non-zero,
  which the kubelet answers by starting it again. It reads the token, the cluster's CA and the namespace from
  `/var/run/secrets/kubernetes.io/serviceaccount/` ([k8s](k8s.md) R4), and:
  - waits for `<dir>/result.json`, looking every 100 milliseconds, and reads it once, opened without following a
    symbolic link and without blocking: it takes only a regular file, reads at most 524,289 bytes of it, and refuses
    one that holds more than 524,288, so that job code can't point it at the token or stall it;
  - sends `PATCH /apis/shibui-runtime.crichter.io/v1alpha1/namespaces/<namespace>/jobresults/<name>` to
    `https://kubernetes.default.svc`, verified against the CA, with the token read from its file at each try,
    `Content-Type: application/merge-patch+json` and the body `{"spec": {"result": <the file's text>}}`;
  - tries again after a call that gets no answer (a connection that fails, or no answer within 10 seconds), a 429 or a
    5xx, at growing intervals, no try starting more than 600 seconds after its first;
  - after a 2xx, writes `<dir>/ack`, a JSON object with `sha256`, the SHA-256 of the bytes it read; after any other
    answer, after the 600 seconds, or for a file it doesn't take (above) or that isn't UTF-8, writes `<dir>/error`, a
    JSON object with the answer's status and its body, or the error, cut at 2,000 characters; either through a file
    of another name and a rename;
  - then waits, and at any point exits 0 on SIGTERM.

  It logs each try's status and duration, and never writes or logs the token or the `Authorization` header. It writes
  nothing else into the directory. Started again after a crash, it begins again: a second patch with the same text
  changes nothing.

### M9: the stop on SIGTERM

- **R41** (D50) From its start the worker handles SIGTERM; a second SIGTERM changes nothing. Its log names the
  SIGTERM and what it stopped. On it:
  - before its job is read and validated (R2, R5, R6): it exits with 143 (R22), and writes no outcome;
  - during the preparation (R9 to R13); once its job is validated and before the preparation starts (R38's ready
    file), and then the preparation doesn't start; or once the preparation has succeeded and
    before Claude Code starts: the setup command that runs is killed with its process group (D19), and Claude Code
    doesn't start;
  - during the run, before a `success` with a valid `structured_output` (R19): it stops the run as at the limit (R18);
  - in these two cases it then uploads what R20 uploads after a failure (the session when its transcript exists, and
    the artifacts, `result.json` without a `result` event), hands nothing over (R39), writes nothing to
    `/dev/termination-log`, leaving the file empty (a text a job wrote there before is removed, D45), and exits with
    143, whatever the run's last `result` event says;
  - once such a `success` came, the run has ended (R19), or the preparation has ended in a failure (`setup` or
    `session_restore`): it finishes as without the SIGTERM, with R20's uploads, R39's handover, R36's outcome and R22's
    exit code.

  The uploads, the handover and the outcome keep their own limits; what the pod's grace period ([k8s](k8s.md) D44)
  leaves undone, the kubelet's SIGKILL cuts, and the operator then finds no outcome, as for any end without one
  ([operator](operator.md) R15). The kubelet stops the pod's sidecar only once the worker's container has exited, so a
  handover after a SIGTERM gets through: a pod deleted while its worker waited for the handover kept both containers
  running, the sidecar then wrote the `JobResult`, and the worker ended `finished` with exit 0 (O10, microk8s 1.36.2,
  Dec 14 2026). The record can still show such a job `lost`, when the pod alone was deleted
  ([operator](operator.md) "Not in scope").

### M11: the live lines

- **R42** (D52) The worker writes one line to its log for each of these blocks of the run, through the logger
  `shibui_runtime.factory.worker.live` (`worker/live.py`), at INFO, so with the time, level and logger prefix of its
  other lines, on stderr like them:
  - an `assistant` event's `text` block: `[text] <text>`;
  - an `assistant` event's `thinking` block: `[thinking] <thinking>`, only when not empty (in `-p` every thinking
    block is empty on 2.1.316 with Haiku 5.5 and Sonnet 5.5, I1);
  - an `assistant` event's `tool_use` block but the `StructuredOutput` tool's, once per tool use ID:
    `[tool_use] <name> <input as JSON>`;
  - a `user` event's `tool_result` block of `message.content` but the `StructuredOutput` tool's, in the stream's
    order: `[tool_result] <name>: <text>`, or `[tool_result] <name> error: <text>` when the block's `is_error` is
    true. `<name>` is the tool's, from the `tool_use` block with its `tool_use_id` (`?` for a tool use never seen, for
    example on a line skipped as too long); `<text>` the result's whole text: a `content` that is a string as it is, a
    list's `text` blocks' texts joined by `\n` with `[image]` for an `image` block (other blocks skipped), anything else
    `''`. Results aren't de-duplicated: Claude Code writes each one once.

  No line for a delta, an empty `text` block, the `StructuredOutput` tool (`result.json` holds the result, R20), any
  other block (a `user` event's `text` block, a `redacted_thinking` or an `image` block) or any other event. A
  subagent's blocks (`parent_tool_use_id` set) are written as the main thread's, unmarked; a line carries no `seq` and
  no attempt. Each text of a block is redacted first (R19, D34); then a tool's input and result are cut to their first
  2,000 characters (`PREVIEW_CHARS`, as [contracts](contracts.md) R18 cut the job events' until M11); text and thinking
  stay whole. Then each control character (U+0000 to U+001F, U+007F to U+009F, tab included) and the line and
  paragraph separators U+2028 and U+2029 are written as Python's `repr` writes them (`\t`, `\n`, `\r`, `\x1b`, `\x85`,
  `\u2028`), so each line is one physical line. The line is written in the task that reads stdout, as the block is read,
  not queued, so the lines keep the stream's order and the worker's own lines after the run, its last line among them,
  come after them (D53).

### M12: the job's workspace

- **R43** (M12, D54) A job whose spec has `workspace` ([contracts](contracts.md) R25):
  - R9's clone of the job's repo takes the field's `url`, not `REPO_URLS`;
  - R33's context repos are the field's `context`, in its order, each cloned from its `url` at
    `/home/factory/work/<name>`;
  - R31's workspace's rules are the field's `rules`, in place of `/opt/factory/conf/workspace.md`, their trailing
    white space cut and one newline added, as the file's were; an empty `rules` gives the file an empty file gave;
  - R14's `--mcp-config` holds, for each name of the spec's `tools.mcp_servers`, in its order, that server's entry in
    the field's `mcp_servers`, as it is; a name the field lacks fails the job with `setup`, the detail naming it, as a
    name the catalog lacked;
  - nothing under `/opt/factory/conf/` is read, so no conf file's absence fails the job.

  The worker doesn't check the field's URLs or entries: the orchestrator checked the `Workspace` they come from
  ([orchestrator](orchestrator.md) R65). A job without `workspace`: until M12's cleanup, R9, R14, R31 and R33 read the
  conf directory's files as before (D29); after the cleanup it fails with `setup` before R9's clone, the detail saying
  that the job's spec names no workspace.

## Not in scope

- `command` jobs and pools other than `default` (M6); KEDA ([k8s](k8s.md) D5).
- (M8b) The sidecar for anything but the result: the session, the artifacts and the outcome keep their ways; and
  root in the worker's container, which the image's `sudo` gives job code (a follow-up, not M8b's).
- (M9) Telling a cancel's SIGTERM from a deadline's or a drain's: the worker can't, and the operator's report does
  ([operator](operator.md) R15, R15b).
- (M12) The worker checking its spec's `workspace`, which the orchestrator checked ([orchestrator](orchestrator.md)
  R65); a check of a catalog entry's content or of a secret written out in one (D31); secrets per workspace: every job
  gets the workers' one environment (R24).

## Open checks

O1 to O9 answered.

- **O1** Answered: see R19.
- **O2** Answered: see R12 and R20.
- **O3** Answered: see R14 and R17.
- **O4** Answered: see [playbooks](playbooks.md) D10 and DESIGN.md, "Job kinds".
- **O5** Answered: see R18.
- **O6** Answered: see R18.
- **O7** Answered: see R14 and D14.
- **O8** Answered: see R14.
- **O9** Answered: see R14, R33 and D30.
- **O10** Answered: see R41.

## Acceptance

Offline, in CI:

- **A1** `tests/test_factory_worker_command.py`, `tests/test_factory_worker_job.py`: R14, R33 and D30, offline.
- **A2** `tests/test_factory_worker_job.py`, `tests/test_factory_worker_live.py`,
  `tests/test_factory_worker_stream.py`: R16, offline.
- **A3** `tests/test_factory_worker_outcome.py`, `tests/test_factory_worker_job.py`,
  `tests/test_factory_worker_stream.py`: R19, offline.
- **A4** Removed (M8's cleanup): R7, R8 and R21 went.
- **A5** `tests/test_factory_worker_job.py`: R18, offline.
- **A6** `tests/test_factory_worker_job.py`: R12 and R20, offline.
- **A7** `tests/test_factory_worker_start.py`, `tests/test_factory_worker_job.py`: R1 to R3 (R1's `FACTORY_RESULT_DIR`,
  and the variables it ignores, among them), offline.
- **A8** `tests/test_factory_worker_repo.py`: R9, offline.
- **A9** `tests/test_factory_worker_context.py`, `tests/test_factory_worker_repo.py`: R9 and D24, offline.
- **A10** Removed (M9's cleanup): R30 and D23 went.
- **A11** `tests/test_factory_worker_context.py`, `tests/test_factory_worker_repo.py`: R10, R31 and D29, offline.
- **A12** `tests/test_factory_worker_job.py`, `tests/test_factory_worker_context.py`,
  `tests/test_factory_worker_repo.py`: R9, R32, R33 and D18, offline.
- **A13** `tests/test_factory_worker_start.py`: R23, D26, D28 and D44, offline.
- **A14** `test_factory_worker_context.py`, `test_factory_worker_command.py`, `test_factory_worker_repo.py` and
  `test_factory_worker_start.py` in `tests/`: R9, R13, R14, R31, R33, D29 and D30, offline.
- **A15** `tests/test_factory_worker_repo.py`, `tests/test_factory_worker_context.py`: R31, R34, D29 and D31, offline.
- **A16** `tests/test_factory_worker_repo.py`: R4 and D32, offline.
- **A17** `tests/test_factory_worker_job.py`: R20 and D33, offline.
- **A18** `tests/test_factory_worker_stream.py`, `tests/test_factory_worker_live.py`,
  `tests/test_factory_worker_job.py`: R16 and D34, offline.
- **A19** `tests/test_factory_worker_repo.py`, `tests/test_factory_worker_context.py`,
  `tests/test_factory_worker_job.py`: R9, R35, D36 and D37, offline.
- **A20** `tests/test_factory_worker_repo.py`: R35 and D37, offline.
- **A21** `tests/test_factory_worker_repo.py`: R35 and D38, offline.
- **A22** `tests/test_factory_worker_s3.py`, `tests/test_factory_worker_start.py`: R2 and D41, offline.
- **A23** `tests/test_factory_worker_start.py`, `tests/test_factory_worker_job.py`: R5, R6, R22 and D42, offline.
- **A24** (M8) `tests/test_factory_worker_job.py`, `tests/test_factory_worker_outcome.py`,
  `tests/test_factory_worker_start.py`: R20, R22, R36 to R38, D45, D46 and D48, offline.
- **A25** (M8b) `tests/test_factory_worker_outcome.py`, `tests/test_factory_sidecar.py`: R20, R36's hash, R39, R40
  (with a symbolic link, a FIFO and a file above 524,288 bytes at `result.json`), D48 and D49, with the Kubernetes API
  faked, offline.
- **A26** (M9) `tests/test_factory_worker_job.py`, `tests/test_factory_worker_outcome.py`: R41 (a SIGTERM before the
  job is read, before the preparation, during a setup command, during a preparation that swallows its cancel and
  then fails, as the preparation succeeds, after a failed preparation, during the run, after a valid or an invalid
  `success`, after the run, and a second SIGTERM), R22's 143, R36's emptied file and D50; and D51's worker, without a
  status subscription and with R38's ready file once the job is read and validated, offline.
- **A27** (M11) `tests/test_factory_worker_live.py`, `tests/test_factory_worker_job.py`: R42 (each kind, the empty
  thinking and text left out, the `StructuredOutput` tool left out, the cut after the redaction, the escapes, a
  secret in a tool's result, the order against the worker's own last line), R1's and R2's `AMQP_URL` and broker
  parts gone, R16, R19's live lines, D34 and D52, offline.
- **A28** (M12) `tests/test_factory_worker_repo.py`, `tests/test_factory_worker_context.py`,
  `tests/test_factory_worker_command.py`, `tests/test_factory_worker_job.py`: R43 and D54, with R9's, R14's, R31's,
  R33's and R34's M12 parts (a job with `workspace` clones from its URLs, writes its rules and its MCP entries and reads
  no conf file, also with the conf directory empty; a name its `mcp_servers` lacks; a job without it reading the conf
  directory as before), offline.

Integration runs with Haiku, by hand:

- **I1** A `new` job in the `factory-worker` container, without volumes, that reads a file with a tool and is told a code
  word: `finished`, a valid result, the transcript in S3, the live lines in its pod's log (`kubectl logs`, R42; until
  M11 the events in `srt submit --template <job.json> --follow`). Its stream, with `tool_use`, the tool's result and
  the `StructuredOutput` tool's input deltas, is A2's fixture
  (`tests/fixtures/factory/stream_i1.jsonl`).
- **I2** A `resume` job in a new container: the model recalls I1's code word, under the same session ID (O2).
- **I3** A `fork` job: the copy's session ID (O3), and the source unchanged in S3. I3b, a fork without a given ID.
- **I4** A job stopped at a 20-second limit (O5), then a job that resumes it (O6): stopped while the model streams
  (I4a, I4b) and while a tool runs (I4c, I4d).
- **I5** A job with a schema the model can't satisfy (O1).
- **I6** `/code-review` against a commit in a test repo (O4); I6b the same through the Skill tool.
- **I7** No memory: a `MEMORY.md` with a code word is planted in the repo's project directory in the container; the job
  asks for the code word, and the model can't name it.
- **I8** In a test repo with a SessionEnd hook that writes a marker file and a `.mcp.json` with a server: the marker
  doesn't appear (O7), and the server isn't available to the job (O8). A control run by hand without the flags shows
  the markers and the server.
- **I9** No workspace rules but the factory's (R10, R31): in the container of a job whose repo has a context repo and
  an MCP server (say `web-app`, whose table in `repos.toml` has `context = ["shared-lib"]` and
  `mcp_servers = ["docs-search"]`), read while the job runs, `/home/factory/work/CLAUDE.md` is `docker/workspace.md`,
  then the workspace's `workspace.md`, then the context repos' line naming `shared-lib`, then the MCP servers' line
  naming `docs-search`, and nothing else. A job in runtime, which
  has no context repos, asked for a fact that only the host's workspace file holds (the scratch directories' table),
  doesn't know it, and knows one that only runtime's CLAUDE.md holds (O7). Its `effort` is `low`,
  and its transcript's requests carry `low` (D16, R14).
- **I10** Removed (M11, [contracts](contracts.md) D33): no dead-letter queue; a job file that doesn't validate exits 2
  (R6, R22).
- **I11** Before I1, the bucket and identity (R28; [RUNTIME.md](../RUNTIME.md), "The S3 bucket and the workers'
  identity"): with the workers' keys, `head-bucket` answers and a `put-object` into another bucket is refused;
  `get-public-access-block`, `get-bucket-encryption` and `get-bucket-lifecycle-configuration` show the bucket's
  settings there.

M3's integration runs: the cancel in [orchestrator](orchestrator.md) I16 and I16b; the workspace file in I9.

D30's check:

- **I12** In a scratch directory, a repo (`git init`, a CLAUDE.md, a SessionStart hook in `.claude/settings.json`) and
  two sibling directories; one holds a CLAUDE.md and `.claude/rules/` with code words, a skill, a command, an agent, and
  settings with a SessionStart hook and `enabledPlugins`. From the repo, `claude -p --model haiku` with D30's flag
  settings for both siblings (`disableAllHooks`, an `env`, `additionalDirectories`, the deny rules), in `acceptEdits`
  and in `default`, and without them as the control. It shows whether Claude Code takes `additionalDirectories` and
  `Edit` deny rules from the flag settings, keeps the rest of that JSON, loads nothing of those directories, and lets
  the job read there but not edit, in `acceptEdits` and `default`.

D36's check:

- **I13** After the deploy, a job on a scratch branch of a target repo, where the branch's `.claude/settings.json` sets
  an `env` variable and `.claude/skills/` holds a skill (R35, D36): the job doesn't see the variable (`printenv`), and
  neither file is in its clone.

D37's check:

- **I14** After the deploy, a job on a scratch branch of runtime whose `sub/.claude/skills/` holds a skill and whose
  `.claude/output-styles/` holds a file, where the job reads a file in `sub/` (R35, D37): neither file is in its clone,
  the skill isn't among the job's skills, and `.claude/rules/` is there.

M8's check, after the deploy of its first step ([contracts](contracts.md) D20); the runs end to end are
[operator](operator.md) I8 to I13:

- **I15** A `job` probe: while it runs, `/tmp/factory-alive` is younger than 60 seconds and `/tmp/factory-ready`
  exists (`kubectl exec`); after it, its pod's terminated `message` is a `JobOutcome` whose `result_sha256` is the
  SHA-256 of its `result.json` in S3.
- **I16** (M8b, after step 2) A `job` probe: while it runs, from its worker's container (`kubectl exec`, as `factory`
  and as root through `sudo`), no file named `token` or under a `serviceaccount` directory, no such mount in
  `/proc/self/mountinfo`, none of the sidecar's processes, and a call to `https://kubernetes.default.svc` without a
  token refused; after it, its sidecar's log shows one patch and no token.

M9's: the stop on SIGTERM in [operator](operator.md) I19 and I20; and this spec's O10, answered.

M11's check, on a deployment after its step 1 ([contracts](contracts.md) D34):

- **I17** A `job` probe whose prompt has it run a tool whose output holds a known token (one of R19's secrets): its
  pod's log (`kubectl logs`) shows one live line per block (R42), the token as `***`; and a `job` probe whose worker
  gets a SIGTERM while its run goes on, its pod left in place (sent to the worker's process with `kubectl exec`; R41):
  its `FactoryJob`'s `status.message` ([operator](operator.md) R5) and its job's `failure_detail`, the log's tail (D53),
  end with the worker's own lines after the run, from `claude exited` to its last line, with no live line after `claude
  exited`.

M12's check, on a deployment after its switch ([contracts](contracts.md) D36, step 4):

- **I18** A `job` probe on a repo of the deployment's `Workspace`: its job's spec has `workspace`, and its
  `/home/factory/work/CLAUDE.md`, read while it runs, holds that `Workspace`'s `rules` after `docker/workspace.md`. In
  the small second workspace of [orchestrator](orchestrator.md) I28, a `job` probe's file holds that workspace's rule
  and not the first's, and its context repo is beside its clone, at master. After M12's cleanup, a worker's pod mounts
  nothing under `/opt/factory/conf/`, and a `job` probe runs end to end.

## Stops

- An open check whose answer breaks a decision, for example a session that doesn't resume from its `.jsonl` alone (D3,
  D4).
- A contract change beyond an added optional field ([contracts](contracts.md) Stops).
- Anything that needs the database, the API or the router.
- A token in the worker's container, or a way for job code to reach the sidecar's (D49).
