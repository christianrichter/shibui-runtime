# Worker

- **Milestone:** M1, Linear GAM-212; M3 (a cancel stops a running job, the workspace rules), GAM-214; M5 (the worker as
  a k8s Job), GAM-206.
- **Status:** its row in [README.md](README.md) ("The specs").
- **Code:** `src/shibui_runtime/factory/worker/`, and modules it shares in `src/shibui_runtime/factory/`: `topology.py`
  (contracts R1 to R3's declarations, shared with the API and the orchestrator), `repos.py` (the conf directory, and the
  target repos, their context repos and their MCP servers from its `repos.toml`, D29 to D31; the clone paths, the forge,
  git's credential helper), `proc.py` (a setup command in its own process group, D19; shared with the router's call),
  `redact.py` (R19's redaction) and `storage.py` (S3, shared with `srt session pull`). Contracts:
  [contracts.md](contracts.md).

## The task

The worker runs one job spec in one container and exits. It takes the spec from `factory.jobs.<pool>`, checks out the
repo, restores the session it continues, runs Claude Code headless with the job's result schema, streams what happens,
uploads the session and the job's files to S3, and reports the result. It keeps nothing: no mounts, no memory, no
database. The orchestrator publishes the jobs (D10), and `srt` shows what they do.

## Decisions

- **D1** The worker wraps the Claude Code CLI (`claude -p`), not the Agent SDK (Christian, Nov 1 2026).
- **D2** The result comes through `--json-schema`; the `report_result` MCP server is not used (Christian, Nov 1 2026).
- **D3** The session ID is set from outside (Christian, Nov 1 2026).
- **D4** Sessions and artifacts live in AWS S3, eu-central-1 (Christian, Nov 1 2026).
- **D5** No mounts, no Claude Code memory, no database access (Christian, Nov 1 2026; DESIGN.md principle 6).
- **D6** The job message is acknowledged at the start ([contracts](contracts.md) D2).
- **D7** The repo sits under the factory's own root, `/home/factory/work/<repo>` (Christian, Nov 25 2026, GAM-364): the
  factory and the host are separate setups. It replaces the host's layout, chosen so that a pulled session would open
  on the host with `claude -r`; a job's paths needn't match the host's, as resume-template showed: its jobs ran at
  another path than its host checkout, and its blog-post tasks worked (Nov 23 2026).
- **D8** Claude Code's config directory is the container's own `~/.claude`: one container runs one job, so it is per job
  already. `CLAUDE_CONFIG_DIR` would only matter for a worker that runs several jobs (proposed with this spec;
  Christian, Nov 2 2026).
- **D9** No pre-cloned repos for the factory worker: each job clones its own repo only, so the factory needs no private
  code in the image, the clones can't go stale, and nothing is rebuilt when a target repo changes (Christian, Nov 2
  2026). Each job makes a full clone of its own repo, and of its context repos (D30), where a job with
  credentials made partial ones: one clone mode for these clones instead of two, and as fast as a partial clone or
  faster for all eight targets, 0.6 to 2.9 seconds against 1.0 to 4.0, each repo's median (Christian, Nov 15 2026,
  GAM-288). Its cache part, `make init` from a uv package cache built into the image, is replaced by D28 (Nov 13 2026).
  D30 adds the repo's context repos, cloned at master beside it, read-only (Nov 13 2026).
- **D10** The orchestrator publishes the jobs, and the starter runs a worker container per waiting job
  ([orchestrator](orchestrator.md), [starter](starter.md)) (proposed with this spec; Christian, Nov 2 2026).
- **D11** The factory worker is the image's entrypoint, and nothing runs before it: no reset of other repos, no `make
  init` but the job's (R9), no shared `local_state`, no plugin install at the start (D26) (from the spec check;
  Christian, Nov 2 2026).
- **D12** No workspace rules but the factory's: a job loads its repo's CLAUDE.md and the factory's workspace file
  (D21), never shibuihq's `WORKSPACE.md`, which is written for sessions on the host (`local_state`, worktrees, `.local`
  credentials) and would contradict the factory (Christian, Nov 2 2026). What the factory's file holds: D35.
- **D13** Replaced by D26 (Nov 6 2026); D11 keeps that no plugin is installed when a container starts.
- **D14** A target repo's hooks don't run in a job. They are conveniences for interactive sessions (shibuihq's
  SessionEnd hook commits and pushes to master), and the factory has its own guards (from the spec check; Christian, Nov 2 2026).
- **D15** A job gets only the MCP servers its tool policy names, from a catalog in the image
  (`conf/mcp-servers.json`, D29); a repo's `.mcp.json` is ignored (from the spec check; Christian, Nov 2 2026). The
  render adds the servers of the job's repo to that policy, and the catalog's rules are D31's (Nov 13 2026).
- **D16** Effort is set per job (`effort`, passed as `--effort`). Without it the image's setting holds, today `max`
  with thinking always on (`docker/settings.json`) (from the spec check; Christian, Nov 2 2026).
- **D17** The S3 bucket and the workers' AWS identity were created by hand for M1, with one-off AWS CLI commands that
  aren't versioned; nothing in this repo creates or changes them. Later a small Terraform project in gamble-infra
  manages the factory's cloud resources, importing these (Christian, Nov 2 2026).
- **D18** Claude Code and the job's setup commands (`git`, and `make init`, which runs the repo's code at the job's
  ref) don't get the worker's own credentials in their environment: it is the worker's without `ANTHROPIC_API_KEY`,
  `AMQP_URL` and every `AWS_*` and `FACTORY_*` variable, so nothing in a job picks them up by itself (an `aws` call, an
  SDK that reads `AWS_*`). It is no boundary: the job's commands run as the worker's user, so a tool that reads the
  worker's `/proc/<pid>/environ` gets them, and with them could do what the worker's broker account allows
  ([contracts](contracts.md) R5a) or overwrite objects in the bucket (DESIGN.md "Security"). That risk is accepted for now; running the job's commands as a second user would close
  it. `GITHUB_TOKEN` and `GITLAB_TOKEN` stay, for `gh` and `glab` (taken while implementing, by the implementing
  session, Nov 2 2026; extended to the setup commands, and the risk accepted by Christian, the same day). The setup
  commands don't get `CLAUDE_CODE_OAUTH_TOKEN` either, with credentials and without (R32): the clone, the context repos
  (R33) and `make init`, which runs the branch's own Makefile. Claude Code gets it back, from the worker's configuration
  (R15) (Christian, Nov 15 2026, GAM-281).
- **D19** Each setup command (`git`, `make init`) has a limit of 15 minutes; a hanging one would keep its job alive on
  heartbeats forever. At the limit it is killed with what it started (it runs in its own process group), and the job
  fails with `setup`. A command's exit ends it even while a process it started holds its output; that process is
  killed with the group after 10 seconds, and the output is read for up to 10 seconds more; one that left the group is
  left behind (taken while implementing, by the implementing session, Nov 2 2026).
- **D20** (M3) A cancel stops a running job: the worker listens for its task's status events and, on `cancelled`,
  stops the run as at its limit and reports `failed` with the reason `cancelled` ([orchestrator](orchestrator.md) D17,
  [contracts](contracts.md) D7) (Christian, Nov 3 2026).
- **D21** (M3) The workspace rules reach a job as a file the worker writes above the repo,
  `/home/factory/work/CLAUDE.md`, for every job: the image's factory workspace file, then the workspace's rules
  (`conf/workspace.md`, D35), then the lines naming the job's context repos and MCP servers (R31) (Christian, Nov 3
  2026, the file's making proposed with this spec the same day; the context and MCP lines from D30 and D31, Nov 13
  2026; for every job, and without shibuihq's shared rules file, from D35, Nov 18 2026; the workspace's rules from
  D35, GAM-361, Christian, Nov 24 2026).
- **D22** (M3) A job whose tool policy says `credentials: false` runs without the GitLab and GitHub tokens: Claude Code
  gets neither in its environment, and git finds no token: the global config holds none (D32), and the environment
  lacks both (R32). A deny list holds against the commands it names, not against a job with Bash and a token (a `curl`
  to GitLab's API merges as well as `glab mr merge`), and the review job runs any Bash on untrusted diffs and needs no
  token. As D18 says, this is no boundary against a job that reads the worker's own `/proc/<pid>/environ`; it takes
  away the ready path (Christian, Nov 3 2026; [contracts](contracts.md) D9). `.env.docker`'s other secrets, its X API
  keys
  (`X_CONSUMER_KEY`, `X_CONSUMER_SECRET`, `X_BEARER_TOKEN`, `X_ACCESS_TOKEN`, `X_ACCESS_TOKEN_SECRET`) and its email
  server's password (`MCP_EMAIL_SERVER_PASSWORD`), which nothing in the factory reads, aren't dropped (D18 drops only
  the worker's own variables) and reach every job, the review job included: an accepted risk for now (Christian, Nov 3
  2026).
- **D23** (M3) The worker names its status queue (R30) `factory.worker.<the job's 8 hex digits>.<8 random hex digits>`
  rather than leaving the name to the broker: aio-pika's robust channel declares a queue again by its name after a
  reconnect, which a broker-named queue (`amq.gen-…`) can't be, and the management API shows whose queue it is, as the
  API's own (api D12). A watch that fails (the broker refuses the declaration or the binding) is logged and the job
  runs without its cancel, as a job whose cancel was missed does (orchestrator D17) (taken while implementing, by the
  implementing session, Nov 3 2026).
- **D24** The worker creates `local_state/` in every clone, as an empty directory, so a job's scratch files have their
  place ([playbooks](playbooks.md) D47) (Christian, Nov 5 2026). Every target repo's `.gitignore` lists `local_state`;
  the worker doesn't check it; [RUNTIME.md](../RUNTIME.md)'s "Adding a target repo" asks for it. D11's "no shared
  `local_state`" means the host's shared one, which stays absent: an empty directory per clone doesn't contradict it.
- **D25** A job reaches the broker with its own account, and the rest of the factory only with credentials no job gets
  (Christian, Nov 5 2026; on k8s, Nov 9 2026): the API asks for a token ([api](api.md) D16), Postgres for a password
  ([store](store.md) R23), and the broker's admin password is in nothing a job gets ([contracts](contracts.md) R5a).
  Approvals come only through the API. A job's pod reaches every pod and Service of the cluster ([k8s](k8s.md) D1,
  R17).
  - Jobs running at once share a node's bridge, and a job is root through the image's `sudo`. With `NET_RAW` it could
    spoof ARP on that bridge and read or forge another worker's plaintext AMQP, past [contracts](contracts.md) R4a, so
    the worker drops it ([k8s](k8s.md) R4). Accepted: one job can reach a port another has open, while no job serves
    anything.
  - Accepted, with no firewall: a job reaches the LAN, the tailnet and the host's ports open on all interfaces (port
    22 of the tailnet's servers answered from a job's container on tp2, but no peer runs Tailscale SSH, so a login still
    needs a key; Nov 5 2026).
    On x500 the cluster's configuration stays as it is and enforces no NetworkPolicy ([k8s](k8s.md) D1,
    R17) (Christian, Nov 9 2026).
  - Accepted: gamble's dev database publishes `0.0.0.0:15439` on x500's host and its login is in gamble's README, so a
    job can reach it ([k8s](k8s.md) R17). Prod's database isn't on x500.
- **D26** The image installs no plugin (Christian, Nov 6 2026). The private `shibui-workflow` plugin left it, with the
  Dockerfile's step that added its marketplace and installed it: no playbook uses it, its skill list misled a review,
  and its skills assume the host's checkout, so they can't run in a job. The Claude Code step's `claude
  plugin marketplace add` of the two public marketplaces, `anthropics/claude-plugins-official` and
  `anthropics/knowledge-work-plugins`, stays: it installs nothing. Replaces D13. D11's "no plugin install at the
  start" still holds. Since Nov 13 2026 shibui-workflow is a target repo (R9): a job clones it like any other, and the
  image holds no clone of it (R23).
- **D27** The factory's workspace file holds the principle *Build the least that meets the spec* (Christian, Nov 11
  2026), its text in `docker/workspace.md` (R31), so every job of every playbook reads it from one place;
  software-change's plan, implement and fix point to it by its title ([playbooks](playbooks.md) D38). The worker
  writes the file for every job (R31), so no prompt carries a copy. It stays in `docker/workspace.md` when the
  workspace's rules move to `conf/workspace.md` (D35), since those prompts point to it by its title (GAM-361,
  Christian, Nov 24 2026).
- **D28** The image holds no uv cache, and a job's `make init` downloads its dependencies from PyPI (Christian, Nov 13
  2026). This replaces D9's cache part. The cache was for a factory on a laptop with an unreliable connection; x500 is
  on the home line, where a `uv sync` without a cache takes seconds (on tp2: gamble 8.0 s and 710 MB, steve-screener
  4.5 s, gamble2sql 2.6 s, runtime 2.3 s, shibuihq 1.6 s; Nov 13 2026). So the build needs no secret and
  clones no repo (R23). Accepted: a PyPI outage fails a job's setup (reason `setup`), and the router asks Christian
  about the failed job. Every target repo keeps its `make init`, which the worker runs in every job's clone (R9).
- **D29** The repos a job can target are in one file, `conf/repos.toml`, one table per repo with its URL, which every
  component reads through the factory's `repos.py`: the worker (R9, R33), the API, the orchestrator and the Linear
  adapter (Christian, Nov 13 2026). The list stood in code, the Dockerfile, tests, specs and docs; the specs and docs
  point to the file. Adding a repo: `docs/RUNTIME.md`, "Adding a target repo". A table's optional `context` key lists
  its context repos (D30), read through `REPO_CONTEXT`, and its optional `mcp_servers` key its MCP servers (D31), read
  through `REPO_MCP_SERVERS`.
  - The conf directory (GAM-361, Christian, Nov 24 2026): the workspace's files, `repos.toml`, the MCP catalog
    `mcp-servers.json` (D15) and the workspace's rules `workspace.md` (D35), are runtime's top-level `conf/`, laid out
    as the factory reads them, which the image copies to `/opt/factory/conf/` (R23). The package ships no
    `repos.toml`, and `docker/` holds no catalog. `repos.py`'s `CONF_DIR` is that directory, or `FACTORY_CONF_DIR`
    when set, which the tests set, and which `srt replay` also reads on the host for the workspace's playbooks
    ([clients](clients.md) R12): the image, `k8s/` and the env files don't set it. A later step that moves `conf/` out
    of runtime changes only how the files arrive, not the code. The image mixed Shibui's workspace into the factory in
    three places. `conf/` also holds the workspace's own playbooks, `playbooks/` ([playbooks](playbooks.md) R1), and
    their specs, `docs/` (GAM-366, Christian, Nov 25 2026).
  - `repos.py` loads `CONF_DIR`'s `repos.toml` once, on first use (`repo_maps`), and serves `REPO_URLS`,
    `REPO_CONTEXT` and `REPO_MCP_SERVERS` from it: the worker, the API and the Linear adapter import the names, so they
    load the file at their import and fail at startup when it is missing or broken; the orchestrator reaches it only
    through the render, which reads the map when it renders, so it fails at its first render instead (accepted);
    `srt` and the TUI never read it, so they work on the host without `conf/`.
  - The factory's tests run against a fixture workspace with made-up repos (`tests/fixtures/factory/conf/`, through
    `FACTORY_CONF_DIR`), and compute their expectations from its file; `tests/test_factory_conf.py` checks runtime's
    `conf/`.
- **D30** Each target repo has a static list of context repos, its table's `context` key in `conf/repos.toml` (D29), and
  every job gets its repo's context repos beside its clone, read-only, at master's commit when the job starts (R33)
  (Christian, Nov 13 2026, GAM-268). A job cloned one repo and could read no other, which blocked cross-repo work and
  research.
  - The lists: shibuihq gets gamble, gamble2sql and runtime; gamble gets gamble2sql; gamble2sql gets gamble and
    shibuihq; gamble-infra gets gamble2sql, runtime and caddy-jsonrpc-matcher; shibui-workflow gets shibuihq;
    steve-screener gets gamble and gamble2sql; resume-template gets runtime, gamble, gamble2sql, shibuihq and
    shibui-workflow; runtime gets none. Each name is another repo of the file. A list isn't chosen per task, per Linear
    label or per playbook: changing one means changing the file. Nothing is pinned per task.
  - resume-template, Christian's site, joined the targets with all five (Christian, Nov 22 2026): the factory is to
    write its blog posts (its `_blog/STRATEGY.md`, "The factory writes posts"), and the posts cite the factory, Shibui
    Finance's data pipeline, MCP server and product repo, and the skills. A job drafts from the evidence files in that repo and checks
    beside its clone each source a file cites in these repos.
  - shibuihq joined gamble2sql's list, and gamble2sql steve-screener's, when shibuihq's shared rules file stopped
    reaching jobs (D35; Christian, Nov 18 2026): gamble2sql's jobs read the content rules and the showcase floors in
    shibuihq's `CONTENT.md`, and steve-screener's the DuckDB rules in gamble2sql's `server_instructions.md.j2`. The MCP
    server sends those rules to no client when it connects (its `initialize` answer has no `instructions`), only as
    the result of its `get_database_schema` tool, which a job calls only when it chooses to (checked Nov 18 2026).
    Accepted (Christian, Nov 18 2026): shibui-workflow gets no SQL context for now, so its jobs can't read the SQL rules
    its CLAUDE.md points to, gamble's and gamble2sql's, which shibuihq's shared rules file had carried.
  - caddy-jsonrpc-matcher gets none: it is the only public target, and a job there must have no private repo beside it
    to copy from into a public PR, commit or comment. gamble-infra still gets it, since reading a public repo is
    harmless.
  - Read-only in three ways: the context repos reach Claude Code as `permissions.additionalDirectories` in the job's
    `--settings` JSON, which lets it read them; the same JSON denies `Edit` under each (`Edit(//<path>/**)`, which
    covers Write, MultiEdit and NotebookEdit too); and each clone's push URL is a path under `/dev/null`, which can
    never exist, so `git push` fails at once and locally.
  - Not `--add-dir`: it loads an added directory's `.claude/skills/`, `.claude/commands/`, `.claude/agents/` and its
    settings' `enabledPlugins` (Claude Code's docs, and I12 on 2.1.316), while `additionalDirectories` grants file
    access only and loads none of the directory's configuration (Christian, Nov 13 2026). So their CLAUDE.md, rules,
    skills, commands,
    agents, settings and hooks don't load, even with `CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD=1`, which matters
    only for `--add-dir` (I12); a job that reads a context repo's CLAUDE.md with Read sees a plain file.
  - It is no sandbox: implement and fix hold tokens and Bash, and a deny rule holds against Claude Code's file tools
    and the file commands and redirections it recognizes in Bash, not against a script that writes files itself, nor
    against a commit in a context repo, which only the push URL keeps in the container. It keeps a job from changing
    another repo by accident.
  - The cost: a few seconds per context repo. Their clones are D9's full clones; they run one after
    another, and the image holds none (D28).
  - Accepted: shape, plan and research can't run `git -C` on a context repo's history, since their tool policies allow
    no such command (a follow-up for the playbooks).
- **D31** Each target repo has a static list of MCP servers from the catalog (D15), its table's `mcp_servers` key in
  `conf/repos.toml` (D29), and every job of that repo gets them: the render merges them into the job spec's tool policy
  (R34, [playbooks](playbooks.md) D43) (Christian, Nov 13 2026, GAM-270). No template named `shibui-finance`, so no job
  could query Shibui Finance's data.
  - The lists: gamble2sql, gamble, shibuihq and steve-screener get `shibui-finance`; runtime, gamble-infra,
    shibui-workflow, caddy-jsonrpc-matcher and resume-template get none. A list isn't chosen per task or per template beyond what the
    templates already name: changing one means changing the file, reviewed in runtime. Each name is a key of the
    catalog's `mcpServers`. The loader doesn't check it, since the catalog is another file of `conf/`; a test checks
    `conf/`'s files, and a spec naming a server the catalog lacks still fails its job with `setup` (R14).
  - The catalog's rules (Christian, Nov 13 2026): remote HTTP servers only, no local commands (`npx`, `uvx`), which
    would run fetched code with the job's tokens; no server that needs an interactive login (such as Linear's) or acts
    outward (such as email); adding a server is a change to `conf/mcp-servers.json` in runtime
    ([RUNTIME.md](../RUNTIME.md), "The MCP catalog"). A repo's own `.mcp.json` stays ignored (D15): it serves
    interactive sessions, and a job's branch could change it.
  - The workspace file names the job's servers and asks that every `user_prompt` the job passes to a tool of theirs
    start with `factory <the task's 8 hex digits>: ` (R31), so Shibui Finance's logs and reports can tell the factory's
    queries apart.
  - Rate limits accepted (Christian, Nov 13 2026): gamble2sql's Caddy allows 150 `tools/call` an hour and 350 a day per
    client IP, and every job on x500 shares its home IP. A job that hits the limit gets the tool's error and reports
    it.
  - A server's tools work in a headless job only with the allow rule `mcp__<name>`, which allows every tool of the
    server; without it, every call is refused (Claude Code 2.1.316). So the render adds `mcp__<name>` for each of
    the repo's servers ([playbooks](playbooks.md) D43).
- **D32** Git gets the GitHub and GitLab tokens through credential helpers that read them from git's environment, not
  from URLs in the global config that hold them (Christian, Nov 13 2026, GAM-273). The URLs
  `url.https://x-access-token:<token>@github.com/.insteadOf` and `url.https://oauth2:<token>@gitlab.com/.insteadOf`
  put a token into `git remote -v`, `git config -l` and git's own error messages, and from there into an uploaded
  transcript (D33). Checked by Christian on Nov 14 2026 in the image (git 2.43.0, `/bin/sh` dash): clone, fetch,
  `ls-remote` and `push --dry-run` against both forges, the `git@github.com:` form included, with no token in the
  config, in `git remote -v` or in any output; without the tokens a private GitLab repo fails at once (exit 128, no
  prompt).
  - R4's entries, in this order: an empty `credential.helper` first, since git reads helpers in the files' order and an
    empty value clears every helper read before it, so after the per-forge helpers it would clear them too;
    `credential.https://github.com.helper` and `credential.https://gitlab.com.helper`, each a shell function `!f() {
    echo username=<user>; echo "password=$<variable>"; }; f` (`x-access-token` with `GITHUB_TOKEN`, `oauth2` with
    `GITLAB_TOKEN`), built by `credential_helper` in `repos.py`; the rewrite of `git@github.com:` to
    `https://github.com/`, which holds no token, so an SSH-style URL goes through the helper too; the identity.
  - What runs with the tokens in its environment authenticates: the worker's setup git commands (R9), and with
    credentials `make init` and Claude Code's tools (R15, D18). A job without credentials has neither (R32), and the
    helpers answer an empty password.
- **D33** Before it uploads a job's session (R20), the worker replaces each of R19's secrets with `***` in the
  transcript and in every file of the session's directory (Christian, Nov 13 2026, GAM-273). R19 redacted only
  `stream.jsonl` and `stderr.log`, while the transcript holds a tool's output in full (D32's leak).
  - Each file is rewritten in place just before its upload: read as bytes, decoded as UTF-8 with
    `errors='surrogateescape'`, redacted, and encoded back the same way. The round trip is byte-exact for any file, so
    every file is treated alike and none is guessed to be binary. A file is written back only when its content
    changed.
  - A file whose read or write fails isn't uploaded (proposed in shaping): a failed redaction must not send a token to
    S3.
  - Only the job's own session: a fork's source is neither redacted nor uploaded. A later job that resumes the session
    restores the redacted copy, which resumes (`claude -p --resume`), and gets its tokens through its
    environment.
  - Every artifact is redacted too (R20; Christian, Nov 15 2026, GAM-288). Only the result in `finished` isn't, so a
    token the model writes into its structured output still reaches the broker and Postgres.
- **D34** Every job event is redacted before it leaves the worker (Christian, Nov 15 2026, GAM-278). `text`,
  `thinking`, `tool_use` and `result_delta` went to the broker and the clients unredacted, and a tool's output in a
  `tool_result` ([contracts](contracts.md) D13), from `env` or an error message, can hold a token.
  - One place does it, the event sink (`EventSink.emit` in `worker/broker.py`, which takes R19's secrets): each secret
    becomes `***` in every string field of every kind. Only then are `tool_use`'s input and `tool_result`'s text cut
    at 2,000 characters (`PREVIEW_CHARS`, [contracts](contracts.md) R18), so a cut never leaves part of a secret. The
    parser (R16) hands the sink whole texts.
  - Accepted: a secret that two consecutive deltas carry in pieces isn't redacted in the live events, since each event
    is redacted alone. `stream.jsonl`'s redaction (R20) handles that case there, and the live events don't take on its
    machinery.
  - The result in `finished` stays unredacted (D33); `detail` and the warnings already are (R19).
- **D35** The factory's workspace file, `docker/workspace.md`, and the workspace's rules, `conf/workspace.md` (D29),
  hold every rule a job of any repo follows that no target repo owns (Christian, Nov 18 2026): the rules about a job's
  environment ([playbooks](playbooks.md) D47), among them `uv run <tool>` instead of the bare tool, a pipeline's exit
  code and the `pgrep -f` and `pkill -f` pitfall, the principle *Build the least that meets the spec* (D27), claims
  verified before the result states them, and where a proposed rule goes.
  - The split (GAM-361, Christian, Nov 24 2026): `docker/workspace.md` holds what holds for every job of the factory,
    whatever the workspace, and names no repo of `conf/repos.toml` and no person: the fresh clone, worked in directly,
    `local_state/` and the manifest, a long text by file, a read-only job, no memory, the result through the schema,
    proposals, nobody answering questions, and *Build the least*. `conf/workspace.md` holds the workspace's rules: that
    the rules of sessions on Christian's host don't apply and the host's `local_state/` and `.local/` aren't here,
    `uv run <tool>`, a pipeline's exit code, the `pgrep -f` pitfall, claims verified, and where another rule goes. They
    are this workspace's habits and Shibui's lines, which leave runtime with `conf/`, while the factory's file stays
    with the factory.
  - A rule about one subject (a repo's workflow, SQL, content) lives in the repo that owns it, which a job reads in its
    clone or, when its repo has that one as a context repo, beside it (D30).
  - This replaces the shared rules file of shibuihq that the factory's file inlined at a commit the orchestrator pinned
    per task (D21, [orchestrator](orchestrator.md) D20): each file now serves one kind of session, these the factory's
    jobs and shibuihq's `WORKSPACE.md` the interactive sessions on the host; nothing is pinned per task, the
    orchestrator runs no git and needs no GitHub token, and the worker makes no clone of shibuihq for a rules file
    (shibuihq stays a target and a context repo, D30).
- **D36** Every job's clone of its own repo leaves out the repo's Claude Code configuration, through a non-cone sparse
  checkout (R35; Christian, Nov 17 2026, GAM-298). D37 replaced its list and its patterns (Nov 19 2026). Claude Code
  uses a repo's `env` block, helper commands such as `apiKeyHelper`, and a project skill's hooks and `allowed-tools`
  even in a folder that was never trusted (Claude Code's docs, permissions, "What runs before you trust a folder"); on
  Nov 16 2026, with 2.1.325 and the worker's flags (R14), a repo's `env` reached the session, and an implement job's
  branch, which review, fix and report check out next, could carry one such as `ANTHROPIC_BASE_URL`.
  - A task that must change a path D37's patterns leave out isn't a factory task: Christian makes such changes by hand.
    On git 2.43.0, without a global gitignore: `git add <path>` on such a path refuses it, with git's sparse-checkout
    advice and a non-zero exit. A file a job writes at such a path committed at the ref, `git add -A` and
    `git commit -a` skip silently, with exit 0. At such a path not committed at the ref (today every repo's
    `.claude/settings.json`, and `.claude/settings.local.json` everywhere but in shibuihq, whose `.gitignore` ignores
    it), `git add -A` stages everything else, then exits 1 with the sparse-checkout warning. Nothing more is built for
    this case.
  - The flags stay: `disableAllHooks` (D14) and `--strict-mcp-config` (D15), and R14 is unchanged. The context repos
    keep their full checkout: nothing of them loads (D30).
  - Not taken: `--setting-sources user`, which also drops the repo's CLAUDE.md and rules (checked Nov 16 2026); the
    worker passing the instructions itself with `--append-system-prompt-file`, a bigger change to what a job loads; a
    setup check that fails on unknown settings keys, which detects instead of preventing.
- **D37** In the job's clone, every `.claude/` folder, at any depth, keeps only `rules/` and `CLAUDE.md`; a symlink
  named `.claude`, at any depth, and the root `.mcp.json` are left out too. `git sparse-checkout set --no-cone` gets
  `/*`, `!/.mcp.json`, `!**/.claude`, `**/.claude/rules` and `**/.claude/CLAUDE.md`, in this order (R35); the patterns
  have one home, `SPARSE_PATTERNS` in `worker/repo.py` (Christian, Nov 19 2026, GAM-304). They replace D36's list and
  its patterns, which three ways got around (checked Nov 19 2026): a nested `sub/.claude/skills/` loads the first time
  the session reads a file in `sub/`; a symlink at `.claude/skills`, `.claude/commands` or `.claude/agents` is checked
  out, since D36's `!/…/` patterns match only directories; a `.claude` that is itself a symlink, at any depth, exposes
  the files behind it under their own names. A denylist also lets through anything a later Claude Code version reads
  from `.claude/`. D38 added two patterns at their end (Nov 19 2026).
  - `rules/` and `CLAUDE.md` are the instruction files Claude Code loads from a `.claude/` folder, the same ones R10
    checks above the repo. A symlink at or under `.claude/rules`, or at `.claude/CLAUDE.md`, is kept: rules and
    CLAUDE.md are content the job is meant to read.
  - A symlink named `.claude` is a single index entry: `!**/.claude` drops it and no pattern adds it back, so it is
    dropped whole, with any rules behind it.
  - No check runs after the checkout, and nothing fails the job: the clone drops these paths and the job continues,
    as with D36.
  - A job can still edit rules: `git add -A` stages changes and new files under `.claude/rules/` and `CLAUDE.md`
    files, nested ones included. Anything else written under a `.claude/` folder behaves as D36 describes: a file
    committed at the ref is skipped silently (exit 0), and a new one makes `git add -A` exit 1.
  - Not taken: D36's six paths at any depth, plus a setup failure on any symlink at or under `.claude`, which breaks
    with dropping and continuing, and fails a repo that symlinks a rules file; the same paths plus a failure only on a
    symlink named `.claude`, still a denylist; leaving nested folders out of scope, so a committed nested skill would
    load in a job.
- **D38** Every `.claude/` folder nested anywhere below a `.claude/<folder>/` stays out of the job's clone, its
  `rules/` and `CLAUDE.md` included: D37's patterns get two more at their end, `!**/.claude/*/**/.claude/rules` and
  `!**/.claude/*/**/.claude/CLAUDE.md` (R35; Christian, Nov 19 2026, GAM-306). D37's add-backs match at any depth, so
  they brought back a `.claude/rules/` or `.claude/CLAUDE.md` nested inside a folder D37 leaves out. Git decides a file
  by the deepest folder of its path that a pattern matches, and among the patterns that match that folder the last one
  wins: hence the two patterns at that depth, and last.
  - With Claude Code 2.1.328 and the worker's flags (R14), `.claude/commands/.claude/rules/evilcmd.md` was listed as
    the command `.claude:rules:evilcmd`, and `.claude/agents/.claude/rules/evilagent.md` as a subagent (checked Nov 19
    2026): a branch's command, with its `allowed-tools`, or agent reached every job on that ref, which D36 and D37 guard
    against. Nested `SKILL.md` files under `.claude/skills/…/.claude/rules/` were not listed.
  - On git 2.43.0, with D37's patterns, the nested `rules/` files of a command and an agent,
    `.claude/skills/x/.claude/CLAUDE.md` and `.claude/rules/deep/.claude/rules/x.md` were checked out; adding
    `!**/.claude/*/**/.claude` changed nothing. With the two patterns, only the kept files were on disk, and the status
    was clean (checked Nov 19 2026).
  - A `.claude/` folder nested inside `.claude/rules/` is left out too, for example
    `.claude/rules/deep/.claude/rules/x.md`: no repo has one, and this keeps the patterns simple.
  - A file a job writes under such a nested folder now behaves as D36 describes.
  - Not taken: `!**/.claude/*/**/.claude`, which matches a folder higher up and doesn't override the add-back; a check
    after the checkout that fails the job, since D37 chose dropping and continuing.
- **D39** The image holds Ruby 3.4 from the Launchpad PPA `ppa:mubiinc/ruby`, with bundler and Ruby's headers, and no
  gems (R23; Christian, Nov 22 2026). resume-template's jobs run `make init` (`bundle install`) and check a change with
  `bundle exec jekyll build`, and without Ruby in the image each of them failed at `make init`. 3.4 is the minor version
  Amplify (image `ruby:3.4`) and the site's GitHub CI build with; Ubuntu 24.04's own Ruby is 3.2.
  - The Dockerfile installs the package `ruby3.4`, named by its minor version and not an exact build: the PPA publishes
    only its newest build, so a pin such as `3.4.13-202611190~noble1` would break the build at its next upload. The
    package holds `ruby`, `bundle` and `gem` in `/usr/bin`, so the image adds no links, and Ruby's headers under
    `/usr/include/ruby-3.4.0`, since the PPA has no headers package (checked Nov 22 2026): the site's gems with native
    extensions compile against them, with the image's `build-essential`.
  - After the install, the build fails with a message unless `ruby -v` starts with `ruby 3.4.`, `bundle -v` runs and
    `ruby.h` exists under `RbConfig::CONFIG["rubyhdrdir"]`, as it checks glab's version.
  - The PPA is added as the Kubernetes and GitHub CLI repos are, in the Dockerfile's first `RUN`. Its signing key comes
    with `curl -fsSL` from `https://keyserver.ubuntu.com/pks/lookup?op=get&search=0x<fingerprint>`, and the build fails
    unless `gpg --show-keys --with-colons` finds exactly one primary key in it, with that fingerprint; `gpg --dearmor`
    writes it to `/etc/apt/keyrings/mubiinc-ruby.gpg`, made readable with `chmod go+r`, which the source line
    `deb [signed-by=/etc/apt/keyrings/mubiinc-ruby.gpg] https://ppa.launchpadcontent.net/mubiinc/ruby/ubuntu noble main`
    names. The fingerprint is pinned in one place, the build argument `RUBY_PPA_FINGERPRINT`, as Launchpad's API gives
    it (`signing_key_fingerprint`). No `add-apt-repository` and no `gpg --recv-keys`.
  - The image holds no gem and no gem cache: a job's `make init` installs its repo's gems into its clone, as D28's jobs
    install their Python dependencies.

## Requirements

### Start

- **R1** The configuration comes from the environment: `AMQP_URL` (its account, [contracts](contracts.md) R5a),
  `FACTORY_POOL` (default `default`),
  `FACTORY_S3_BUCKET`, `AWS_REGION` (default `eu-central-1`), AWS credentials (variables, on k8s too: [k8s](k8s.md)
  D14), `GITHUB_TOKEN`, `GITLAB_TOKEN`, `CLAUDE_CODE_OAUTH_TOKEN`, `FACTORY_HEARTBEAT_S` (default 60),
  `FACTORY_STOP_GRACE_S` (default 30) and `FACTORY_WORKER_NAME` (default: the host name; on k8s the pod's name, which
  the record keeps as the job's `worker`, [k8s](k8s.md) D11).
- **R2** Before it takes a message, the worker checks that every required variable is set and that the S3 bucket
  answers (a `HeadBucket`, which proves the AWS credentials however they are provided), then that `claude --version`
  answers, that R4's git config is written and that the broker answers and has its jobs queue, `factory.results-in` and
  `factory.events` ([contracts](contracts.md) R3). A failure exits with 3 and takes no message.
- **R3** `ANTHROPIC_API_KEY` is removed from the environment Claude Code runs in: it would take precedence over the OAuth
  token. So are the worker's own credentials (D18).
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
  5. `user.name` = `Claude`;
  6. `user.email` = `claude@shibui.finance`.

  The global config holds no token. A failing command's output is redacted (R19), and the worker exits with 3 (R2).
- **R5** The worker takes one message from `factory.jobs.<pool>`. An empty queue: it exits with 0.
- **R6** A message that doesn't validate as a job spec is rejected without requeue ([contracts](contracts.md) R8); the
  worker exits with 2.
- **R7** The worker publishes `started`, with its `heartbeat_s`, and waits up to 30 seconds for the broker's confirm.
  Confirmed: it acknowledges the job message. Not confirmed: it rejects the job message with requeue and exits with 4
  ([contracts](contracts.md) R11).
- **R8** Heartbeats run from right after the confirm, before the preparation, which can take minutes, until the final
  message is out, from a background task ([contracts](contracts.md) R12). A lost broker connection is re-established
  and the heartbeats resume; the run goes on meanwhile.

### Prepare

- **R9** The repo (D9): a full clone, `git clone --no-checkout <url> /home/factory/work/<repo>`, with the URL
  from `conf/repos.toml` (`REPO_URLS` in the factory's `repos.py`, D29). Full as D9 decides, and since a job without
  credentials (R32) diffs once its remote can't be reached: a blob-less clone fetches older file versions from the
  remote when a diff needs them, and that fetch fails once the credentials are gone. In the job's repo, R35's sparse
  checkout follows the clone. The ref resolves as `origin/<ref>` (a branch) if that exists, otherwise as `<ref>` (a tag
  or a commit), each tried with `git rev-parse --verify --end-of-options <candidate>^{commit}`; then `git checkout
  --detach <commit>` and `make init`, which downloads its dependencies (D28). Besides the job's repo, only its context
  repos are cloned, without `make init` (R33). A repo the map doesn't hold, a failing clone, a ref that doesn't resolve,
  or a failing `make init`: `failed` with reason `setup`. Every git command of the setup (this clone, R35's sparse
  checkout, its `rev-parse` and its checkout, R33's clones and push-URL command) runs in the setup environment (D18),
  which holds both tokens (R1), and authenticates through R4's helpers (D32). A directory already at that path is
  removed first (the image holds none, R23). D24: after the checkout succeeds, the worker makes `<clone>/local_state` a
  plain directory, in its own code and not as a setup command. A directory already there (the checkout brought one) is
  kept as it is; a symlink at the path, even a broken one or one to a directory (its target lies outside the clone,
  where `acceptEdits` doesn't reach), anything else that isn't a directory (a file, a FIFO), or a failing `mkdir`:
  `failed` with reason `setup`.

  The preparation runs in this order (`prepare` in `worker/job.py`):
  1. the clone, R35's sparse checkout and the checkout (above);
  2. `local_state/` (D24, above);
  3. the context repos (R33);
  4. the workspace file (R31);
  5. R10's check;
  6. `make init`;
  7. the prompt (R11);
  8. the MCP config (R14), when the tool policy names servers;
  9. the restore (R12), for `resume` and `fork`;
  10. the task's inputs and their manifest, for a spec with inputs ([inputs](inputs.md) R13, R14).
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
- **R11** The prompt is the spec's `prompt`, or the S3 object at `prompt_key`.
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
  - `--mcp-config <file>` with exactly the servers the tool policy names, taken from `conf/mcp-servers.json` (in the
    image at `/opt/factory/conf/mcp-servers.json`, D29), when it names any. A name that isn't in the catalog:
    `failed` with reason `setup`. `--strict-mcp-config` keeps a repo's `.mcp.json` out, even when the repo's settings
    enable its servers (O8);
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
- **R15** Claude Code runs in the repo's directory with `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`, `DISABLE_AUTOUPDATER=1`
  and the OAuth token.
- **R16** Each line on stdout is one JSON event. A line that isn't JSON, or is longer than 10 MB, is skipped, logged,
  and named in the final message's warnings or detail. The worker publishes, each with the job's `attempt`
  ([contracts](contracts.md) R16 to R18):
  - `thinking_delta` as `thinking`, `text_delta` as `text`;
  - the `input_json_delta` of the `StructuredOutput` tool as `result_delta`;
  - each other `tool_use` block of an assistant message as `tool_use`, once per tool use ID, with its whole input as
    JSON, which the sink redacts and cuts (D34);
  - each `tool_result` block of a `user` event's `message.content` as `tool_result`, but the `StructuredOutput`
    tool's, in the stream's order: `name` the tool's, from the `tool_use` block with its `tool_use_id` (`?` for a tool
    use never seen, for example on a line skipped as too long); `is_error` the block's flag, false when it has none;
    `preview` the result's whole text: a `content` that is a string as it is, a list's `text` blocks' texts joined by
    `\n` with `[image]` for an `image` block (other blocks skipped), anything else `''`. Results aren't de-duplicated:
    Claude Code writes each one once.

  A subagent's tool uses and results (`parent_tool_use_id` set) are published as the main thread's, without
  attribution. An empty delta (Claude Code sends one at the start of a block) isn't published; in `-p` every `thinking_delta` is
  empty on 2.1.316 with Haiku 5.5 and Sonnet 5.5, so no `thinking` events come yet (I1). Events are
  queued and published by a background task, so a slow broker doesn't hold up the reading of stdout; past 10,000
  queued events the worker drops them, which leaves a gap in `seq`.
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

- **R19** The outcome comes from the last `result` event, whatever the exit code:
  - subtype `success` with a `structured_output` that is valid against `result_schema`: `finished`, even if it came
    after the limit;
  - otherwise, if the worker stopped the run on a cancel (R30, M3): `failed`, `cancelled`; if it stopped it at the
    limit (R18): `failed`, `timeout`;
  - `success` with a `structured_output` that isn't valid: `failed`, `invalid_result`;
  - `success` without `structured_output`, or `error_max_structured_output_retries`: `failed`, `no_structured_output`
    (a schema the model can't satisfy ends with `success` and no `structured_output`, O1);
  - `error_max_turns`: `failed`, `max_turns`; `error_max_budget_usd`: `failed`, `max_budget`;
  - `error_during_execution`, an unknown subtype, or no `result` event: `failed`, `claude_error`.

  After a `result` event the worker waits up to `FACTORY_STOP_GRACE_S` for Claude Code to exit, then kills it; that
  doesn't change the outcome. `detail` carries the subtype, the exit code, the result's text (its first 500
  characters) whenever the job fails, a `success` included (the text says why there's no valid result, O1), and the
  last 2,000 characters of stderr. `finished` carries the result event's `structured_output`, `num_turns` and
  `duration_ms` (as seconds), and its `total_cost_usd` when there is one, as `failed` does ([contracts](contracts.md)
  D10); `failed` carries its `total_cost_usd` when there is one, and the job's session ID when its transcript exists.
  For a resume or a fork, `total_cost_usd` is the session's running total, its earlier runs included. Both carry the
  run's own cost as `own_cost_usd` ([contracts](contracts.md) D14; [orchestrator](orchestrator.md) R18, D30): the
  `costUSD` of each model in each `result` event's `model_usage_since_last_result`, summed over every `result` event
  of the run (a run can have more than one, as when a background command ends after the turn); none when no `result`
  event carried that field. The GitHub, GitLab and OAuth tokens are replaced
  by `***` in `detail`, the warnings, every artifact (`prompt.md`, `context.json`, `result.json`, `stderr.log`,
  `stream.jsonl`, R20) and every job event (D34), before a text is cut, and in the uploaded session (R20, D33).
- **R20** Uploads, after a failure too: the job's own session (`session_id`, or for a `fork` the init event's ID),
  meaning its transcript and its directory when they exist, and never the source session; and the artifacts
  `prompt.md`, `context.json`, `result.json` (the `result` event), `stderr.log` and `stream.jsonl`, each redacted
  (R19, D33): `prompt.md`, `context.json` and `result.json` as they are written. `stream.jsonl` is
  Claude Code's stdout as the worker read it, line by line, each line redacted (R19), its newest whole lines within
  5 MB; a line R16 skips as too long isn't in it. `stderr.log` keeps at least the last 5 MB of stderr: each time it
  passes 6 MB it is cut back to the last 5 MB, and it is never cut at the end (`process.py`, `STDERR_KEEP`,
  `STDERR_SLACK`). A token that a content block's deltas carry in pieces, one per line, is redacted too: its piece in
  the first line becomes `***`, the others are emptied, before the oldest lines are cut. The transcript isn't the stream (it has no partial deltas and
  no `result` event), so this is what a stream fixture or a debugging session needs. Each upload is tried three times.
  One that still fails becomes a warning on `finished`, or part of `detail` on `failed`; it doesn't turn a finished job
  into a failed one. Just before each file of the session is uploaded (the transcript, then each file under its
  directory), the worker redacts it in place (D33): R19's secrets become `***`, through a UTF-8 round trip with
  `surrogateescape`, and the file is written back only when it changed. A file whose read or write fails isn't
  uploaded, and `redacting <path>: <error>` becomes a warning on `finished`, or part of `detail` on `failed`, as a
  failed upload does; the rest of the session is uploaded.
- **R21** `finished` or `failed` is published persistently with a confirm, retried for up to 5 minutes. Still not
  confirmed: the worker exits with 4; the orchestrator finds the job by its lease, and the uploaded session lets a retry
  resume.
- **R22** Exit codes:

  | Code | Meaning |
  |---|---|
  | 0 | `finished` sent, or the queue was empty |
  | 1 | `failed` sent |
  | 2 | the job spec didn't validate and was dead-lettered |
  | 3 | the configuration check failed (R2); no message was taken |
  | 4 | the broker didn't confirm `started` or the final message, or failed while the job message was taken or rejected |

  Kubernetes never retries the Job; retrying is the orchestrator's.

### Image and deployment

- **R23** The image pins the Claude Code version (a build argument), sets `DISABLE_AUTOUPDATER=1`, installs no plugin
  (D26), and holds runtime's `conf/` at `/opt/factory/conf/`: `repos.toml`, the MCP catalog `mcp-servers.json`
  (D15), the workspace's rules `workspace.md`, the workspace's own playbooks `playbooks/` ([playbooks](playbooks.md)
  R1) and their specs `docs/` (D29, R31; `!conf` is in `.dockerignore`'s allowlist). It installs the
  package's dependencies at `uv.lock`'s versions, the ones CI tested (`uv export --frozen --no-dev`, with their hashes,
  then the package with `--no-deps`; `uv.lock` is in `.dockerignore`'s allowlist; Christian, Nov 15 2026, GAM-281). It
  holds no uv cache, and the build clones no repo and reads no secret (D28). It holds Ruby 3.4 from `ppa:mubiinc/ruby`,
  the package `ruby3.4` with bundler and Ruby's headers in it, and no gems (D39). The image's entrypoint is the factory
  worker (D11); it holds no clone of a target repo. M3: it also holds the built-in playbooks at
  `/opt/factory/playbooks/` ([playbooks](playbooks.md) R1) and the factory's workspace file
  (`docker/workspace.md`) at `/opt/factory/workspace.md` (R31); both are in `.dockerignore`'s allowlist. The
  image's user `factory` has `/bin/bash` as login shell, so a job's Bash tool runs bash, and the image installs no zsh
  (Christian, Nov 16 2026, GAM-296): zsh's defaults broke commands the model writes as bash, with zsh errors in 31 of
  328 jobs (Nov 16 2026).
- **R24** A worker is a Job from [k8s](k8s.md) R4's template, which the starter creates ([starter](starter.md) R14):
  the runtime image with the entrypoint `python3 -m shibui_runtime.factory.worker` (D11) after `tini --`, and no
  volumes. Its environment is `.env.docker` (x500's Secret `factory-env-docker`, [k8s](k8s.md) R9) plus the R1
  variables `AMQP_URL=amqp://factory-worker:factory-worker@rabbitmq/`, `FACTORY_POOL=default` and
  `AWS_REGION=eu-central-1`. It drops `NET_RAW` (D25).
- **R25** The worker never connects to Postgres: its environment has no `DATABASE_URL`.

### The S3 bucket and the workers' identity

- **R27** Removed (Nov 15 2026, GAM-283); the bucket's settings: [RUNTIME.md](../RUNTIME.md), "The S3 bucket and the
  workers' identity".
- **R28** The workers' identity may list the bucket and get and put its objects, nothing else, and the worker deletes
  nothing. Its setup: [RUNTIME.md](../RUNTIME.md), "The S3 bucket and the workers' identity".
- **R29** Removed (Nov 15 2026, GAM-283); who creates and changes the bucket and the identity: D17 and
  [RUNTIME.md](../RUNTIME.md), "The S3 bucket and the workers' identity".

### M3: the cancel and the workspace file

- **R30** The cancel (D20): before it publishes `started` (R7), the worker declares on its connection an exclusive,
  auto-delete queue of its own name (D23), binds it to `factory.events` with `task.<task id>.status` (contracts R4), and
  consumes it, taking only the orchestrator's events ([contracts](contracts.md) R4a); a reconnect declares and binds it
  again. A failure to declare or bind is logged, and the job runs
  without its cancel (D23). A message that doesn't validate as the contracts' `Event` is dropped, and so is a
  `TaskStatus` of another task. On a `TaskStatus` whose `state` is `cancelled`:
  - during the preparation (R9 to R13): the setup command that runs is killed with its process group (D19), Claude Code
    doesn't start, and the job fails with `cancelled`;
  - during the run: the worker stops it as at the limit (R18), and the outcome is R19's: `failed` with `cancelled`,
    unless a `success` with a valid `structured_output` came first, which stays `finished`;
  - after the run: nothing.

  The uploads (R20) and the final message (R21) follow as after any run. A cancel published while the worker's
  connection was down doesn't reach it, and the job runs to its end ([orchestrator](orchestrator.md) D17).
- **R31** The workspace file (D21, D35): for every job, as step 4 of R9's order, the worker writes
  `/home/factory/work/CLAUDE.md`: the image's `/opt/factory/workspace.md` (`docker/workspace.md`, what
  holds for every job of the factory, [playbooks](playbooks.md) D47: a fresh clone at its path (D7), worked in
  directly, another repo named in the repo's docs at the path the context repos' line gives when it is a context repo
  and absent otherwise, the instructions for interactive sessions that don't apply, the worker creating `local_state/`
  in the clone (R9, D24), empty but for the task's inputs, and the manifest that lists them ([inputs](inputs.md) R15),
  and a job's scratch files going there, never under `/tmp`, a long text passed to its command by a file there, a
  read-only job writing nothing, no memory, the result through the schema, proposals instead of memory writes, nobody
  answering questions during the job, and the principle *Build the least that meets the spec*, D27), its trailing white
  space cut and one newline added; then the workspace's rules, `/opt/factory/conf/workspace.md` (`conf/workspace.md`,
  D29, D35: the rules of sessions on Christian's host that don't apply, the host's `local_state/` and `.local/` absent,
  `uv run <tool>`, a pipeline's exit code, the `pgrep -f` pitfall, claims verified before the result states them, and
  where another rule goes), its trailing white space cut and one newline added. The factory's file says that the
  context repos' line comes after the workspace's rules. When the job has context repos (R33), one line follows the
  workspace's rules: ``- **Context repos, read-only.** Beside the repo, at master's commit when the job started:
  `<name>` (`/home/factory/work/<name>`), …. Read their code, docs and history; don't change them: edits there
  are denied and they have no push URL.``, the repos in their list's order; without them the file is as above. When
  the spec's `tools.mcp_servers` isn't empty (R34, D31), one more line follows the workspace's rules, right after the
  context repos' line when there is one: ``- **MCP servers.** This job has `<name>`, …. Start every `user_prompt` you
  pass to a tool of theirs with `factory <8 hex>: `, so the server's logs tell the factory's queries apart.``, the
  servers in the spec's order and `<8 hex>` the first 8 hex digits of the spec's `task_id`; without servers the file is
  as above. The worker reads both files before it writes anything: an image file or a workspace's rules file that
  can't be read (the detail naming the file), or a file that can't be written, fails the job with `setup`, before
  `make init`.
- **R32** A job without credentials (D22): when the spec's `tools.credentials` is `false`, the worker makes R9's steps 1
  to 5 with the credentials (R9's setup environment), then runs `make init` and the rest of the preparation, whose
  environment, like Claude Code's (R15, D18), lacks `GITLAB_TOKEN` and `GITHUB_TOKEN`: the branch under review runs its
  Makefile without them, and R4's helpers answer an empty password (D32). That environment also lacks
  `CLAUDE_CODE_OAUTH_TOKEN`, as every job's setup does (D18), while Claude Code gets it (R15). `context.json` records
  `credentials: false`.

### The context repos

- **R33** The context repos (D30): the repo map's `context` list of the job's repo (`REPO_CONTEXT`, empty for a table
  without the key); `conf/repos.toml` fails at its first use (D29) when an entry is no repo of the file or names its own
  repo, the message naming the repo and the entry. As step 3 of R9's order, so with the credentials, which the private
  ones need, the worker takes each context repo in its list's order, one after another:
  - R9's clone of it at `/home/factory/work/<name>`, from the map's URL, and the checkout of the commit
    `origin/master` resolves to when the job starts (R9's `rev-parse`, ref `master`);
  - `git remote set-url --push origin /dev/null/context-repo-read-only` in the clone, in the setup environment (D18).

  A context repo gets no `make init`, no `local_state/` and no other ref. A failing clone, a `master` that resolves to
  no commit, a failing checkout or a failing push-URL command fails the job with `setup`, its detail starting with
  `context repo <name>: ` and naming the command, the secrets redacted (R19). R10's check is unchanged: the context
  repos are siblings of the job's repo, not above it. Claude Code gets them through its flag settings (R14), and the
  workspace file names them (R31); `context.json` records their commits (R13).

### The MCP servers

- **R34** The MCP servers (D31): the repo map's `mcp_servers` list of each repo (`REPO_MCP_SERVERS`, in the list's
  order, empty for a table without the key), read without a check against the catalog (`conf/`'s other file, D29). The
  render reads it ([playbooks](playbooks.md) R8, D43) and merges it into every job spec of that repo, in
  `tools.mcp_servers` and, as `mcp__<name>`, in `tools.allowed_tools`. The worker reads only the spec's
  `tools.mcp_servers`: R14's `--mcp-config` and its refusal of a name the catalog lacks are unchanged, and the workspace
  file names them (R31). A job without servers gets the same command line and settings JSON as before, and the workspace
  file without the servers' line.

### Sessions on the host

- **R26** Removed (Nov 15 2026, GAM-283); `srt session pull` is [clients](clients.md) R2's.

## Not in scope

- `command` jobs and pools other than `default` (M6); KEDA ([k8s](k8s.md) D5).

## Open checks

All answered.

- **O1** Answered: see R19.
- **O2** Answered: see R12 and R20.
- **O3** Answered: see R14 and R17.
- **O4** Answered: see [playbooks](playbooks.md) D10 and DESIGN.md, "Job kinds".
- **O5** Answered: see R18.
- **O6** Answered: see R18.
- **O7** Answered: see R14 and D14.
- **O8** Answered: see R14.
- **O9** Answered: see R14, R33 and D30.

## Acceptance

Offline, in CI:

- **A1** The command line for each session mode, tool policy, effort and MCP selection, exactly; the prompt is never in
  it. The worker's log line holds the whole command, `--output-format stream-json` included, and not the prompt
  (`test_the_log_line_holds_the_whole_command_and_no_prompt`).
- **A2** A recorded stream (I1's, trimmed) gives the expected events, each with `attempt` and `seq` from 0, and the
  expected result message: among them one `tool_result`, the `Read` tool's text right after its `tool_use`, and none
  for the `StructuredOutput` tool (R16).
- **A3** Each case of R19 gives its message and reason, a `success` after the stop and a non-zero exit after a `success`
  included; `own_cost_usd` from real `result` events (x500, Haiku, Claude Code 2.1.316): one event's, and a run's two
  events' added, and none without the field.
- **A4** With a stubbed broker: `started` is confirmed before the acknowledgement; without the confirm there's no
  acknowledgement and the exit code is 4; heartbeats start before the preparation and come at the interval; they resume
  after a reconnect; exactly one final message goes out.
- **A5** With a stub `claude` that ignores signals and `FACTORY_STOP_GRACE_S` of 1: `failed` with `timeout` within the
  limit plus two grace periods plus 30 seconds.
- **A6** With a stubbed S3: the restore's keys and local paths; after a fork, only the job's own session is uploaded;
  a failing upload becomes a warning.
- **A7** A missing variable or a bucket that doesn't answer exits with 3 before a message is taken; `ANTHROPIC_API_KEY`
  doesn't reach Claude Code.
- **A8** The ref resolves for a branch, a tag and a commit, and the first matching candidate wins.
- **A9** With the job's preparation (the fake runner, the stub `claude`), the clone is full, of the job's repo, from
  `REPO_URLS`'s URL at its path under the work root, and an unknown repo fails with `setup` before any command. D24
  (R9's step 2), with the fake runner: the clone has an empty `local_state/` directory, which existed when `make init`
  ran, with the job's preparation (with and without credentials), and no setup command was added for it; a directory
  the checkout brought is kept with its contents; a file, a symlink to a directory and a broken symlink each fail with
  `setup` before `make init`; a failing `mkdir` fails with `setup`.
- **A10** (M3) R30 with a stubbed broker and the stub `claude`: the status queue bound before `started`; a `cancelled`
  during the setup kills it and fails with `cancelled` without starting `claude`; during the run it stops it as at the
  limit (SIGINT first) and fails with `cancelled`; a `success` before the stop stays `finished`; a `TaskStatus` of
  another state, and an event that doesn't validate, change nothing.
- **A11** (M3) R31 with the fake runner, on the tests' fixture workspace (D29): every job's file, the image's text and
  the workspace's rules alone for a repo without context repos or servers (the fixture's `alpha`), and no clone but
  the job's own; `context.json` without `workspace`; R10 accepting that file and refusing any other; a file that can't
  be written, a missing image file or a missing workspace's rules file fails the job with `setup` before `make init`,
  and a missing file writes nothing, the detail of a missing workspace's rules file naming it.
- **A12** (M3) R32: with `credentials: false`, the clone is made with the credentials; every git command of R9 and
  R33 gets both tokens, equal to the configuration's, with and without credentials; `make init` and the stub `claude`
  see neither token in their environment; R31's file is the same as with the credentials; in R9's clone of a test repo
  whose remote is then removed, `git diff` against an older commit works; with the default, both tokens stay. D18: no
  setup command gets `CLAUDE_CODE_OAUTH_TOKEN`, with and without credentials, and the stub `claude` does
  (`test_setup_commands_run_without_the_oauth_token`).
- **A13** The Dockerfile's text holds no `claude plugin install`, adds no marketplace but D26's two public ones, and
  names no shibui-workflow (R23). It copies `uv.lock`, exports it with `--frozen` and its hashes, installs that list
  and then the package with `--no-deps`, every `uv` call with `--no-cache`, and `!uv.lock` is in `.dockerignore`
  (`test_the_image_installs_the_locked_dependencies`, R23).
- **A14** R33 with the fake runner and the stub `claude`, for a repo with three context repos (the fixture
  workspace's `delta`, D29): each context repo cloned in order at its
  path from the map's URL, `origin/master` resolved in it and that commit checked out, its push-URL command, the clone
  full, in R9's order (step 3); no `make init` and no `local_state/` in a context repo, while the job's repo gets
  both; a failing clone (by URL or path), a `master` that resolves to nothing and a failing push-URL command each fail
  with `setup`, the detail naming the context repo, and `claude` doesn't start; the stub's `--settings` JSON holds
  `additionalDirectories` and the deny rules (R14), its argv no `--add-dir`; the workspace file's line (R31) and
  `docker/workspace.md`'s clause; `context.json`'s `context` (R13). `flag_settings` and `build_command` exactly (A1).
  The loader refuses an unknown name and a repo naming itself, and `REPO_CONTEXT` equals the fixture's tables, read
  apart from the loader; `conf/repos.toml` loads; `srt` and the TUI import with `FACTORY_CONF_DIR` at an empty
  directory (D29). A job of a repo without context repos (`alpha`) runs the same commands, command line and
  settings JSON as before them, and gets the workspace file without the context repos' line.
- **A15** R34, D31: the loader reads a table's `mcp_servers` in its order and `()` for a table without the key;
  `REPO_MCP_SERVERS` equals the fixture's tables, read apart from the loader (D29), and every name in
  `conf/repos.toml` is a key of `conf/mcp-servers.json`'s `mcpServers` (`tests/test_factory_conf.py`, which also checks
  `conf/workspace.md`'s rules and that `docker/workspace.md` names no repo of `conf/repos.toml`).
  R31 with the fake runner and the stub `claude`: a job of a repo without context repos (`alpha`) with a server gets
  the workspace file with the line, its task's 8 hex digits in it; a job with a context repo (`beta`) gets the whole
  file in R31's order, the image's text, the workspace's rules, the context repos' line and the line; a job without
  servers gets the file without the line (A11's and A14's tests).
- **A16** R4, D32, against real git and a temporary global config (`GIT_CONFIG_GLOBAL`): after `configure_git` runs
  twice, the config holds neither token and one value per key, in R4's order; `git credential fill` for
  `https://github.com` and `https://gitlab.com` answers `x-access-token` with `GITHUB_TOKEN` and `oauth2` with
  `GITLAB_TOKEN` when both are in its environment, also past a helper of the system config, and without them its
  output holds no token and nothing prompts (`GIT_TERMINAL_PROMPT=0`); in a local repo with the remotes
  `https://github.com/Shibui-Finance/shibuihq.git` and `git@github.com:Shibui-Finance/shibuihq.git`, `git remote -v`
  with the tokens in its environment shows no token, and the SSH one as `https://github.com/…`. With the fake runner,
  `configure_git`'s exact commands, and a failing `git config` names no token.
- **A17** R20, D33, with the fake S3 and the stub `claude`: a job whose transcript and session-directory files (a text
  file under `subagents/` and a file with non-UTF-8 bytes) hold each of the three tokens uploads objects that hold
  none of them, `***` in their place and every other byte unchanged; a file without a secret is uploaded byte-identical
  and isn't written; a file whose redaction fails isn't uploaded, and its problem is in the final message; a later
  `resume` job restores the redacted copy; after a fork only the copy is uploaded (A6).
- **A18** R16, D34: the parser's `tool_result` (the error flag, false when absent; a list's texts and `[image]`, a
  string as it is, anything else `''`; `?` for an unknown tool use; a subagent's result published; the
  `StructuredOutput` tool's not; a `user` event without a list content publishing nothing), and `tool_use`'s whole
  input. The sink: a secret in each kind's string fields (`text`, `thinking`, `tool_use`'s `name` and `input_preview`,
  `result_delta`, `tool_result`'s `preview`) published as `***`; a secret across character 2,000 of `tool_use`'s
  input and of `tool_result`'s text redacted whole, both previews at most 2,000 characters; a secret split across two
  `text` deltas published as it came (the accepted case). With the stub `claude`, the three tokens in a tool's input,
  its result and a text delta reach no event.
- **A19** R35, D37, against real git: R9's clone of an origin that commits the six paths D36 named (a skill, a command
  and an agent as files under their directories), a CLAUDE.md, a file under `.claude/rules/` and another file. None of
  those six paths is in the clone, while the other three files are; `git status --porcelain` is empty; a commit after
  editing the other file leaves each excluded file at HEAD as the origin's; a file written afterwards at an excluded
  path committed at the ref stays out of a commit made with `git add -A`, which exits 0; one at an excluded path the ref
  doesn't hold makes `git add -A` exit 1 naming it, the other file staged, and stays out of the commit. With the fake
  runner: a failing sparse-checkout command fails the job with `setup`, its detail redacted, no checkout runs and
  `claude` doesn't start; the job's repo's exact command lists (A12, A14) hold the command right after its clone, and no
  context repo's does.
- **A20** R35, D37, against real git: R9's clone of an origin that commits, each file's text its path, a root `.claude/`
  with `rules/r.md`, `CLAUDE.md`, `settings.json`, `settings.local.json`, `skills/a/SKILL.md`, `commands/c.md`,
  `agents/a.md` and `output-styles/x.md`; `.mcp.json`; `sub/.claude/rules/r.md` and `sub/.claude/skills/b/SKILL.md`; a
  symlink `deep/.claude -> ../cfg`, with `cfg/settings.json`; a symlink `.claude/rules/shared.md -> ../../docs/x.md`,
  with `docs/x.md`; `other.txt`. The files on disk are exactly `.claude/rules/r.md`, `.claude/rules/shared.md` (a
  symlink to `../../docs/x.md`), `.claude/CLAUDE.md`, `sub/.claude/rules/r.md`, `cfg/settings.json`, `docs/x.md` and
  `other.txt`; `deep/.claude` is absent; `git status --porcelain` is empty. After an edit of `.claude/rules/r.md` and
  the new files `.claude/rules/new.md` and `newpkg/.claude/rules/x.md`, `git add -A` exits 0 and stages exactly those
  three.
- **A21** R35, D38, against real git: R9's clone of an origin that commits, each file's text its path,
  `.claude/commands/.claude/rules/x.md`, `.claude/commands/.claude/rules/sub/w.md`,
  `.claude/agents/.claude/rules/y.md`, `.claude/skills/s/.claude/CLAUDE.md`, `.claude/rules/deep/.claude/rules/z.md`,
  `sub/.claude/commands/.claude/rules/v.md` and `sub/.claude/skills/t/.claude/CLAUDE.md`, and `.claude/rules/r.md`,
  `.claude/CLAUDE.md`, `sub/.claude/rules/r.md` and `sub/.claude/CLAUDE.md`. The files on disk are exactly the last
  four, and `git status --porcelain` is empty.

Integration runs with Haiku, by hand:

- **I1** A `new` job in the `factory-worker` container, without volumes, that reads a file with a tool and is told a code
  word: `finished`, a valid result, the transcript in S3, the events in `srt submit --template <job.json> --follow`.
  Its stream, with `tool_use`, the tool's result and `result_delta`, is A2's fixture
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
- **I9** No workspace rules but the factory's (R10, R31): in a gamble2sql job's container, read while the job runs,
  `/home/factory/work/CLAUDE.md` is `docker/workspace.md`, then `conf/workspace.md`, then the context repos'
  line naming gamble and shibuihq, then the MCP servers' line naming `shibui-finance`, and nothing else. A job in
  runtime, which has no context repos, asked for a fact that only shibuihq's `WORKSPACE.md` holds (the scratch
  directories' table), doesn't know it, and knows one that only runtime's CLAUDE.md holds (O7). Its `effort` is `low`,
  and its transcript's requests carry `low` (D16, R14).
- **I10** A job spec with `version` 2 lands in `factory.dead-letters` ([contracts](contracts.md) I1).
- **I11** Before I1, the bucket and identity (R28; [RUNTIME.md](../RUNTIME.md), "The S3 bucket and the workers'
  identity"): with the workers' keys, `head-bucket` answers and a `put-object` into another bucket is refused;
  `get-public-access-block`, `get-bucket-encryption` and `get-bucket-lifecycle-configuration` show the bucket's
  settings there.

M3's integration runs: the cancel in [orchestrator](orchestrator.md) I16 and I16b; the workspace file in I9.

GAM-268's check:

- **I12** In a scratch directory, a repo (`git init`, a CLAUDE.md, a SessionStart hook in `.claude/settings.json`) and
  two sibling directories; one holds a CLAUDE.md and `.claude/rules/` with code words, a skill, a command, an agent, and
  settings with a SessionStart hook and `enabledPlugins`. From the repo, `claude -p --model haiku` with D30's flag
  settings for both siblings (`disableAllHooks`, an `env`, `additionalDirectories`, the deny rules), in `acceptEdits`
  and in `default`, and without them as the control. It shows whether Claude Code takes `additionalDirectories` and
  `Edit` deny rules from the flag settings, keeps the rest of that JSON, loads nothing of those directories, and lets
  the job read there but not edit, in `acceptEdits` and `default`.

GAM-298's check:

- **I13** After the deploy, a job on a scratch branch of a target repo, where the branch's `.claude/settings.json` sets
  an `env` variable and `.claude/skills/` holds a skill (R35, D36): the job doesn't see the variable (`printenv`), and
  neither file is in its clone.

GAM-304's check:

- **I14** After the deploy, a job on a scratch branch of runtime whose `sub/.claude/skills/` holds a skill and whose
  `.claude/output-styles/` holds a file, where the job reads a file in `sub/` (R35, D37): neither file is in its clone,
  the skill isn't among the job's skills, and `.claude/rules/` is there.

## Stops

- An open check whose answer breaks a decision, for example a session that doesn't resume from its `.jsonl` alone (D3,
  D4).
- A contract change beyond an added optional field ([contracts](contracts.md) Stops).
- Anything that needs the database, the API or the router.
