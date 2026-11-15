# History

How the software factory was built, and what it replaced. The design is [DESIGN.md](DESIGN.md), what each part does
is in [specs/](specs/README.md), and a map of the built factory is [OVERVIEW.md](OVERVIEW.md); this page is the one
home for the history those leave out.

## The old pipeline

Until Nov 2 2026 runtime was a Plan → Implement → Review pipeline: the `srt` CLI and a Textual TUI over AMQP, one
queue per stage, the `srt-watcher` that started a container per message, and the `TaskEnvelope`, which carried every
earlier stage's result in each message. Nobody used it, and it was deleted with !64 after M1. Its code and its
`docs/ARCHITECTURE.md` are at commit `945bbc7` (`git show 945bbc7:<path>`). The design notes that came before the
factory (a Kubernetes operator, a Linear integration on the envelope, a long-running stream-json worker) went with
!59; they are at its parent, `36f6290` (`docs/K8S-OPERATOR.md`, `LINEAR-INTEGRATION.md`, `STREAM-JSON.md`).

- **Ported:** the stream parsing of `server/claude.py` (the worker, M1); the TUI's widgets and display helpers
  (`client/tui/`, M2); the stage prompts, as the first `software-change` templates (M3); the image build and CI.
- **Replaced:**
  - the `TaskEnvelope` by job specs and Postgres (DESIGN.md, "Messages and state");
  - the routing with verdicts and per-stage queues by the orchestrator, the router and the four RabbitMQ parts;
  - the acknowledgement at the end of a stage by the acknowledgement at the start, with heartbeats and leases;
  - the `report_result` MCP server by `--json-schema`;
  - the TUI's AMQP connection by HTTP and SSE;
  - the Compose mounts of `~/.claude/projects` and `shared_runner` by S3;
  - `/shibui-workflow:code-review` by Claude Code's built-in `/code-review`.

## The milestones

The design was written with Christian on Nov 1 2026. Until M3 each spec was implemented the way gamble's balance-sheet
work runs: the spec as the task prompt, one session implementing it alone, then a review loop with a fresh reviewer
each round. Since M3 the factory builds its own MRs; the MRs marked "factory" came from a `software-change` task.

| MR | Merged | What |
|---|---|---|
| !59 | Nov 1 | The design and its drawing |
| !60, !61 | Nov 1 | The specs' rules and the message contracts; the S3 bucket and the workers' identity |
| !62 | Nov 2 | M1: the worker and its dev tool (later replaced by `srt`) |
| !63 | Nov 2 | M1: the worker's image and its integration runs (worker I1 to I11) |
| !64 | Nov 2 | The old pipeline removed |
| !65, !66 | Nov 2 | M2's specs; M2's code: the store, the API, the orchestrator, the starter and the clients |
| !67 | Nov 2 | M2's integration runs; the orchestrator's consumers survive a broker outage |
| !68 | Nov 2 | The Compose project `factory`, its containers and volumes |
| !69 | Nov 3 | M3's spec: the router, the guards and the playbooks |
| !70, !71 | Nov 3 | M3's foundation (contracts, migration 0002, the playbooks, the worker's cancel); the router and the orchestrator |
| !72 | Nov 3 | factory: `srt session pull`'s exit codes 9 and 10, M3's acceptance run (playbooks I2) |
| !73 | Nov 3 | M3's integration runs on its image, and its specs finished |
| !74 | Nov 4 | factory: a job's own cost, not its session's running total (migration 0003, orchestrator D30) |
| !75 | Nov 4 | factory: plan resumes its session after a reply; the report reads the pipeline once |
| !76 | Nov 4 | A fix round fixes only what breaks something written down (playbooks D22) |
| !77 | Nov 4 | factory: the TUI's workers off closed panes, and the Nov 4 runs' follow-ups |
| !78 | Nov 4 | factory: the router reads the task's text once (orchestrator D31), and more follow-ups |
| !79 | Nov 4 | factory: a reply that only asks gets an answer; shape and plan without tokens; the TUI stops its work on quit |
| !83 | Nov 6 | Workers on a network of their own, with a broker account that can't touch the commands (contracts R5a, worker D25) |
| !88 | Nov 6 | M4's spec: the Linear adapter |
| !89, !90 | Nov 7 | factory: M4's code: a task's Linear issue (D13); the adapter's record and its Linear client |
| !91 | Nov 8 | M4's open checks O4 and O5, answered with live deliveries |
| !93, !94 | Nov 9 | factory: M4's code: the service, its webhook, the prompts and the sweep; the pass |
| !95 | Nov 9 | factory: a refused start ends the wait for a repo, and the adapter's cleanups |
| !98 | Nov 9 | M4's integration runs (linear I1 to I8) |
| !99 | Nov 9 | factory: a Stop from the Linear chat while a question waits; a released reply closes its session again (linear D21, D22) |
| !103 | Nov 10 | M5's spec: the factory on k8s beside Compose |
| !104, !105 | Nov 10 | factory: M5's token for the API and Postgres's password, on Compose and k8s alike; only the first Authorization header read |
| !107 | Nov 11 | factory: M5's starter, a k8s backend, with the rules both backends share in its loop |
| !108, !109 | Nov 11 | factory: M5's manifests, `k8s/Makefile`, the Secrets target and CI's deploy; the target's failing calls reported in full |
| !111 | Nov 11 | The deploy docs for the group's `K8S_CONFIG`: CI deploys every merge, the Secrets only after tp2's factory stops |
| !112, !113 | Nov 11 | factory: the first two `software-change` tasks on x500 (k8s I3, I4), two notes in RUNTIME.md, from the first deploy and from the first CI deploy that passed |
| !114 | Nov 11 | factory: k8s I10's task, a note in RUNTIME.md that the cluster keeps a pod's events only minutes |
| !115 | Nov 11 | M5's first deploy and integration runs (k8s I1 to I13), its open checks answered: M5 built |

## The specs, part by part

What was built when, by the day each spec recorded; a part's MR can have merged a day later (the table above). A
spec's status now is its row in [specs/README.md](specs/README.md).

- **[contracts](specs/contracts.md):** Nov 1 2026 (!60) and Nov 2 (!62, !65); D7 to D9 Nov 3 (!70); D10 Nov 4 (!77);
  D11, D12, R4a and R5a Nov 5 (!83).
- **[worker](specs/worker.md):** M1 Nov 2 2026; M3's part (D20 to D23, R30 to R32 and the entries marked "M3") Nov 3;
  D24 (`local_state/` in every clone, R9) and D25 Nov 5; D26 Nov 6; M5's worker as a Job (R24's k8s sentence, k8s R4)
  Nov 11 (!108).
- **[store](specs/store.md):** migration 0001 Nov 2 2026 (!66); 0002 Nov 3 (!70: D7, R17 to R20); 0003 Nov 4 (!74:
  D8); 0004 Nov 6 (R21); 0005 Nov 7 (R22); M5's password (D9, R23, A8) Nov 10 (!104).
- **[api](specs/api.md):** Nov 2 2026 (!66; I1 to I4 run with !67); M3's part (D14, D15, R23 and what is marked "M3")
  Nov 3 (!71); R20's and D2's additions Nov 5; M4's `linear_issue` and `source` `linear` (what is marked "M4", linear
  R40) Nov 6; the Linear adapter's port 8010 in R22 and I3 (linear R45), with the service, Nov 8 (!93); M5's token
  (D16, D17, R24, A9) Nov 10 (!104, !105); O1 answered for a vanished client host, R18's sentence on it and D18
  (proposed) Nov 11 (!115).
- **[orchestrator](specs/orchestrator.md):** M2's part Nov 2 2026; M3's (D12 on, R24 on, R7 to R10 and R19, and M3's
  parts of R1 (the playbooks, the env file, the workspace rules, the Linear keys, the router's timeout, the decisions
  due), R12 (a cancelled task's status repeated), R13 (a decision due cleared), R15 and R16 (the task's spec, the
  decision due) and R23 (`tini`, the env file, its variables)) Nov 3; D30, D31 and a job rendered with its decision's
  trigger (R33) Nov 4; R1's additions Nov 5, and the hand run that showed plan's resume after a reply (task 85a45370,
  under playbooks); the task's own issue in D16 and R36 (linear R42) Nov 6; M5's `DATABASE_URL` with Postgres's
  password Nov 10 (!104).
- **[starter](specs/starter.md):** Nov 2 2026 (!66; R11's Docker CLI, I1 to I4 and O1 with !67); D7 and R9a Nov 5; M5's
  k8s backend and the rules both backends share (D8, D9, R12 to R18, A6) Nov 11 (!107), and I5 on x500 (k8s I7) Nov 11;
  the Compose backend removed (R18, O1, I1 to I4 stubs; k8s D30) Nov 15 (GAM-294).
- **[clients](specs/clients.md):** M2 Nov 2 2026; M3's part (D9, D10, R12 and the entries marked "M3") Nov 3; the
  TUI's shutdown (D12) and the replay cut (R12, orchestrator D31) Nov 4; M4's line in `srt show` Nov 6; the TUI's
  detail pane as Markdown with rules (R5, D13) Nov 8; M5's token (D14, R13, A7) Nov 10 (!104), and I5 on x500 (k8s I2,
  I8) Nov 11.
- **[playbooks](specs/playbooks.md):** M3 Nov 3 2026; D18 to D27 Nov 4; D28 to D30 Nov 5; D31 to D34 Nov 6; D35 to
  D37 (the review loop's prose stop, test gaps) Nov 10. Plan's
  resume after a reply (D18) was shown in a hand run, task 85a45370 (Nov 5): plan a978cd19, started by Christian's
  reply 35d50143 (a change to plan 1), resumed plan 172e4f11's session 591cc86a and returned the whole plan revised in
  3 turns and $0.38 (its own cost), against plan 1's 41 turns and $1.36; the session's `total_cost_usd` went from
  $1.3605 to $1.7405, and implement 59ad1850 resumed the same session.
- **[linear](specs/linear.md):** agreed Nov 6 2026 (!88); R39 to R44 (a task's issue, D13) Nov 6 (!89); R24, R25,
  R27, R38 and R26's hold Nov 7 (!90); O4 and O5 answered Nov 8 (!91); R1 to R13, R15 to R23, R35 to R37 and R45 to
  R47 (the service, its webhook, the prompts and the sweep), with R26 for a prompt's own posts and reads, Nov 8 (!93);
  R28 to R32 and R34 (the pass), with R26 for its posts, Nov 9 (!94); R21's refused start (the wait for a repo ends)
  and the pass's and the prompts' cleanups Nov 9 (!95); the integration runs I1 to I8 passed Nov 9 (!98); D21 (a
  typed `/stop`, the Stop option) and D22 (a released reply closes its session again) Nov 9 (!99); M5's token (D23,
  R48, A11) Nov 10 (!104).
- **[k8s](specs/k8s.md):** agreed Nov 10 2026 (!103); the manifests, `k8s/Makefile`, the Secrets target and CI's deploy
  (R1 to R11, A1 to A8) Nov 11 (!108, !109); the Tailscale operator (R13) Nov 11, in gamble-infra (its !32); the first
  deploy (R14) and the integration runs I1 to I13 Nov 11, O1 to O8 answered (!115), and I9's two merges in quick
  succession, which were !114 and !115 themselves (!116); Compose removed, the factory on x500 only (D30, A2's direct
  checks) Nov 15 (GAM-294).

## What the specs measured and checked

The facts that the items of six specs rest on, which left those specs with GAM-283: measurements, costs, probe results
and what was found. Each entry names the item it backs, which still holds its rule; the integration runs' own results
are in the next section.

### contracts

- **contracts D12** (!83, Nov 5 2026): found in that change's review and shown on a real broker: a forged `TaskStatus`
  reached a watcher through an exchange that the workers' account declared under its status queue's name and bound
  into `factory.events`.

### worker

- **worker D9** (M1, Nov 2 2026): a partial clone of gamble2sql took 3.5 seconds, and a `uv sync` without a cache 4.6
  seconds; the four repos' environments would have added about 1.3 GB to the image.
- **worker D24** (Nov 5 and 13 2026): every target repo's `.gitignore` lists `local_state`, checked on each master: on
  Nov 5 runtime line 14, gamble line 19, gamble2sql line 25 and shibuihq line 30; on Nov 13 gamble-infra line 6,
  shibui-workflow line 3, steve-screener line 9 and caddy-jsonrpc-matcher line 3.
- **worker D25** (Nov 5 2026): from a job's container, port 22 of the tailnet's servers answered, and no peer runs
  Tailscale SSH, so keys are still needed.
- **worker D26** (Nov 6 2026): why `shibui-workflow` left the image. No playbook used it: its only mention in
  `playbooks/` was review's guard against its `code-review` (playbooks D33). Every job loaded its skill list, among
  them `submit`, whose description tells a session to run it after any change, and one review ran
  `shibui-workflow:code-review` instead of Claude Code's built-in `code-review` (playbooks D10, O2). Its skills assume
  the host's checkout, worktrees, the claude.ai Shibui connector and `~/.config/shibui`. And it was the only private
  code the image was known to hold, the reason the docs gave for keeping branch images on the LAN-only registry.
- **worker D27** (Nov 11 2026): in task 968b6cf0 (M5's manifests, $42.64), implement built more than k8s R9 asked,
  four fix rounds patched one module up to 373 lines until review's limit, and the follow-up task dd22a45e deleted the
  mechanism.
- **worker D28** (Nov 13 2026): a `uv sync` without a cache, on tp2, on x500's line: gamble 8.0 s and 710 MB,
  steve-screener 4.5 s, gamble2sql 2.6 s, runtime 2.3 s, shibuihq 1.6 s.
- **worker D29** (Nov 13 2026): adding gamble-infra and shibui-workflow (!122) touched nine files, since the list stood
  in code, the Dockerfile, tests, specs and docs.
- **worker D30** (GAM-268, Nov 13 2026): M5's manifests task needed gamble2sql's removed k8s files pasted into its
  text. A push from a context clone fails at its push URL in 5 ms, exit 128. gamble's master has
  `.claude/commands/clenaup.md`, which `--add-dir` would load. The cost, measured from the job's container, three runs
  each: gamble-infra's three context repos add 8.3 to 8.5 seconds with partial clones and 5.6 to 5.9 seconds with full
  ones; gamble, the largest, takes 3.8 to 4.0 seconds partial (34 MB) and 2.7 to 3.0 seconds full (36 MB).
- **worker D31** (GAM-270, Nov 13 and 14 2026): on Nov 13 a gamble2sql task had to hand a live-data check of a new SQL
  pattern to Christian, since no job could query Shibui Finance. Checked on Nov 14 on x500 (Claude Code 2.1.316, a
  gamble2sql job in `default` mode): the server connects, and its tools work only with the allow rule
  `mcp__shibui-finance`. Without it, in the control job 988c7935 (task 6cdf657d), every call was refused, once per
  call, with Claude Code's own refusal in a headless job for any tool without an allow rule, which names an MCP tool
  by its full name: `Claude requested permissions to use mcp__<server>__<tool>, but you haven't granted it yet.`
  (playbooks D30's probe table records the same refusal for the Write tool without an `Edit(...)` rule). Of Shibui
  Finance's tools only `stock_data_query` takes a `user_prompt`, a required string (gamble2sql's
  `src/gamble2sql/tools/query.py:43` at 51fd9c2); the others have none (`get_database_schema` and
  `load_screening_workflow` were called with `{}`). The allowed job passed a `user_prompt` starting with `factory ` to
  `stock_data_query`, and the query succeeded.
- **worker D32** (GAM-273, Nov 13 and 14 2026): on Nov 13 an implement job ran `git remote -v` in a context clone, the
  GitHub token landed in its session transcript, and the worker uploaded that transcript unredacted (D33). Checked by
  Christian on Nov 14 in the image `runtime:0b924328` (git 2.43.0, `/bin/sh` is dash): clone, fetch, `ls-remote` and
  `push --dry-run` against GitLab and GitHub, the `git@github.com:` form included, with no token in the config, in `git
  remote -v` or in any output. Without the tokens in the environment a private GitLab repo fails at once (exit 128, no
  prompt).
- **worker D33** (GAM-273, Nov 14 2026): a redacted transcript resumes (`claude -p --resume`), checked by Christian.
- **worker R9** (M3, Nov 3 2026): a blob-less clone fetches older file versions from the remote when a diff needs them,
  and that fetch fails once the credentials are gone (`runs/m3/partial-clone-check/`).
- **worker R10** (M1, Nov 2 2026): Claude Code 2.1.316 loads a `CLAUDE.md`, `CLAUDE.local.md`, `.claude/CLAUDE.md` or a
  file under `.claude/rules/` from any directory above the repo.
- **worker R14** (M1, Nov 2 2026, checked on 2.1.316 in the MR's review): with `--effort low` alone the requests
  carried `max`, the image's settings' `CLAUDE_CODE_EFFORT_LEVEL`.
- **worker R16** (M1, Nov 2 2026): Sonnet 5.5's `thinking_delta`s in `-p` are empty too, checked in the MR's review.
- **worker O1 to O8** (M1, Nov 2 2026, answered by the integration runs on Claude Code 2.1.316 with Haiku):
  - O1 (I5): a schema the model can't satisfy ends with subtype `success` without `structured_output`, not
    `error_max_structured_output_retries`, and the result's text says why.
  - O2 (I2): a session resumes in a fresh container from its downloaded `.jsonl`; the `.jsonl` alone is enough.
  - O3 (I3, I3b): `--session-id` works with `--fork-session`: the copy carries the given ID and the source stays
    unchanged; a fork without one takes the init event's.
  - O4 (I6, I6b): `/code-review <effort> <commit>` reviews that commit itself (`git show <commit>`), not the commits
    after it, in a forked subagent that calls `StructuredOutput` itself, so the main session gets no findings.
  - O5 (I4a, I4c): SIGINT ends the turn, while the model streams and while a tool runs (the tool aborted): a `result`
    event with `error_during_execution`, and Claude Code exits 0 within a second; SIGTERM and SIGKILL are the fallback.
  - O6 (I4b, I4d): a session stopped so resumes in a later job, the interrupted turn included.
  - O7 (I8, I9): `--settings '{"disableAllHooks": true}'` keeps a repo's hooks from running while its CLAUDE.md still
    loads.
  - O8 (I8): `--strict-mcp-config` keeps a repo's `.mcp.json` out, even with `enableAllProjectMcpServers` in the repo's
    settings.
  - I4: Claude Code 2.1.316 blocks a standalone `sleep 90` itself.
- **worker O9** (GAM-268, Nov 13 2026, I12): Claude Code 2.1.316 takes `additionalDirectories` and `Edit` deny rules
  from the flag settings, keeps the rest of that JSON, loads nothing of those directories, and lets the job read there
  but not edit, in `acceptEdits` and `default`: the directories and the rules apply, hooks stay off, nothing of the
  directories loads, Read there is allowed in both modes, and Write and Edit there are refused in both, so the `Edit`
  rule covers Write.

### store

- **store D8** (Nov 4 2026, !74): what migration 0003 does, as D8 said it; its comments hold the same. It adds the
  column, then computes the jobs and the tasks recorded so far again: each job's total from its `cost_usd`, or for a
  job started twice, whose `cost_usd` holds both runs' totals added, from its attempt's applied `finished` and
  `failed` messages in `received`, by arrival (the first with a cost); each job's base by orchestrator R18 from those
  totals alone, so no step reads an own cost already computed; each job's own cost, its total less its base, at least
  0, and for a job started twice the sum of each run's against the same base; each task's cost, its jobs' own costs
  and its router calls'. A job without a total keeps its cost. The worker and the messages didn't change; `finished`'s
  cost became optional afterwards (contracts D10). Data the rule doesn't cover stops it with an error that names the
  job, so nothing is applied: a job started twice without a final message in `received`, a job with more than one
  final message of its attempt and no second one recorded (a third `started`, orchestrator D11), and a job with a
  total whose session its spec doesn't explain: one the orchestrator's `SessionSpec` refuses (a mode it doesn't know;
  `new` without its own ID or with a source; a resume or fork without a source; a resume writing another session than
  its source; a fork writing its source), a reported session other than the one it writes to, and, with a message of
  its own, a session ID in a form 0003's cast to a UUID or `SessionSpec` can't read (both read 32 hex digits, or
  8-4-4-4-12 with or without braces, in either case). So no job passes 0003 that the orchestrator can't read. A job
  without a total is never a base and keeps its cost, so its sessions aren't checked: they can't stop the factory's
  start. Of the job a retried fork names (`resumes_job_id`), only the session it reported is read, which is the one the
  fork continued (playbooks R9), whatever the session it writes to.

### api

- **api O1** (M2, Nov 2 2026, I4; M5, Nov 11 2026, k8s O2): FastAPI's SSE response notices a client whose connection
  closes, sooner than the next keep-alive comment, and its binding goes; a client host that vanishes without closing
  its connection isn't noticed by the next comment.

### orchestrator

- **orchestrator D20** (M3, Nov 3 2026): the shared file comes from Christian's split of `WORKSPACE.md` (GAM-202
  point 5; shibuihq `76fdfba`). A session in a repo below the workspace drops an `@` import from outside the repo when
  it runs headless, checked on Claude Code 2.1.317; worker D21 inlines the file for that reason.
- **orchestrator D30** (Nov 4 2026, !74): found in playbooks I2 (task 8f5d10db), whose recorded jobs' costs were their
  sessions' running totals. I2's jobs, each total as its `finished` reported it (the implement and fix jobs all write
  plan 2's session), and each job's own cost by orchestrator R18; orchestrator A2 and store A5 check against this
  table:

  | Job | Resumes | Recorded | Base (whose total) | Own |
  |---|---|---|---|---|
  | shape 1 | (new) | 0.7318 | 0 | 0.7318 |
  | shape 2 | shape 1 | 0.8501 | 0.7318 (shape 1) | 0.1183 |
  | plan 1 | (new) | 2.3434 | 0 | 2.3434 |
  | plan 2 | (new) | 1.7617 | 0 | 1.7617 |
  | implement 1 | plan 2 | 5.0912 | 1.7617 (plan 2) | 3.3295 |
  | implement 2 | plan 2 | 5.6412 | 5.0912 (implement 1) | 0.5499 |
  | review 1 | (new) | 0.7939 | 0 | 0.7939 |
  | fix 1 | implement 2 | 8.8693 | 5.6412 (implement 2) | 3.2281 |
  | review 2 | (new) | 0.5640 | 0 | 0.5640 |
  | fix 2 | fix 1 | 9.8089 | 8.8693 (fix 1) | 0.9396 |
  | report | (new) | 0.0126 | 0 | 0.0126 |
  | **all** | | **36.4682** | | **14.3730** |

  Implement 2, which resumes "plan 2's session", restored a transcript that held implement 1 as well, so its base is
  implement 1's total. The undercount after a killed run was found in task 80ce1032 (!74), where a background
  command's notice started another turn after the result; why Claude Code leaves a killed run's total out was not
  checked. No job of the record had been started twice.
- **orchestrator D31** (Nov 4 2026, !75): task 9605a937's largest input, 91,322 characters against the cap of 100,000,
  held its 13,738-character prompt whole and the 18,072-character spec shape wrote from it.
- **orchestrator D32** (GAM-264, Nov 10 and 13 2026): task 1da9f90d reached its review limit on Nov 10 with one
  finding open, and only a playbook override on the host could go on.
- **orchestrator O1 to O3** (M3, Nov 3 2026, answered by I11 to I20):
  - O1 (I11, I13): Haiku 5.5 takes `--effort low` and the effort in `--settings`, on the host and in the image.
  - O2 (I11): `--tools ""` with `--json-schema` keeps `StructuredOutput`, and `--no-session-persistence` gives
    `structured_output` and leaves nothing under `~/.claude/projects/`.
  - O3 (I11 to I20, playbooks I2): a call with its input near the cap takes 3.6 to 11.0 s, against R32's 60 seconds
    and D13's bound.

### clients

- **clients O1** (M2, Nov 2 2026, I1; also contracts O1): one event per delta isn't too chatty with two clients on a
  long run: no client missed an event or lagged more than a second behind the worker's `sent_at`, and the API stayed
  below 20 % of a core.

## The integration runs' records

Each milestone's MR description says what its integration runs did and showed; the specs keep what each run must show.
On Christian's host, the run books, their scripts and the job templates are in `local_state/factory-design/runs/`. The
earlier milestones' raw run logs and the review rounds' transcripts were deleted on Nov 4 2026; a job's own record
stays in S3 until the bucket expires it.

- **M1 (!63, Nov 2 2026):** worker I1 to I11, by hand, with Haiku on Claude Code 2.1.316, in Compose (the
  `factory-worker` container); `runs/m1/`.
- **M2 (!67, Nov 2 2026):** orchestrator I1 to I10b, store I1, api I1, I2 and I4, clients I1 to I3 and the starter's I1
  to I4 (below), with Haiku, in Compose; `runs/m2/`.
- **M3 (!73, Nov 3 2026):** orchestrator I11 to I20 (O1 to O3 answered there), in Compose on M3's image with the test
  playbooks on Haiku, recorded at the time with their evidence; the worker's cancel and workspace rules in them
  (orchestrator I16, I16b and I19), store I3 and clients I4; `runs/m3/` (`RUNS.md`), with M3's spec checks:
  `router-check/`, `partial-clone-check/`, `code-review-check/`.
- **A job's own cost (!74, Nov 4 2026):** store I2, and I4 with migration 0003 on the factory's own database, after a
  `pg_dump` of it; orchestrator I21, by hand on the host; `runs/own-cost/`.
- **The workers' broker account (!83, Nov 5 2026):** contracts I2, by hand on a real RabbitMQ 4.4, recorded in the MR's
  description. Every refusal I2 names held. A forged status through an exchange of the account's own does arrive,
  without `admin`'s `user_id` (contracts D12), and a genuine one replayed by dead-lettering arrives with it. Over AMQP
  1.0 nothing reached `factory.commands` or a jobs queue, and the broker refused `user_id` and the reads.
- **The first task outside runtime (task 85a45370, Nov 5 2026):** gamble2sql's "Remove the k8s deployment", which
  showed plan's resume after a reply (playbooks D18); `runs/cross-repo/`.
- **M4 (!98, Nov 9 2026):** linear I1 to I8, on the test issues GAM-235 to GAM-237; GAM-237's two tasks merged as !96
  and !97; `runs/m4/`.
- **M5 (!115, Nov 11 2026):** k8s I1 to I13 on x500, on the test issues GAM-255 and GAM-257; the tasks of k8s I3 and I4
  merged as !112 and !113; and !116, I9's two quick merges, !114 and !115. M5's RUNS.md, with its templates and logs,
  is in `local_state/factory-design/m5/`.
- **The context repos (GAM-268, Nov 13 2026):** worker I12, recorded in its MR's description, in two parts, both on
  2.1.316: the loading in the implementing job's container, without an API call (the job's Bash has no OAuth token,
  since Claude Code keeps `CLAUDE_CODE_OAUTH_TOKEN` out of its tools' environment); the tool calls by Christian in the
  deployed image (7c2e40dd), with the MR's flag settings for two context dirs (gamble and runtime beside gamble2sql),
  the files checked on disk afterwards.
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
  - So the `Edit` rule covers Write, and worker D30's deny rules need no `Write(…)` rule.

The starter's integration runs on Compose, which left [specs/starter.md](specs/starter.md) with Compose (GAM-294; k8s
I7 ran them again on x500), as they stood; they ran with !67, with Haiku:

- **I1** Five tasks at once: never more than three workers (`docker ps` every 2 seconds), and all five `done`.
- **I2** (O1) The starter stopped while a worker runs: the worker goes on and its job finishes; started again, the
  starter counts it; after it exits, no container is left behind. O1, answered: a worker keeps running when the
  starter's container stops, and Compose's `run --rm` removes its container when it exits (Docker's `AutoRemove`).
- **I3** The deadline: with `FACTORY_STARTER_DEADLINE_S=60` and a job that runs about 120 seconds, the container is
  stopped at about 60 seconds, the job is lost after its lease, and its task fails.
- **I4** A worker that fails its configuration check (`FACTORY_COMPOSE_FILE` names an uncommitted copy of the compose
  file whose `factory-worker` sets a `FACTORY_S3_BUCKET` that doesn't exist): one container, exit 3, then 60 seconds
  without a launch, and the job still in the queue.

## What the first factory runs taught (Nov 3 to 5 2026)

| Found | Fixed |
|---|---|
| A resumed job's cost was its session's running total: tasks looked 2.5 times as expensive and reached the $100 cap early | a job's own cost (!74) |
| A reply to plan's question started plan from scratch | plan resumes on a reply (!75) |
| Jobs wrote their own loops to wait for the pipeline; one never matched and ran for 10 minutes | no waiting; the report reads the pipeline once (!75) |
| The review loop didn't converge: 47 of 50 findings sorted `fix` | fix only what breaks something written down (!76) |
| The router's input reached 96,000 of its 100,000 characters, the task's text in it twice | the text once (!78) |
| By the rules, a reply that only asked a question reran the job; the router answered on its own judgment instead | an answer by rule, the gate kept (!79) |
| A job's container reaches the API, the factory's Postgres and RabbitMQ's admin user | a network and a broker account of its own (!83, contracts R5a, worker D25) |
| shape and plan had no Grep or Glob, though their prompts said so: Claude Code offers those two only when `--allowedTools` names them | named in their tools (!81, playbooks D28) |
| shape's and plan's Bash refused `git grep` | allowed (!81, playbooks D28); `git grep -O<cmd>` runs a program, which Christian accepted, with no deny entry |
| plan's prompt never named the MR's branch, so a plan made one up | shape's and plan's prompts name it (!81, playbooks D29) |
| `local_state/`, where implement and fix put scratch files, didn't exist in a job's clone | the worker creates it in every clone (!81, worker D24) |
| report's note didn't post once it was long: Claude Code refuses a Bash command it can't parse, and the note was inside the command | the note written to a file in `local_state/` and posted from stdin, in this MR (playbooks D30) |

Real costs per `software-change` task, after !74: $13 to $41, and $5.64 for task 85a45370 (7 jobs; 11 router
decisions at $0.0566 in all), the cheapest `software-change` task so far. The router: under a cent per decision.
