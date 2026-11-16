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
  D11, D12, R4a and R5a Nov 5 (!83); D14 (a final message's own cost) Nov 16 (GAM-292).
- **[worker](specs/worker.md):** M1 Nov 2 2026; M3's part (D20 to D23, R30 to R32 and the entries marked "M3") Nov 3;
  D24 (`local_state/` in every clone, R9) and D25 Nov 5; D26 Nov 6; M5's worker as a Job (R24's k8s sentence, k8s R4)
  Nov 11 (!108); R19's own cost from the stream Nov 16 (GAM-292); R23's bash login shell Nov 16 (GAM-296).
- **[store](specs/store.md):** migration 0001 Nov 2 2026 (!66); 0002 Nov 3 (!70: D7, R17 to R20); 0003 Nov 4 (!74:
  D8); 0004 Nov 6 (R21); 0005 Nov 7 (R22); M5's password (D9, R23, A8) Nov 10 (!104); the backends' bases, R25 to
  R27 (D11 to D13), and 0003's tests removed by R3a (D14, A5) Nov 15 (GAM-287); 0007 (R28, A10: the Linear record's
  `sending` dropped) Nov 16 (GAM-291); 0008 (D15, R29, A11: one typed trigger, the second runs' columns dropped; D6
  removed) Nov 16 (GAM-292).
- **[api](specs/api.md):** Nov 2 2026 (!66; I1 to I4 run with !67); M3's part (D14, D15, R23 and what is marked "M3")
  Nov 3 (!71); R20's and D2's additions Nov 5; M4's `linear_issue` and `source` `linear` (what is marked "M4", linear
  R40) Nov 6; the Linear adapter's port 8010 in R22 and I3 (linear R45), with the service, Nov 8 (!93); M5's token
  (D16, D17, R24, A9) Nov 10 (!104, !105); O1 answered for a vanished client host, R18's sentence on it and D18
  (proposed) Nov 11 (!115); R8's read-only snapshot (store R27) Nov 15 (GAM-287); the writes repeated with a
  client-chosen `request_id` (D19, R25, A10) Nov 16 (GAM-291); no second run in R9's and R10's checks and R8's job
  view Nov 16 (GAM-292).
- **[orchestrator](specs/orchestrator.md):** M2's part Nov 2 2026; M3's (D12 on, R24 on, R7 to R10 and R19, and M3's
  parts of R1 (the playbooks, the env file, the workspace rules, the Linear keys, the router's timeout, the decisions
  due), R12 (a cancelled task's status repeated), R13 (a decision due cleared), R15 and R16 (the task's spec, the
  decision due) and R23 (`tini`, the env file, its variables)) Nov 3; D30, D31 and a job rendered with its decision's
  trigger (R33) Nov 4; R1's additions Nov 5, and the hand run that showed plan's resume after a reply (task 85a45370,
  under playbooks); the task's own issue in D16 and R36 (linear R42) Nov 6; M5's `DATABASE_URL` with Postgres's
  password Nov 10 (!104); GAM-292 Nov 16: one typed trigger (R30), one attempt function (R31 to R33), a job's own cost
  from its stream (D30, R18; D30's base and R17's second run removed), no second-run tracking (R13 to R17, R19b
  removed), a message's decision taken as R38 takes every decision due (D13, R30, R38), R33.5 without the trigger.
- **[starter](specs/starter.md):** Nov 2 2026 (!66; R11's Docker CLI, I1 to I4 and O1 with !67); D7 and R9a Nov 5; M5's
  k8s backend and the rules both backends share (D8, D9, R12 to R18, A6) Nov 11 (!107), and I5 on x500 (k8s I7) Nov 11;
  the Compose backend removed (R18, O1, I1 to I4 stubs; k8s D30) Nov 15 (GAM-294).
- **[clients](specs/clients.md):** M2 Nov 2 2026; M3's part (D9, D10, R12 and the entries marked "M3") Nov 3; the
  TUI's shutdown (D12) and the replay cut (R12, orchestrator D31) Nov 4; M4's line in `srt show` Nov 6; the TUI's
  detail pane as Markdown with rules (R5, D13) Nov 8; M5's token (D14, R13, A7) Nov 10 (!104), and I5 on x500 (k8s I2,
  I8) Nov 11; `srt replay` through the orchestrator's attempt (R12) and `srt show`'s second worker (R2) Nov 16
  (GAM-292); one stream loop for both clients (R2, R6), the detail pane's Markdown through a subclass of Rich's (D13),
  Textual's own quit (D12), `srt tui` inside `run` and `srt replay`'s partial line (R12) Nov 16 (GAM-293).
- **[playbooks](specs/playbooks.md):** M3 Nov 3 2026; D18 to D27 Nov 4; D28 to D30 Nov 5; D31 to D34 Nov 6; D35 to
  D37 (the review loop's prose stop, test gaps) Nov 10; D45 to D51 (GAM-290: the code nothing used, one home per
  rule and the tests by property, the workspace file's rules, drafts by title on both forges, the final checks in the
  foreground, review's narrow deny list and the approved plan in its prompt; the prose's rules in order, the evidence
  of D1 to D44 moved here) Nov 16; D18 rewritten (plan resumes its own newest session on every decision; R3's and
  R5's `on`, R9's mapping removed) Nov 16 (GAM-292). Plan's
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
  R48, A11) Nov 10 (!104); the record on the store's bases (store R25, R26) Nov 15 (GAM-287); D25 (the writes to the
  API repeated with their ID: R10, R16's own cancel, R21, R48, the record's `sending` and the "may not have gone
  through" note removed), D26 (a prompt set aside after three bugs, R8) and the review's cleanups (`for_now.py`, `prompt_rows.py`, the typed posts, no test hooks, exit 1 when
  the worker ends by itself, a stop's cancel refused with another 4xx) Nov 16 (GAM-291).
- **[k8s](specs/k8s.md):** agreed Nov 10 2026 (!103); the manifests, `k8s/Makefile`, the Secrets target and CI's deploy
  (R1 to R11, A1 to A8) Nov 11 (!108, !109); the Tailscale operator (R13) Nov 11, in gamble-infra (its !32); the first
  deploy (R14) and the integration runs I1 to I13 Nov 11, O1 to O8 answered (!115), and I9's two merges in quick
  succession, which were !114 and !115 themselves (!116); Compose removed, the factory on x500 only (D30, A2's direct
  checks) Nov 15 (GAM-294).

## What the specs measured and checked

The facts that the items of the specs, and RUNTIME.md's steps, rest on, which left them with GAM-283 and GAM-284,
and playbooks.md's with GAM-290: measurements, costs, probe results and what was found. Each entry names the item it backs, which still holds its
rule; the integration runs' own results are in the next section.

### contracts

- **contracts D12** (!83, Nov 5 2026): found in that change's review and shown on a real broker: a forged `TaskStatus`
  reached a watcher through an exchange that the workers' account declared under its status queue's name and bound
  into `factory.events`.

### worker

- **worker D9** (M1, Nov 2 2026): a partial clone of gamble2sql took 3.5 seconds, and a `uv sync` without a cache 4.6
  seconds; the four repos' environments would have added about 1.3 GB to the image.
- **worker D9** (GAM-288, Nov 15 2026): full against partial clones of the eight targets, measured in the implement
  job's container on x500: three runs of each kind per repo, the kinds alternating; each run timed as `git clone
  --no-checkout <url>` (with `--filter=blob:none` for a partial clone) plus `git checkout --detach origin/master`, and
  `.git`'s size taken after the checkout. A full clone was as fast as a partial one or faster for every target, since
  a partial clone's checkout fetches the blobs in a second round:

  | Repo | Full, median (min–max) | Partial, median (min–max) | Full `.git` | Partial `.git` |
  |---|---|---|---|---|
  | shibuihq | 1.0 s (0.9–1.1) | 1.5 s (1.5–1.6) | 4.0 MB | 3.3 MB |
  | gamble | 2.9 s (2.7–3.0) | 4.0 s (4.0–4.0) | 8.0 MB | 4.0 MB |
  | gamble2sql | 2.6 s (2.6–2.6) | 3.9 s (3.7–3.9) | 8.9 MB | 4.5 MB |
  | runtime | 2.3 s (2.2–2.3) | 3.4 s (3.4–3.7) | 3.2 MB | 1.4 MB |
  | gamble-infra | 1.7 s (1.6–1.9) | 2.7 s (2.6–2.7) | 0.3 MB | 0.3 MB |
  | shibui-workflow | 0.8 s (0.8–0.9) | 1.3 s (1.3–1.5) | 0.5 MB | 0.4 MB |
  | steve-screener | 0.8 s (0.8–1.0) | 1.3 s (1.3–1.4) | 0.4 MB | 0.3 MB |
  | caddy-jsonrpc-matcher | 0.6 s (0.6–0.8) | 1.0 s (1.0–1.0) | 0.2 MB | 0.2 MB |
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
- **store A5** (Nov 4 2026, !74; removed Nov 15 2026 by store R3a): what 0003's tests checked. Its text: the column
  first; then the refusals, each naming the job; the totals, from `received` for a job started twice, and the
  sessions' refusal for the jobs with one; the bases by orchestrator R18, reading the totals alone; the own costs,
  clamped at 0; the tasks' costs, with their router calls'; no deletion, and no transaction of its own. On Postgres,
  as part of I2, 0003 ran on rows as 0002 left them: playbooks I2's jobs (orchestrator D30) got its table's own costs,
  each case of orchestrator R17 and R18 its numbers, each refusal its error (each kind of session 0003 refuses, the
  forms its cast and `SessionSpec` read alike), and jobs without a total kept their empty costs whatever their
  sessions.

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
- **orchestrator D30** (Nov 15 2026, GAM-292): the own cost from the stream. I21 (Nov 4) and the check of Nov 15, over
  252 of x500's `stream.jsonl` artifacts and the cases checked by hand, showed each run's `result` events'
  `model_usage_since_last_result` `costUSD` to be the run's own cost; a run with two `result` events (a background
  command that ended after the turn, session bcb84eaa) reported $0.00054662 and $0.00058532 since the last one, which
  add up to its second event's `total_cost_usd`, $0.00113194, while that event's `modelUsage` is cumulative. The
  worker's tests take both events as fixtures (worker A3).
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

### starter

- **starter D2** (M2, Nov 2 2026): a normal setup takes about 22 seconds.

### clients

- **clients O1** (M2, Nov 2 2026, I1; also contracts O1): one event per delta isn't too chatty with two clients on a
  long run: no client missed an event or lagged more than a second behind the worker's `sent_at`, and the API stayed
  below 20 % of a core.

### linear

- **linear D20** (Nov 6 2026): the factory stayed up while Funnel was gone: `tailscaled` was `disabled` on tp2, so
  after the reboot of Nov 6 2026 12:26 the factory came back and Funnel didn't, and a sweep at start alone wouldn't
  have noticed. The spike left six sessions on GAM-223, whose prompts are older than the adapter's first start.
- **linear D22** (Nov 9 2026, I7): a reply written during a job at 12:07:37 UTC was held by Linear (O5), stored by the
  sweep and answered with D5's note at 12:08:02; the cancel came at 12:12:52, and "Stopped." went out at 12:12:55.96.
  That `response` released the reply: its `prompted` delivery came at 12:12:57.0, "stored already" by R6's key, so
  nothing answered it, and the session was `pending` from 12:12:56 on, "thinking" for a task that had ended.
  `agentSession(id) { status }`, read with the app's token, gave `pending` for the stuck session, while Linear's
  retries of a delivery were seen leaving a session `awaitingInput` and `complete`.
- **linear D24** (Nov 10 2026): a follow-up written as a reply became a new task with its own MR: 9 jobs and $8.62,
  where a fix and a review on the open MR would have done.
- **linear R43** (Nov 6 2026): the line `Closes <the issue>` at the end of a pull request's description closed the
  issue at its merge on GitHub (PR #140); GitLab's MRs have always closed theirs.
- **linear R47** (Nov 9 2026; RUNTIME.md, "The Linear adapter's setup"): saving the app's webhook form gave the webhook
  a new signing secret, and Linear didn't retry a delivery refused with 401: none came 6 hours later.
- **linear O1 to O5** (M4): O1, O2 and part of O3 and O4 answered on Nov 6 2026, by hand with `.env.linear`, on the
  test issue GAM-223; the rest of O4, and O5, on Nov 8 2026, with live deliveries: the spike's `listener.py` behind a
  temporary Funnel (`sudo tailscale funnel --bg --set-path /hooks http://127.0.0.1:8790`), session `510a1a69` on
  GAM-223 (recorded on the host, FINDINGS.md's last section).
  - O1: a second `agentActivityCreate` or `commentCreate` with one `id` answers HTTP 200 with the GraphQL error
    `conflict on insert of AgentActivity` or `conflict on insert of Comment`, type `invalid input`, code
    `INPUT_ERROR`, and creates nothing; R25's derived ID is taken. A second `addedExternalUrls` with one URL leaves one
    link.
  - O2: the client-credentials token reads root `agentActivities` with R35's filter. It found all 18 prompts the
    spike's deliveries hold, with the same IDs, the same `user.id` as their `userId`, the same bodies, and the stop
    with its `signal`. Only one app has sessions in the workspace, so R35 keeps its filter on `appUser`.
  - O3, in part: an activity on a `complete` session is taken, a `thought` moves it to `active`, and a `response`
    closes it again, so R28's silence after a task's end is needed (D17). What is left of O3 is by hand from an
    interactive session on the host, or seen in the integration runs.
  - O4: `issueUpdate` by the app moved GAM-223 to In Progress and back, although the app's user is in no team (Nov 6
    2026). A mention (Nov 8 2026): only a mention picked from the editor's list opens a session; typed text "@Factory"
    stays plain text. Its `created` arrived 2.6 seconds after the comment and carries an `agentActivity` of type
    `prompt`, its `sourceCommentId` the comment, its body the comment's text starting with the app's label, `@factory
    O4 test: read this comment and say what it asks`; the activity's `userId` and the session's `creatorId` are the
    mentioner's. So R23 leaves the leading `@factory` out of the request.
  - O5 (Nov 8 2026): Linear holds a prompt written while the session is `active`: `agentActivities` shows it within
    seconds, `queued` `true` and `sentAt` empty, and no delivery comes. Neither two minutes nor an `elicitation` (the
    session `awaitingInput`) released it; a `response` did, within 3 seconds: `sentAt` set, then `prompted` with the
    same activity ID and its original `createdAt`, and the session back to `pending` until the next `response`. So the
    spike's held "and add a test" (delivered 8.4 seconds after it was written, against 0.75 to 1.65 for every other
    prompt) was released by the `response` 7 seconds later.
- **linear, the spike** (Nov 5 2026), without a requirement behind it: whether buttons need a reload only in a session
  already open in the browser, or every time (they showed only after a reload). A question's text still names
  `/approve` and `/reject`, which work typed.

### k8s

- **k8s, the cluster as found** (Nov 9 2026, read-only, `kubectl --context microk8s`, `ssh x500`; D1, D8, D13, D17, R2,
  R5): the facts the requirements rest on, which a job can't look up. gamble-infra's `X500.md` is x500's runbook (its
  notes on gamble2sql's k8s deployment predate that deployment's removal on Nov 5 2026).
  - microk8s v1.36.2 with containerd 2.2.3 in three LXD VMs on x500 (AMD 5700G, 8 cores and 16 threads, 64 GB):
    `master`, `worker1`, `worker2`, each 4 vCPUs, 6 GiB (about 5.95 GB allocatable) and a 78 GiB disk, none tainted. In
    use: master 1.2 GB (most system pods), the workers about 0.5 GB each; CPU near idle.
  - **The network plugin is flannel** (`args/cni-network/flannel.conflist`, the service `microk8s.daemon-flanneld`
    active, the `ha-cluster` add-on disabled). Flannel enforces no NetworkPolicy: the API server stores one, and
    nothing applies it.
  - **Authorization allows everything:** the `rbac` add-on is disabled and the API server runs with
    `--authorization-mode=AlwaysAllow`, so any authenticated request may do anything, a pod's ServiceAccount token
    included, and every pod of the add-ons holds such a token. A request without credentials gets 401 (checked from
    x500's host on `/version` and on a list of Secrets). The kubelets run with `--anonymous-auth=false` and
    `--read-only-port=0`; the datastore's port on master, 12379, gave no answer without a client certificate.
  - Storage: one StorageClass, `microk8s-hostpath` (default, `WaitForFirstConsumer`, no expansion). A volume is a
    directory on the node where its pod first ran, and stays there.
  - Running: only infrastructure. The ingress (ingress-nginx v1.5.1, class `public`, without its admission webhook) on
    MetalLB's one LAN address, 192.168.178.232; cert-manager; external-dns; the dashboard (login by token, no skip);
    metrics-server; CoreDNS; Helm 3 (an add-on); and the registry `registry.matheplus.ninja` (namespace
    `container-registry`, Service `registry:5000`, on worker1, no authentication: anyone on the LAN, or in the cluster,
    can push and delete). No KEDA, no Tailscale operator.
  - CI pushes `stock2market/runtime:<commit>` of every branch and of master to that registry, 30 to 40 a day, and pulls
    its own builder image from it by tag (`discoemail/disco-builder:0.0.13`). x500's weekly cleanup keeps each repo's
    20 newest tags and every tag a cluster pod or workload names as `<repo>:<tag>`, and deletes every other manifest by
    digest; an image named by digest alone counts as unused.
  - Also on x500: the GitLab runner (Docker executor, 5 jobs at once), gamble's dev stack in Docker (its Postgres
    published on `0.0.0.0:15439`), Tailscale on the host. The VMs reach the LAN on `br0` and the internet through
    x500's NAT.
- **k8s D7** (Nov 9 2026): a worker's memory, measured on GAM-239's task, every 2 seconds: peaks of 654 MiB
  (implement, with `make check`), 541 (fix), 402 (review), 243 (report), and about 1.3 cores; every target repo's
  pytest runs in one process today.
- **k8s D9** (Nov 11 2026): `K8S_CONFIG` was set before M5, as the GitLab group's variable (R5), so every master
  pipeline has deployed since the job was added (Nov 11 2026), before the first deploy. Those deploys applied the
  manifests, and the pods waited for the Secrets, which R14 made only once tp2's factory was stopped: so no pipeline
  started x500's factory beside tp2's, and each master pipeline's `deploy-k8s` failed at its rollout wait until the
  first deploy was done. The retry of an earlier pipeline's `deploy-k8s` as a rollback was found in I9, with the
  project's setting "Allow job retries for rollback deployments" already on.
- **k8s D14** (Nov 10 2026): the development user's policy is one inline policy, `factory-s3`, checked.
- **k8s R14** (Nov 11 2026): at the first deploy's step 2, tp2's factory was stopped and its Funnel turned off for
  `/hooks/linear`.
- **k8s, the cluster's events** (Nov 11 2026, UTC; RUNTIME.md, "Operating"): a deploy's events from 19:33 were gone by
  19:46, and a worker's from 19:41 by about 19:48; why so soon was not checked.
- **k8s O1 to O8** (M5, Nov 11 2026, answered by the integration runs on x500):
  - O1 (I1, I5), whether a request to R7's `/hooks/linear` reaches the adapter as `/hooks/linear`, what `/`, `/health`
    and `/hooks` answer from outside, and whether `tls.hosts` gives the names R7 says: the names are R7's, with no
    suffix. From outside through Funnel, an unsigned and a forged delivery get the adapter's 401, `GET /hooks/linear`
    its 405 and `/hooks/linear/x` its 404; the proxy itself answers "404 page not found" to `/`, `/hooks`, `/hooks/`,
    `/hooks/linearx`, `/health`, `/tasks`, `/docs` and `/hooks/linear/../health`, which never reach the adapter
    (`Prefix` matches whole path segments).
  - O7 (I1), whether CI's pushes are a single manifest, Docker v2 or OCI (Docker 29 on x500), or an index, whose
    untagged children x500's cleanup would delete: a single Docker v2 manifest
    (`application/vnd.docker.distribution.manifest.v2+json`).
  - O8 (I12), whether a deploy that mends a crashing singleton replaces its pod by itself (`Parallel`, k8s 1.36, D23):
    by itself. The starter, crashing at each start (exit 1, `CrashLoopBackOff`), had its pod replaced 2 seconds after
    `make -C k8s apply` set its template back, none deleted by hand.
  - O2 (I8), server-sent events through R7's tailnet Ingress, and api O1's client off the API's host: each event comes
    as it happens, and a stream stayed open through 71 seconds without an event. With tp2's tailnet down for about 70
    seconds, the API kept the proxy's connection, since it never sees tp2; the client's connection survived too, and
    its held events came in one burst about 40 seconds after the tailnet was back, none lost or doubled, with no
    reconnect. A much longer cut wasn't tried. I8 ran before clients D15, by which `srt follow` and the TUI count 45
    seconds without a line as a drop, and no cut was run since. By clients D15 a cut like I8's would end the client's
    connection instead of keeping it, and the clients would open the stream again after the tailnet is back; how long
    after wasn't measured. They get a new `state`, not the events held during the cut, which a new stream doesn't
    replay (api R16).
  - O3 (I6, I3), a worker's disk, the largest clone with its `make init` (gamble's) in the pod's writable layer, on a
    78 GiB node disk that also holds the 2.7 GB image: gamble's clone with its `.venv` takes 739 MiB, runtime's 133
    MiB, by `du` in the pod; `make init` adds little to the uv cache (`~/.cache/uv` 985 MiB in gamble's job, all of
    `~/.cache`, mostly uv's, about 980 MiB in runtime's); worker1's disk had 55 GiB free. About 0.8 GiB per gamble
    job, an estimate (the writable layer itself wasn't read), 3.2 GiB for four. Since Nov 13 2026 (worker D28) the
    image has no uv cache, and a job's `make init` fills its own `~/.cache/uv` in the pod's writable layer, so a job's
    disk grows by its download (gamble's 710 MB, measured on tp2); not measured in a pod.
  - O4 (I6), whether a pod reaches the tailnet's addresses (100.64.0.0/10) through x500's NAT: it does: a job connected
    to the API proxy's tailnet address on 443, and tp2's tailnet address refused its port 22, so the packets got
    there.
  - O5 (I1), how long R14 step 5's first probe takes to get its 401, since the operator may provision a name's
    certificate on its first connection: the hook's name answered its first connection in 0.48 seconds, its
    certificate likely fetched when its proxy started (not verified), and the probe got its 401 at its first try; only
    the API's name waited for its certificate: its first connection took 6.2 seconds, all of it the TLS handshake.
  - O6 (I7), how long a worker's pod takes from the Job's creation to its container's start on a node without the
    image (from the LAN registry), against starter R17's 5 minutes: 70 seconds on master, all of it the image's pull
    ("Image size: 993884734 bytes", as the kubelet reported it, against the 2.7 GB the image takes unpacked), measured
    with the pod's `.metadata.creationTimestamp` and `.status.containerStatuses[0].state.running.startedAt`.

### playbooks

- **playbooks D6** (M2, Nov 2 2026; !67, orchestrator I10): in M2's runs Haiku ended a job of 36 files after the first,
  and Claude Code's structured-output enforcement ended it `success` with a result that couldn't tell a short run from
  a full one.
- **playbooks D10** (Nov 3 2026): a check with Haiku on Claude Code 2.1.316
  (`local_state/factory-design/runs/m3/code-review-check/RESULTS.md`) set three of the conditions. The skill's own diff
  command starts with `(` or `{`, and when it is refused the skill reviews whole files, beyond the round. Told "the
  skill `code-review`", Haiku ran the plugin's `shibui-workflow:code-review`. The skill called `StructuredOutput`
  itself (worker I6b), so its findings can stand only in the subagent's transcript. The fourth condition was found in
  I1, on Opus 5.5: since the job's clone has no upstream, the skill fell back to a base of its own, master, the base
  commit's parent, and its range then held the base commit too.
- **playbooks D18** (Nov 4 2026): in I2, plan 2 started over in a new session after a one-line "yes" and read the repo
  again, while resumed jobs cost little.
- **playbooks D19** (Nov 4 2026): found in task 80ce1032 (!74), where fix 1's own wait never matched its poll's output
  and ran until Claude Code's 10-minute Bash limit. glab 1.128.0 is in the image; for a branch without a pipeline it
  exits 1 with "no pipeline found for branch …" (checked in the image while implementing).
- **playbooks D20** (Nov 4 2026): found in task 80ce1032's streams (!74).
- **playbooks D21** (Nov 4 2026, on !75 before its review): in tasks 80ce1032 and 9605a937 (!74, !75), `checks` held
  every run, failing ones among them, and R18's implement rule (a check whose `exit_code` isn't 0) gave the same data
  two different decisions. !75's review found that a prompt asking for the final run in the step before the commit
  had it recorded for a tree that wasn't yet the commit, that implement continuing a branch whose MR exists must mark
  that MR a draft as fix does, and that each round runs the checks once more even when its last working run saw the
  same tree, which Christian kept; he decided the ready rule in that review.
- **playbooks D22** (Nov 4 2026): in tasks 80ce1032 and 9605a937 (!74, !75), with `fix` meaning "it holds", neither
  review loop ended before its caps: fixing true but minor points added code or prose the next round found new points
  in, and each review of the same code samples different edge cases.
- **playbooks D24** (Nov 4 2026): found in task f05e585f (!77), where plan's compound commands were refused, each
  refusal a turn on Opus at `xhigh`.
- **playbooks D25** (Nov 4 and 5 2026; replaced by D47): found in task f05e585f (!77). In task 85a45370, implement
  59ad1850's `make check > local_state/make-check-final.log 2>&1` failed with "no such file or directory" until it ran
  `mkdir -p local_state`, so the worker creates it (worker D24). The target repos' `.gitignore` lines: worker D24,
  above.
- **playbooks D26** (Nov 4 2026): found in task 4fa35e2b (!78), where the router answered such a question from the
  plan's `summary` and named the plan again as `approve_job` on its own judgment, while the rule then numbered 3 said
  `start_job plan`; the rule then numbered 4 had been read two ways before D21.
- **playbooks D27** (Nov 4 2026): the risk was found by !78's plan.
- **playbooks D28** (Nov 5 2026): found in task 85a45370, the first task outside runtime, gamble2sql's "Remove the k8s
  deployment", on the image of Nov 4 from 302bc87, Claude Code 2.1.316. The init event's `tools` of both shape jobs
  (40d1a756, 0c04fba4), both plan jobs (172e4f11, a978cd19) and implement 59ad1850 list `Read` but neither `Grep` nor
  `Glob`; review a3d6f4a8, whose `allowed_tools` were `[Bash, Read, Grep, Glob, Skill, Task, Agent]`, listed both and
  called Grep (extraction `transcript`). Plan 172e4f11 got "Error: No such tool available: Grep. Grep is not available
  in this session — search file contents with `grep` via the Bash tool instead." The shape and plan jobs of the
  cancelled task 6ecaa5a0 showed the same, and so did the shape job of the task that wrote the decision (Nov 5 2026).
  Plan 172e4f11's `git grep` was refused, and it fell back to `grep -r` for the task's proof that nothing was left.
  `git grep -O<cmd>` was found in !81's review (Nov 5 2026): with git 2.43.0, `git grep -O'touch <file>'` created the
  file, and a bundled `-nO<cmd>` and an abbreviated `--open=<cmd>` ran their commands too.
- **playbooks D29** (Nov 5 2026): found in task 85a45370, where plan 172e4f11's first step created
  `remove-k8s-deployment` and Christian's reply corrected it to `factory/85a45370`.
- **playbooks D30** (Nov 5 2026): found in task b676f939 (!81, merged as 2b1679a), whose note never reached the MR.
  Both of its report jobs, 683260f6 and bd27b335, with notes of 10,208 and 10,293 characters, were refused with
  "Parser aborted (timeout, resource limit, or over-length)", which used up report's limit. The earlier tasks' notes,
  of 1,204, 2,173 and 4,080 characters, were posted. Christian's probes, with Haiku 5.5 on the image from 2b1679a
  (Claude Code 2.1.316):

  | Probe | Outcome |
  |---|---|
  | the note inside the command, 6,245 characters | ran |
  | the note inside the command, 10,010 characters | refused: the parser aborted |
  | the same with and without backticks in the note | no difference |
  | `--message "$(cat <file>)"` | refused, whatever is allowed |
  | `glab mr note create <MR> < <file>` | passed |
  | the Write tool without an `Edit(...)` rule | refused ("you haven't granted it yet") |

  Their four conclusions: length alone aborts the parser; `--message "$(cat file)"` is refused whatever is allowed; a
  redirect from a file passes; the Write tool needs an `Edit(...)` rule. glab 1.128.0 reads the note's body from stdin
  when `--message` is absent (checked with `glab mr note create --help` in the image while implementing, where the
  editor opens only for a command without the redirect). b676f939's missing note wasn't posted again; the next
  software-change task's report was to show the command in its `stream.jsonl` and `posted` true.
- **playbooks D31** (Nov 6 2026): at `medium`, up to Nov 6 2026, 23 finished review jobs took on average 1.6 minutes,
  $0.85 and 2.0 code findings a round; together they cost $19.63 of about $198 of software-change job costs, the
  cheapest step of the loop after `report`. At `high`, on MR !83 (worker isolation; an interactive session, not a
  factory run): 5 rounds, 15 to 22 minutes and 240,000 to 310,000 tokens each, 11 to 14 findings a round; round 1
  found that a job could get a forged task status past the broker's permissions, which every test passed. The limits
  of that evidence: one MR and a security change; those rounds reviewed the whole diff, not the fix commits; and no
  dollar figure for a `high` round yet. Task 8cdae01e's review reported that the skill's `high` recipe aims for at least
  5 findings and also surfaces unverified candidates, which fits !83's rounds.
- **playbooks D32** (Nov 6 2026): a task on shibuihq ran shape, plan and implement, pushed its branch, and failed at the
  MR step. Christian approved the decisions, proposed in the shaping sessions, the schema's two descriptions and the two
  test edits, on Nov 6 2026. The three templates rendered for runtime on every path the tests rendered, once with
  master's code and playbooks and once with that change's, gave an empty diff (until D48 changed the GitLab text).
  Checked by hand on Nov 6 2026, in the image `shibui-runtime` with the job's `GITHUB_TOKEN` (a job can't check them):
  gh 2.103.3 and glab 1.128.0 are in the image; the token is a classic PAT with the scopes `notifications`, `read:org`
  and `repo`, admin on `Shibui-Finance/shibuihq`, and may open PRs (a POST with a head that doesn't exist answers 422
  `head invalid`, not 403); shibuihq's default branch is `master`, not protected, and it has no GitHub Actions
  workflows, so its report says `Pipeline: none` for now; glab on a GitHub remote exits 1; the flags of the commands'
  table exist in gh 2.103.3. The organisation is on GitHub's free plan and shibuihq is private, so GitHub may refuse a
  draft; none of its 139 PRs was ever one (D48). After the merge, one small task on shibuihq was to show its PR, what
  GitHub does with a draft, report's comment with `Pipeline: none`, and gh finding the repo from `origin` after git's
  `insteadOf` rewrite.
- **playbooks D34** (Nov 6 2026): without an issue, every case was rendered for both repos once with master's code and
  playbooks and once with that change's: the diff was empty (shown in !89's description, as for D32).
- **playbooks D35** (Nov 10 2026): found in task 1da9f90d (M5's first MR, $41.28): its last two review rounds were
  about how one spec decision words the token header's parsing, findings about spec text, which the review sorted
  `docs` whether they were contradictions or matters of precision. `wording_only` counted only `wording`, so the loop
  didn't end, and review's limit of 5 ended it with the last fix's commit unreviewed.
- **playbooks D37** (Nov 10 2026): found in task 1da9f90d: replacing `strip(_OWS)` with a plain `strip()` in the API's
  token check passes every test, and none of its five review rounds found it. !106's review found that the store suite
  without `FACTORY_TEST_DATABASE_URL` skips and exits 0, so a run with skipped covering tests proves nothing, and that
  the wide deny patterns refused the restore of a file whose path holds `commit` or `push` (D50).
- **playbooks D38, D40** (Nov 11 2026): task 968b6cf0 (worker D27, above); its fix rounds hid kubectl's values in its
  errors, then their encodings, then built an allowlist.
- **playbooks D43** (Nov 14 2026): seen on x500: only the store's `jobs.spec` shows the merged servers.
- **playbooks D44** (Nov 14 2026): task d6e96551's plan job 1d496e3b wrote its question out, the model; task 99c815ef's
  plan job 71aaeaa7 wrote "There is one, listed below." and nothing followed, since the question stood at the top.
- **playbooks D49** (Nov 15 2026): found in task ce3d69c0's implement job adafb264: in a job, ending the turn while a
  command runs in the background makes Claude Code demand its result at once, so the final check never finished.
- **playbooks D50** (Nov 15 2026): checked by hand by Christian, on the image 5370aa7b with Claude Code 2.1.316: the
  narrow patterns refuse `git commit`, `git push` and `gh` at a command's start, and let `git -C <dir> commit` and
  `bash -c '…'` through, which D50 accepts.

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
  - I9: a retry of an earlier pipeline's `deploy-k8s` in GitLab ran as a rollback (k8s D9, R5).
  - I12 made the starter crash at its start with `kubectl set env statefulset/starter FACTORY_STARTER_BACKEND=none`,
    an unknown backend then (starter R12); that variable went with Compose (k8s D30) and no longer exists. What I12
    showed is k8s O8's answer, above.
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
