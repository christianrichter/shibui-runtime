# Worker

- **Milestone:** M1, Linear GAM-212; M3 (a cancel stops a running job, the workspace rules), GAM-214.
- **Status:** implemented, Nov 2 2026; O1 to O8 answered by the integration runs the same day. The draft of that day was
  checked by a fresh session, its findings fixed. M3's part (D20 to D22, R30 to R32, and the requirements marked "M3")
  implemented, Nov 3 2026 (the code with !70; the cancel and the workspace rules run as orchestrator I16, I16b and I19
  with !73 the same day).
- **Code:** `src/shibui_runtime/factory/worker/` (it ported the old pipeline's stream parsing, `server/claude.py`) and
  `src/shibui_runtime/factory/topology.py` (contracts R1 to R3's declarations, shared with M2). The dev tool of R26
  (`devtool.py`) was replaced by `srt` in M2 ([clients](clients.md) D1). Contracts: [contracts.md](contracts.md).

## The task

The worker runs one job spec in one container and exits. It takes the spec from `factory.jobs.<pool>`, checks out the
repo, restores the session it continues, runs Claude Code headless with the job's result schema, streams what happens,
uploads the session and the job's files to S3, and reports the result. It keeps nothing: no mounts, no memory, no
database. In M1 a dev tool started jobs and showed what they do; since M2 the orchestrator does, and `srt` shows them.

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
  cache 4.6 seconds; the four repos' environments would add about 1.3 GB to the image). From M3 a job without
  credentials makes a full clone (D22, R9).
- **D10** In M1 jobs are started by hand with the dev tool; the API and a minimal orchestrator take over in M2 (proposed
  with this spec; Christian, Nov 2 2026).
- **D11** The factory worker has its own entrypoint, not `docker/entrypoint.sh`. That script resets all four repos, runs
  `make init` in each, links `local_state` to the shared `/shared_runner` and installs plugins at every start; the
  factory wants none of it (from the spec check; Christian, Nov 2 2026). The script went with the old pipeline after
  M1, and the factory worker became the image's entrypoint (Nov 2 2026).
- **D12** No workspace rules in M1: a job loads its repo's CLAUDE.md and nothing from the workspace. shibuihq's
  `WORKSPACE.md` is written for sessions on the host (`local_state`, worktrees, `.local` credentials) and would
  contradict the factory. Before M3 it is split (GAM-202): the rules that hold for every session move to their own file
  in shibuihq, whose text the factory's own workspace file carries (D21), at a shibuihq commit pinned per task
  (Christian, Nov 2 2026). M3 builds the factory's side (D21).
- **D13** Plugins are installed when the image is built, not when a container starts, so a job sees the plugins of its
  image and nothing that changed since (from the spec check; Christian, Nov 2 2026).
- **D14** A target repo's hooks don't run in a job. They are conveniences for interactive sessions (shibuihq's
  SessionEnd hook commits and pushes to master), and the factory has its own guards (from the spec check; Christian, Nov 2 2026).
- **D15** A job gets only the MCP servers its tool policy names, from a catalog in the image
  (`docker/mcp-servers.json`); a repo's `.mcp.json` is ignored (from the spec check; Christian, Nov 2 2026).
- **D16** Effort is set per job (`effort`, passed as `--effort`). Without it the image's setting holds, today `max`
  with thinking always on (`docker/settings.json`) (from the spec check; Christian, Nov 2 2026).
- **D17** The S3 bucket and the workers' AWS identity were created by hand for M1, with one-off AWS CLI commands that
  aren't versioned; nothing in this repo creates or changes them. Later a small Terraform project in gamble-infra
  manages the factory's cloud resources, importing these (Christian, Nov 2 2026; this replaces "AWS CLI commands
  documented in the repo", decided the same day before the bucket was made).
- **D18** Claude Code and the job's setup commands (`git`, and `make init`, which runs the repo's code at the job's
  ref) don't get the worker's own credentials in their environment: it is the worker's without `ANTHROPIC_API_KEY`,
  `AMQP_URL` and every `AWS_*` and `FACTORY_*` variable, so nothing in a job picks them up by itself (an `aws` call, an
  SDK that reads `AWS_*`). It is no boundary: the job's commands run as the worker's user, so a tool that reads the
  worker's `/proc/<pid>/environ` gets them, and with them could publish to the broker or overwrite objects in the
  bucket (DESIGN.md "Security"). That risk is accepted for now; running the job's commands as a second user would close
  it. `GITHUB_TOKEN` and `GITLAB_TOKEN` stay, for `gh` and `glab` (taken while implementing, by the implementing
  session, Nov 2 2026; extended to the setup commands in the MR's review, and the risk accepted by Christian, the same
  day).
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
  2026, in MR A's review).
- **D23** (M3) The worker names its status queue (R30) `factory.worker.<the job's 8 hex digits>.<8 random hex digits>`
  rather than leaving the name to the broker: aio-pika's robust channel declares a queue again by its name after a
  reconnect, which a broker-named queue (`amq.gen-…`) can't be, and the management API shows whose queue it is, as the
  API's own (api D12). A watch that fails (the broker refuses the declaration or the binding) is logged and the job
  runs without its cancel, as a job whose cancel was missed does (orchestrator D17) (taken while implementing, by the
  implementing session, Nov 3 2026).

## Requirements

### Start

- **R1** The configuration comes from the environment: `AMQP_URL`, `FACTORY_POOL` (default `default`),
  `FACTORY_S3_BUCKET`, `AWS_REGION` (default `eu-central-1`), AWS credentials (variables, or the pod's identity on
  x500), `GITHUB_TOKEN`, `GITLAB_TOKEN`, `CLAUDE_CODE_OAUTH_TOKEN`, `FACTORY_HEARTBEAT_S` (default 60),
  `FACTORY_STOP_GRACE_S` (default 30) and `FACTORY_WORKER_NAME` (default: the host name).
- **R2** Before it takes a message, the worker checks that every required variable is set and that the S3 bucket
  answers (a `HeadBucket`, which proves the AWS credentials however they are provided), then that `claude --version`
  answers, that R4's git config is written and that the broker answers. A failure exits with 3 and takes no message.
- **R3** `ANTHROPIC_API_KEY` is removed from the environment Claude Code runs in: it would take precedence over the OAuth
  token. So are the worker's own credentials (D18).
- **R4** Git gets credentials for github.com and gitlab.com from `GITHUB_TOKEN` and `GITLAB_TOKEN`, in the container's
  global git config (never in a repo's `.git/config`), and the identity `Claude` / `claude@shibui.finance`.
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
  /home/richter/work/shibui/<repo>`, with the URL from the worker's repo map (shibuihq on GitHub, gamble, gamble2sql and
  runtime on GitLab; the same repos the image's uv cache step clones, R23). The ref resolves as `origin/<ref>` (a
  branch) if that exists, otherwise as `<ref>` (a tag or a commit), each tried with `git rev-parse --verify
  --end-of-options <candidate>^{commit}`; then `git checkout --detach <commit>` and `make init`, with uv's cache from
  the image. Only the job's repo is cloned. A repo the map doesn't hold, a failing clone, a ref that doesn't resolve, or
  a failing `make init`: `failed` with reason `setup`. A directory already at that path is removed first (the image
  holds none since the old pipeline's pre-clones went, after M1). M3: a job without credentials (R32) gets a full clone,
  without `--filter`, since a blob-less clone fetches older file versions from the remote when a diff needs them, and
  that fetch fails once the credentials are gone (checked Nov 3 2026,
  `local_state/factory-design/m3-spec/partial-clone-check/`).
- **R10** No workspace rules but the factory's (D12, D21): the container has no `/home/richter/work/shibui/CLAUDE.md`,
  so a job loads only its repo's CLAUDE.md, unless its spec carries `workspace` and the worker wrote that file (R31).
  The worker checks it: a `CLAUDE.md`, `CLAUDE.local.md`, `.claude/CLAUDE.md` or a file under `.claude/rules/` in any
  directory above the repo, but the file R31 wrote, fails the job with `setup`. Claude Code loads each of them from
  there (2.1.316, checked Nov 2 2026).
- **R11** The prompt is the spec's `prompt`, or the S3 object at `prompt_key`.
- **R12** For `resume` and `fork`, the source session is restored: `sessions/<source>.jsonl`, and every object under
  `sessions/<source>/`, downloaded to `~/.claude/projects/<project_dir_name(repo path)>/`. A missing transcript:
  `failed` with reason `session_restore`; any other storage error of the restore: `failed` with reason `setup`, since
  the orchestrator passes over a session found missing ([orchestrator](orchestrator.md) R8, R8a; changed in M2). That
  is enough for a resume in a fresh container (O2); the directory holds what the session made, such as its subagents'
  transcripts (`<id>/subagents/`, I6b).
- **R13** The artifact `context.json` records the repo, the ref and the commit it resolved to, the Claude Code version
  and the worker's name.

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
    in the MR's review, Nov 2 2026: with `--effort low` alone the requests carried `max`).

  The prompt goes on stdin, never into the arguments: an option that takes a list swallows a prompt that follows it.
- **R15** Claude Code runs in the repo's directory with `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`, `DISABLE_AUTOUPDATER=1`
  and the OAuth token.
- **R16** Each line on stdout is one JSON event. A line that isn't JSON, or is longer than 10 MB, is skipped, logged,
  and named in the final message's warnings or detail. The worker publishes, each with the job's `attempt`
  ([contracts](contracts.md) R16 to R18):
  - `thinking_delta` as `thinking`, `text_delta` as `text`;
  - the `input_json_delta` of the `StructuredOutput` tool as `result_delta`;
  - each other `tool_use` block of an assistant message as `tool_use`, once per tool use ID.

  An empty delta (Claude Code sends one at the start of a block) isn't published; in `-p` every `thinking_delta` is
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
  by `***` in `detail`, the warnings, `stderr.log` and `stream.jsonl`, before a text is cut.
- **R20** Uploads, after a failure too: the job's own session (`session_id`, or for a `fork` the init event's ID),
  meaning its transcript and its directory when they exist, and never the source session; and the artifacts
  `prompt.md`, `context.json`, `result.json` (the `result` event), `stderr.log` and `stream.jsonl`. `stream.jsonl` is
  Claude Code's stdout as the worker read it, line by line, each line redacted (R19), its newest whole lines within
  5 MB, as `stderr.log` keeps the last 5 MB of stderr; a line R16 skips as too long isn't in it. A token that a
  content block's deltas carry in pieces, one per line, is redacted too: its piece in the first line becomes `***`,
  the others are emptied, before the oldest lines are cut. The transcript isn't the stream (it has no partial deltas and
  no `result` event), so this is what a stream fixture or a debugging session needs (added in MR B for A2's fixture;
  Christian, Nov 2 2026). Each upload is tried three times. One that still fails becomes a warning on `finished`, or
  part of `detail` on `failed`; it doesn't turn a finished job into a failed one.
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

- **R23** The image pins the Claude Code version (a build argument), sets `DISABLE_AUTOUPDATER=1`, installs the plugins
  at build time (D13), and holds the MCP catalog `docker/mcp-servers.json` (D15) and a uv package cache (D9). The build
  fills the cache by cloning the target repos and installing their dependencies, then deletes the clones and their
  environments in the same build step, so no layer keeps them. The image's entrypoint is the factory worker (D11); it
  holds no clone of a target repo (the old pipeline's pre-clones went after M1). M3: it also holds the playbooks at
  `/home/richter/factory/playbooks/` ([playbooks](playbooks.md) R1) and the factory's workspace file
  (`docker/workspace.md`) at `/home/richter/factory/workspace.md` (R31); both are in `.dockerignore`'s allowlist.
- **R24** The Compose service `factory-worker` runs the runtime image with the entrypoint `python3 -m
  shibui_runtime.factory.worker` (D11), with `init: true` and no volumes. Its environment is
  `.env.docker` plus the R1 variables. Running it on Kubernetes (tini, a Job) is M5's.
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
  `AWS_SECRET_ACCESS_KEY`. On x500 the same policy serves the cluster's identity (M5).
- **R29** For M1 the bucket and the user of the Compose environment, `shibui-factory-dev` and
  `shibui-factory-worker-dev`, with R27's and R28's settings, were created by hand by Christian with the `richter`
  profile (D17); the repo holds no policy file and no commands for them. A change to them, and the resources of later
  environments, are Christian's or need his go, until gamble-infra's Terraform project manages them.

### M3: the cancel and the workspace rules

- **R30** The cancel (D20): before it publishes `started` (R7), the worker declares on its connection an exclusive,
  auto-delete queue of its own name (D23), binds it to `factory.events` with `task.<task id>.status` (contracts R4), and
  consumes it; a reconnect declares and binds it again. A failure to declare or bind is logged, and the job runs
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
  (what holds for every job: a fresh clone at the host's path, the host's `local_state/` and `.local/` absent and a
  job's scratch files under `local_state/` in its clone, never `/tmp` ([playbooks](playbooks.md) D25), no memory, the
  result through the schema, proposals instead of memory writes), a blank line, then the shared file's text. The
  temporary clone is removed. A failure fails the job with `setup`. `context.json` (R13) records the commit and the
  path. Without `workspace`, no file is written.
- **R32** A job without credentials (D22): when the spec's `tools.credentials` is `false`, the worker makes R9's clone
  (a full one) and its checkout, and all of R31 (its clone, its `git show`, the file it writes), with the credentials,
  then removes the credentials R4 wrote from the container's global git config and reads its `url.` keys back (a
  token still there, or a removal or a read-back that fails, fails the job with `setup`), and only then runs `make
  init` and the rest of the preparation, whose environment, like Claude Code's (R15, D18), lacks `GITLAB_TOKEN` and
  `GITHUB_TOKEN`: the branch under review runs its Makefile without them. `context.json` records `credentials: false`.

### The dev tool (M1; replaced in M2)

- **R26** Replaced by [clients.md](clients.md) (D1, R9): `srt` and the orchestrator came in one MR, which deleted
  `devtool.py` and its tests; `srt session pull` took over its `session pull`. What it did in M1,
  `python -m shibui_runtime.factory.devtool`:
  - `submit <job.json> [--follow] [--run]` publishes a job spec, filling in missing IDs (`job_id`, `task_id`, and
    `session_id` for a `new` session), `attempt` (1) and `created_at`. With
    `--follow` it binds its own queue to `factory.events` for the task (`task.<task id>.#`) before it publishes, then
    prints the task's events and result messages. With `--run` it starts one container with `docker compose -f
    docker/docker-compose.yml run --rm factory-worker`;
  - `follow <task id>` does the same printing for a task that is already running;
  - both read `factory.results`, which has no other consumer before M2, and acknowledge every message they read: they
    print another task's messages marked as such, since M1 runs one task at a time;
  - `session pull <session id> <repo>` downloads a transcript to `~/.claude/projects/<project_dir_name(repo path)>/`,
    so `claude -r <session id>` opens it on the host. It uses the host's AWS profile (`richter`), not the workers'
    identity.

## Not in scope

- The API, a minimal orchestrator and Postgres (M2); the router, templates and playbooks
  ([orchestrator](orchestrator.md), [playbooks](playbooks.md), M3).
- `command` jobs and pools other than `default` (M6); KEDA and Kubernetes Jobs (M5).
- The old pipeline (`server/pipeline_worker.py`, `docker/entrypoint.sh`), which M1 left running; it was deleted after
  M1, unused (Christian, Nov 2 2026), and its code is at `945bbc7`.

## Open checks

Each one was answered by an integration run (below), on Claude Code 2.1.316 with Haiku, Nov 2 2026; the runs are
recorded in MR B's description. The answers are in the requirements they name and, where they change the design, in
DESIGN.md.

- **O1** What a schema the model can't satisfy produces (the docs: `error_max_structured_output_retries`). Can change
  R19. **Answered (I5):** Claude Code checks the `StructuredOutput` input against the schema and returns the error to
  the model, enforces one more call ("You MUST call the StructuredOutput tool"), then ends with subtype `success` and
  no `structured_output`, after 4 turns. Not `error_max_structured_output_retries`. R19 already gave
  `no_structured_output`; its `detail` now carries the result's text on every failure, since here the text says why.
- **O2** Whether a session resumes in a fresh container from a downloaded `.jsonl`, or needs more files. Can change R12
  and R20. **Answered (I2):** the `.jsonl` alone is enough; the model recalled I1's code word under I1's session ID,
  and the resume appended to that transcript, which R20 uploaded. R12 and R20 unchanged.
- **O3** Whether `--session-id` works together with `--fork-session`. Can change R14, R17 and the contracts'
  `SessionSpec`. **Answered (I3):** it works: the copy carries the given ID, and the source's transcript in S3 stays
  unchanged. R14 and R17 unchanged, `SessionSpec` too. A fork without a given ID takes a new ID from the init event
  (I3b).
- **O4** What `/code-review <effort> <commit>` reviews: only the commits after it? It concerns M3's review template;
  it's checked here because the setup is the same. **Answered (I6, I6b):** that commit itself (`git show <commit>`),
  not the commits after it. The prompt resolves to Claude Code's built-in `code-review`, which runs forked, in a
  subagent that sees the session's `StructuredOutput` tool and calls it itself, so the findings don't reach the main
  session: with the slash command as the prompt the whole prompt is its argument and the main session takes no turn
  (`no_structured_output`); through the Skill tool the skill's result is only "Skill execution completed". DESIGN.md's
  review template changes; nothing in this spec does.
- **O5** How to stop a run at the limit. The current docs say SIGINT ends the turn cleanly and SIGTERM exits without a
  result; research on CLI 2.1.81 (Mar 2026) found that every signal exits at once in `--print` mode. Can change R18.
  **Answered (I4a, I4c):** SIGINT ends the turn cleanly, while the model streams (`terminal_reason`
  `aborted_streaming`) and while a tool runs (`aborted_tools`, the tool aborted): a `result` event with
  `error_during_execution` follows at once, and Claude Code exits 0 within half a second. R18 says it; SIGTERM and
  SIGKILL stay as the fallback.
- **O6** Whether a session stopped as in O5 can be resumed by a later job (it failed in Mar 2026). Can change R18, and
  the retry rules of M2 and M3. **Answered (I4b, I4d):** it resumes, and the model sees the interrupted turn, the
  aborted tool call included; Claude Code adds "No response requested." before the new prompt. A retry after a
  `timeout` can resume the session.
- **O7** How to keep a repo's hooks from running while its CLAUDE.md still loads: the `disableAllHooks` setting passed
  with `--settings`, or `--setting-sources user`. Can change R14. **Answered (I8, I9):** `--settings
  '{"disableAllHooks": true}'`: neither the SessionStart nor the SessionEnd hook of a test branch ran (a control
  without the flag ran both), and the repo's CLAUDE.md still loaded. R14 keeps the flag.
- **O8** Whether `--strict-mcp-config` keeps the servers of a repo's `.mcp.json` out. Can change R14. **Answered
  (I8):** it does, even with `enableAllProjectMcpServers` in the repo's settings: the job had only the catalog's
  `shibui-finance` (a control without the flag connected the repo's `i8-probe`). R14 unchanged.

## Acceptance

Offline, in CI:

- **A1** The command line for each session mode, tool policy, effort and MCP selection, exactly; the prompt is never in
  it.
- **A2** A recorded stream (I1's, trimmed) gives the expected events, each with `attempt` and `seq` from 0, and the
  expected result message.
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
- **A9** The clone is partial, of the job's repo only, from the repo map's URL; an unknown repo fails with `setup`.
- **A10** (M3) R30 with a stubbed broker and the stub `claude`: the status queue bound before `started`; a `cancelled`
  during the setup kills it and fails with `cancelled` without starting `claude`; during the run it stops it as at the
  limit (SIGINT first) and fails with `cancelled`; a `success` before the stop stays `finished`; a `TaskStatus` of
  another state, and an event that doesn't validate, change nothing.
- **A11** (M3) R31 with the fake runner: the shibuihq clone in a temporary directory, `git show` of the commit and path,
  the file's text (the image's file, a blank line, the shared text), the clone removed; R10 accepting that file and
  refusing any other; a failure fails with `setup`; without `workspace`, no clone and no file.
- **A12** (M3) R32: with `credentials: false`, the clone is full (no `--filter`) and made with the credentials; `make
  init` and the stub `claude` see neither token in their environment, and the global git config holds no credential when
  they start; with `workspace` too, R31's file is written before the removal; in a full clone of a test repo whose
  remote is then removed, `git diff` against an older commit works; with the default, the clone is partial and both
  tokens stay.

Integration runs with Haiku in Compose, by hand, each recorded in the MR:

- **I1** A `new` job in the `factory-worker` container, without volumes, that reads a file with a tool and is told a code
  word: `finished`, a valid result, the transcript in S3, the events in `devtool submit --follow`. Its stream, with
  `tool_use` and `result_delta`, becomes A2's fixture.
- **I2** A `resume` job in a new container: the model recalls I1's code word, under the same session ID (O2).
- **I3** A `fork` job: the copy's session ID (O3), and the source unchanged in S3. I3b, a fork without a given ID.
- **I4** A job stopped at a 20-second limit (O5), then a job that resumes it (O6): stopped while the model streams
  (I4a, I4b) and while a tool runs (I4c, I4d; Claude Code 2.1.316 blocks a standalone `sleep 90` itself, so I4a's
  stop came between tools).
- **I5** A job with a schema the model can't satisfy (O1).
- **I6** `/code-review` against a commit in a test repo (O4); I6b the same through the Skill tool.
- **I7** No memory: a `MEMORY.md` with a code word is planted in the repo's project directory in the container; the job
  asks for the code word, and the model can't name it.
- **I8** In a test repo with a SessionEnd hook that writes a marker file and a `.mcp.json` with a server: the marker
  doesn't appear (O7), and the server isn't available to the job (O8). A control run by hand without the flags shows
  the markers and the server.
- **I9** No workspace rules: a job in runtime whose spec carries no `workspace`, asked for a fact that only shibuihq's
  workspace rules hold (the market-cap floors for showcase queries, in `WORKSPACE.md` in M1, in `WORKSPACE_SHARED.md`
  since its split), doesn't know it, and knows one that only runtime's CLAUDE.md holds (O7). With `workspace`, M3's
  [orchestrator](orchestrator.md) I19.
  Its `effort` is `low`, and its transcript's requests carry `low` (D16, R14).
- **I10** A job spec with `version` 2 lands in `factory.dead-letters` ([contracts](contracts.md) I1).
- **I11** Before I1, the bucket and identity (R27 to R29): with the workers' keys, `head-bucket` answers and a
  `put-object` into another bucket is refused; `get-public-access-block`, `get-bucket-encryption` and
  `get-bucket-lifecycle-configuration` show R27's settings.

M3's integration runs: the cancel in [orchestrator](orchestrator.md) I16 and I16b, the workspace rules in
orchestrator I19.

## Stops

- An open check whose answer breaks a decision, for example a session that doesn't resume from its `.jsonl` alone (D3,
  D4).
- A contract change beyond an added optional field ([contracts](contracts.md) Stops).
- Anything that needs the database, the API or the router.
