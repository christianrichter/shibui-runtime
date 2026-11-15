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
- **[orchestrator](specs/orchestrator.md):** M2's part Nov 2 2026; M3's (D12 on, R24 on, the requirements marked "M3")
  Nov 3; D30, D31 and a job rendered with its decision's trigger (R33) Nov 4; R1's additions Nov 5, and the hand run
  that showed plan's resume after a reply (task 85a45370, under playbooks); the task's own issue in D16 and R36 (linear
  R42) Nov 6; M5's `DATABASE_URL` with Postgres's password Nov 10 (!104).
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

## The integration runs' records

Each milestone's MR description says what its integration runs did and showed: !63 (M1), !67 (M2), !73 (M3), !74 (store
I2, I4 with migration 0003 on the factory's own database, orchestrator I21), !98 (M4, linear I1 to I8, on the test
issues GAM-235 to GAM-237; GAM-237's two tasks merged as !96 and !97), !115 (M5, k8s I1 to I13 on x500, on the test
issues GAM-255 and GAM-257; the tasks of k8s I3 and I4 merged as !112 and !113) and !116 (I9's two quick merges, !114
and !115). On Christian's host, the run books, their scripts and the job templates are in
`local_state/factory-design/runs/`: `m1/`, `m2/`, `m3/` (with M3's spec checks: `router-check/`, `partial-clone-check/`,
`code-review-check/`), `m4/`, `own-cost/` and `cross-repo/` (task 85a45370, gamble2sql's "Remove the k8s deployment",
the first task outside runtime, which showed plan's resume after a reply, playbooks D18); M5's, RUNS.md with its
templates and logs, are in `local_state/factory-design/m5/`. The earlier milestones' raw run logs and the review rounds'
transcripts were deleted on Nov 4 2026; a job's own record stays in S3 until the bucket expires it.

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
