# Orchestrator

- **Milestone:** M2 (the minimal orchestrator); M3 (the router, the guards, the retry of a lost job, the cancel of a
  running job); M4 (a task's Linear issue, the MR guard's own issue, [linear](linear.md) R42); M5 (k8s, Postgres's
  password); M7 (a `FactoryJob` per job, the small sync call, the workers' broker account); M8 (a job's start and end
  from the operator's reports, its result from S3; the lease goes at M8's cleanup); M8b (the result from the
  operator's end report; no S3); M9 (a task as a `PlaybookRun` and each reply, approval or cancel as a `RunMessage`,
  recorded at the operator's run call; the status events in Postgres; and from its cleanup no commands, Kubernetes or
  broker); M10 (a workspace's playbooks from the operator's playbook call, checked, recorded and used without a
  restart; each task's and job's playbook version); M12 (the workspaces from the operator's workspace call, checked,
  recorded and used from the next unit on; each job's part of its workspace in its spec; each task's and job's
  workspace and its version).
- **Status:** its row in [README.md](README.md) ("The specs").
- **Code:** `src/shibui_runtime/factory/orchestrator/` (`python -m shibui_runtime.factory.orchestrator`), and from M3
  `src/shibui_runtime/factory/router/` (the router's call, its prompt's frame, the guards and `attempt.py`, which runs
  them, R31 to R33; shared with `srt replay`), `orchestrator/questions.py` (the factory's own questions), and
  `src/shibui_runtime/factory/envfile.py` (R40's credential, read by `srt replay` too, [clients](clients.md) R12). From
  M7 the sync call's server in `orchestrator/` (R43). From M9 the run call's route beside the sync call's (R47), and the
  checks it shares with the API in a module of `src/shibui_runtime/factory/` both import, `checks.py` (D46). From M10
  the playbook call's route beside them (R57). From M12 the workspace call's route beside them (R64), and its check in
  `src/shibui_runtime/factory/workspaces.py` (R65), which `srt conf check` runs too ([clients](clients.md) D23). The
  operator: [operator.md](operator.md). The store:
  [store.md](store.md); the contracts: [contracts.md](contracts.md); the worker: [worker.md](worker.md); the playbooks:
  [playbooks.md](playbooks.md).

## The task

The orchestrator records each task and its inputs when the operator's run call brings them, owns every state change in
Postgres, names to the [operator](operator.md) the `FactoryJob`s it should create, takes each job's start and end from
the operator's reports and, from M8b, its result from the end report, and writes the status events into Postgres
(DESIGN.md "Orchestrator"). It keeps the results and, from M8's cleanup, marks a job lost whose pod ended without an
outcome. After every result of a task's newest job, every lost job that isn't retried, and every reply and approval, the
router, a Haiku call, picks the next step from a closed set of actions, and code checks the pick against the guards
before it carries it out (DESIGN.md principle 3). A new task starts its playbook's first template, a lost job is retried
as its template allows, and a cancel stops a running job. The playbooks themselves are [playbooks.md](playbooks.md)'s.

From M9 a task is a `PlaybookRun` and each reply, approval or cancel a `RunMessage`, which the
[operator](operator.md) reconciles: the orchestrator records them when the operator's run call brings them, checks
each again, and answers which `FactoryJob`s should exist, which the operator creates (D45, D46, R47 to R53); it writes
the status events into Postgres, where the [API](api.md) reads them (D47, R54). It has no commands consumer, no
Kubernetes client or token, no broker connection and no management API, and a task from before the API's switch,
without a run, takes no input (D49).

From M10 a workspace's playbooks are `Playbook` resources: the operator posts each one's files through the playbook
call, and the orchestrator checks them with the playbooks' loader, records each valid version, and decides with the
current one from the next decision on, with no restart; each task and each job records its playbook's version (D51 to
D53, R57 to R63). A playbook whose recorded version a start skipped is waited for, for 15 minutes, and the record's
playbooks, the chart's built-in ones among them, are the only ones it knows, whatever their names (D55).

From M12 a deployment's workspaces are `Workspace` resources: the operator posts each one's spec through the workspace
call, and the orchestrator checks it, records each valid version and takes it from the next unit on, with no restart;
the workspace that has a task's repo as a target gives the task's jobs their repo's URL, context repos, MCP servers
and rules, which each job's spec carries, and each task and job records its workspace and version (D56 to D59, R64 to
R71). Until M12's cleanup a repo no `Workspace` has still comes from the mounted `repos.toml` (D60).

## Decisions

- **D1** One instance, which applies one change at a time: the operator's calls and the sweep take turns, and a
  change's status events are written in its transaction (R54). The load is a few calls a minute; this keeps each task's
  status events in `seq` order (contracts R16) without row locks (proposed with this spec; Christian, Nov 2 2026).
- **D2** Replaced by D21 (Nov 3 2026); the `job` playbook renders its jobs from the task's template
  ([playbooks](playbooks.md) R4).
- **D3** Replaced by D12 (Nov 3 2026); the `job` playbook's prose keeps its rule ([playbooks](playbooks.md) R12).
- **D4** Replaced by D17 (Nov 3 2026); a stopped job's result is still recorded (R16).
- **D5** Removed (M8's cleanup, [contracts](contracts.md) D20): no lease; a job whose pod ended without an outcome is
  lost at once (D42, R44).
- **D6** Replaced by D12 and D15 (Nov 3 2026); a task is `running` while a job is queued or running (R7, R34).
- **D7** Removed (M9's cleanup, [contracts](contracts.md) D29): the orchestrator publishes no job and creates no
  `FactoryJob`; R53's answer names a task's queued jobs to the operator (R56).
- **D8** Removed (M8's cleanup, [contracts](contracts.md) D20): no lease to renew at start or after an outage (R1,
  R19).
- **D9** A database failure means the database is unreachable, going away or out of resources: a lost connection, a
  timeout (a statement past the store's limit among them, [store](store.md) R5, D19), SQLSTATE class 08 (connection),
  53 (disk full, out of memory, too many connections), 58 (system errors) or 57P01 to 57P03. The sync call and the run
  call answer one 503, and the operator asks again (R43, R47). An error about the data (classes 22 and 23, such as a
  NUL character in a text) is the call's own, answered 500, since asking again would fail the same way (proposed with
  this spec; Christian, Nov 2 2026; from the spec check, Nov 2 2026; the commands' requeue and dead letters went at
  M9's cleanup, [contracts](contracts.md) D29).
- **D10** A reply to a task none of whose jobs reported a session (its first job failed in its setup, or was lost)
  starts a new session, with the reply as its prompt (proposed with this spec; Christian, Nov 2 2026).
- **D11** Removed (M8's cleanup) with R13: no `started`.

M3's decisions:

- **D12** The router decides every step that isn't a deterministic path: after each `finished` or `failed` of a
  task's newest job, after each lost job that isn't retried, and for each reply and approval. It picks one of four
  actions (`start_job`, `ask_user`, `complete`, `fail`); code checks the pick against the guards and carries it out.
  The deterministic paths stay few: a new task starts its playbook's first template, a lost job is retried as its
  template declares, a cancel ends the task (DESIGN.md principle 3, "Orchestrator", "The router"; Christian, Nov 1
  2026).
- **D13** The router's call runs under the orchestrator's lock, so D1 holds; how a decision is marked due, called and
  applied is R30's, and every decision due, a message's, a sweep's or one left by a crash, is taken as R38 says
  (Christian, Nov 3 2026; R38 for a message's too, Nov 16 2026). With two calls of 60 seconds
  (R32, D22) a unit waits about two minutes at most.
- **D14** The router sees each earlier job's template, state and failure reason, and of its result only the fields its
  template's front matter marks for the router (`router_fields`); the newest job's result whole; the messages; the
  earlier decisions' actions and reasons; within a size cap. What a result contains stays in the playbook (Christian,
  Nov 3 2026).
- **D15** Christian's approvals are guards, declared by the playbook ([playbooks](playbooks.md) D9), and the API refuses
  one while a job is queued or running (Christian, Nov 3 2026). An approval counts for the job the question it answers
  asked him to approve: the router's `ask_user` names that job (`approve_job`), and an approval or a rejection of a
  question that names none is refused, by the API and here (R9), since it would approve nothing and the router could
  only guess what it meant (Christian, Nov 3 2026); a later rejection of the same job undoes an approval.
- **D16** The MR guard checks the branch, title and description a job's result reports (`mr_fields`) for any Linear
  issue ID but the task's own, its `linear_issue` ([linear](linear.md) R42), which a task from `srt` doesn't
  have. The jobs' tool policies deny merging, approving and force pushes ([playbooks](playbooks.md) R16). The real MR
  isn't read through GitLab's API, and the workers' token is unchanged (Christian, Nov 3 2026). Deny lists are best
  effort against a job with Bash and a token, so the review job, which runs any Bash on untrusted diffs, runs without
  the tokens ([worker](worker.md) D22; Christian, Nov 3 2026, after the spec check).
- **D17** Replaced by D48 (M9's cleanup, [contracts](contracts.md) D29): a cancel deletes the task's `FactoryJob`s,
  whose workers stop on SIGTERM ([worker](worker.md) D50); no `cancelled` is repeated at a start report (R44).
- **D18** A lost job is retried once, by code, as attempt 2 of the same job, when its template's `retry` is `fresh` or
  `resume` ([playbooks](playbooks.md) D4); a lost job that isn't retried goes to the router (DESIGN.md "A job's start,
  liveness and end") (proposed with this spec; Christian, Nov 3 2026).
- **D19** The orchestrator runs Claude Code for the router, so it needs Claude Code's credential, one of
  `CLAUDE_CODE_OAUTH_TOKEN` and `ANTHROPIC_API_KEY` (R40): it gets `.env.docker` mounted read-only at its mount path
  (on k8s the Secret `factory-env-docker-file`, [k8s](k8s.md) R9), reads that one only, and runs after `tini --`, since
  as PID 1 it ignored SIGTERM ([k8s](k8s.md) D18). This changes [api](api.md) D9 for the orchestrator (proposed with
  this spec; Christian, Nov 3 2026; `GITHUB_TOKEN` dropped with D20, Nov 18 2026; the API key: Christian, Dec 1 2026).
- **D20** Removed (Nov 18 2026): the orchestrator pins no workspace rules; the worker writes the factory's workspace
  file for every job ([worker](worker.md) D21, D35).
- **D21** A task carries a playbook ([playbooks](playbooks.md) D7), and its first job is the playbook's `first`
  template, rendered with no decision (Christian, Nov 3 2026).
- **D22** A decision that breaks a guard, or a call that fails, goes back to the router once with the verdict; if the
  second breaks one too, the task waits for Christian with both verdicts as its question (DESIGN.md "Guards"; M3's
  acceptance; the list of guards proposed with this spec, Christian, Nov 3 2026).
- **D23** The decision: `action` and `reason` always; `template`, `params`, `source_job` and `notes` for `start_job`;
  `question` for `ask_user`, asked in `srt`, and `approve_job` when it asks for an
  approval (D15); `summary` for `complete`. The router's input is capped at 100,000 characters. The question Christian
  sees is the router's, followed verbatim by the newest job's `user_field`, so the job's own words reach him (proposed
  with this spec; Christian, Nov 3 2026).
- **D24** The router's call is `claude -p` with `--tools ""`, `--json-schema`, `--no-session-persistence`, no hooks, no
  MCP servers, effort `low`, in an empty directory without memory; its cost counts toward the task's (DESIGN.md "The
  router"; the flags proposed with this spec, Christian, Nov 3 2026).
- **D25** A job's budget is the smaller of its template's and what is left of its stint's (R41, D32); the MR guard's
  pattern is the Linear team keys (`GAM-<n>`), not any `ABC-123`, which would match "UTF-8" (proposed with this spec;
  Christian, Nov 3 2026), matched in any case, since Linear's branch names are lower case (`gam-<n>-…`; the spec
  check).
- **D26** The newest job's `user_field` value in R34's question "as it stands": a string as it is, a list of strings
  one item per line (`- <item>`), any other value as indented JSON, and nothing for an empty value (none, `""`, `[]`,
  `{}`); implement's and fix's `questions` are lists (taken while implementing, by the implementing session, Nov 3
  2026).
- **D27** The router's input (R31) holds a little more than R31 first named: each job and each message carries its
  `created_at`, so the router can tell what came after what (software-change's prose asks "a later reply while no plan
  job has been started"); each template its session mode (`new`, `resume (…)`, `fork`), since a fork needs
  `source_job`; each earlier decision its trigger (a reply's or a rejection's text cut to 200 characters) and the job
  it started, so that after a `research` or an `ask` the router finds the trigger that led to it. The
  messages leave out those the factory refused, as the rendering does ([playbooks](playbooks.md) D16): they
  changed nothing (taken while implementing, by the implementing session, Nov 3 2026). The task's first prompt, when
  it is cut, carries `cut` too (D31).
- **D28** Removed (Nov 18 2026) with the workspace pin (D20); git's credential helpers are [worker](worker.md) D32's.
- **D29** The decisions due at start are taken once the sync calls' server listens (R1, R38), so a call waiting
  meanwhile goes in between, as in a sweep (taken while implementing, Nov 3 2026). A task's first job renders from its
  prompt alone (R7), in the unit that records the task and its prompt (R48), so the task holds no other message then
  (taken while implementing, Nov 3 2026, for the replies to a failed workspace pin, which went with the pin; kept for
  the cancels while implementing, Nov 18 2026, which went with the commands at M9's cleanup).
- **D30** A job's cost is its own cost, which the worker reads from Claude Code's stream ([worker](worker.md) R19,
  [contracts](contracts.md) D14): the `costUSD` of each model in each `result` event's `model_usage_since_last_result`,
  summed over every `result` event of the run, since a run can have more than one (a background command that ends after
  the turn starts another). Claude Code's `total_cost_usd`, for a resumed or forked session the session's running total,
  stays on the job as `session_cost_usd` ([store](store.md) R7, D8) (Christian, Nov 15 2026; it reopens the rule of Nov
  4 2026, a total less a session's base, which migration 0003 applied to the jobs before it, [store](store.md) D8). Why:
  252 of a deployment's streams showed the stream's figure to be the run's own cost, while the base needed a rule for
  every way a session is resumed, forked or retried. One error is accepted: a run killed before its `result` event and
  then resumed has its spend uncounted.
- **D31** The router's input holds the task's text once (Christian, Nov 4 2026): one task's input of 91,322 characters,
  against the cap of 100,000, held a 13,738-character prompt whole beside the spec built from it. The task's first
  message of kind `prompt`, when its text is longer than 2,000 characters, shows its first 2,000 characters as `text`,
  and a field of its own, `cut`, says so, with the text's full length, and that the task's spec holds the task: `the
  first 2,000 of 13,738 characters; the task's spec (task.spec) holds the task`. The note is not appended to `text`, so
  R31's 500-character step cuts only the text and the note survives. A prompt of 2,000 characters or fewer is unchanged
  and has no `cut`; every other message, Christian's replies included, stays whole. The cap and R31's cutting steps and
  their order stay, and so does the frame (`router/prompt.md`). The cut is the router's input's only: a job's rendering
  context still gets every message whole ([playbooks](playbooks.md) R7). The cut is idempotent (a message that has `cut`
  is left as it is), and `srt replay` applies it to a stored input before R31's cap, so a decision stored before this
  cut shows it too ([clients](clients.md) R12).
- **D32** A playbook's limits count per stint (Christian, Nov 13 2026). Until then they counted over a task's
  whole life, so a task that reached one could run no more, neither after it ended nor at the limit's question.
  The limits stand in for Christian's checkpoint, so a stint starts only from his own message (R8, R41):
  - every reply R8 takes, to a task that is `done`, `failed` or `waiting`, whatever question it answers
    ([playbooks](playbooks.md) D57); the first stint starts with the task. An approval or a rejection (R9) and a
    message R8 refuses start none, and the limits bound what runs between two of Christian's messages;
  - every limit counts per stint: the jobs per template, the jobs in all, and the cost, the router's calls included.
    There is no ceiling on the whole task, and the code names no playbook (DESIGN.md principle 7), so a reply to an
    ended `question` or `job` task gets fresh limits too;
  - the task's cost stays its total, recorded and shown (R18; [store](store.md) R6): the API, `srt` and
    Linear show it, the router sees it beside the stint's, and software-change's summary names it
    ([playbooks](playbooks.md) D42). A stint's cost exists only where a limit is checked: guard 3, `left`, a job's
    budget and `srt replay`'s `left`;
  - a stint's jobs are those created at or after its start: R8 takes a message only while no job is queued or running,
    so the start splits them, and no cost of an earlier job arrives after it: each has ended by then, and an ended job
    takes no later outcome (R44), which alone brings a job's cost (R18); the stint's cost is the total less the cost at
    its start.

  The word is "stint", not "round": a round is software-change's review round, a review and its fix (Christian, Nov
  13 2026).
- **D33** The newest job's result, which the router sees whole (D14), comes with its template's `router_fields` first,
  in the template's order and only those the result holds, then its other fields in their order (Christian, Nov 20
  2026). Why: `jsonb` keeps no key order, and with `questions` behind a long `summary` the router overlooked them in
  15 of 16 replays on Claude Code 2.1.316 and 2.1.329, and in none of 16 with `questions` first. Only the order changes,
  never a value: a result that isn't an object, and one of a template without `router_fields` or that the playbook
  doesn't hold, stays as it is, and the older jobs keep only their `router_fields` (D14). R31's cutting steps keep the
  order, so the newest result cut as JSON starts with those fields. A stored input comes back in the database's key
  order too, so `srt replay` puts the newest result's `router_fields` first again, in the order of the playbook it
  replays with ([clients](clients.md) R12); the ordering is idempotent.
- **D34** `FACTORY_LINEAR_KEYS` has no default (Christian, Dec 2 2026): unset, empty or only separators, the
  orchestrator has no Linear keys, so the MR guard finds no issue ID, its verdict is `ok` on any result (R36), and guard
  6 refuses no `complete` on its account (R33). A deployment that uses Linear sets the chart's `orchestrator.linearKeys`
  to its team's key or keys, comma-separated ([k8s](k8s.md) D35). Why: the public image carries no workspace's team key.

M7's decisions:

- **D35** Removed (M9's cleanup, [contracts](contracts.md) D29): the orchestrator creates no `FactoryJob`; the
  operator creates a run's from R53's answer ([operator](operator.md) D26, R56).
- **D36** The small sync call: the operator reports each `FactoryJob`'s end, and from M8 its start (R44), over HTTP, and
  the orchestrator answers whether it has recorded it (R43, R44). The orchestrator serves it with FastAPI, behind a
  bearer token no worker gets ([k8s](k8s.md) R9, R10), its shapes the contracts' ([contracts](contracts.md) R19)
  (Christian, Dec 6 2026). A call is a unit under the orchestrator's lock (D1), so it can wait for a decision, about two
  minutes at most (D13), which the operator's timeout allows for ([operator](operator.md) D14) (Christian, Dec 7 2026).
  From M9 the run call is a second route of the same server (D45, R47).
- **D37** Replaced by D42 (M8's cleanup, [contracts](contracts.md) D20): an end without the worker's outcome of a job
  that may have run makes it lost at once (R44).
- **D38** Removed (M9's cleanup, [contracts](contracts.md) D29): the orchestrator holds no broker credential (D49);
  from M11 there is no broker ([contracts](contracts.md) D33).
- **D39** Removed (M9's cleanup, [contracts](contracts.md) D29): the orchestrator has no Kubernetes client or token
  (D49).
- **D40** Removed (M7's cleanup): a job reaches its worker only as a `FactoryJob` ([operator](operator.md) D26).
- **D41** Removed (M9's cleanup, [contracts](contracts.md) D29): the orchestrator has no round of creates (R21).
- **D42** (M8) The operator's reports are a job's start and end (Christian, Dec 8 2026). An end with the worker's
  outcome ends the job as the outcome says, its structured result taken from the report (M8b, D44) and checked against
  the outcome's hash (R46). An end without one, from M8's cleanup ([contracts](contracts.md) D20), which replaces D37: a
  job that may have run is lost, and retried or decided as D18 says. A `FactoryJob` deleted before its end fails its job
  with `deleted` (from M9 `cancelled` when its task is cancelled, R55), without a retry, logged as a WARNING, since a
  delete is someone's deliberate act, and the pre-start ends fail it as in M7 (`invalid_spec`, `setup`), logged as an
  ERROR. The start report makes a `queued` job `running`. A report that finds its job ended changes nothing and is
  logged at INFO (R44). Accepted, as D37 accepted it: a job lost before it wrote its session, whose template retries
  with `resume` (R29), fails attempt 2 with `session_restore` (R8a) when its session was new, and the router decides;
  when its session resumed an earlier job's, which keeps its ID, attempt 2 starts again from the copy the earlier job
  left in S3 ([playbooks](playbooks.md) D4). Why: a job's end has one source; a job at its deadline or ended by its
  liveness probe is lost at once instead of after a lease (5 minutes by default before M8's cleanup), and a normal end
  logs no WARNING.
- **D43** Replaced by D44 (M8b's cleanup, Dec 10 2026).
- **D44** (M8b) The orchestrator takes a `finished` job's structured result from the operator's end report,
  `JobObserved`'s `result` ([contracts](contracts.md) D23), checks it against the outcome's `result_sha256` (R46), and
  reads nothing from S3: it has no S3 client, bucket, AWS settings or bucket check, and uses no AWS identity, though
  the env file it reads for Claude Code's credential alone (R40) may still hold the workers' AWS keys (Christian, Dec 9
  and 10 2026). It replaces D43, under which it read `result.json` from S3 and checked its bucket once after its
  start. Why: its decisions no longer depend on S3, which stays the archive of every artifact ([worker](worker.md)
  D48); the hash, not the way the bytes come, makes the result the job's own, and the orchestrator checks it as it
  checks every rule of an outcome ([contracts](contracts.md) D19).

M9's decisions:

- **D45** (M9) The run call: the operator calls `POST /runs/<name>/sync` for each `PlaybookRun` ([operator](operator.md)
  D28, [operator](operator.md) R27) with the run's spec and uid, its messages not yet recorded and its `FactoryJob`s;
  the orchestrator records a new run as a task and each new message in the call's unit, and answers what should exist
  ([contracts](contracts.md) R22). It is the record's only writer: the API writes no row of a task with a run
  ([api](api.md) D24, [store](store.md) R36) (Christian, Dec 10 2026). It replaces the commands the API published
  through its outbox, which went at M9's cleanup ([contracts](contracts.md) D29). Why: a run from the API and one
  applied with `kubectl` take one path, and the resource is the durable write, so neither an outbox nor a commands
  queue is needed.
- **D46** (M9) Every input is checked again at the run call, with the code of the API's checks ([api](api.md) R5,
  [api](api.md) R9 to R11's 422s) and its body's model ([api](api.md) R4), which both run from one module, and the state
  checks of R8 to R10; the orchestrator's verdict counts, and the API's checks are advisory ([api](api.md) D24). A run
  that fails them is refused: answered with the reason, and not recorded as a task (Christian, Dec 10 2026). Why: a run
  applied with `kubectl` passes no check of the API's, and the API reads a record that may not hold an input made a
  moment before.
- **D47** (M9) Each status event (R22) is written into the table `status_events` ([store](store.md) R34) in the
  transaction of the change it reports, and the API sends it to its streams from there ([api](api.md) D27); none is
  published (Christian, Dec 10 2026; [contracts](contracts.md) D29). It replaces R22's publication. Why: the
  orchestrator has no broker connection; the events, their `seq` and the clients stay as they are; and a stream reads
  what is committed, so it misses no event between its `state` and the rows after it.
- **D48** (M9) A run's cancel is a `RunMessage` of `type` `cancel`, on which the operator deletes the run's
  `FactoryJob`s at once and creates none after ([operator](operator.md) D29, [operator](operator.md) R30), and their
  workers stop on SIGTERM without an outcome ([worker](worker.md) D50). The orchestrator records the cancel as R10 says,
  ends the task's `queued` jobs that have no `FactoryJob`, and records a `Deleted` report of a cancelled task's job as
  `failed` with `cancelled`, not `deleted` (R55) (Christian, Dec 10 2026). It replaces D17: a cancel deletes
  `FactoryJob`s, and no `cancelled` is repeated at a start report. Why: the cancel works while the
  orchestrator is down, reaches a worker without a broker, and stops a job that hasn't started before it runs.
- **D49** (M9) The orchestrator has no commands consumer, no Kubernetes client or token, no broker connection and no
  management API's credential, and from M11 there is no broker ([contracts](contracts.md) D33). No task gets a
  `FactoryJob` from the orchestrator (R56), and a task without a run, one recorded from a `task_created` before the
  API's switch ([contracts](contracts.md) D28), takes no input ([api](api.md) R28) (Christian, Dec 10 2026; from M9's
  cleanup, [contracts](contracts.md) D29, before which such a task kept the commands' path). Why: the orchestrator
  reaches only Postgres, its playbooks and the router's call.
- **D50** (M9) A task's ID is its run's name, a UUID ([operator](operator.md) D27). The orchestrator records the run's
  uid on its task (`tasks.run_uid`, [store](store.md) R35) and refuses a run whose name is a task recorded with
  another uid or with none (R49) (Christian, Dec 10 2026). Why: a name used again, a run applied again after a delete,
  would otherwise take over another run's record; with the name as the ID, the API's IDs ([api](api.md) R25), the
  Linear adapter's lookup of its own writes and the inputs' keys stay as they are.

M10's decisions:

- **D51** (M10) The playbook call: the [operator](operator.md) calls `POST /playbooks/<name>/sync` for each `Playbook`
  ([operator](operator.md) D33, [operator](operator.md) R34) with its files, and a workspace's playbooks reach the
  orchestrator only so, beside the built-in ones from the image ([playbooks](playbooks.md) D61); from D55 one with a
  built-in's name takes the built-in's place, and from Dec 18 2026 every playbook reaches it so, the chart's built-in
  ones too, the image holding none (D55). The orchestrator checks the files with the playbooks' loader, unchanged,
  on their names and texts ([playbooks](playbooks.md) R5, R6, D61); a valid version is recorded with its files
  ([store](store.md) R37, R38), becomes the playbook's current one and is used from the next unit on; nothing is
  pinned, as before: a task's next decision and job use the version current then (Christian, Dec 15 2026). It
  replaces the playbooks once mounted from ConfigMaps ([k8s](k8s.md) D49), which only a restart brought in. Why: a new
  or changed playbook needs no pod restarted, its version and files are in the record, and the operator reaches the
  orchestrator for every resource it reconciles through one kind of call, so the orchestrator stays without Kubernetes
  (D49).
- **D52** (M10) A version that fails the checks changes nothing: the version before it stays in use, and the answer says
  why, which the operator shows as the `Playbook`'s `Ready` false ([operator](operator.md) R35). At the start, a
  recorded current version that now fails a check (one a new image adds) is skipped and logged, and the start goes on,
  the playbook missing for now, whatever its name (D55) (Christian, Dec 15 2026; the stop for a recorded current
  version whose name a new image gives a built-in went with D55, and the image's copy of a built-in in a skipped
  one's place, with the stop for a broken built-in, went with the image's copies, Dec 18 2026). It replaces, for the
  record's playbooks, [playbooks](playbooks.md) R5's
  all-or-nothing start. Why: one workspace playbook stops no task of another, neither by a bad change nor at a restart,
  and the operator's resync ([operator](operator.md) D35) brings a skipped one's `Ready` false within minutes.
- **D53** (M10) Each task records the version its playbook had when the task was recorded, and each job the version
  its spec was rendered from ([store](store.md) R39) (Christian, Dec 15 2026). Why: until M10 only decisions recorded a
  version (R26), so a task's first job, rendered without a decision (R7), and a retry (R29) named none; and once a
  playbook changes without a restart, the image no longer tells which version a job ran.
- **D54** Removed (M10's cleanup, [contracts](contracts.md) D32): no workspace playbook is mounted as a folder
  ([k8s](k8s.md) D49); the orchestrator decides with the record's current versions alone (D51, R57, R62; until Dec 18
  2026 beside the image's built-in playbooks, D55).
- **D55** A playbook whose recorded version the orchestrator doesn't hold waits, a decision takes the task's spec, and
  a `Playbook` may take a built-in playbook's place (Christian, Dec 18 2026). A name's row of `playbooks`
  ([store](store.md) R38) says what a playbook the orchestrator doesn't hold means: with a current version, it is
  missing for now; without one, its `Playbook` was deleted (R61); without a row, the name is unknown. While one is
  missing for now, for 15 minutes after the start (a constant, without a setting): a new run of it is answered 503 with
  nothing written (R48), and so is the end report of its lost job whose attempt is 1 and whose task is `running`, the
  report's whole unit rolled back, so that the operator calls again ([operator](operator.md) R17, R27) and the retry
  follows (R29, R44); its decision due stays due, and is taken once the orchestrator holds the playbook (R30, R38);
  every other call goes through. From then on, and at once for a deleted or unknown playbook, the run is refused, the
  job is lost without a retry, and the decision asks R30's question, as before. Each decision takes the task's spec
  before the router's call (R30; [playbooks](playbooks.md) D5, R10), no longer a job's end (R15). A `Playbook` with a
  built-in playbook's name is checked, recorded and used like any other (R57, R58, R60 to R62); a deployment copies a
  built-in playbook under a new name instead ([RUNTIME.md](../RUNTIME.md)). It replaces R58's refusal of a built-in's
  name ([playbooks](playbooks.md) R5) and D52's stopped start. Why: a playbook goes missing only at a start that skips
  its recorded version, and the operator sends every `Playbook` again within 10 minutes ([operator](operator.md) D35),
  while a refused run, a lost job without its retry, a spec never taken and a decision turned into a question are lost
  for good; and with the record's version first, a later release can install the built-in playbooks as `Playbook`s and
  still be rolled back to this one. Until the third of those releases, the image's copy of a built-in was used
  whenever the record had no version of its name that loaded. From the chart 0.10.0 the image holds no playbooks
  (Christian, Dec 18 2026; [k8s](k8s.md) D51): no name is special, and the rules above hold for every name, `question`,
  `job`, `software-change` and `small-change` too, whose `Playbook`s the chart installs. The orchestrator starts with
  the record's current versions alone, and with none when the record has none; a deleted built-in playbook is out of
  use like any other, until the next upgrade with Helm makes its `Playbook` again.

M12's decisions:

- **D56** (M12) The workspace call: the [operator](operator.md) calls `POST /workspaces/<name>/sync` for each
  `Workspace` ([operator](operator.md) D38, [operator](operator.md) R39) with its spec, and a deployment's workspaces
  reach the orchestrator only so, until M12's cleanup beside the mounted `repos.toml` (D60). The orchestrator checks the
  spec (R65), records each valid version with its spec ([store](store.md) R42, R43), makes it current and takes it
  from the next unit on; the workspace that has a repo as a target is the one a task of that repo and its jobs take
  (R70). Nothing is pinned: a task's next job takes the version current then, and a job queued or running keeps the
  part of its workspace its spec carries (D59) (Christian, Dec 20 2026). It replaces the workspace mounted from the
  chart's ConfigMap `factory-conf` ([k8s](k8s.md) D34, D54), which only a deploy of the chart and a restart changed.
  Why: a change of a workspace needs no deploy and no restart, every version a task or a job ran with is in the
  record, and the operator reaches the orchestrator through one kind of call for every resource it reconciles, so the
  orchestrator stays without Kubernetes (D49).
- **D57** (M12) A spec that fails the check changes nothing: the version before it stays in use, and the answer says
  why, which the operator shows as the `Workspace`'s `Ready` false ([operator](operator.md) R40). At the start, a
  recorded current version that now fails a check (one a new image makes stricter) is skipped and logged, and the start
  goes on, the workspace missing for now (D58) (Christian, Dec 20 2026). Why: a broken change harms no task, one
  workspace's skipped version stops no other's, and the operator's resync ([operator](operator.md) D38) shows a
  skipped one's `Ready` false within 10 minutes.
- **D58** (M12) A repo that no workspace the orchestrator holds has as a target and that, until M12's cleanup, the
  mounted file doesn't serve (R70, D60) gets no new task and no new job: a
  new run of it is refused, a reply to a task of it with a job template is refused, and a task of it waits at its next
  decision with R30's question naming the repo; a job queued or running goes on with the part its spec carries (D59),
  and the retry of its lost attempt 1 copies that spec (R29). For 15 minutes after the start, D55's constant, a repo
  of a workspace of the record that the orchestrator doesn't hold (D57) is missing for now instead: a new run of it is
  answered 503 with nothing written, a reply to its task is taken, and its task's decision due stays due, as for a
  playbook missing for now (D55). A repo that no current version of the record names, nor until M12's cleanup the
  mounted file, is refused at once, as an unknown playbook is. A repo of a workspace the orchestrator doesn't hold is
  never served from the mounted file (D60) (Christian, Dec 20 2026; the replies, as R70 has them, taken in the spec's
  review the same day, as a reply goes through for a playbook missing for now; the unknown repo refused at once,
  Christian, the same day, after the review's second round). Why: a deleted workspace, or a repo taken out of one, stops
  its tasks without ending them, as a deleted playbook does (R61); and after a start that skipped a workspace, a run or
  a decision of one of its repos that would be refused for good waits instead, for at most those 15 minutes. The
  skipped workspace's targets are the keys of its recorded spec's `repos`, which can be read whatever a stricter check
  says of the rest, so the orchestrator tells its repos from a repo no record names, as D55 tells a playbook missing
  for now from an unknown name.
- **D59** (M12) Each job's spec carries its part of its workspace, the field `workspace` ([contracts](contracts.md)
  R25), built at the render from the workspace R70 gives the task's repo ([playbooks](playbooks.md) D65): the
  workspace's name and version, the repo's URL, its context repos with their URLs, the catalog entry of every MCP
  server the job's tools name, and the rules (Christian, Dec 20 2026). A server the workspace's catalog lacks fails the
  render: a decision's verdict that goes back to the router (R33), or a first job's question (R7), where a worker
  failed its setup before. Why: a worker reads no mounted file for such a job ([worker](worker.md) D54), a retry runs
  with what attempt 1 had (R29), a running job ends with what it started with, and the record shows which version a
  job ran; a deployment's whole workspace was 3.6 KB (Dec 20 2026), against the 256 KiB a spec may hold
  ([api](api.md) D22).
- **D60** (M12) Until M12's cleanup the mounted `repos.toml` ([worker](worker.md) D29) still serves every repo that no
  `Workspace` has, whole: its URL, its context repos and its MCP servers come from the file, and its job's spec has no
  `workspace` field, so the worker reads the mounted files ([worker](worker.md) D54). A `Workspace` whose current
  version in the record has the repo as a target wins, whole, and nothing of the file is read for that repo, also while
  the orchestrator doesn't hold that version (R69, D58); the two never mix. A deleted `Workspace`, or a repo taken out
  of one, gives the file its place back (Christian, Dec 20 2026). Why: the steps before the cleanup
  deploy while jobs run, the switch needs no quiet moment, and deleting the `Workspace` is the way back until the
  cleanup ([contracts](contracts.md) D36).

## Requirements

### Start

- **R1** `python -m shibui_runtime.factory.orchestrator`, configured by `DATABASE_URL`, `FACTORY_ENV_FILE` (R40) and
  `FACTORY_OPERATOR_TOKEN` (R43), these three required; also `FACTORY_SWEEP_S` (default 30), `FACTORY_LINEAR_KEYS`
  (R36, no default, D34) and `FACTORY_ROUTER_TIMEOUT_S` (R32, default 60). `AMQP_URL`, `RABBITMQ_MANAGEMENT_URL` and
  `FACTORY_WORKER_AMQP_URL` aren't read, and one still set is ignored (D49); nor are, from Dec 18 2026,
  `FACTORY_PLAYBOOKS_DIR`, the directory of the image's playbooks an older orchestrator loaded first, and
  `FACTORY_DEFAULT_PLAYBOOK` (D55). A credential missing or doubled (R40), or a required variable missing or empty
  exits non-zero; from M10 a playbook of the record that fails a check is skipped (R62), whatever its name (D55), and
  from M12 so is a workspace of the record (R69). Until M12's cleanup, the mounted `repos.toml` missing ends the start
  before anything else, with [worker](worker.md) D29's line, as before. At start: the credential, the store's
  migrations ([store](store.md) R4), from M10 the record's playbooks (R62), from M12 the record's workspaces (R69), then
  the sync calls' server (R43, R47, from M10 R57, from M12 R64), then its ready file (R42), then the decisions due (R38,
  D29).
- **R2** One change at a time (D1). A sync call (R43, from M9 R47, from M10 R57, from M12 R64) or a decision is one
  unit: its transaction, with its status events (R54), then the call's answer. The next unit starts after it.

### Every input

A run call's inputs are R47 to R53's, which take R7 to R10's rules for a run's task and messages.

- **R3** Removed (M9's cleanup, [contracts](contracts.md) D29): no command; a body that doesn't validate as the run
  call's is answered 422 (R47).
- **R4** Removed (M9's cleanup): no `received`; an input is recorded under its resource's name, so a call that brings
  it again changes nothing (R49, R50; [contracts](contracts.md) R10).
- **R5** Removed (M9's cleanup): no message to acknowledge; a call is answered after its unit (R2), 503 for a
  database failure (D9).
- **R6** Removed (M9's cleanup): a run whose name names no task is recorded as one (R48).
- **R6a** A refused reply, approval or cancel, each a `RunMessage` recorded as a message (R50), is marked refused
  ([store](store.md) R8), so that the timeline shows it ([api](api.md) R8) and `srt reply --follow` ends
  ([clients](clients.md) R2).

### Inputs

- **R7** (M3) A new task's first job (D21), in the run call's unit that records the task (R48): its playbook's `first`
  template rendered from the task's prompt alone (D29), as [playbooks](playbooks.md) R7 to R9 give it, or from the
  task's job template for a playbook with `task_template` (playbooks R4), with no decision: a new `job_id`, `attempt` 1,
  `created_at` now. It is stored `queued`, with its template's name, its spec and session (from M10 its playbook's
  version, R63; from M12 the spec's `workspace`, built from the workspace R70 gives the task's repo, D59, and that
  workspace's name and version, R71), and named in the call's answer (R53), from which the operator creates its
  `FactoryJob` (R56); the
  task's phase becomes the template's (playbooks R10); events: `TaskStatus` (`running`, the phase) and `JobStatus`
  (`queued`). A first job that doesn't render or validate: the task waits with the question "The first job of playbook
  `<name>` couldn't be rendered: `<error>`.", which a reply hands to the router (R8).
- **R8** (M3) A reply (D12): a task in `done`, `failed` or `waiting`, with no job queued or running (a task with a
  decision due is `running`, R30): the message is the trigger of a decision (R30). The unit marks the decision
  due, marks the message taken ([store](store.md) R19), makes the task `running` and clears its question, with a
  `TaskStatus`; the decision follows (R30). The same unit starts a new stint for every reply it takes (R41, D32; an
  approval or a rejection, R9, starts none): the task's stint start becomes the time the message is marked taken, and
  its stint's base its cost then ([store](store.md) R24), with no `TaskStatus` of its own. Any other task: `refused`.
  (A job resuming the newest session a job of the task reported, passing over one a later job found missing (R8a), is
  how [playbooks](playbooks.md) R9 finds the session of a `resume` template.)
- **R8a** `session_restore` means that the transcript to resume isn't in S3 (worker R12, contracts' `FailureReason`),
  not that S3 failed: the worker sends it for a missing transcript only (`MissingObjectError`), and `setup` for any
  other storage error of the restore, so a passing S3 failure never makes R8 pass over a session that is there.
- **R9** (M3) An approval (D15): a task in `waiting`, with no job queued or running, whose newest question names a job
  (R34's `approve_job`): the approval, or the rejection, is the trigger of a decision, as R8 handles a message, and the
  unit records that job as the one it approves ([store](store.md) R19). Any other task, one whose newest question
  names no job included: `refused` (R6a marks its message). Every question a task waits on, the factory's (R7,
  R21a, R30, R35) and the router's (R34), is a `question` message ([store](store.md) R8), with an `approves_job_id` only
  when it names a job (R34's `approve_job`, R35's), so the task's newest `question` message is the one it waits on.
- **R10** (M3) A cancel (D48): a task not yet cancelled becomes `cancelled` and ends, its decision due cleared, with a
  `TaskStatus` (`cancelled`); its `queued` jobs that have no `FactoryJob` fail (R55), and the others' rows stay as they
  are until their ends arrive, the operator's reports (R44), once the operator has deleted their `FactoryJob`s
  ([operator](operator.md) R30). A cancelled task: `refused`.
- **R10a** Removed (M9's cleanup): R50 takes each message on the task as the unit has it at that point.

### Results

- **R11** Removed (M8's cleanup): a report of an attempt that isn't its job's current one changes nothing (R44).
- **R12** Removed (M8's cleanup): the start report makes a `queued` job `running` (R44).
- **R13** Removed (M8's cleanup): nothing flags a job started twice; `jobs.second_worker` keeps the earlier ones'
  ([store](store.md) R33).
- **R14** Removed (M8's cleanup): no heartbeats; the alive file and its probe ([worker](worker.md) R37).
- **R15** `finished`, a report's outcome (R44), of a job that hasn't ended: it becomes `finished`, with the
  result, the session ID, the cost, turns, duration and warnings, and its end; `JobStatus` (`finished`).
  From D55 the task's spec is the next decision's to take (R30), not the job's end: a result that gets no later
  decision (a cancelled task's) sets the spec at the task's next decision, if any. Then, when the task is `running`:
  the message is the trigger of a decision (R30), marked due in the same unit. A task in any other state
  (`cancelled`, `waiting`, `done` or `failed`): recorded only, its cost included (R18). A job that hasn't ended is its
  task's newest: a decision starts a job only when none is queued or running (R38), and R8 and R9 refuse a message
  while one is (Christian, Dec 18 2026).
- **R16** `failed`, a report's outcome (R44), of a job that hasn't ended: it becomes `failed`, with the
  reason and the detail, the session ID and the cost when given, and its end; `JobStatus` (`failed`).
  Then as R15, a decision due on the same conditions. A failure with the reason `cancelled` ([contracts](contracts.md)
  D7) is recorded like any other; its task is cancelled, so nothing follows.
- **R17** Removed (M8's cleanup): a report of a job that ended changes nothing (R44).
- **R18** A job's cost is its own (D30). A `finished` or `failed` outcome (R44) that carries `own_cost_usd`
  ([contracts](contracts.md) D14) sets the job's cost to it and adds it to the task's; its `cost_usd` (Claude Code's
  `total_cost_usd`, for a resume or a fork the session's running total, [worker](worker.md) R19) sets the job's
  `session_cost_usd`. An outcome without `own_cost_usd` leaves the job's cost unset and the task's unchanged, with no
  fallback. A task's cost is the sum of its jobs' own costs, each added with the outcome that carries it, and of its
  router calls' costs (R32), each added when its call ends. It is the total across the task's stints (R41, D32): a new
  stint changes nothing of it.

### The sweep

- **R19** (M3) Every `FACTORY_SWEEP_S` seconds, the sweep takes the decisions due (R38). The sweep never stops: one
  that fails is logged, and the next one runs.
- **R19a** Removed (M8's cleanup): no lease, so the sweep never stops (R19).
- **R19b** Removed (Nov 16 2026): the factory no longer tracks a second run's end (R13).

### The `FactoryJob`s

- **R20** (M7, D45) A job whose `FactoryJob` the cluster refused, which the run call brings (R51): the cluster refuses
  the object with 400 or 422 (a field the applied definition doesn't know, a 400 under `fieldValidation=Strict`; a
  field it requires that is missing, or a value it refuses, a 422; as when that definition is older than the
  `FactoryJob` the operator builds from the job), and the job fails as R21a does, with the API server's message as
  its `failure_detail`; the question names the job as R21a's does and goes on "couldn't be started: the cluster
  refused its `FactoryJob`: `<the message>`.".
- **R21** Removed (M9's cleanup, [contracts](contracts.md) D29): the orchestrator creates no `FactoryJob`; R53's answer
  names a task's queued jobs whose `FactoryJob` the call doesn't list, and the operator creates them (R56).
- **R21a** A queued job whose stored spec no longer validates as a `ClaudeJob` (one an older image stored), which R53
  finds, gets no `FactoryJob`: in the unit (R2), the job becomes `failed`, with its end, the `failure_reason`
  `invalid_spec` and as `failure_detail` the validation's errors, each one's dotted location and its message, joined
  with `; ` (as for a rendered spec that doesn't validate, [playbooks](playbooks.md) R8), and a `JobStatus`
  (`failed`); when its task is `running`, the task waits with the question "The `<template>` job <8 hex digits>
  couldn't be started: its stored spec no longer validates: `<the errors>`." ("The job <8 hex digits> …" for a job
  without a template), a `question` message that names no job, which a reply hands to the router (R8). A task in
  another state isn't asked: an ended one needs no question, and a waiting one keeps the question it waits on. The other
  jobs are answered as R53 has it (Christian, Nov 15 2026).
- **R22** Status events: a `JobStatus` for each change of a job's state (or attempt, R29), a `TaskStatus` for each
  change of a task's state, phase or question, written into `status_events` in the unit's transaction (R54), none
  published (D47). Each takes its `seq` from the task's `status_seq`, which the unit's transaction increments
  ([store](store.md) R15).

### Deployment

- **R23** The StatefulSet `orchestrator` ([k8s](k8s.md) R3, D23): the runtime image with the entrypoint `python3 -m
  shibui_runtime.factory.orchestrator`, `DATABASE_URL`, and from M7 the port 8020 (R43, from M9 R47 too) behind the
  Service `orchestrator`; its pod runs as the ServiceAccount `factory-orchestrator`, which has no Role, and mounts no
  token ([k8s](k8s.md) D8, R2); `FACTORY_OPERATOR_TOKEN` from `factory-env` ([k8s](k8s.md) R10). With D19, which
  changes [api](api.md) D9 for the orchestrator: `tini --` first ([k8s](k8s.md) D18); the Secret
  `factory-env-docker-file`, which holds the whole `.env.docker` ([k8s](k8s.md) R9), mounted read-only at
  `/opt/factory/env/.env.docker`, which `FACTORY_ENV_FILE` names; the orchestrator reads only `CLAUDE_CODE_OAUTH_TOKEN`
  and `ANTHROPIC_API_KEY` from it (R40), and none of `.env.docker`'s other variables is in its environment;
  `FACTORY_LINEAR_KEYS` from the values' `orchestrator.linearKeys`, left out when empty ([k8s](k8s.md) D35).
  `DATABASE_URL` carries Postgres's password ([store](store.md) R23). It gets no `AMQP_URL`, `RABBITMQ_MANAGEMENT_URL`
  or `FACTORY_WORKER_AMQP_URL` (D49). k8s restarts it when it exits.

### M3: the router

- **R24** A decision (D23) validates as the router package's `Decision` model, whose JSON Schema is the call's
  `--json-schema`: `action` (`start_job`, `ask_user`, `complete` or `fail`) and `reason` (not empty), always; for
  `start_job`, `template`, `params` (an object, empty by default), `source_job` (a job's full ID, as R31's history gives
  it, for a template whose session is `fork`) and `notes`; for `ask_user`, `question` and `approve_job` (a job's full
  ID, when the question asks for an approval of it); for `complete`, `summary`. Fields another action uses are
  ignored.
- **R25** The router's prompt is a frame in the router package (`router/prompt.md`), the same for every playbook: that
  it picks the next step of one task; the four actions and their fields; that every reply of Christian's starts a new
  stint with fresh limits, and an approval or a rejection none (R41); that it picks a template the playbook allows and
  fills its `params`, and that its own words reach a job only as `notes`; that it decides by the playbook's prose;
  then the input (R31) as JSON. The frame's SHA-256 is recorded with each decision, as the playbook's version is.
- **R26** Each call is recorded in `decisions` ([store](store.md) R17) once it ends: a broken call in a transaction of
  its own, an applied one in R34's. The row holds the task; the trigger (R30's, [store](store.md) R18); the call's
  number (1 or 2); the input as R31 builds it, structured, so that it can be
  rendered again; the playbook, its version and the frame's; the model (R32's) and Claude Code's version (`claude
  --version`, read at start); the output (the decision) or the call's failure; the action, the reason and the verdict;
  the job or the question message it led to; its cost, duration and time.
- **R27** `srt replay` ([clients](clients.md) R12) runs a stored decision again: it renders the stored input with R25's
  frame and the playbooks it is given and makes R32's call on the host, with the router package's code, reading the
  stored decisions through the API ([api](api.md) R23), nothing from the store itself, and writing nothing.
- **R28** The router's own words reach a job only as `notes`, in the section [playbooks](playbooks.md) R8 appends, and
  Christian only as `question`; a decision changes the store only through R34 and R35.

### M3: a lost job

- **R29** The retry (D18): a job lost in R44 whose attempt is 1 and whose template's `retry` is `fresh` or `resume`
  becomes attempt 2 of the same job, in the unit that lost it: its spec is attempt 1's stored spec, its JSON object as
  it is, with only `attempt` (2), `created_at` (now, as the JSON text `ClaudeJob` validates as a time) and the session
  replaced, `new` with a new ID (`fresh`), or `resume` of the session attempt 1 wrote to (`resume`: the session the job
  writes to: its row's `session_id`, the copy's for a fork); nothing else is added, removed or normalised, and nothing
  is validated, so that a stored spec that no longer validates is retried all the same, and the next run call fails it
  as R21a has it (R53); its row takes attempt 2, `queued`, the new spec and session (its playbook's version kept,
  R63, and from M12 its workspace and version with the spec's `workspace`, R71, so a retry needs no workspace the
  orchestrator holds, D58), and loses attempt 1's start, end, worker and failure detail (from Dec 18 2026 its
  `published_at` and `second_worker`, which nothing reads, keep what they held, [store](store.md) R7); `JobStatus`
  (`queued`, attempt 2); its `FactoryJob`, `<job id>-a2`, is named in the run call's next answer (R53, R56); the task
  stays as it was. A report of attempt 1 that arrives afterwards changes nothing (R44). Attempt 2 lost, or a template
  whose `retry` is `none`: the loss is the trigger of a decision (R44). (D55) The `retry` is read from the playbook the
  orchestrator holds: while the task's playbook is missing for now, the loss of attempt 1 of a `running` task is
  answered 503 with nothing written (R44), so the retry follows the operator's report once the playbook is held; once
  15 minutes have passed since the start, and for a deleted playbook (R61), the job is lost without a retry, and its
  loss is a decision's trigger.

### M3: a decision, step by step

- **R30** A change that calls for a decision (R8, R9, R15, R16, R44) marks it due on the task in its own transaction:
  `decision_due_at` and the trigger ([store](store.md) R18, D15): a `reply` (R8), an `approval` or a `rejection` (R9, by
  the message's `approved`), a `result` (R15, R16) or `lost` (R44). After that unit and its answer (R2), the
  orchestrator takes the decisions due, as R38 takes them (D13), each one: from D55 first, in the transaction that reads
  the task, the task's spec ([playbooks](playbooks.md) D5, R10): the value of the newest finished job, in the task's
  job order, whose template in the playbook the decision holds has a `spec_field` and whose result a value there (a job
  whose template that playbook doesn't have is skipped), written when it differs from the task's spec and never
  cleared, with no `TaskStatus` (R22); then R31's input
  from a read of the store, with that spec, R32's call, R33's guards, then R34 or R35, every job the decision renders
  with that spec too. A call that fails or breaks a guard leaves the spec written. While a decision is due its task is
  `running` with no job queued or running, so a reply or an approval is refused (R8, R9; [api](api.md) R9, R10). The
  decisions due of the start and of a sweep follow R38 too. A database failure during a decision (D9) leaves its
  decision due set, and R38 takes the decision up again. (D55) A playbook missing for now, within 15 minutes of the
  start, leaves the decision due, with nothing written, logged as a WARNING naming the task and the playbook, and R38
  takes it up again, once the orchestrator holds the playbook. (M12) Then, in the same transaction, the task's repo:
  one that R70 gives no workspace and that is missing for now (D58) leaves the decision due in the same way, logged as
  a WARNING naming the task and the repo. Any other error (its playbook not loaded: from M10 one
  whose `Playbook` was deleted (R61), from D55 one missing for now once those 15 minutes have passed; from M12 its repo
  without a workspace, one of R70's two reasons; an input that
  can't be built): the task waits with the question "The router's decision failed: `<error>`. Reply, or cancel the
  task." (a `question` message, R9), and the decision due is cleared.
- **R31** The input (D14, D23), built from the store, as JSON:
  - the playbook: its name, version and prose, and each template it allows with its `description`, `params` and
    session mode (D27: `new`, `resume (plan)`, `fork`, [playbooks](playbooks.md) R3); its limits and approvals;
  - the task: ID, repo, ref, spec, phase, state, cost (the total, R18), its stint's start (`stint_started_at`, null in
    the first stint) and cost (`stint_cost_usd`), and what is left of its limits in that stint (`left`: jobs in all,
    per template, cost; R41);
  - the history: each job, oldest first, with its ID, template, state, attempt, failure reason, cost, whether it
    reported a session, `created_at` (D27) and, of its result, its template's `router_fields`; the newest job's whole
    result, its template's `router_fields` first (D33);
  - the messages, oldest first, but those refused (D27): kind, text, source, `approved`, the job an approval, a
    rejection or a question approves (`approves_job_id`), `created_at`, and its inputs ([inputs](inputs.md) R11); the
    task's first `prompt` message, when its text is longer than 2,000 characters, shows its first 2,000 characters,
    with `cut` saying so (D31);
  - the earlier decisions, oldest first: action, template, reason, verdict, and (D27) the trigger and the job it
    started;
  - the trigger: a result names its job by ID (its result is the history's newest, not repeated) and its failure if
    it failed; or the reply (with its inputs, [inputs](inputs.md) R11), the approval or rejection with its text, or
    the loss; and the MR guard's verdict on the task's newest result that has `mr_fields` (R36).

  At most 100,000 characters. While it is longer, in this order, each step to its end before the next: the older jobs
  lose their result fields, oldest first; the messages are cut to their first 500 characters, oldest first; the earlier
  decisions go, oldest first; the newest result's strings are cut to their first 2,000 characters; the task's spec is
  cut to its first 20,000 characters; the trigger's text (a reply's, an approval's) to its first 2,000; the newest
  result's JSON as a whole to its first 20,000 characters. Each step is noted in the input; a job's own prompt comes
  from the stored messages, not from this input ([playbooks](playbooks.md) R4). An input still longer is a failed call
  (`call: the input is above 100,000 characters`, R35). The stored input is what was sent.
- **R32** The call (D24): `claude -p --model <the router's model> --tools "" --json-schema <R24's schema>
  --no-session-persistence --strict-mcp-config --output-format json --settings '{"disableAllHooks": true, "env":
  {"CLAUDE_CODE_EFFORT_LEVEL": "low"}}' --effort low`, the prompt on stdin, in a new empty temporary directory that is
  removed afterwards, in an environment of `HOME`, `PATH`, the credential given (`CLAUDE_CODE_OAUTH_TOKEN` or
  `ANTHROPIC_API_KEY`, R40), `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` and `DISABLE_AUTOUPDATER=1` only. `HOME` is a second
  new temporary directory holding only the image's onboarding state (`docker/claude.json` as `.claude.json`), so the
  image's `~/.claude/settings.json` (thinking, verbose) and plugins don't take part, and `srt replay` makes the same
  call ([clients](clients.md) R12). After `FACTORY_ROUTER_TIMEOUT_S` (60 seconds; a call with its input near the cap
  took 3.6 to 11.0 seconds with Haiku 5.5, O3) it is stopped (SIGINT, then SIGKILL to its
  process group 5 seconds later). Once it has exited, its output is read until it closes, for up to 5 seconds; if it
  is still open then, SIGKILL goes to its process group and nothing more is read. Its `result` message (the output:
  one JSON object with the temporary `HOME`, or, if Claude Code writes an array, its last element) gives the call's
  cost, `total_cost_usd`, added to the task's (R18), and the decision, `structured_output`. An exit other than 0, a
  timeout, no result, a subtype other than `success`, or no `structured_output`: the call failed, and its verdict is
  `call: <the detail>` (D22). The router's model is Haiku 5.5, a constant of the router package
  ([playbooks](playbooks.md) D45).
- **R33** The guards (D15, D16, D22), in this order; the first that fails is the verdict, `<guard>: <detail>`:
  1. `call`: the call didn't fail (R32), and its decision validates (R24);
  2. `template` (`start_job`): the template is among the playbook's `templates`; `params` validate against its
     `params`; for a `fork`, `source_job` is a job of the task that ended (`finished` or `failed`) and reported a
     session; for `ask_user`, an `approve_job` is the task's newest job of a template that is the `after` of one of the
     playbook's approval rules, and has `finished`;
  3. `limit` (`start_job`): the stint's jobs of that template are below its `per_template` limit, its jobs in all below
     `max_jobs`, its cost (the router's calls of this decision included) below `max_cost_usd` (R41); the verdicts name
     the stint (`limit: the stint has 5 review jobs, the limit is 5`);
  4. `approval` (`start_job`): for each approval rule whose `before` is the template, the task's newest job of `after`
     has `finished`, and the newest approval taken for that job (R9) has `approved` true. An approval of an earlier job,
     of no job, a refused one, or one followed by a rejection of the same job doesn't count;
  5. `render` (`start_job`): the job renders, validates and is at most 256 KiB ([playbooks](playbooks.md) R7, R8);
  6. `mr` (`complete`): the task's newest result that has `mr_fields` passes the MR guard (R36).

  `ask_user` passes guards 3 to 6, and `fail` 2 to 6. A decision that passes all is `ok`.
- **R34** An `ok` decision is applied in one transaction with its record (R26), and the decision due is cleared:
  - `start_job`: the job as [playbooks](playbooks.md) R7 to R9 render it, `queued`, with its template's name, the
    decision's `params`, the job it resumes or forks, from M10 its playbook's version (R63), and from M12 its spec's
    `workspace`, built from the workspace R70 gives the task's repo (D59), with that workspace's name and version
    (R71); the task `running`, its
    phase the template's, its question cleared; a trigger that is a reply, an approval or a rejection records the job
    ([store](store.md) R8); `JobStatus` (`queued`); its `FactoryJob` named in the run call's next answer (R53, R56);
  - `ask_user`: a `question` message, the decision's `question` and, when the newest job's template has a `user_field`
    and its result a value there, a blank line and that value as it stands (D23, D26), with the decision's
    `approve_job` as the job it approves ([store](store.md) R19); when it names one, a last line written by code,
    "/approve approves `<template>` job <8 hex digits>; /reject rejects it.", so Christian sees what his approval
    counts for whatever the router wrote; the task `waiting` with it;
  - `complete`: the task `done` and ended, the summary on the decision;
  - `fail`: the task `failed` and ended, the reason on the decision;

  each with a `TaskStatus` when the task's state, phase or question changed.
- **R35** A first call whose verdict isn't `ok` is recorded (R26), and a second call follows whose input adds the first
  decision and its verdict, with "Your decision broke a guard: `<verdict>`. Decide again." (R31's cap and its steps
  apply to that input as a whole). An `ok` second decision is applied (R34). A second broken one is recorded, and in
  the same transaction the task waits with the question "The router's decisions broke the guards twice: 1.
  `<verdict>`. 2. `<verdict>`. Reply with what to do, or cancel the task.", a `question` message, and the decision due
  is cleared. When the second verdict is `approval:`, the question also names as its `approve_job` the newest job of
  that rule's `after`, when it has finished, with R34's last line, so an approval can answer it; a first `approval:`
  verdict on another rule names nothing.
- **R36** The MR guard (D16, D25): each string value of a result's `mr_fields` is searched for
  `(?<![A-Za-z0-9])<KEY>-\d+(?!\d)`, for each key in `FACTORY_LINEAR_KEYS` (comma-separated), in any case, so
  `gam-12-fix`, `fix_gam-12` and `gam-12_fix` match (a `\b` would miss the last two: `_` is a word character). A match
  that isn't the task's own Linear issue (its `linear_issue`, compared in any case, [linear](linear.md) R42) is a
  violation, naming the field and the ID. The verdict on the task's newest result that has `mr_fields` goes into the
  router's input (R31) and refuses a `complete` (R33). With no keys (`FACTORY_LINEAR_KEYS` unset, empty or only
  separators), nothing matches and the verdict is `ok` (D34).
- **R37** A job's budget (D25): its `limits.max_budget_usd` is the smaller of its template's (when set) and the
  playbook's `max_cost_usd` less its stint's cost (R41: the task's cost, R18, its router calls' included, less the
  cost at the stint's start; [playbooks](playbooks.md) R8). A stint with nothing left is refused by guard 3 first.
- **R38** At start, once the sync calls' server listens (R1), in each sweep (R19), after each end report's unit that
  ended its job, and its answer (R43), and after each run call's unit that marked a decision due, and its answer (R47):
  every task with a decision due, oldest first, gets its decision (R30), each under the lock on its own, so a call
  waiting meanwhile goes in between (D29). Each is taken only if, when its turn comes, the task is still `running`
  with its decision due and no job queued or running (a call in between may have changed it: R10 clears a decision
  due). After a call, that costs one read of the tasks due (Christian, Nov 16 2026: one way to take a decision instead
  of two). A decision cut short by a crash or a stop (its decision due still set) is taken again from its first call;
  a first call it had recorded stays recorded.

### M3: the credential

- **R39** Removed (Nov 18 2026): the workspace pin (D20); [worker](worker.md) R31 writes the factory's workspace file
  for every job, and [store](store.md) R30 drops the task's `workspace`.
- **R40** The credential (D19): the orchestrator reads `FACTORY_ENV_FILE` (an env file, in which `.env.docker` is
  written: `NAME=value` lines, comments and blank lines, `envfile.parse_env`) for `CLAUDE_CODE_OAUTH_TOKEN` and
  `ANTHROPIC_API_KEY`, and for nothing else; exactly one of the two is set, an empty value counting as unset. Both or
  neither stop the start, the message naming both and never a value. It never logs either value. The router's call
  gets the one set, in R32's environment, and redacts its value from a failure's detail.

### The stints

- **R41** A task's playbook's limits ([playbooks](playbooks.md) R2) count per stint (D32). The first stint starts with
  the task; every reply R8 takes starts a new one, and nothing else does. The task records its stint's start
  (`stint_started_at`, empty in the first stint) and its cost at that start (`stint_base_cost_usd`, 0 in the first)
  ([store](store.md) R24).
  - The stint's jobs are the task's jobs whose `created_at` is at or after its start, every job in the first stint.
  - The stint's cost is the task's cost (R18) less its base, so a cost that arrives in a stint counts in it, whatever
    job it is of.
  - Guard 3 (R33.3), `left` (R31), a job's budget (R37) and `srt replay`'s `left` ([clients](clients.md) R12) count
    the stint's jobs and cost; nothing else does. The router's history, the job's rendering context
    ([playbooks](playbooks.md) R7) and the task's cost (R18), which the API, the clients and Linear show, keep every
    job and the total.

### Readiness

- **R42** Once its start has succeeded (R1: the playbooks, the credential, the migrations, from M10 R62's playbooks of
  the record, from M12 R69's workspaces of the record, and the sync calls' server),
  and before the decisions due (R38), the orchestrator writes `/tmp/ready`, an empty file, which k8s's readiness probe
  looks for ([k8s](k8s.md) D29). A start that fails writes none. Not after the decisions due: they catch their own
  errors and can take minutes in router calls, which would eat into a deploy's rollout wait ([k8s](k8s.md) R11). The
  orchestrator never removes the file or writes it again, so a crash later on isn't caught (Christian, Nov 15 2026).

### M7: the sync call

- **R43** The sync call (D36): `POST /jobs/{name}/observed` on port 8020, served by FastAPI in the orchestrator's
  process. A request whose `Authorization` header isn't `Bearer <FACTORY_OPERATOR_TOKEN>`, compared in constant time, is
  answered 401 and changes nothing; a body that doesn't validate as the contracts' `JobObserved`
  ([contracts](contracts.md) R19), 422. A valid one is a unit (R2) under the lock: R44's transaction, with R46's check
  of a `finished` outcome's result, then its events, then the answer, 200 with the contracts' `JobObservedAnswer`,
  `recorded` true. A database failure (D9) is answered 503, and the operator asks again ([operator](operator.md) R17,
  R17a); so is a report whose unit R44 rolls back for a playbook missing for now (D55), logged as a WARNING, not as a
  database failure, the body's `detail` saying that the orchestrator doesn't hold that playbook's recorded version
  yet. The server has no other route but, from M9, the run call's (R47), from M10, the playbook call's (R57) and, from
  M12, the workspace call's (R64), and no log line holds the token.
- **R44** What a report changes (D42), by the `FactoryJob`'s name, `<job id>-a<attempt>`; from M8's cleanup
  ([contracts](contracts.md) D20), every report that changes its job also records the report's `pod` and `started_at`
  as the job's worker and start when the job has none, before anything else the report changes, so before R29's
  retry:
  - a name that doesn't parse, a job without a row, or an attempt that isn't the job's current one: no change,
    logged, and `recorded`, so the operator stops asking;
  - a job that has ended (`finished`, `failed` or `lost`), whatever the report brings, an outcome included: no change,
    logged at INFO, and `recorded` (a lost job stays lost, Christian, Dec 18 2026);
  - the phase `Running`, the start report ([operator](operator.md) R17a): from M8's cleanup
    ([contracts](contracts.md) D20), a `queued` job becomes `running`, with the report's `pod` as
    its worker and its `started_at` as its start, and a `JobStatus` (`running`); when its task is `cancelled`, the
    unit changes nothing else (D48). Of any other job: no change;
  - an end with an `outcome` ([contracts](contracts.md) D19), of a job that hasn't ended: R46's check, then
    R15 for a `finished` outcome and R16 for a `failed` one, with the outcome's fields and its Claude Code version; a
    `queued` job ends as a `running` one does. A report whose outcome isn't one by [contracts](contracts.md) D19 (a
    field its state's message requires is missing), which the operator doesn't send either, counts as one without an
    outcome (the last case);
  - the `reason` `InvalidJobFile` ([operator](operator.md) R14; the reasons are the contracts' closed set,
    [contracts](contracts.md) R19): the job becomes `failed`, with its end, the `failure_reason` `invalid_spec` and
    as `failure_detail` the report's `message`, and a `JobStatus` (`failed`); then a decision due on R16's
    conditions;
  - the `reason` `TooManyRestarts` ([operator](operator.md) R13): the same, with the `failure_reason` `setup`;
  - the `reason` `Deleted` ([operator](operator.md) R15b): the same, with the `failure_reason` `deleted`
    ([contracts](contracts.md) D21), and no retry; from M9, of a job whose task is `cancelled`, `cancelled` (R55);
  - any other end without an outcome (the worker crashed, or was ended by its liveness probe, the OOM killer or its
    deadline, or its Job went): from M8's cleanup, the job, `queued` or `running`, becomes `lost` and ends, with
    `<reason>, exit <code>: <message>` from the report as its `failure_detail` (without the exit code when there is
    none), and a `JobStatus` (`lost`); then, when its task is `running`, attempt 1 of a template
    whose `retry` is `fresh` or `resume` is retried (R29), and any other lost job is the trigger of a decision
    (R30), marked due in the same unit. Before any of it (D55), attempt 1 of a `running` task whose playbook is
    missing for now rolls the whole unit back, the pod and start recorded first included, and is answered 503 (R43).

  A report sent again after its answer was lost finds its job changed already, and changes nothing more.
- **R45** Removed (M9's cleanup, [contracts](contracts.md) D29): the orchestrator makes no broker account (D49); from
  M11 there is no broker ([contracts](contracts.md) D33).

### M8: the outcome's result

- **R46** (D42, D44) For a report's `finished` outcome, in the report's unit as R44 applies it: the job's result is
  the report's `result` ([contracts](contracts.md) D23), whose bytes in UTF-8 the orchestrator compares, as SHA-256,
  with the outcome's `result_sha256`; the job's result is that JSON's `structured_output`. A report without `result`, a
  hash that differs, an outcome without `result_sha256`, a `result` that isn't JSON, or a `structured_output` that
  isn't a JSON object: the job is `failed` instead, with the `failure_reason` `result_mismatch`
  ([contracts](contracts.md) D21), a `failure_detail` naming which, and the outcome's session ID and costs; R16
  follows. A `failed` outcome ignores `result`. Nothing of it reads S3 or answers 503.

### M9: runs and messages

- **R47** (D45) The run call: `POST /runs/{name}/sync` on port 8020, beside R43's route and served as it is: a request
  whose `Authorization` header isn't `Bearer <FACTORY_OPERATOR_TOKEN>`, compared in constant time, is answered 401
  and changes nothing; a body that doesn't validate as the contracts' `RunObserved` ([contracts](contracts.md) R22),
  422. A valid one is a unit (R2) under the lock: in one transaction the run (R48, R49, or R52's for a name that names
  no task), its `FactoryJob`s (R51), its messages in order (R50), its deletion (R52), and R53's answer read after
  them, its status events among its writes (R54); then the answer, 200 with the contracts' `RunAnswer`; then the
  decisions due (R38). A run that R48 or R49 refuses ends the transaction there, with nothing written. A database
  failure (D9) is answered 503, and the operator asks again ([operator](operator.md) R27); so is a new run of a
  playbook missing for now (R48, D55), and from M12 one of a repo missing for now (R48, D58), with nothing written,
  logged as a WARNING as R43's is.
- **R48** (D46) A run whose name names no task (and whose call doesn't say `deleted`, R52): its name is a UUID (the
  definition requires one too, [operator](operator.md) R23) and no recorded message's ID (its prompt message takes it,
  below; [api](api.md) R25 refuses such a `request_id` on `POST /tasks`), and its spec, read as [api](api.md) R4's body
  by the same model, validates as that body does: the body is the spec's fields but `files` and `template`,
  `linearIssue` as `linear_issue`, and beside them the `template`'s fields that are [api](api.md) R4's template fields
  (`repo`, `ref`, `prompt`, `result_schema`, `tools`, `model`, `effort`, `limits`, `pool`), as the body carries them,
  the spec's own `repo`, `ref` and `prompt` over the template's; a `template` key that isn't one of them is refused,
  whatever its value, `null` included ([api](api.md) D35); a known field that is null counts as an absent one; the
  body's defaults apply (`ref` `master`), but `source` is `kubectl` when the spec names none, and there is no default
  playbook (an empty `playbook` names none loaded). So a run without a `repo` or a `prompt`, or with a `ref` the
  body's pattern refuses, is refused with the validation's reason. The spec then passes
  the checks [api](api.md) R5 makes of `POST /tasks`, run by the same code: the playbook loaded (the ones it decides
  with, from M10 the record's current versions among them, R59, R61; from D55, in its place, a playbook missing for now
  answers the call 503, with nothing written, R47, while one deleted or unknown is refused at once); the repo known
  (from M12, one that R70 gives a workspace or, until M12's cleanup, the mounted file, as R70 says, else refused with
  R70's words; from D58, in its place, a repo missing for now answers the call 503, with nothing written, R47);
  for a playbook with `task_template` the template's checks, an unknown field of its `tools` or `limits` refused with
  its path among them ([api](api.md) D35), for another a prompt of at most 64 KiB of UTF-8 and no
  template (refused with [api](api.md) R4's 422 for a template's field, or as "a template for a playbook without
  `task_template`" when it holds none of them); a `linear_issue` of [api](api.md) R5's pattern; a `source` that is
  one of the contracts' `Source` values; and its files' references as [inputs](inputs.md) R23 checks them, without S3
  (D44). A run that fails a check is refused: nothing is written, and the answer carries `refused`, the first failed
  check's reason in the API's words.
  Otherwise the unit records the task, `running`, with its repo, its playbook and, for a playbook with `task_template`,
  its template, as `POST /tasks` once recorded one ([store](store.md) R6): its ID the run's name, `run_uid` the run's
  uid ([store](store.md) R35), its `ref` and `source` as read ([contracts](contracts.md) D26), from M10 its playbook's
  version (R63), from M12 its workspace and that workspace's version (R71), its first message (`prompt`) with the
  task's ID as its own, and an `inputs` row per file, with that
  message ([inputs](inputs.md) R8); then R7's first job in the same unit, `queued`, without a `FactoryJob` from the
  orchestrator (R56).
- **R49** (D50) A run whose name names a recorded task: when the task's `run_uid` is the run's uid, the run is that
  task, and its spec is neither checked nor recorded again (it can't change, [operator](operator.md) D27); when it is
  another uid, or none (a task without a run), the run is refused with the reason "the task `<name>` belongs to
  another run", and nothing is written.
- **R50** (D45, D46) The messages, in the order the call sends them (by creation time, then name,
  [operator](operator.md) R27), each in turn:
  - one whose ID, its name, is a recorded message of the run's task and of its `type`'s kind is a repeat: no change,
    and its verdict is the recorded one, `refused` when R6a marked it (with the reason "refused when it was
    recorded"), else `accepted`; one whose ID is a message of another task or kind is refused, with a reason saying
    so, and not recorded;
  - a new one whose name isn't a UUID is refused, with that reason, and not recorded; a new one that fails a check the
    API answers with 422 on its route ([api](api.md) R9 to R11, run by the same code: a text above 64 KiB of UTF-8, a
    reply without a text, a reply whose job fails [api](api.md) R5's checks for a playbook with `task_template`, from
    M12 its repo as R70 checks it, an approval without `approved`, a reply or a cancel with one (`approved` is an
    approval's, [operator](operator.md) R24); a `source` that isn't one of the contracts' `Source` values; its files'
    references as [inputs](inputs.md) R23 checks them) is refused with that check's reason and recorded as refused
    (R6a), with its text (empty when it has none, and cut to its first 64 KiB of UTF-8, no character cut in two),
    `source` `kubectl` when its own isn't one of the contracts' values, `approved` only for an approval, and without its
    files' rows, so that the timeline shows it and `srt reply --follow` ends ([clients](clients.md) R2);
  - any other is recorded as a message of the task: its ID the name, its kind the `type` (`reply`, `approval` or
    `cancel`, [store](store.md) R8), its text, `approved` and `source` (`kubectl` when it names none). Then a reply is
    taken as R8 takes a `message`, an approval as R9, a cancel as R10 with R55, each on the task as the unit has it at
    that point. One they refuse is marked refused (R6a), its verdict `refused` with a reason naming the condition it
    failed (the task's state, a job queued or running, a question that names no job); every other one
    is `accepted`. A reply's `inputs` rows ([inputs](inputs.md) R8) are written once R8 has taken it, in the same unit,
    and a reply R8 refuses gets none, so its names stay free and its files count towards no limit of the task
    ([inputs](inputs.md) D5, D7) (Christian, Dec 18 2026).
- **R51** (D45) The `FactoryJob`s the call lists ([contracts](contracts.md) R22): one of a `queued` job's current
  attempt of the task, `<job id>-a<attempt>`, listed with `refused`, the API server's message for a create it refused
  ([operator](operator.md) R28), fails as R20 fails a job on a 400 or 422, with that message as its `failure_detail`
  and R20's question. Any other listed one changes nothing (until Dec 18 2026 it set the job's `published_at`, which
  nothing read, [store](store.md) R7), and neither does a listed `phase`: a job's start and end come from R43's reports
  alone (R44). A name that doesn't parse, or names no `queued` job's current attempt of the task, changes nothing.
- **R52** (D45) A call that says `deleted` ([operator](operator.md) R31): for a name that names no task, nothing is
  recorded (R48 doesn't apply), and the answer is `recorded`; for a run R49 refuses, nothing either; for the run's
  task (R49), after its messages, a task that hasn't ended (`running` or `waiting`) is cancelled as R10 cancels one,
  with R55, without a message of its own, and an ended task stays as it is.
- **R53** (D45) The answer, the contracts' `RunAnswer` ([contracts](contracts.md) R22), read in the unit's transaction
  after its changes: for a refused run (R48, R49), `recorded` false and `refused` with the reason, and nothing else, no
  message's verdict either; for a deleted run that names no task (R52), `recorded` true and nothing else; otherwise
  `recorded` true, the task's `state`, `phase`, `question` and `cost_usd` (R18's total); each message of the call with
  its verdict and reason (R50); in `factory_jobs` each of the task's `queued` jobs whose `FactoryJob` the call doesn't
  list, with its name and its stored spec as a `ClaudeJob` (a stored spec that no longer validates fails as R21a does,
  in the same unit, and isn't listed); `deciding`, true while the task has a decision due (R30); and from M12
  `workspace`, the name of the task's workspace (R71), none for a task without one, from which the operator labels the
  run ([operator](operator.md) R42). A call sent again after its answer was lost changes nothing more, and is answered
  from the record as it is then.
- **R54** (D47) `status_events` ([store](store.md) R34): every status event of R22, `JobStatus` and `TaskStatus`, is
  inserted with its task, its `seq` and its JSON in the transaction of the change it reports, so a committed change has
  its events and a rolled-back one none; none is published (D49). Its `seq` is the task's `status_seq` (R22), so no
  two rows of a task share one, and a task's rows leave no gap.
- **R55** (D48) A cancel (R10, from its `RunMessage` or R52): in the same unit each `queued` job of
  the task whose `FactoryJob` the call doesn't list (R51) becomes `failed`, with its end, the `failure_reason`
  `cancelled` and the `failure_detail` "cancelled before its FactoryJob was created", and a `JobStatus` (`failed`);
  nothing follows, as for any job of a cancelled task (R16). A `Deleted` report (R44) of a job whose task is
  `cancelled`, with a run or without, fails it with the `failure_reason` `cancelled` in place of `deleted`, without a
  retry.
- **R56** (D49) No task gets a `FactoryJob` from the orchestrator: R7's first job, R29's retry and R34's `start_job`
  leave its `queued` jobs to R53's answer, from which the operator creates them ([operator](operator.md) R28). A task
  without a run, one from before the API's switch, takes no input ([api](api.md) R28).

### M10: playbooks

- **R57** (D51) The playbook call: `POST /playbooks/{name}/sync` on port 8020, beside R43's and R47's routes and served
  as they are: a request whose `Authorization` header isn't `Bearer <FACTORY_OPERATOR_TOKEN>`, compared in constant
  time, is answered 401 and changes nothing; a body that doesn't validate as the contracts' `PlaybookObserved`
  ([contracts](contracts.md) R23), 422. The name in the path is the `Playbook`'s. A valid one is a unit (R2) under the
  lock: for a call that doesn't say `deleted`, R58's check, then R59 or R60; for one that does, R61; its reads and
  writes in one transaction, R60's too, which writes nothing but reads the name's row. Once that transaction has
  committed, and only then, the playbook the orchestrator decides with under the name is the record's current version
  of it, loaded as R62 loads one; without one, or when that load fails, none, whatever the name (D55); then the
  answer, 200 with the contracts' `PlaybookAnswer`. So at the end of every playbook
  unit answered 200, memory follows the record for its name, also after an earlier unit whose commit a lost connection
  answered 503. A database failure (D9) is answered 503, changes nothing in memory, and the operator asks again
  ([operator](operator.md) R34).
- **R58** (D51) The check of a call's files, in this order, the first failure its text, a built-in playbook's name
  checked as any other (D55, which replaces its refusal): a name that isn't R1's pattern (lower case letters, digits
  and `-`) fails with the loader's own text for that check, naming the playbook (Christian, Dec 16 2026); a key that
  can't be a file's name (empty, `.`, `..`, or holding a `/` or a NUL) fails, its text naming the key as no file name;
  then a key that starts with a dot is left out, neither checked nor recorded, as the loader leaves such an entry out
  ([playbooks](playbooks.md) D60); a file of the rest whose text holds a NUL fails, its text naming the key, since the
  record's text can't hold one ([store](store.md) R12a) and the recorded files would then give another version. Then
  the playbooks' loader runs on the names and texts, unchanged, with the checks and the version it gives a folder
  ([playbooks](playbooks.md) R5, R6, D61), its first failure the text, its file named by its key in `files` (a failure
  of the playbook itself by the playbook's name). Nothing is written to a file system (Christian, Dec 18 2026): until
  then the files were written into a temporary folder for the loader, a key the file system refused as a name
  (`ENAMETOOLONG`, `EINVAL` or `EILSEQ`) failed the check, and any other error of that file system failed the call
  with a 500; a key longer than 255 bytes is now a name like any other.
- **R59** (D51) A version that passes R58: in the call's transaction its files are recorded under its name and version
  in `playbook_versions` when that pair isn't there yet ([store](store.md) R37), and when it isn't the name's current
  version, the name's row of `playbooks` gets it as current, `changed_at` now ([store](store.md) R38); once that has
  committed, the playbooks the orchestrator decides with hold it under its name (R57), in place of the version before
  it. From the next unit on, every use of the playbook takes it: a new run's checks and first job (R48, R7), a task's
  next decision (R30) and `start_job` (R34); nothing is pinned. A version that is the name's current one already writes
  nothing. The answer: `ready` true, `playbook_version` the version, no `message`.
- **R60** (D52) A version that fails R58: nothing is written, so the version before it stays in use (R57). The answer:
  `ready` false, `message` the check's text, and `playbook_version` the version the orchestrator decides with under
  that name after the unit, none when it has none, whatever the name (D55).
- **R61** (D51) A call that says `deleted` ([operator](operator.md) R36): in its transaction the name's row of
  `playbooks` loses its current version, the row and the name's versions staying ([store](store.md) R12, R38); once that
  has committed, the name leaves the playbooks the orchestrator decides with (R57), whatever the name (D55). A name
  without a row or without a current version writes nothing. From then on a run naming it is refused (R48: the
  playbook isn't loaded), and a task of it waits at its next decision with R30's question; a job already queued or
  running goes on, its spec rendered, and if it is lost it isn't retried, since its template's `retry` is read from
  the playbook (R29), and its loss is a decision's trigger that waits as above. The answer: `ready` false, no
  `message`, `playbook_version` none.
- **R62** (D52) The start (R1), in this order: the credential (R40); the migrations ([store](store.md) R4); in one
  read-only transaction, each row of `playbooks` with a current version, whatever its name (D55), its files read from
  `playbook_versions`, each checked and loaded as R58 checks a call's and held under its name. Nothing is recorded:
  every version a `Playbook` brings is recorded with its files at its call (R59), and until Dec 18 2026 each start
  recorded the image's built-in playbooks, so that from M10 every version a task, a job or a decision names has its
  files in the record. One that fails a check is skipped, logged as a WARNING naming the playbook, its version and
  the check, and the start goes on without it (D52): it is missing for now (D55). A log line names the playbooks it
  then decides with, `deciding with the playbooks <name>, …`, or says `deciding with no playbook` when it holds none,
  as on a fresh install until the operator has delivered the chart's `Playbook`s. Then, from M12, the record's
  workspaces (R69), then the sync calls' server (R43, R47, R57, from M12 R64), the ready file (R42) and the decisions
  due (R38). It doesn't wait
  for the operator: the record holds every `Playbook`'s current version, since the operator asks again until a call is
  answered and holds a deleted `Playbook` until its delete is ([operator](operator.md) R34, [operator](operator.md)
  R36).
- **R63** (D53) The versions: R48's unit records on the task the version of its playbook that the orchestrator decides
  with then (`tasks.playbook_version`, [store](store.md) R39); R7's first job and R34's `start_job` record on the job,
  in the unit that stores its spec, the version of the playbook that spec was rendered from (`jobs.playbook_version`);
  R29's retry keeps attempt 1's, since it copies attempt 1's spec. A task or a job recorded before M10 has none. R26's
  version on each decision stays as it is.

### M12: workspaces

- **R64** (M12, D56) The workspace call: `POST /workspaces/{name}/sync` on port 8020, beside R43's, R47's and R57's
  routes and served as they are: a request whose `Authorization` header isn't `Bearer <FACTORY_OPERATOR_TOKEN>`,
  compared in constant time, is answered 401 and changes nothing; a body that doesn't validate as the contracts'
  `WorkspaceObserved` ([contracts](contracts.md) R24), 422. The name in the path is the `Workspace`'s. A valid one is a
  unit (R2) under the lock: for a call that doesn't say `deleted`, R65's check, then R66 or R67; for one that does,
  R68; its reads and writes in one transaction, R65's item 9 and R67's too, which write nothing but read the record.
  Once that transaction has committed, and only then, the workspace the orchestrator holds under the name is the
  record's current version of it: the one the call checked (R66), the one it holds already, or one loaded from its
  recorded spec as R69 loads one; without one, or when that load fails, none; then the answer, 200 with the contracts'
  `WorkspaceAnswer`. So at the end of every workspace unit answered 200, memory follows the record for its name, also
  after an earlier unit whose commit a lost connection answered 503. A database failure (D9) is answered 503, changes
  nothing in memory, and the operator asks again ([operator](operator.md) R39). No decision follows the call: a
  version is taken from the next unit on, and a decision due that waited for a repo missing for now (D58) is taken by
  R38's next round.
- **R65** (M12, D56, D57) The check of a call's spec, in `workspaces.py`, which `srt conf check` runs too
  ([clients](clients.md) D23): every failure, in this order; the answer's `message` is the first one, followed by
  ` (and <n> more)` when there are more, and `srt conf check` prints them all:
  1. the name in the path matches the contracts' `NAME_PATTERN` (lower case letters, digits and `-`) and has at most 63
     characters, since it becomes a label's value ([operator](operator.md) R42);
  2. no key and no text of the spec holds a NUL or a lone surrogate (a code point from U+D800 to U+DFFF):
     [store](store.md) R12a would replace it, and the recorded spec would then give another version;
  3. `repos` has at least one repo;
  4. each name of `repos` and of `contextRepos` matches `NAME_PATTERN`, and no name is in both;
  5. each URL, a target's and a context repo's: its scheme `https`, its host one of `repos.FORGES`
     ([playbooks](playbooks.md) D32), and no user name and no password in it, since the URL stands in the record and in
     every job's spec (D59);
  6. each entry of a repo's `context` names a repo of `repos` or of `contextRepos` other than its own;
  7. each entry of a repo's `mcpServers` names a server of the spec's `mcpServers`;
  8. `rules`, when it has a non-blank line, is a bullet list without a heading, which the worker writes after the
     factory's own rules ([worker](worker.md) R31): its first non-blank line a bullet (`- `), every other non-blank line
     a bullet or a continuation (white space first), no line a heading (`#`). An absent `rules`, `""` and a text of
     blank lines alone mean no rules and pass, since the version and the record give an absent one as `""` (below),
     which R69 checks again at every start;
  9. no target is a target of another name's current version in the record ([store](store.md) R43), read in the call's
     transaction, the text naming that workspace; one the orchestrator skipped at its start (R69) counts too.

  It is these checks' one home: until M12's cleanup, `srt conf check`'s checks of `repos.toml`, the catalog and
  `workspace.md` ([clients](clients.md) R2) run its code where they check the same thing. A catalog entry gets no check:
  what an entry may be is [worker](worker.md) D31's rule, for the people who change a `Workspace` ([k8s](k8s.md) D52).
  The version of a spec that passes: the SHA-256, in hex, of the spec as the check read it, each absent optional field
  given its empty value (a repo's `context` and `mcpServers` `[]`, `contextRepos` and `mcpServers` `{}`, `rules` `""`),
  as JSON with its keys sorted, no white space, in UTF-8 (`json.dumps(…, sort_keys=True, separators=(',', ':'),
  ensure_ascii=False)`), so an absent field and an empty one give one version. The record keeps that version beside that
  same object (R66), and nothing computes a version again from the record.
- **R66** (M12, D56) A spec that passes R65: in the call's transaction it is recorded under its name and version in
  `workspace_versions` when that pair isn't there yet ([store](store.md) R42), as the object its version was taken of,
  and when it isn't the name's current version, the name's row of `workspaces` gets it as current, `changed_at` now
  ([store](store.md) R43); once that has committed, the orchestrator holds it under its name (R64), in place of the
  version before it, and its targets are the workspace's (R70). From the next unit on, every use of one of its repos
  takes it: a new run's checks and first job (R48, R7), a task's next decision (R30) and `start_job` (R34); nothing is
  pinned. A version that is the name's current one already writes nothing. The answer: `ready` true,
  `workspace_version` the version, no `message`, and `repos`, `context_repos` and `mcp_servers` the numbers of its
  targets, of its context repos and of its catalog's entries.
- **R67** (M12, D57) A spec that fails R65: nothing is written, so the version before it stays in use (R64). The
  answer: `ready` false, `message` R65's text, and `workspace_version` and the three counts those of the version the
  orchestrator holds under that name after the unit, none when it holds none.
- **R68** (M12, D58) A call that says `deleted` ([operator](operator.md) R41): in its transaction the name's row of
  `workspaces` loses its current version, the row and the name's versions staying ([store](store.md) R12, R43); once
  that has committed, the name leaves the workspaces the orchestrator holds (R64), and its targets are no workspace's
  (R70; until M12's cleanup, the mounted file's when it has them, D60). A name without a row or without a current
  version writes nothing. From then on a run on one of its targets is refused (R48), and a task of one waits at its next
  decision with R30's question (D58), but for a target that, until M12's cleanup, the mounted file serves (D60); a job
  already queued or running goes on with its spec's `workspace` (D59), and the retry of its lost attempt 1 copies that
  spec (R29). The answer: `ready` false, no `message`, and `workspace_version` and the three counts none.
- **R69** (M12, D57) The record's workspaces at the start (R1), after R62's playbooks and before the sync calls'
  server: in one read-only transaction, each row of `workspaces` with a current version ([store](store.md) R43), its
  spec read from `workspace_versions` ([store](store.md) R42), each checked as R65 checks a call's but for its item 9,
  and held under its name with its recorded version, which isn't computed again. Item 9 isn't checked again: each
  version was checked against the others at its call, under the lock, so the record holds no target twice. Nothing is
  recorded. One that fails a check is skipped, logged as a WARNING naming the workspace, its version and the check, and
  the start goes on without it: it is missing for now (D58). A log line names the workspaces it then holds,
  `deciding with the workspaces <name>, …`, or says `deciding with no workspace` when it holds none, as on a fresh
  install until the operator has delivered a deployment's `Workspace`s. Until M12's cleanup the mounted `repos.toml` is
  read as before ([worker](worker.md) D29; a missing one ended the start already, R1). It doesn't wait for the
  operator: the record holds every `Workspace`'s current version, since the operator asks again until a call is
  answered and holds a deleted `Workspace` until its delete is ([operator](operator.md) R39, [operator](operator.md)
  R41).
- **R70** (M12, D58, D60) A repo's workspace, for every use of the repo: a new run's check (R48), its first job (R7), a
  reply's check of its task's job template (R50), a decision (R30) and its `start_job` (R34): the workspace the
  orchestrator holds whose `repos` has the repo as a target, at most one (R65's item 9). Without one, the unit's
  transaction reads the targets of every current version in the record, the keys of each recorded spec's `repos`
  ([store](store.md) R42, R43), which can be read whatever a check now says of that spec: a repo one of them names is
  a repo of a workspace the orchestrator doesn't hold (one its start skipped, R69, or one whose recorded version a call
  answered 503 hasn't brought into memory yet, R64), and it never comes from the mounted file; until M12's cleanup, a
  repo that no current version names comes from the mounted `repos.toml` when it has the repo, whole (D60); else the
  repo has none. The render takes the workspace ([playbooks](playbooks.md) D65): the forge from its URL, the repo's MCP
  servers from its repo's `mcpServers`, and the job's `workspace` field (D59), which holds the catalog entry of every
  server the merged `tools.mcp_servers` names ([playbooks](playbooks.md) D43); a server the catalog lacks is a rendering
  error naming it ([playbooks](playbooks.md) R7), the first job's question (R7) or the decision's verdict (R33). A repo
  with none: a new run is refused with the reason, in the API's words ([api](api.md) R34), `no workspace has the repo
  '<name>': recorded: <names>`, the list api R34 gives: the targets of every current version in the record, which the
  unit's transaction reads already, and, until M12's cleanup, the mounted file's repos, each once and sorted, or `none`;
  a repo with none is in neither. A repo of a workspace not held, once the 15 minutes below have passed: a new run is
  refused with the reason `the workspace '<workspace>' of the repo '<name>': the orchestrator doesn't hold its recorded
  version`, naming the workspace to look at; why it isn't held is in R69's WARNING and the `Workspace`'s `Ready`, or,
  after a workspace call answered 503, in its `WorkspaceCallFailed` event ([operator](operator.md) R39), until the
  operator's next call (R64). In both, a reply whose task has a job template is refused with the same reason and
  recorded as refused (R50, R6a), and a decision asks R30's question with that text; the API, which reads the record,
  refuses only a repo with none ([api](api.md) R34). (D58) For 15 minutes after the start, D55's constant, a repo of a
  workspace the orchestrator doesn't hold is missing for now: a new run of it is answered 503 with nothing written (R47,
  R48); a reply's check takes it as known, so the reply is taken and the decision it triggers waits, as a reply goes
  through for a playbook missing for now (D55); and a decision due of a task of it stays due, logged as a WARNING naming
  the task and the repo (R30). Once those minutes have passed it is refused and asks as above. A repo with none is
  refused at once, within those minutes too, as an unknown playbook is (D55). Both checks come after the playbook's
  (R30, R48). A lost job's retry needs no workspace: it copies attempt 1's spec (R29).
- **R71** (M12, D59) The workspaces and their versions: R48's unit records on the task the name and version of the
  workspace R70 gives its repo then (`tasks.workspace`, `tasks.workspace_version`, [store](store.md) R44), none for a
  repo from the mounted file (D60); R7's first job and R34's `start_job` record on the job, in the unit that stores its
  spec, the name and version of its spec's `workspace` (`jobs.workspace`, `jobs.workspace_version`), none for a job
  without one; R29's retry keeps attempt 1's, since it copies attempt 1's spec. A task or a job recorded before M12 has
  none, and a task keeps its own when its repo later moves to another workspace. R53's answer carries the task's
  `workspace`.

## Not in scope

- The router's own read-only tools (DESIGN.md "The router": later), and the Linear adapter (M4, [linear](linear.md)).
- A check of the real MR through GitLab's API, and a workers' GitLab token that can't merge (D16).
- Deleting a cancelled task's `FactoryJob`s: the operator deletes them (D48, [operator](operator.md) R30). The sync
  calls' token rotated without a restart of the orchestrator and the operator.
- An S3 or AWS identity of the orchestrator's: it uses none (D44).
- (M9) A task from before the API's switch taken over by a run (R49 refuses one named after it); the status events
  replayed to a client ([contracts](contracts.md) D27); a check that a run's or a message's files are in S3 (R48).
- (M9) The cost of a job its task's cancel stopped while it ran: its `Deleted` report carries no outcome (R55;
  [worker](worker.md) R41), so the job's cost stays unset and the task's leaves it out (R18), as for any end without
  an outcome (operator I19, Dec 14 2026; accepted by Christian, Dec 15 2026).
- (M10) Pinning a task to its playbook's version, and a version of a playbook kept in memory beside its current one
  (D51); replaying a decision with the record's version of its playbook ([clients](clients.md) R12 reads folders).
- (M12) Ending a task whose workspace is gone, or whose repo left its workspace: it waits at its next decision (D58);
  pinning a task to its workspace's version, and two versions of one workspace in use at once (D56); a check of the
  MCP catalog's entries, or of a secret written into one instead of a variable ([worker](worker.md) D31); one repo as
  a target in two workspaces (R65's item 9).

## Open checks

All answered.

- **O1** Answered: see R32.
- **O2** Answered: see R32.
- **O3** Answered: see R31 and R32.

## Acceptance

Offline, in CI, with an in-memory store, each task a run brought by the run call (`tests/factory_world.py`); the
scenarios an item names "on Postgres in CI" also with a `PgStore` on CI's Postgres ([store](store.md) I2):

- **A1** `tests/test_factory_orchestrator.py`: R6a and R7 to R10, offline.
- **A2** `tests/test_factory_orchestrator.py`: R6a, R8, R15, R16, R18, D30 and D32, offline; a run to its end, with a
  result and a spec, offline and on Postgres in CI.
- **A3** `tests/test_factory_orchestrator.py`: R1, R19, R20 and R21a, offline.
- **A4** `tests/test_factory_orchestrator.py`: R2 and D9, offline.
- **A5** `tests/test_factory_orchestrator.py`: R7 and R8, offline.
- **A6** `tests/test_factory_worker_job.py`: R8a, offline.

M3's, with the router's call stubbed (a stub `claude` that records its command line, environment and stdin and
returns a decision a test sets, as the worker's tests stub Claude Code):

- **A7** `tests/test_factory_orchestrator.py`, `tests/test_factory_router.py`: R18, R26 and R30 to R35, offline.
- **A8** `tests/test_factory_orchestrator.py`: R8, R9, R15, R16, R18, R19 and R38, offline.
- **A9** `tests/test_factory_orchestrator.py`, `tests/test_factory_router.py`: R9, R33 to R35 and
  [playbooks](playbooks.md) R9, R13, R18, D18 and D26, offline.
- **A10** `tests/test_factory_orchestrator.py`: R29, offline; a lost job's retry, and that of one whose stored spec no
  longer validates (R21a, R53), offline and on Postgres in CI.
- **A11** `tests/test_factory_orchestrator.py`: R10 and R44, offline.
- **A12** `tests/test_factory_router.py`, `tests/test_factory_orchestrator.py`, `tests/test_factory_playbooks.py`: R31,
  R35 to R37, D31 and D33, offline.
- **A13** `tests/test_factory_router.py`, `tests/test_factory_orchestrator.py`, `tests/test_factory_k8s.py`: R7, R23,
  R30, R32, R40, D29, [playbooks](playbooks.md) R7 to R9 and [k8s](k8s.md) A2, offline.
- **A14** `tests/test_factory_orchestrator.py`, `tests/test_factory_router.py`: R8, R9, R35, R41 and D32, offline.
- **A15** `tests/test_factory_orchestrator.py`: R42, offline.

M7's:

- **A16** `tests/test_factory_orchestrator.py`: R1, R2, R19, R20, R21a, R29 and R34, offline.
- **A17** `tests/test_factory_orchestrator.py`: R43, R44, D36 and D42, offline.
- **A18** Removed (M9's cleanup): R45 and D38 went.
- **A19** Removed (M9's cleanup): the orchestrator builds no `FactoryJob`; the operator's is checked against its
  definition by [operator](operator.md) R22's build.
- **A20** (M8) `tests/test_factory_orchestrator.py`: R44's start report, outcomes, `Deleted` and ends without an
  outcome, offline. Its S3 cases (R1's S3 settings and bucket check, R46's read of S3, D43) were replaced by A21 (M8b's
  cleanup).
- **A21** (M8b) `tests/test_factory_orchestrator.py`: R46 from the report's `result`, R43 without the 503 for S3, R1
  without S3, and D44, offline; a result with a lone surrogate ([store](store.md) R12a) offline and on Postgres in CI.
- **A22** (M9) `tests/test_factory_orchestrator.py`: R47 to R56 and D45 to D50, with R7's, R10's, R20's, R22's, R38's
  and R44's changes, and R1's start without the broker, Kubernetes' variables or a token file (D49), offline; a cancel
  of a running task offline and on Postgres in CI.
- **A23** (M10) `tests/test_factory_orchestrator.py`: R57 to R63, D51 to D53 and D55, with R1's, R2's, R7's, R15's,
  R29's, R30's, R34's, R42's, R43's, R44's, R47's and R48's changes, offline; a playbook call, and a run on the version
  it brought, offline and on Postgres in CI. From Dec 18 2026 (D55): a start with an empty record decides with no
  playbook until a call brings one, a recorded `software-change` the loader refuses is missing for now after a start,
  and a deleted `question` is out of use, offline.
- **A24** (M12) `tests/test_factory_orchestrator.py`: R64 and R66 to R71, D56 to D60, with R1's, R2's, R7's, R29's,
  R30's, R34's, R42's, R43's, R47's, R48's, R50's, R53's and R62's changes, offline; a workspace call, and a run on one
  of its repos whose first job's spec carries the workspace's part and whose task and job record its name and version,
  offline and on Postgres in CI; R65's items one by one, and the version of a spec with its optional fields absent and
  empty, in `tests/test_factory_workspaces.py`, offline.

Integration runs with Haiku, with `srt` ([clients](clients.md)):

- **I1** A task to `done`: `srt submit` with M1's I1 job (read a file, a code word) as its template, without its
  `session`, which a template doesn't take ([api](api.md) D35); the job goes from
  `queued` to `finished`, the record holds its run's task once, and the status events come in order, `seq` from 0.
- **I2** A reply resumes: `srt reply` to I1's task gives a second job that resumes the first's session; the model
  recalls the code word; the task is `done` again.
- **I3** A cancel: a task cancelled while its job runs is `cancelled` at once; its `FactoryJob` is deleted, its worker
  stops on SIGTERM and the job is `failed` with `cancelled` (R55); the task stays `cancelled`, and a reply is
  refused.
- **I4** A lost job: the worker's pod killed (`kubectl delete pod --force --grace-period=0`) during the run; once the
  operator reports its end the job is `lost`, the task `failed`, and the stream shows the `JobStatus`.
- **I5** Removed (M8's cleanup): see [operator](operator.md) I8 to I13.
- **I6** Removed (M8's cleanup): see [operator](operator.md) I8 to I13.
- **I7** Removed (M9's cleanup): no commands.
- **I8** A failing job and a reply to it: a template whose schema the model can't satisfy (M1's I5) ends `failed`
  (`no_structured_output`) with a session; a reply resumes that session (R8).
- **I9** A setup failure and a reply to it: a template with a ref that doesn't exist ends `failed` (`setup`) without a
  session; a reply starts a `new` session (D10).
- **I10** Removed (M8's cleanup): see [operator](operator.md) I8 to I13.

M3's, on the image, with the test playbooks on Haiku ([playbooks](playbooks.md) R13, R14). The image holds no
playbooks and the chart installs neither test playbook (D55, [k8s](k8s.md) D51): whoever runs these applies them from
a checkout first (Christian, Dec 18 2026):

```bash
srt playbook render playbooks/test-flow playbooks/test-guards | kubectl -n <namespace> apply --server-side -f -
```

- **I11** (O1, O2, O3) `test-flow` to `done`: `count`, the router asks for the approval of its count, `srt approve`,
  `confirm`, `complete`. Each decision recorded (action, reason, verdict `ok`, cost, duration); each job's template and
  the task's phase in the status stream; nothing under the orchestrator's `~/.claude/projects/`.
- **I12** M3's second acceptance line: `test-guards` with the message "start forbidden": the router's start of a
  template the playbook doesn't allow is refused, then the second call's too, and the task waits with both verdicts.
- **I13** The MR guard: `test-guards` with "start mr with the title Fix `<KEY>-1` in the test": `mr`'s result breaks the
  guard, a `complete` is refused twice, and the task waits; the router's input shows the violation.
- **I14** Approvals: an `srt approve` while `count` runs gets 409; the router's question names the `count` job (R34's
  last line), and `confirm` starts only after an approval of that job.
- **I15** A retry: `count`'s worker pod killed (`kubectl delete pod --force --grace-period=0`) during its run; after 5
  the job is lost once its end is reported, attempt 2 starts in a new session and finishes, and the task goes on.
- **I16** A cancel: a `job`-playbook task with M2's 40 × `sleep 15` template, cancelled while it runs; its worker stops
  within seconds on SIGTERM, its `FactoryJob` deleted, the job `failed` with `cancelled` (R55), its session uploaded,
  the task `cancelled`. I16b: a task cancelled while its job's `FactoryJob` is `Pending` (every slot of the operator's
  limit, `operator.maxRunning` by [k8s](k8s.md) D35, taken by other sleep jobs): the `FactoryJob` is deleted, and the
  job fails with `cancelled` without running.
- **I17** A crash in a decision: the orchestrator's process, `tini`'s child, killed with SIGKILL inside its pod during
  the router's call after `count`, with
  `kubectl exec orchestrator-0 -- pkill -KILL -P 1 -f shibui_runtime.factory.orchestrator`; `tini` exits with it, and
  k8s restarts the container in the same pod. Not a forced delete of the pod: it removes the pod's object at once,
  while its container may still run, so the StatefulSet would start a new pod beside it, which [k8s](k8s.md) D23's
  StatefulSet is there to prevent. Restarted, it takes the decision due up, and one decision is applied.
- **I18** Replay: `srt replay` of I11's task with the checkout's playbooks gives the same actions; with `test-flow`'s
  prose changed in a worktree ("complete after count"), the decision after `count` differs.
- **I19** Removed (Nov 18 2026) with the workspace pin (D20); the workspace file's run is [worker](worker.md) I9.
- **I20** The small playbooks: `srt submit runtime '<a question>'` answers on Sonnet 5.5 and the task is `done`; `srt
  reply` resumes it; `srt submit --template` with M1's I1 job, without its `session` (I1), runs it through `job` to
  `done`.

M3's first acceptance line is [playbooks](playbooks.md) I2.

D30's, by hand on the host:

- **I21** After the deploy of D30's own cost: a new job's own cost in `srt show` equals its transcript's, the `costUSD`
  its `result` events' `model_usage_since_last_result` give. (Before it, on Nov 4 2026, a resume and a fork on Haiku
  with a host-only `cost-check` playbook showed each job's own cost equal to that figure.)

M8b's, after its cleanup ([contracts](contracts.md) D24):

- **I22** A `job` task ends `finished`, its result in the record that of its `JobResult`; the orchestrator's
  environment has no `FACTORY_S3_BUCKET` and no AWS key, and its log no bucket check since its start.

M9's, after its cleanup ([contracts](contracts.md) D28); the runs themselves are [operator](operator.md) I16 to I23:

- **I23** The orchestrator's pod mounts no ServiceAccount token, its environment has no `AMQP_URL`,
  `RABBITMQ_MANAGEMENT_URL` or `FACTORY_WORKER_AMQP_URL`, and its log names no broker since its start; a `job` task
  from `srt submit --follow` runs to `done`, its status events in order, `seq` from 0 without a gap.

M10's, after its third step ([contracts](contracts.md) D31), I26 after its cleanup; the `Playbook`s themselves are
[operator](operator.md) I24 to I28:

- **I24** A task of a test playbook applied as a `Playbook` (its folder printed by `srt playbook render`, applied with
  `kubectl apply`): the task's `playbook_version` and each of its jobs' are the `Playbook`'s `version`, which is the
  folder's ([playbooks](playbooks.md) R6), and no pod of the factory restarted. A change applied while the task waits:
  its next job, after a reply, records the new version.
- **I25** A broken change (the `Playbook`'s `first` naming a template it doesn't have): a new task of it runs on the
  version before, its first job's `playbook_version` that version. Then the orchestrator restarted (its pod deleted):
  its log names the playbook as the record's, and a new task of it runs.
- **I26** After M10's cleanup: nothing is mounted under `/opt/factory/conf/playbooks/` in the orchestrator's pod, and a
  change to a workspace playbook, applied as its `Playbook`, is used by the next task's first job, whose
  `playbook_version` is the new version, with no pod restarted.

M12's, after its fourth step, the switch ([contracts](contracts.md) D36); the `Workspace`s themselves are
[operator](operator.md) I29 to I32:

- **I27** A task on a repo of the deployment's `Workspace`: its `workspace` and `workspace_version` in the record are
  the `Workspace`'s name and `status.version`, and so are its jobs', whose specs carry the `workspace` field. A change
  of the workspace's rules applied while the task waits: its next job, after a reply, records the new version, and its
  workspace file holds the new rule ([worker](worker.md) I18), with no pod of the factory restarted.
- **I28** A second, small `Workspace`, with one target that no other workspace has and, until M12's cleanup, no values
  of the deployment hold (D60), a rule and a context repo of its own: a `job`
  task on that target runs, its job's `workspace` the second's, with that rule and that context repo
  ([worker](worker.md) I18); then the `Workspace` is deleted, and a new task on its target is refused with
  `no workspace has the repo`, by the API's check ([api](api.md) R34) and, for a run applied with `kubectl`, as a run
  `Refused`.
- **I29** The orchestrator restarted (its pod deleted): its log names the record's workspaces, `deciding with the
  workspaces <name>, …`, and a new task on one of their repos runs.

## Stops

- A contract change beyond an added optional field, and beyond [contracts](contracts.md) D7, D9 and D15 and, from M9,
  the run call's shapes and `Source`'s `kubectl` ([contracts](contracts.md) D25, [contracts](contracts.md) D26) and,
  from M12, the workspace call's shapes ([contracts](contracts.md) D35).
- Orchestrator code that names a playbook, a template or a result field (DESIGN.md principle 7; M3's third
  acceptance line).
- A guard the router's decision can get around, or a job that could widen what a later job may do (DESIGN.md
  "Security").
- An AWS change, or a change to the host's workspace file (Christian's).
- Any Kubernetes right (D49); a `FactoryJob`'s or a run's or a message's status, or from M10 a `Playbook`'s and from
  M12 a `Workspace`'s, written by the orchestrator (D36, D45, D51, D56).
- (M9) A `FactoryJob` created by the orchestrator for a task with a run (R56), or a run's input recorded outside the
  run call (D45).
- (M10) A task pinned to its playbook's version, or two versions of one playbook in use at once (D51).
- (M12) A task pinned to its workspace's version, or two versions of one workspace in use at once (D56); a repo's URL,
  context repos, MCP servers or rules taken from anything but the workspace R70 gives it, a job's spec or, until M12's
  cleanup, the mounted file (D59, D60): for example a render that can't reach the workspace the orchestrator holds
  for the task's repo.
