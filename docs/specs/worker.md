# Worker

- **Milestone:** M1, Linear GAM-212; M3 (a cancel stops a running job, the workspace rules), GAM-214; M5 (the worker as
  a k8s Job), GAM-206; the context repos, GAM-268; the MCP servers per target repo, GAM-270; git's tokens through a
  credential helper and the redacted session, GAM-273; the tool results in the events and every event redacted,
  GAM-278; the OAuth token out of the setup (D18), the image's dependencies from `uv.lock` (R23) and the whole command
  in the log (A1), GAM-281.
- **Status:** its row in [README.md](README.md) ("The specs"); what was built when is in [HISTORY.md](../HISTORY.md).
- **Code:** `src/shibui_runtime/factory/worker/`, `src/shibui_runtime/factory/topology.py` (contracts R1 to R3's
  declarations, shared with the API and the orchestrator) and `src/shibui_runtime/factory/repos.toml` (the target
  repos, their context repos and their MCP servers, D29 to D31). Contracts: [contracts.md](contracts.md).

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
- **D7** The repo sits at the host's path, `/home/richter/work/shibui/<repo>`, so a session can be pulled to the host and
  opened there with `claude -r` (DESIGN.md "Worker").
- **D8** Claude Code's config directory is the container's own `~/.claude`: one container runs one job, so it is per job
  already. `CLAUDE_CONFIG_DIR` would only matter for a worker that runs several jobs (proposed with this spec;
  Christian, Nov 2 2026).
- **D9** No pre-cloned repos for the factory worker: each job makes a partial clone of its own repo only, and `make
  init` installs from a uv package cache built into the image. The cache holds only public packages, so the factory
  needs no private code in the image, the clones can't go stale, and nothing is rebuilt when a target repo changes
  (Christian, Nov 2 2026; measured that day: a partial clone of gamble2sql takes 3.5 seconds, a `uv sync` without a
  cache 4.6 seconds; the four repos' environments would add about 1.3 GB to the image). A job without credentials
  makes a full clone (D22, R9). Its cache part is replaced by D28 (Nov 13 2026). D30 adds the repo's context repos,
  cloned at master beside it, read-only (Nov 13 2026).
- **D10** The orchestrator publishes the jobs, and the starter runs a worker container per waiting job
  ([orchestrator](orchestrator.md), [starter](starter.md)) (proposed with this spec; Christian, Nov 2 2026).
- **D11** The factory worker is the image's entrypoint, and nothing runs before it: no reset of other repos, no `make
  init` but the job's (R9), no shared `local_state`, no plugin install at the start (D13) (from the spec check;
  Christian, Nov 2 2026).
- **D12** No workspace rules but the factory's: a job loads its repo's CLAUDE.md and, when its spec carries
  `workspace`, the factory's workspace file (D21), never shibuihq's `WORKSPACE.md`, which is written for sessions on the
  host (`local_state`, worktrees, `.local` credentials) and would contradict the factory. The rules that hold for every
  session have their own file in shibuihq, `WORKSPACE_SHARED.md` (split from `WORKSPACE.md` in shibuihq `76fdfba`, Nov
  3 2026, [orchestrator](orchestrator.md) D20), whose text the factory's file carries at a shibuihq commit pinned per
  task (Christian, Nov 2 2026).
- **D13** Plugins are installed when the image is built, not when a container starts, so a job sees the plugins of its
  image and nothing that changed since (from the spec check; Christian, Nov 2 2026). Replaced by D26 (Nov 6 2026).
- **D14** A target repo's hooks don't run in a job. They are conveniences for interactive sessions (shibuihq's
  SessionEnd hook commits and pushes to master), and the factory has its own guards (from the spec check; Christian, Nov 2 2026).
- **D15** A job gets only the MCP servers its tool policy names, from a catalog in the image
  (`docker/mcp-servers.json`); a repo's `.mcp.json` is ignored (from the spec check; Christian, Nov 2 2026). The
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
  session, Nov 2 2026; extended to the setup commands in the MR's review, and the risk accepted by Christian, the same
  day). The setup commands don't get `CLAUDE_CODE_OAUTH_TOKEN` either, with credentials and without (R32): the clone,
  the context repos (R33), R31's commands and `make init`, which runs the branch's own Makefile. Claude Code gets it
  back, from the worker's configuration (R15) (Christian, Nov 15 2026, GAM-281).
- **D19** Each setup command (`git`, `make init`) has a limit of 15 minutes; a hanging one would keep its job alive on
  heartbeats forever. At the limit it is killed with what it started (it runs in its own process group), and the job
  fails with `setup`. A command's exit ends it even while a process it started holds its output; that process is
  killed with the group after 10 seconds (taken while implementing, by the implementing session, Nov 2 2026).
- **D20** (M3) A cancel stops a running job: the worker listens for its task's status events and, on `cancelled`,
  stops the run as at its limit and reports `failed` with the reason `cancelled` ([orchestrator](orchestrator.md) D17,
  [contracts](contracts.md) D7) (Christian, Nov 3 2026).
- **D21** (M3) The workspace rules reach a job as a file the worker writes above the repo,
  `/home/richter/work/shibui/CLAUDE.md`: the image's factory workspace file, then the shared rules file of shibuihq at
  the commit the job spec carries, inlined rather than imported (an `@` import from outside the repo is dropped when
  the session runs headless, checked on Claude Code 2.1.317: [orchestrator](orchestrator.md) D20) (Christian, Nov 3
  2026; the file's making proposed with this spec, Christian, the same day).
- **D22** (M3) A job whose tool policy says `credentials: false` runs without the GitLab and GitHub tokens: Claude Code
  gets neither in its environment, and git's credentials are gone from the container's config before it starts. A deny
  list holds against the commands it names, not against a job with Bash and a token (a `curl` to GitLab's API merges
  as well as `glab mr merge`), and the review job runs any Bash on untrusted diffs and needs no token. As D18 says, this
  is no boundary against a job that reads the worker's own `/proc/<pid>/environ`; it takes away the ready path
  (Christian, Nov 3 2026; [contracts](contracts.md) D9). `.env.docker`'s other secrets, its X API keys
  (`X_CONSUMER_KEY`, `X_CONSUMER_SECRET`, `X_BEARER_TOKEN`, `X_ACCESS_TOKEN`, `X_ACCESS_TOKEN_SECRET`) and its email
  server's password (`MCP_EMAIL_SERVER_PASSWORD`), which nothing in the factory reads, aren't dropped (D18 drops only
  the worker's own variables) and reach every job, the review job included: an accepted risk for now (Christian, Nov 3
  2026, in !70's review). Since Nov 14 2026 (GAM-273) there is nothing to remove from git's config: git finds no token
  in such a job, since the global config holds none (D32) and its environment lacks both (R32).
- **D23** (M3) The worker names its status queue (R30) `factory.worker.<the job's 8 hex digits>.<8 random hex digits>`
  rather than leaving the name to the broker: aio-pika's robust channel declares a queue again by its name after a
  reconnect, which a broker-named queue (`amq.gen-…`) can't be, and the management API shows whose queue it is, as the
  API's own (api D12). A watch that fails (the broker refuses the declaration or the binding) is logged and the job
  runs without its cancel, as a job whose cancel was missed does (orchestrator D17) (taken while implementing, by the
  implementing session, Nov 3 2026).
- **D24** The worker creates `local_state/` in every clone, as an empty directory, so a job's scratch files have their
  place ([playbooks](playbooks.md) D25) (Christian, Nov 5 2026: "should the dir local_state be created everytime a
  repo is cloned, it's already in .gitignore of all repos"). Found in task 85a45370 (gamble2sql): implement
  59ad1850's `make check > local_state/make-check-final.log 2>&1` failed with "no such file or directory", and it
  then ran `mkdir -p local_state`, while implement's and fix's prompts and the workspace file told them to put
  scratch files there. Every target repo's `.gitignore` lists `local_state` (checked on each master, Nov 5 2026:
  runtime line 14, gamble line 19, gamble2sql line 25, shibuihq line 30; Nov 13 2026: gamble-infra line 6,
  shibui-workflow line 3, steve-screener line 9, caddy-jsonrpc-matcher line 3); the worker doesn't check it, the
  workspace rule holds it. D11's "no shared `local_state`" means the host's shared one, which stays absent: an empty
  directory per clone doesn't contradict it.
- **D25** A job's container reaches the broker and the other running jobs, and nothing else of the factory (Christian,
  Nov 5 2026). The network
  `workers` holds `factory-worker` and `rabbitmq`, so the API, which had no authentication then ([api](api.md) D2; from
  M5 it asks for a token, [api](api.md) D16), and the
  factory's Postgres don't answer, by name or by address, and the broker's admin password is in nothing a job gets
  ([contracts](contracts.md) R5a). Approvals come only through the API. Before this, on Compose's one network, a
  throwaway container reached `api:8000`, `postgres:5432` and RabbitMQ as `admin/admin` (found Nov 4 2026 in task
  80ce1032, measured again Nov 5 2026).
  - Jobs running at once share `workers`, and a job is root through the image's `sudo`. With `NET_RAW` it could spoof
    ARP on that bridge and read or forge another worker's plaintext AMQP, past [contracts](contracts.md) R4a, so the
    service drops it. Accepted: one job can reach a port another has open. Docker's switch for that would cut the
    broker too, and a network per worker isn't worth it while no job serves anything.
  - Accepted, with no firewall: a job's traffic leaves through the host, so it reaches the LAN, the tailnet and the
    host's ports open on all interfaces. Tested Nov 5 2026: port 22 of the tailnet's servers answers, and no peer runs
    Tailscale SSH, so keys are still needed. M5 had been meant to close this with a NetworkPolicy; on x500 the cluster's
    configuration stays as it is and enforces none, and on k8s a job's pod reaches more: every pod and Service of the
    cluster, kept from the factory by credentials ([k8s](k8s.md) D1, R17) (Christian, Nov 9 2026).
  - Accepted, since tp2 is a development machine: `gamble-postgres-1` publishes `0.0.0.0:15439` and its login is in
    gamble's README, so a job can reach the local dev database. Prod's database isn't on tp2.
- **D26** The image installs no plugin (Christian, Nov 6 2026). The private `shibui-workflow` plugin left it, with the
  Dockerfile's step that added its marketplace and installed it:
  - no playbook uses it: its only mention in `playbooks/` was review's guard against its `code-review`
    ([playbooks](playbooks.md) D33);
  - every job loaded its skill list, among them `submit`, whose description tells a session to run it after any change,
    and that caused one mistake: a review ran `shibui-workflow:code-review` instead of Claude Code's built-in
    `code-review` ([playbooks](playbooks.md) D10, O2);
  - its skills can't run in a job as they are, since they assume the host's checkout, worktrees, the claude.ai Shibui
    connector and `~/.config/shibui`;
  - it was the only private code the image was known to hold, and the reason the docs gave for keeping branch images
    on the LAN-only registry.

  The Claude Code step's `claude plugin marketplace add` of the two public marketplaces,
  `anthropics/claude-plugins-official` and `anthropics/knowledge-work-plugins`, stays: it installs nothing. Replaces
  D13. D11's "no plugin install at the start" still holds. Since Nov 13 2026 shibui-workflow is a target repo (R9): a
  job clones it like any other, and the image holds no clone of it (R23).
- **D27** The factory's workspace file holds the principle *Build the least that meets the spec* (Christian, Nov 11
  2026), its text in `docker/workspace.md` (R31), so every job of every playbook reads it from one place;
  software-change's plan, implement and fix point to it by its title ([playbooks](playbooks.md) D38). Found in task
  968b6cf0 (M5's manifests, $42.64): implement built more than [k8s](k8s.md) R9 asked, four fix rounds patched one
  module up to 373 lines until review's limit, and the follow-up task dd22a45e deleted the mechanism. The file is
  written only when the job spec carries `workspace` ([orchestrator](orchestrator.md) R39, `FACTORY_WORKSPACE_RULES`,
  set by Compose and by x500's `k8s/base/orchestrator.yaml`); a job without it doesn't read the principle, and no prompt
  carries a copy: accepted.
- **D28** The image holds no uv cache, and a job's `make init` downloads its dependencies from PyPI (Christian, Nov 13
  2026). This replaces D9's cache part. The cache was for a factory on a laptop with an unreliable connection; x500 is
  on the home line, where a `uv sync` without a cache took 1.6 to 8.0 seconds (measured on tp2, on the same line, Nov 13
  2026: gamble 8.0 s and 710 MB, steve-screener 4.5 s, gamble2sql 2.6 s, runtime 2.3 s, shibuihq 1.6 s). So the build
  needs no secret and clones no repo (R23). Accepted: a PyPI outage fails a job's setup (reason `setup`), and the router
  asks Christian about the failed job. Every target repo keeps its `make init`, which the worker runs in every job's
  clone (R9).
- **D29** The repos a job can target are in one file in the package, `src/shibui_runtime/factory/repos.toml`, one table
  per repo with its URL, which every component reads through the worker's `REPO_URLS`: the worker (R9, R31), the API,
  the orchestrator and the Linear adapter (Christian, Nov 13 2026). Adding gamble-infra and shibui-workflow (!122)
  touched nine files, because the list stood in code, the Dockerfile, tests, specs and docs; the tests now compute their
  expectations from the file, and the specs and docs point to it. Adding a repo: `docs/RUNTIME.md`, "Adding a target
  repo". A table's optional `context` key lists its context repos (D30), read through `REPO_CONTEXT`, and its
  optional `mcp_servers` key its MCP servers (D31), read through `REPO_MCP_SERVERS`.
- **D30** Each target repo has a static list of context repos, its table's `context` key in `repos.toml`, and every job
  gets its repo's context repos beside its clone, read-only, at master's commit when the job starts (R33) (Christian,
  Nov 13 2026, GAM-268). A job cloned one repo and could read no other, which blocked cross-repo work and research: M5's
  manifests task needed gamble2sql's removed k8s files pasted into its text.
  - The lists: shibuihq gets gamble, gamble2sql and runtime; gamble gets gamble2sql; gamble2sql gets gamble;
    gamble-infra gets gamble2sql, runtime and caddy-jsonrpc-matcher; shibui-workflow gets shibuihq; steve-screener gets
    gamble; runtime gets none. Each name is another repo of the file. A list isn't chosen per task, per Linear label or
    per playbook: changing one means changing the file. Nothing is pinned per task.
  - caddy-jsonrpc-matcher gets none: it is the only public target, and a job there must have no private repo beside it
    to copy from into a public PR, commit or comment. gamble-infra still gets it, since reading a public repo is
    harmless.
  - Read-only in three ways: the context repos reach Claude Code as `permissions.additionalDirectories` in the job's
    `--settings` JSON, which lets it read them; the same JSON denies `Edit` under each (`Edit(//<path>/**)`, which
    covers Write, MultiEdit and NotebookEdit too); and each clone's push URL is a path under `/dev/null`, which can
    never exist, so `git push` fails at once and locally (exit 128 in 5 ms, checked Nov 13 2026).
  - Not `--add-dir`: it loads an added directory's `.claude/skills/`, `.claude/commands/`, `.claude/agents/` and its
    settings' `enabledPlugins` (Claude Code's docs and I12; gamble's master has `.claude/commands/clenaup.md`), while
    `additionalDirectories` grants file access only and loads none of the directory's configuration (Christian, Nov 13
    2026, in the plan's review). So their CLAUDE.md, rules, skills, commands, agents, settings and hooks don't load,
    even with `CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD=1`, which matters only for `--add-dir` (I12); a job that
    reads a context repo's CLAUDE.md with Read sees a plain file.
  - It is no sandbox: implement and fix hold tokens and Bash, and a deny rule holds against Claude Code's file tools
    and the file commands and redirections it recognizes in Bash, not against a script that writes files itself, nor
    against a commit in a context repo, which only the push URL keeps in the container. It keeps a job from changing
    another repo by accident.
  - The cost, measured from the job's container on Nov 13 2026 (three runs each): gamble-infra's three context repos add
    8.3 to 8.5 seconds with partial clones and 5.6 to 5.9 seconds with full ones; gamble, the largest, takes 3.8 to 4.0
    seconds partial (34 MB) and 2.7 to 3.0 seconds full (36 MB). A partial clone is the slower one: its checkout fetches
    the blobs in a second round. The clones run one after another, and the image holds none (D28).
  - Accepted: a job without `workspace` gets its context repos too, and no workspace file tells it about them, as with
    D27's gap; shape, plan and research can't run `git -C` on a context repo's history, since their tool policies
    allow no such command (a follow-up for the playbooks).
- **D31** Each target repo has a static list of MCP servers from the image's catalog, its table's `mcp_servers` key in
  `repos.toml`, and every job of that repo gets them: the render merges them into the job spec's tool policy (R34,
  [playbooks](playbooks.md) D43) (Christian, Nov 13 2026, GAM-270). No template named `shibui-finance`, so no job
  could query Shibui Finance's data: on Nov 13 2026 a gamble2sql task had to hand a live-data check of a new SQL
  pattern to Christian.
  - The lists: gamble2sql, gamble, shibuihq and steve-screener get `shibui-finance`; runtime, gamble-infra,
    shibui-workflow and caddy-jsonrpc-matcher get none. A list isn't chosen per task or per template beyond what the
    templates already name: changing one means changing the file, reviewed in runtime. Each name is a key of the
    catalog's `mcpServers`. The loader doesn't check it, since the catalog is `docker/`'s file and not the package's; a
    test checks the shipped file, and a spec naming a server the catalog lacks still fails its job with `setup` (R14).
  - The catalog's rules (Christian, Nov 13 2026): remote HTTP servers only, no local commands (`npx`, `uvx`), which
    would run fetched code with the job's tokens; no server that needs an interactive login (such as Linear's) or acts
    outward (such as email); adding a server is a change to `docker/mcp-servers.json` in runtime
    ([RUNTIME.md](../RUNTIME.md), "The MCP catalog"). A repo's own `.mcp.json` stays ignored (D15): it serves
    interactive sessions, and a job's branch could change it.
  - With `workspace`, the workspace file names the job's servers and asks that every `user_prompt` the job passes to a
    tool of theirs start with `factory <the task's 8 hex digits>: ` (R31), so Shibui Finance's logs and reports can
    tell the factory's queries apart. Accepted: a job without `workspace` gets its servers and no line, as with D27's
    and D30's gaps.
  - Rate limits accepted (Christian, Nov 13 2026): gamble2sql's Caddy allows 150 `tools/call` an hour and 350 a day per
    client IP, and every job on x500 shares its home IP. A job that hits the limit gets the tool's error and reports
    it.
  - Checked on Nov 14 2026 on x500 (Claude Code 2.1.316, a gamble2sql job in `default` mode): the server connects, and
    its tools work only with the allow rule `mcp__shibui-finance`, which allows every tool of the server. Without it,
    in the control job 988c7935 (task 6cdf657d), every call was refused, once per call, with Claude Code's own refusal
    in a headless job for any tool without an allow rule, which names an MCP tool by its full name:
    `Claude requested permissions to use mcp__<server>__<tool>, but you haven't granted it yet.` (Claude Code 2.1.316;
    [playbooks](playbooks.md) D30's probe table records the same refusal for the Write tool without an `Edit(...)`
    rule). So the render adds `mcp__<name>` for each of the repo's servers ([playbooks](playbooks.md) D43). Of Shibui
    Finance's tools only `stock_data_query` takes a `user_prompt`, a required string (gamble2sql's
    `src/gamble2sql/tools/query.py:43` at 51fd9c2); the others have none (`get_database_schema` and
    `load_screening_workflow` were called with `{}`). The allowed job passed a `user_prompt` starting with `factory ` to
    `stock_data_query`, and the query succeeded.
- **D32** Git gets the GitHub and GitLab tokens through credential helpers that read them from git's environment, not
  from URLs in the global config that hold them (Christian, Nov 13 2026, GAM-273). The URLs
  `url.https://x-access-token:<token>@github.com/.insteadOf` and `url.https://oauth2:<token>@gitlab.com/.insteadOf`
  put a token into `git remote -v`, `git config -l` and git's own error messages: on Nov 13 2026 an implement job ran
  `git remote -v` in a context clone, the GitHub token landed in its session transcript, and the worker uploaded that
  transcript unredacted (D33).
  - R4's entries, in this order: an empty `credential.helper` first, since git reads helpers in the files' order and an
    empty value clears every helper read before it, so after the per-forge helpers it would clear them too;
    `credential.https://github.com.helper` and `credential.https://gitlab.com.helper`, each a shell function `!f() {
    echo username=<user>; echo "password=$<variable>"; }; f` (`x-access-token` with `GITHUB_TOKEN`, `oauth2` with
    `GITLAB_TOKEN`), built by the function that builds the orchestrator's pin's helper ([orchestrator](orchestrator.md)
    D28); the rewrite of `git@github.com:` to `https://github.com/`, which holds no token, so an SSH-style URL goes
    through the helper too; the identity.
  - What runs with the tokens in its environment authenticates: the worker's setup git commands (R9), and with
    credentials `make init` and Claude Code's tools (R15, D18). A job without credentials has neither (R32), and the
    helpers answer an empty password.
  - Checked by Christian on Nov 14 2026 in the image `runtime:0b924328` (git 2.43.0, `/bin/sh` is dash): clone, fetch,
    `ls-remote` and `push --dry-run` against GitLab and GitHub, the `git@github.com:` form included, with no token in
    the config, in `git remote -v` or in any output. Without the tokens in the environment a private GitLab repo fails
    at once (exit 128, no prompt).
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
    restores the redacted copy, which resumes (`claude -p --resume`, checked by Christian on Nov 14 2026), and gets its
    tokens through its environment.
  - `result.json`, `prompt.md`, `context.json` and the result in `finished` aren't redacted: a token the model writes
    into its structured output still reaches S3, the broker and Postgres.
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

- **R9** The repo (D9): a partial clone, `git clone --filter=blob:none --no-checkout <url>
  /home/richter/work/shibui/<repo>`, with the URL from `repos.toml` (the worker's repo map `REPO_URLS`, D29). The ref
  resolves as `origin/<ref>` (a branch) if that exists, otherwise as `<ref>` (a tag or a commit), each tried with `git
  rev-parse --verify --end-of-options <candidate>^{commit}`; then `git checkout --detach <commit>` and `make init`,
  which downloads its dependencies (D28). Besides the job's repo, only its context repos are cloned, without `make
  init` (R33). A repo the map doesn't hold, a failing clone,
  a ref that doesn't resolve, or a failing `make init`: `failed` with reason `setup`. Every git command of the setup
  (this clone, its `rev-parse` and its checkout, R33's clones and push-URL command, R31's clone and `git show`) runs in
  the setup environment (D18), which holds both tokens (R1), and authenticates through R4's helpers (D32). A directory
  already at that path is removed first (the image holds none, R23). M3: a job without credentials (R32) gets a full
  clone, without `--filter`, since a blob-less clone fetches older file versions from the remote when a diff needs
  them, and that fetch fails once the credentials are gone (checked Nov 3 2026,
  `local_state/factory-design/runs/m3/partial-clone-check/`). D24: after the checkout succeeds, and before R33, R31,
  R10, R32 and `make init`, the worker makes `<clone>/local_state` a plain directory, in its own code and not as a setup
  command. A directory already there (the checkout brought one) is kept as it is; a symlink at the path, even a broken
  one or one to a directory (its target lies outside the clone, where `acceptEdits` doesn't reach), anything else that
  isn't a directory (a file, a FIFO), or a failing `mkdir`: `failed` with reason `setup`.
- **R10** No workspace rules but the factory's (D12, D21): the container has no `/home/richter/work/shibui/CLAUDE.md`,
  so a job loads only its repo's CLAUDE.md, unless its spec carries `workspace` and the worker wrote that file (R31).
  The worker checks it: a `CLAUDE.md`, `CLAUDE.local.md`, `.claude/CLAUDE.md` or a file under `.claude/rules/` in any
  directory above the repo, but the file R31 wrote, fails the job with `setup`. Claude Code loads each of them from
  there (2.1.316, checked Nov 2 2026).
- **R11** The prompt is the spec's `prompt`, or the S3 object at `prompt_key`.
- **R12** For `resume` and `fork`, the source session is restored: `sessions/<source>.jsonl`, and every object under
  `sessions/<source>/`, downloaded to `~/.claude/projects/<project_dir_name(repo path)>/`. A missing transcript:
  `failed` with reason `session_restore`; any other storage error of the restore: `failed` with reason `setup`, since
  the orchestrator passes over a session found missing ([orchestrator](orchestrator.md) R8, R8a). That is enough for
  a resume in a fresh container (O2); the directory holds what the session made, such as its subagents' transcripts
  (`<id>/subagents/`, I6b).
- **R13** The artifact `context.json` records the repo, the ref and the commit it resolved to, the Claude Code version
  and the worker's name, and `context`, a map from each context repo's name to the commit it was checked out at (R33),
  `{}` when there are none.

### Run

- **R14** The command is `claude -p --output-format stream-json --verbose --include-partial-messages --json-schema
  <result_schema as JSON> --permission-mode <mode> --strict-mcp-config`, plus:
  - for `new`: `--session-id <session_id>`; for `resume`: `--resume <source>`; for `fork`: `--resume <source>
    --fork-session`, and `--session-id <session_id>` when the spec gives one, which the copy then carries (O3);
  - `--allowedTools` and `--disallowedTools` when their lists aren't empty; `--max-turns`, `--max-budget-usd`,
    `--model` and `--effort` when set;
  - `--mcp-config <file>` with exactly the servers the tool policy names, taken from `docker/mcp-servers.json` (in the
    image at `/home/richter/factory/mcp-servers.json`), when it names any. A name that isn't in the catalog: `failed`
    with reason `setup`. `--strict-mcp-config` keeps a repo's `.mcp.json` out, even when the repo's settings enable
    its servers (O8);
  - `--settings '{"disableAllHooks": true}'`, which keeps the repo's hooks from running, SessionEnd included, while
    its CLAUDE.md still loads (D14, O7). When the job sets `effort`, the same JSON also carries `"env":
    {"CLAUDE_CODE_EFFORT_LEVEL": "<effort>"}` (D16): the image's settings set that variable to `max`, and it outranks
    `--effort` and the process's environment, while the flag settings' `env` outranks the image's (2.1.316, checked
    in the MR's review, Nov 2 2026: with `--effort low` alone the requests carried `max`). When the job's repo has
    context repos (R33, D30), the same JSON also carries `"permissions": {"additionalDirectories": ["<path>", …],
    "deny": ["Edit(/<path>/**)", …]}`, one entry of each per context repo in its list's order, `<path>` its
    `/home/richter/work/shibui/<name>` (so the rule starts with `Edit(//`, an absolute path). Without context repos the
    JSON is as above, byte for byte. The context repos never come as `--add-dir` (D30).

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
  empty on 2.1.316 with Haiku 5.5 and Sonnet 5.5, so no `thinking` events come yet (I1; Sonnet checked in the MR's
  review). Events are queued and published by a background task, so a slow broker doesn't hold up the reading of
  stdout; past 10,000 queued events the worker drops them, which leaves a gap in `seq`.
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
  For a resume or a fork, `total_cost_usd` is the session's running total, its earlier runs included; the orchestrator
  computes the job's own cost ([orchestrator](orchestrator.md) R18). The GitHub, GitLab and OAuth tokens are replaced
  by `***` in `detail`, the warnings, `stderr.log`, `stream.jsonl` and every job event (D34), before a text is cut,
  and in the uploaded session (R20, D33).
- **R20** Uploads, after a failure too: the job's own session (`session_id`, or for a `fork` the init event's ID),
  meaning its transcript and its directory when they exist, and never the source session; and the artifacts
  `prompt.md`, `context.json`, `result.json` (the `result` event), `stderr.log` and `stream.jsonl`. `stream.jsonl` is
  Claude Code's stdout as the worker read it, line by line, each line redacted (R19), its newest whole lines within
  5 MB, as `stderr.log` keeps the last 5 MB of stderr; a line R16 skips as too long isn't in it. A token that a
  content block's deltas carry in pieces, one per line, is redacted too: its piece in the first line becomes `***`,
  the others are emptied, before the oldest lines are cut. The transcript isn't the stream (it has no partial deltas and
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

### Image and Compose

- **R23** The image pins the Claude Code version (a build argument), sets `DISABLE_AUTOUPDATER=1`, installs no plugin
  (D26), and holds the MCP catalog `docker/mcp-servers.json` (D15). It installs the package's dependencies at
  `uv.lock`'s versions, the ones CI tested (`uv export --frozen --no-dev`, with their hashes, then the package with
  `--no-deps`; `uv.lock` is in `.dockerignore`'s allowlist; Christian, Nov 15 2026, GAM-281). It holds no uv cache, and
  the build clones no repo and reads no secret (D28). The image's entrypoint is the factory worker (D11); it holds no clone of a target repo.
  M3: it also holds the playbooks at `/home/richter/factory/playbooks/` ([playbooks](playbooks.md) R1) and the
  factory's workspace file (`docker/workspace.md`) at `/home/richter/factory/workspace.md` (R31); both are in
  `.dockerignore`'s allowlist.
- **R24** The Compose service `factory-worker` runs the runtime image with the entrypoint `python3 -m
  shibui_runtime.factory.worker` (D11), with `init: true` and no volumes. Its environment is
  `.env.docker` plus the R1 variables. Its only network is `workers`, which it shares with `rabbitmq` and no other
  service, and it drops `NET_RAW` (D25). On k8s (M5) a worker is a Job from [k8s](k8s.md) R4's template, which the
  starter creates ([starter](starter.md) R14); it drops `NET_RAW` too.
- **R25** The worker never connects to Postgres: its environment has no `DATABASE_URL`.

### The S3 bucket and the workers' identity

- **R27** One bucket per environment, its name including the environment (for Compose, for example
  `shibui-factory-dev`), in eu-central-1, with:
  - all four Block Public Access settings on, and ACLs disabled (bucket owner enforced);
  - default encryption (SSE-S3);
  - a lifecycle rule that expires every object 90 days after it was written, and aborts incomplete multipart uploads
    after 7 days.
- **R28** The workers' identity: an IAM user per environment (for example `shibui-factory-worker-dev`) whose only policy
  allows `s3:ListBucket` on the bucket and `s3:GetObject` and `s3:PutObject` on its objects; nothing else, not even
  deleting, which the lifecycle rule does. Its access keys go into `.env.docker` as `AWS_ACCESS_KEY_ID` and
  `AWS_SECRET_ACCESS_KEY`. On x500 a user of its own, `shibui-factory-worker-x500`, on its own bucket,
  `shibui-factory-x500`, its keys in `.env.x500` ([k8s](k8s.md) D14, R9).
- **R29** For M1 the bucket and the user of the Compose environment, `shibui-factory-dev` and
  `shibui-factory-worker-dev`, with R27's and R28's settings, were created by hand by Christian with the `richter`
  profile (D17); the repo holds no policy file and no commands for them. A change to them, and the resources of later
  environments, are Christian's or need his go, until gamble-infra's Terraform project manages them.

### M3: the cancel and the workspace rules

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
- **R31** The workspace rules (D21): when the spec carries `workspace` (its `commit` and `path`,
  [contracts](contracts.md) D8), after the clone of R9 and before R10's check, the worker makes a partial clone of
  shibuihq (the repo map's URL) into a new temporary directory outside `/home/richter/work/shibui/`, reads `git show
  <commit>:<path>`, and writes `/home/richter/work/shibui/CLAUDE.md`: the image's `/home/richter/factory/workspace.md`
  (what holds for every job: a fresh clone at the host's path, the host's `local_state/` and `.local/` absent, the
  worker creating `local_state/` in the clone (R9, D24) and a job's scratch files going there, never under `/tmp`
  ([playbooks](playbooks.md) D25), no memory, the result through the schema, proposals instead of memory writes,
  nobody answering questions during the job, and the principle *Build the least that meets the spec*, D27), a blank
  line, then the shared file's text. When the job has context repos (R33), one line follows the image's text, before
  the blank line: ``- **Context repos, read-only.** Beside the repo, at master's commit when the job started: `<name>`
  (`/home/richter/work/shibui/<name>`), …. Read their code, docs and history; don't change them: edits there are
  denied and they have no push URL.``, the repos in their list's order; without them the file is as above. When the
  spec's `tools.mcp_servers` isn't empty (R34, D31), one more line follows the image's text, right after the context
  repos' line when there is one, before the blank line: ``- **MCP servers.** This job has `<name>`, …. Start every
  `user_prompt` you pass to a tool of theirs with `factory <8 hex>: `, so the server's logs tell the factory's queries
  apart.``, the servers in the spec's order and `<8 hex>` the first 8 hex digits of the spec's `task_id`; without
  servers the file is as above. The temporary clone is removed. A failure fails the job with `setup`. `context.json`
  (R13) records the commit and the path. Without `workspace`, no file is written.
- **R32** A job without credentials (D22): when the spec's `tools.credentials` is `false`, the worker makes R9's clone
  (a full one) and its checkout, R33's context repos, and all of R31 (its clone, its `git show`, the file it writes),
  with the credentials (R9's setup environment), then runs a guard, `git config --global --list` (a token in its
  output, or a command that fails, fails the job with `setup`, its detail redacted), and only then runs `make init` and
  the rest of the preparation, whose environment, like Claude Code's (R15, D18), lacks `GITLAB_TOKEN` and
  `GITHUB_TOKEN`: the branch under review runs its Makefile without them, and R4's helpers answer an empty password
  (D32). That environment also lacks `CLAUDE_CODE_OAUTH_TOKEN`, as every job's setup does (D18), while Claude Code
  gets it (R15). `context.json` records `credentials: false`.

### The context repos

- **R33** The context repos (D30): the repo map's `context` list of the job's repo (`REPO_CONTEXT`, empty for a table
  without the key); `repos.toml` fails at import when an entry is no repo of the file or names its own repo, the
  message naming the repo and the entry. Right after R9's clone and its `local_state/`, and before R31, R10, R32 and
  `make init`, so with the credentials, which the private ones need, the worker takes each context repo in its list's
  order, one after another:
  - R9's clone of it at `/home/richter/work/shibui/<name>`, from the map's URL, partial with credentials and full
    without (R32), and the checkout of the commit `origin/master` resolves to when the job starts (R9's
    `rev-parse`, ref `master`);
  - `git remote set-url --push origin /dev/null/context-repo-read-only` in the clone, in the setup environment (D18).

  A context repo gets no `make init`, no `local_state/` and no other ref. A failing clone, a `master` that resolves to
  no commit, a failing checkout or a failing push-URL command fails the job with `setup`, its detail starting with
  `context repo <name>: ` and naming the command, the secrets redacted (R19). R10's check is unchanged: the context
  repos are siblings of the job's repo, not above it. Claude Code gets them through its flag settings (R14) and, with
  `workspace`, the workspace file names them (R31); `context.json` records their commits (R13). A job without
  `workspace` gets them all the same.

### The MCP servers

- **R34** The MCP servers (D31): the repo map's `mcp_servers` list of each repo (`REPO_MCP_SERVERS`, in the list's
  order, empty for a table without the key), read without a check against the catalog. The render reads it
  ([playbooks](playbooks.md) R8, D43) and merges it into every job spec of that repo, in `tools.mcp_servers` and, as
  `mcp__<name>`, in `tools.allowed_tools`. The worker reads only the spec's `tools.mcp_servers`: R14's `--mcp-config`
  and its refusal of a name the catalog lacks are unchanged, and with `workspace` the workspace file names them
  (R31). A job without servers gets the same command line, settings JSON and workspace file as before.

### Sessions on the host

- **R26** A job's session opens on the host: `srt session pull <session id> <repo>` ([clients](clients.md) R2, D2, D11)
  downloads its transcript and its directory, as R12 restores them, to
  `~/.claude/projects/<project_dir_name(repo path)>/`, so `claude -r <session id>` opens it in
  `/home/richter/work/shibui/<repo>` (D7). It uses the host's AWS profile (`richter`), not the workers' identity (R28).

## Not in scope

- `command` jobs and pools other than `default` (M6); KEDA ([k8s](k8s.md) D5).

## Open checks

O1 to O8 answered by M1's integration runs (below), on Claude Code 2.1.316 with Haiku; O9 by I12.

- **O1** What a schema the model can't satisfy produces: subtype `success` without `structured_output`, not
  `error_max_structured_output_retries`, and the result's text says why (I5); R19's `no_structured_output` and `detail`.
- **O2** Whether a session resumes in a fresh container from its downloaded `.jsonl`: the `.jsonl` alone is enough
  (I2); R12, R20.
- **O3** Whether `--session-id` works with `--fork-session`: it does, the copy carries the given ID and the source stays
  unchanged; a fork without one takes the init event's (I3, I3b); R14, R17.
- **O4** What `/code-review <effort> <commit>` reviews: that commit itself (`git show <commit>`), not the commits after
  it, in a forked subagent that calls `StructuredOutput` itself, so the main session gets no findings (I6, I6b);
  DESIGN.md's review template.
- **O5** How to stop a run at the limit: SIGINT ends the turn, while the model streams and while a tool runs (the tool
  aborted): a `result` event with `error_during_execution`, and Claude Code exits 0 within a second (I4a, I4c); R18,
  with SIGTERM and SIGKILL as the fallback.
- **O6** Whether a session stopped as in O5 resumes in a later job: it does, the interrupted turn included (I4b, I4d);
  R18, so a retry after a `timeout` can resume it.
- **O7** How to keep a repo's hooks from running while its CLAUDE.md still loads (I8, I9):
  `--settings '{"disableAllHooks": true}'`; R14, D14.
- **O8** Whether `--strict-mcp-config` keeps a repo's `.mcp.json` out: it does, even with `enableAllProjectMcpServers`
  in the repo's settings (I8); R14.
- **O9** Whether Claude Code 2.1.316 takes `additionalDirectories` and `Edit` deny rules from the flag settings, keeps
  the rest of that JSON, loads nothing of those directories, and lets the job read there but not edit, in
  `acceptEdits` and `default`: it does all of it (I12). The directories and the rules apply, hooks stay off, nothing of
  the directories loads, Read there is allowed in both modes, and Write and Edit there are refused in both, so the
  `Edit` rule covers Write; R14, R33, D30.

## Acceptance

Offline, in CI:

- **A1** The command line for each session mode, tool policy, effort and MCP selection, exactly; the prompt is never in
  it. The worker's log line holds the whole command, `--output-format stream-json` included, and not the prompt
  (`test_the_log_line_holds_the_whole_command_and_no_prompt`).
- **A2** A recorded stream (I1's, trimmed) gives the expected events, each with `attempt` and `seq` from 0, and the
  expected result message: among them one `tool_result`, the `Read` tool's text right after its `tool_use`, and none
  for the `StructuredOutput` tool (R16).
- **A3** Each case of R19 gives its message and reason, a `success` after the stop and a non-zero exit after a `success`
  included.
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
- **A9** With `prepare_repo`, the clone is partial, of the job's repo only (no context repo, R33), from the repo map's
  URL; an unknown repo fails with `setup`.
  D24, with the fake runner: the clone has an empty `local_state/` directory, which existed when `make init` ran, with
  `prepare_repo` and with the job's preparation (with and without credentials, with and without `workspace`), and no
  setup command was added for it; a directory the checkout brought is kept with its contents; a file, a symlink to a
  directory and a broken symlink each fail with `setup` before `make init`; a failing `mkdir` fails with `setup`.
- **A10** (M3) R30 with a stubbed broker and the stub `claude`: the status queue bound before `started`; a `cancelled`
  during the setup kills it and fails with `cancelled` without starting `claude`; during the run it stops it as at the
  limit (SIGINT first) and fails with `cancelled`; a `success` before the stop stays `finished`; a `TaskStatus` of
  another state, and an event that doesn't validate, change nothing.
- **A11** (M3) R31 with the fake runner: the shibuihq clone in a temporary directory, `git show` of the commit and path,
  the file's text (the image's file, a blank line, the shared text), the clone removed; R10 accepting that file and
  refusing any other; a failure fails with `setup`; without `workspace`, no clone and no file.
- **A12** (M3) R32: with `credentials: false`, the clone is full (no `--filter`) and made with the credentials; every
  git command of R9, R33 and R31 gets both tokens, equal to the configuration's, with and without credentials; `make
  init` and the stub `claude` see neither token in their environment; with `workspace` too, R31's file is written
  before the guard, `git config --global --list`, which runs after R31's `git show` and before `make init`; a guard
  whose answer holds a token, or whose command fails, fails the job with `setup` before `make init`, the token
  redacted, and against real git the guard passes on R4's config and fails once a token is in it; in a full clone of a
  test repo whose remote is then removed, `git diff` against an older commit works; with the default, the clone is
  partial, no guard runs and both tokens stay. D18: no setup command but the guard (which runs in the worker's own
  environment) gets `CLAUDE_CODE_OAUTH_TOKEN`, with and without credentials, and the stub `claude` does
  (`test_setup_commands_run_without_the_oauth_token`).
- **A13** The Dockerfile's text holds no `claude plugin install`, adds no marketplace but D26's two public ones, and
  names no shibui-workflow (R23). It copies `uv.lock`, exports it with `--frozen` and its hashes, installs that list
  and then the package with `--no-deps`, every `uv` call with `--no-cache`, and `!uv.lock` is in `.dockerignore`
  (`test_the_image_installs_the_locked_dependencies`, R23).
- **A14** R33 with the fake runner and the stub `claude`, for gamble-infra: each context repo cloned in order at its
  path from the map's URL, `origin/master` resolved in it and that commit checked out, its push-URL command, partial
  with credentials and full without, all before R31, R32's guard and `make init`; no `make init` and
  no `local_state/` in a context repo, while the job's repo gets both; a failing clone (by URL or path), a `master`
  that resolves to nothing and a failing push-URL command each fail with `setup`, the detail naming the context repo,
  and `claude` doesn't start; the stub's `--settings` JSON holds `additionalDirectories` and the deny rules (R14), its
  argv no `--add-dir`; the workspace file's line (R31) and `docker/workspace.md`'s clause; `context.json`'s `context`
  (R13). `flag_settings` and `build_command` exactly (A1). The loader refuses an unknown name and a repo naming
  itself, and the shipped `repos.toml` holds D30's lists. A job of a repo without context repos (runtime) runs the
  same commands, command line, settings JSON and workspace file as before them.
- **A15** R34, D31: the loader reads a table's `mcp_servers` in its order and `()` for a table without the key; the
  shipped `repos.toml` holds D31's lists, and every name in it is a key of `docker/mcp-servers.json`'s `mcpServers`.
  R31 with the fake runner and the stub `claude`: a runtime job with `shibui-finance` gets the workspace file with
  the line, its task's 8 hex digits in it; a gamble2sql job gets it right after the context repos' line; a job without
  servers gets the file as before (A11's and A14's tests, unchanged).
- **A16** R4, D32, against real git and a temporary global config (`GIT_CONFIG_GLOBAL`): after `configure_git` runs
  twice, the config holds neither token and one value per key, in R4's order; `git credential fill` for
  `https://github.com` and `https://gitlab.com` answers `x-access-token` with `GITHUB_TOKEN` and `oauth2` with
  `GITLAB_TOKEN` when both are in its environment, also past a helper of the system config, and without them its
  output holds no token and nothing prompts (`GIT_TERMINAL_PROMPT=0`); in a local repo with the remotes
  `https://github.com/Shibui-Finance/shibuihq.git` and `git@github.com:Shibui-Finance/shibuihq.git`, `git remote -v`
  with the tokens in its environment shows no token, and the SSH one as `https://github.com/…`. With the fake runner,
  `configure_git`'s exact commands, and a failing `git config` names no token. The orchestrator's pin command is
  unchanged ([orchestrator](orchestrator.md) D28).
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

Integration runs with Haiku in Compose, by hand, recorded in the description of !63 (on the host:
`local_state/factory-design/runs/m1/`):

- **I1** A `new` job in the `factory-worker` container, without volumes, that reads a file with a tool and is told a code
  word: `finished`, a valid result, the transcript in S3, the events in `srt submit --template <job.json> --follow`.
  Its stream, with `tool_use`, the tool's result and `result_delta`, is A2's fixture
  (`tests/fixtures/factory/stream_i1.jsonl`).
- **I2** A `resume` job in a new container: the model recalls I1's code word, under the same session ID (O2).
- **I3** A `fork` job: the copy's session ID (O3), and the source unchanged in S3. I3b, a fork without a given ID.
- **I4** A job stopped at a 20-second limit (O5), then a job that resumes it (O6): stopped while the model streams
  (I4a, I4b) and while a tool runs (I4c, I4d; Claude Code 2.1.316 blocks a standalone `sleep 90` itself).
- **I5** A job with a schema the model can't satisfy (O1).
- **I6** `/code-review` against a commit in a test repo (O4); I6b the same through the Skill tool.
- **I7** No memory: a `MEMORY.md` with a code word is planted in the repo's project directory in the container; the job
  asks for the code word, and the model can't name it.
- **I8** In a test repo with a SessionEnd hook that writes a marker file and a `.mcp.json` with a server: the marker
  doesn't appear (O7), and the server isn't available to the job (O8). A control run by hand without the flags shows
  the markers and the server.
- **I9** No workspace rules: a job in runtime whose spec carries no `workspace`, asked for a fact that only shibuihq's
  workspace rules hold (the market-cap floors for showcase queries, in `WORKSPACE_SHARED.md`), doesn't know it, and
  knows one that only runtime's CLAUDE.md holds (O7). Its `effort` is `low`, and its transcript's requests carry `low`
  (D16, R14). With `workspace`: [orchestrator](orchestrator.md) I19.
- **I10** A job spec with `version` 2 lands in `factory.dead-letters` ([contracts](contracts.md) I1).
- **I11** Before I1, the bucket and identity (R27 to R29): with the workers' keys, `head-bucket` answers and a
  `put-object` into another bucket is refused; `get-public-access-block`, `get-bucket-encryption` and
  `get-bucket-lifecycle-configuration` show R27's settings.

M3's integration runs, recorded in !73's description: the cancel in [orchestrator](orchestrator.md) I16 and I16b, the
workspace rules in orchestrator I19.

GAM-268's check (O9), recorded in its MR's description:

- **I12** In a scratch directory, a repo (`git init`, a CLAUDE.md, a SessionStart hook in `.claude/settings.json`) and
  two sibling directories; one holds a CLAUDE.md and `.claude/rules/` with code words, a skill, a command, an agent, and
  settings with a SessionStart hook and `enabledPlugins`. From the repo, `claude -p --model haiku` with D30's flag
  settings for both siblings (`disableAllHooks`, an `env`, `additionalDirectories`, the deny rules), in `acceptEdits`
  and in `default`, and without them as the control. Done on Nov 13 2026 in two parts, both on 2.1.316: the loading
  in the implementing job's container, without an API call (the job's Bash has no OAuth token, since Claude Code keeps
  `CLAUDE_CODE_OAUTH_TOKEN` out of its tools' environment); the tool calls by Christian in the deployed image
  (7c2e40dd), with the MR's flag settings for two context dirs (gamble and runtime beside gamble2sql), the files
  checked on disk afterwards.
  - The init event lists both siblings as `additional_directories`, and no skill, command or agent of theirs; with
    `--add-dir` in their place it lists the sibling's skill, command and agent.
  - `/context`, which runs locally in `-p`, lists the repo's CLAUDE.md and those above it, and none of the siblings'
    files, also with `CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD=1`; with `--add-dir` and that variable it lists the
    sibling's CLAUDE.md and its `.claude/rules/words.md`.
  - The debug log shows the two deny rules added from the flag settings. No hook ran with the settings (no marker),
    while the control ran the repo's SessionStart hook; the sibling's hook never ran. Nothing was written into the
    repo.
  - `acceptEdits`: Read in both context dirs allowed; Write and Edit in a context dir refused ("File is in a directory
    that is denied by your permission settings"), the files unchanged; Write in the job's repo allowed, the file
    created.
  - `default`: Read in both context dirs allowed; Write and Edit in a context dir refused by the deny rule; Write in
    the job's repo refused too, since `default` grants no edit in `-p`.
  - So the `Edit` rule covers Write, and D30's deny rules need no `Write(…)` rule.

## Stops

- An open check whose answer breaks a decision, for example a session that doesn't resume from its `.jsonl` alone (D3,
  D4).
- A contract change beyond an added optional field ([contracts](contracts.md) Stops).
- Anything that needs the database, the API or the router.
