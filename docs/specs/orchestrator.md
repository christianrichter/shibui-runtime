# Orchestrator

- **Milestone:** M2 (the minimal orchestrator), Linear GAM-213; M3 (the router, the guards, the retry of a lost job,
  the cancel of a running job, the workspace pin), GAM-214; M4 (a task's Linear issue, the MR guard's own issue,
  [linear](linear.md) R42); M5 (k8s, Postgres's password), GAM-206; GAM-264 (the limits per stint, D32, R41);
  GAM-281 (the ready file, R42).
- **Status:** its row in [README.md](README.md) ("The specs"); what was built when is in [HISTORY.md](../HISTORY.md).
- **Code:** `src/shibui_runtime/factory/orchestrator/` (`python -m shibui_runtime.factory.orchestrator`), and from M3
  `src/shibui_runtime/factory/router/` (the router's call, its prompt's frame, the guards; shared with `srt replay`),
  and `src/shibui_runtime/factory/envfile.py` (R40's credentials, read by `srt replay` too, [clients](clients.md) R12).
  The store: [store.md](store.md); the contracts: [contracts.md](contracts.md); the worker: [worker.md](worker.md); the
  playbooks: [playbooks.md](playbooks.md).

## The task

The orchestrator consumes `factory.commands` and `factory.results`, owns every state change in Postgres, and publishes
the jobs and the status events (DESIGN.md "Orchestrator"). It keeps the results and the leases, and marks a job whose
lease ran out lost. After every result of a task's newest job, every lost job that isn't retried, and every reply and
approval, the router, a Haiku call, picks the next step from a closed set of actions, and code checks the pick against
the guards before it carries it out (DESIGN.md principle 3). A new task starts its playbook's first template,
a lost job is retried as its template allows, a cancel stops a running job, and each task reads the workspace rules
at one pinned shibuihq commit. The playbooks themselves are [playbooks.md](playbooks.md)'s.

## Decisions

- **D1** One instance, which applies one change at a time: the commands, the results and the sweep take turns, and a
  change's events are published before the next change starts. The load is a few messages a minute; this keeps each
  task's status events in `seq` order (contracts R16) without row locks (proposed with this spec; Christian, Nov 2
  2026).
- **D2** A new task's one job is rendered from the task's template ([api](api.md) D3) (Christian, Nov 2 2026).
  Replaced by D21: the `job` playbook renders its jobs so ([playbooks](playbooks.md) R4).
- **D3** A reply, when no job of the task is queued or running, starts a job that resumes the task's last session, with
  the reply as its prompt and the template for the rest; a done or failed task runs again (Christian, Nov 2 2026).
  Replaced by D12: a reply goes to the router, and the `job` playbook's prose keeps the rule ([playbooks](playbooks.md)
  R12).
- **D4** A cancel ends the task at once. A queued or running job runs to its end, its result is recorded, and nothing
  follows (Christian, Nov 2 2026). Replaced by D17: the worker stops a running job; its result is still recorded.
- **D5** The lease is 5 × the job's `heartbeat_s` (contracts R13: at least three), from `started` and from each
  heartbeat; a sweep every 30 seconds marks the jobs whose lease ran out lost. A lost job is retried as its template
  declares (D18), or goes to the router. A `finished` or `failed` of that attempt that arrives later is still taken
  (Christian, Nov 2 2026). It is recorded on its job but changes the task only when that job is the task's newest: a
  reply may have started another job meanwhile (narrowed after the spec check; Christian, Nov 2 2026).
- **D6** A task is `running` while its job is queued or running, `done` when the job finishes, `failed` when it fails or
  is lost; a job started twice puts it into `waiting` whatever its state, unless it is cancelled (contracts R15;
  orchestrator R13). An approval is stored and changes nothing (proposed with this spec; Christian, Nov 2 2026).
  Replaced by D12 and D15: the router's decision sets the task's state (R34), and an approval goes to the router;
  `running` while a job is, and R13's `waiting`, stay.
- **D7** A job is published after its row is committed, and the jobs not yet published go out at start and in each
  sweep. A crash between the broker's confirm and its record sends a job twice, and contracts R15 catches the second
  run (proposed with this spec; Christian, Nov 2 2026).
- **D8** At start the orchestrator gives every running job a fresh lease: it took no heartbeats while it was down, and
  its first sweep would otherwise mark those jobs lost (proposed with this spec; Christian, Nov 2 2026). The same holds
  for an outage of its broker or its database while it runs: no sweep while either is unreachable, and every running
  job gets a fresh lease once both are back (after the spec check; Christian, Nov 2 2026).
- **D9** A database failure requeues the message after 5 seconds; any other error with a valid message dead-letters it,
  so that one message can't block its queue (proposed with this spec; Christian, Nov 2 2026). A database failure means
  the database is unreachable, going away or out of resources: a lost connection, a timeout, SQLSTATE class 08
  (connection), 53 (disk full, out of memory, too many connections), 58 (system errors) or 57P01 to 57P03. An
  error about the data (classes 22 and 23, such as a NUL character in a text) is a message's own, and dead-letters it,
  since a requeued message comes back to the head of its queue and would block every heartbeat behind it (from the
  spec check, Nov 2 2026).
- **D10** A reply to a task none of whose jobs reported a session (its first job failed in its setup, or was lost)
  starts a new session, with the reply as its prompt (proposed with this spec; Christian, Nov 2 2026).
- **D11** A third `started` of the same attempt is handled as the second (R13): the job records the newest worker, and
  that run counts as going (taken while implementing, by the implementing session, Nov 2 2026).

M3's decisions:

- **D12** The router decides every step that isn't a deterministic path: after each `finished` or `failed` of a
  task's newest job, after each lost job that isn't retried, and for each reply and approval. It picks one of four
  actions (`start_job`, `ask_user`, `complete`, `fail`); code checks the pick against the guards and carries it out.
  The deterministic paths stay few: a new task starts its playbook's first template, a lost job is retried as its
  template declares, a cancel ends the task (DESIGN.md principle 3, "Orchestrator", "The router"; Christian, Nov 1
  2026).
- **D13** The router's call runs under the orchestrator's lock, so D1 holds: the change that calls for a decision marks
  the task's decision due in its own transaction and is acknowledged; the router is called holding the lock; the
  decision is applied in a second transaction. A decision due left by a crash is taken up at the next start. A call has
  60 seconds; one that fails counts as a broken decision (D22). With two calls a heartbeat waits about two minutes at
  most, inside the 5-minute lease (Christian, Nov 3 2026). Several decisions in a row could still keep heartbeats out
  past a lease, so every decision and every workspace pin, which hold the lock, extends every running job's lease by
  the time it held it (found by the spec check, Nov 3 2026).
- **D14** The router sees each earlier job's template, state and failure reason, and of its result only the fields its
  template's front matter marks for the router (`router_fields`); the newest job's result whole; the messages; the
  earlier decisions' actions and reasons; within a size cap. What a result contains stays in the playbook (Christian,
  Nov 3 2026).
- **D15** Christian's approvals are guards, declared by the playbook ([playbooks](playbooks.md) D9), and the API refuses
  one while a job is queued or running (Christian, Nov 3 2026). An approval counts for the job the question it answers
  asked him to approve: the router's `ask_user` names that job (`approve_job`), and an approval or a rejection of a
  question that names none is refused, by the API and here (R9), since it would approve nothing and the router could
  only guess what it meant (Christian, Nov 3 2026, in !70's review, after a "no" that started a job and a "yes" that
  started an empty fix); a later rejection of the same job undoes an approval. An approval tied to a time, or to the
  newest plan whatever was asked, let a rejection block a re-plan, or a "yes" to another question count for a rejected
  plan (the spec check).
- **D16** The MR guard checks the branch, title and description a job's result reports (`mr_fields`) for any Linear
  issue ID but the task's own, its `linear_issue` ([linear](linear.md) R42), which a task from `srt` or the TUI doesn't
  have. The jobs' tool policies deny merging, approving and force pushes ([playbooks](playbooks.md) R16). The real MR
  isn't read through GitLab's API, and the workers' token is unchanged (Christian, Nov 3 2026, choosing the first of
  three). Deny lists are best effort against a job with Bash and a token, so the review job, which runs any Bash on
  untrusted diffs, runs without the tokens ([worker](worker.md) D22; Christian, Nov 3 2026, after the spec check).
- **D17** A cancel stops a running job: its worker listens for its task's status events and stops the run as at its
  limit, reporting `failed` with the reason `cancelled` ([worker](worker.md) D20; [contracts](contracts.md) D7). A job
  of a task cancelled before it started gets the task's `cancelled` status again when its `started` arrives. An event
  missed during a broker outage leaves the job running to its end (Christian, Nov 3 2026).
- **D18** A lost job is retried once, by code, as attempt 2 of the same job, when its template's `retry` is `fresh` or
  `resume` ([playbooks](playbooks.md) D4); a lost job that isn't retried goes to the router (DESIGN.md "Acknowledgements
  and leases") (proposed with this spec; Christian, Nov 3 2026).
- **D19** The orchestrator runs Claude Code for the router and `git ls-remote` for the workspace pin, so it needs
  `CLAUDE_CODE_OAUTH_TOKEN` and `GITHUB_TOKEN`: it gets `.env.docker` mounted read-only at its host path (on k8s the
  Secret `factory-env-docker-file`, [k8s](k8s.md) R9), and reads those two only, and runs after `tini --`, since as
  PID 1 it ignored SIGTERM ([k8s](k8s.md) D18). This changes
  [api](api.md) D9 for the orchestrator (proposed with this spec; Christian, Nov 3 2026).
- **D20** The workspace rules reach jobs (DESIGN.md "Playbooks", Nov 2 2026): when a task is created the orchestrator
  pins shibuihq's `master`, and every job of the task carries that commit and the shared file's path
  ([worker](worker.md) R31); with the setting unset nothing is pinned (Christian, Nov 3 2026; the pin's mechanics
  proposed with this spec, Christian, the same day). The shared file is `WORKSPACE_SHARED.md` at shibuihq's root, from
  Christian's split of `WORKSPACE.md` (GAM-202 point 5; shibuihq `76fdfba`, Nov 3 2026), which the host loads through
  the link `/home/richter/work/shibui/.claude/CLAUDE.md`, not through an `@` import in `WORKSPACE.md` (a session in a
  repo below the workspace drops an import from outside the repo when it runs headless; checked on Claude Code
  2.1.317), so x500's manifest sets `FACTORY_WORKSPACE_RULES=WORKSPACE_SHARED.md` (Christian, Nov 3 2026).
- **D21** A task carries a playbook ([playbooks](playbooks.md) D7), and its first job is the playbook's `first`
  template, rendered with no decision (Christian, Nov 3 2026).
- **D22** A decision that breaks a guard, or a call that fails, goes back to the router once with the verdict; if the
  second breaks one too, the task waits for Christian with both verdicts as its question (DESIGN.md "Guards"; GAM-214's
  acceptance; the list of guards proposed with this spec, Christian, Nov 3 2026).
- **D23** The decision: `action` and `reason` always; `template`, `params`, `source_job` and `notes` for `start_job`;
  `question` for `ask_user`, asked in the TUI and `srt` (Linear comes in M4), and `approve_job` when it asks for an
  approval (D15); `summary` for `complete`. The router's input is capped at 100,000 characters. The question Christian
  sees is the router's, followed verbatim by the newest job's `user_field`, so the job's own words reach him (proposed
  with this spec; Christian, Nov 3 2026).
- **D24** The router's call is `claude -p` with `--tools ""`, `--json-schema`, `--no-session-persistence`, no hooks, no
  MCP servers, effort `low`, in an empty directory without memory; its cost counts toward the task's (DESIGN.md "The
  router"; the flags proposed with this spec, Christian, Nov 3 2026).
- **D25** A job's budget is the smaller of its template's and what is left of its stint's (R41, D32; before D32, of the
  task's); the MR guard's pattern is the Linear team keys (`GAM-<n>`), not any `ABC-123`, which would match "UTF-8"
  (proposed with this spec; Christian, Nov 3 2026), matched in any case, since Linear's branch names are lower case
  (`gam-213-…`; the spec check).
- **D26** The newest job's `user_field` value in R34's question "as it stands": a string as it is, a list of strings
  one item per line (`- <item>`), any other value as indented JSON, and nothing for an empty value (none, `""`, `[]`,
  `{}`); implement's and fix's `questions` are lists (taken while implementing, by the implementing session, Nov 3
  2026).
- **D27** The router's input (R31) holds a little more than R31 first named: each job and each message carries its
  `created_at`, so the router can tell what came after what (software-change's prose asks "a later reply while no plan
  job has been started"); each template its session mode (`new`, `resume (…)`, `fork`), since a fork needs
  `source_job`; each earlier decision its trigger (a reply's or a rejection's text cut to 200 characters) and the job
  it started, so that after a `research` or an `ask` the router finds the trigger that led to it (!70's review). The
  messages leave out those the factory refused, as the rendering does ([playbooks](playbooks.md) D16): they
  changed nothing (taken while implementing, by the implementing session, Nov 3 2026). The task's first prompt, when
  it is cut, carries `cut` too (D31).
- **D28** The pin's credential (R39, R40): `git -c credential.helper= -c credential.helper=<a shell function that
  prints the token from git's environment> ls-remote <url> refs/heads/master`, with `HOME`, `PATH` and `GITHUB_TOKEN` as
  its environment: the token is in no command line, a URL with it never reaches an error, and every error is redacted
  as well (taken while implementing, by the implementing session, Nov 3 2026). The helper's string is built by the
  function that builds the worker's helpers, [worker](worker.md) D32 (Nov 14 2026).
- **D29** The decisions due at start (R1, R38) are taken once the consumers run, so a message waiting meanwhile goes in
  between, as in a sweep; no decision due is taken while the sweep is off (R19a), since its leases aren't fresh yet;
  and a reply to a task whose pin failed (R8) is taken whether or not the pin works this time (taken while
  implementing, by the implementing session, Nov 3 2026). The first job such a reply starts renders from the task's
  prompt alone, as R7 renders it when the task is created: the pin's questions and the replies to them are the
  factory's exchange, not the task's, and `question`'s `answer`, which takes the newest prompt or reply, would answer
  "try again" (taken while implementing, in !71's review, Nov 3 2026).
- **D30** A job's cost is its own (Christian, Nov 4 2026). A job's `finished` and `failed` carry Claude Code's
  `total_cost_usd` ([worker](worker.md) R19), which for a resumed or forked session is the session's running total,
  every earlier run of it included. Recorded as the job's cost and added to the task's, that total made the task's cost
  much too high, reached guard 3's `max_cost_usd` too early and left every job's budget (R37) too low (found in
  [playbooks](playbooks.md) I2, task 8f5d10db). The total stays on the job as `session_cost_usd`, and its cost is its
  own: the total less a base, at least 0 (R18; [store](store.md) R7, D8, whose migration 0003 computed the jobs and
  tasks recorded before again). I2's jobs, each total as its `finished` reported it (the implement and fix jobs all
  write plan 2's session):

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

  The base is the total of the newest upload of the session the job restores, not of the job it names
  (`resumes_job_id`): the worker restores its source session's newest upload, a fork's too ([worker](worker.md) R12;
  I21), so implement 2, which resumes "plan 2's session", restored a transcript that held implement 1 as well. A job
  that reported the session without a total (a final message without a cost) is passed over, and its spend counts as the
  next job's own. The clamp at 0 covers the cases in which the next resume's total starts below its base, so that job is
  undercounted instead of costing less than nothing. A failed session upload, which the worker takes as a warning
  ([worker](worker.md) R20) while it still sends the session and its total: the next resume restores an older copy, and
  is undercounted by at most what the failed upload's job spent. And a run the worker killed after its result event
  ([worker](worker.md) R19), as when a background command's notice starts another turn after the result: the next
  resume's total leaves that run out, and that job is undercounted by at most what the killed run spent (found in task
  80ce1032, !74; why Claude Code leaves a killed run's total out was not checked). Both undercounts are accepted, and
  the base rule stays (Christian, Nov 4 2026). A job started twice (R13, R17) keeps its first final message's total as
  `session_cost_usd`, but S3 holds whichever run uploaded last, so the next resume's own cost is off by the difference
  between the two runs' spends, in either direction, clamped at 0: an accepted error, and no job of the record was
  started twice (Christian, Nov 4 2026). A lost job reports nothing; when it uploaded its transcript first, the next
  resume's total holds its spend, which then counts as that job's own, and the task's cost stays right. A lost job's
  late result (D5) that arrives after a later job resumed the same session counts the lost job's spend twice, once in
  the later job's own cost and once in its own: that overcount is accepted, and nothing is computed again (Christian,
  Nov 4 2026). A second run's late cost (R17) overcounts the same way: R19b had counted the run as ended, and the cost
  arrives after a later job resumed the session from that run's upload, so that run's spend counts twice; that overcount
  is accepted too (Christian, Nov 4 2026). The base's cases, the fallback through `resumes_job_id` and the 0 included,
  are R18's.
- **D31** The router's input holds the task's text once (Christian, Nov 4 2026). The task's first message of kind
  `prompt`, when its text is longer than 2,000 characters, shows its first 2,000 characters as `text`, and a field of
  its own, `cut`, says so, with the text's full length, and that the task's spec holds the task: `the first 2,000 of
  13,738 characters; the task's spec (task.spec) holds the task`. The note is not appended to `text`, so R31's
  500-character step cuts only the text and the note survives. A prompt of 2,000 characters or fewer is unchanged and
  has no `cut`; every other message, Christian's replies included, stays whole. Until a `spec_field` sets a spec, the
  spec is that prompt ([playbooks](playbooks.md) D5), so an uncut input holds the prompt twice verbatim; once shape has
  written the spec from it, the spec holds the task (found in task 9605a937, !75: its largest input, 91,322 characters
  against the cap of 100,000, held its 13,738-character prompt whole and the 18,072-character spec shape wrote from
  it). The cap and R31's cutting steps and their order stay, and so does the frame (`router/prompt.md`). The cut is the
  router's input's only: a job's rendering context still gets every message whole ([playbooks](playbooks.md) R7).
  The cut is idempotent (a message that has `cut` is left as it is), and `srt replay` applies it to a stored input
  before R31's cap, so a decision stored before this cut shows it too ([clients](clients.md) R12).
- **D32** A playbook's limits count per stint (Christian, Nov 13 2026, GAM-264). Until then they counted over a task's
  whole life, so a task that reached one could run no more, neither after it ended nor at the limit's question: task
  1da9f90d reached its review limit on Nov 10 2026 with one finding open, and only a playbook override on the host
  could go on. The limits stand in for Christian's checkpoint, so a stint starts only from his own message (R8, R41):
  - a reply to a task that is `done` or `failed`, or to a `waiting` task whose newest `question` message the router
    asked at a limit and flagged `at_limit` (R24, R34); the first stint starts with the task. An approval or a
    rejection (R9), a message R8 refuses, and R8's re-pin start none;
  - every limit counts per stint: the jobs per template, the jobs in all, and the cost, the router's calls included.
    There is no ceiling on the whole task, and the code names no playbook (DESIGN.md principle 7), so a reply to an
    ended `question` or `job` task gets fresh limits too;
  - the task's cost stays its total, recorded and shown (R18; [store](store.md) R6): the API, `srt`, the TUI and
    Linear show it, the router sees it beside the stint's, and software-change's summary names it
    ([playbooks](playbooks.md) D42). A stint's cost exists only where a limit is checked: guard 3, `left`, a job's
    budget and `srt replay`'s `left`;
  - a stint's jobs are those created at or after its start: R8 takes a message only while no job is queued or running,
    so the start splits them; a cost that arrives later for an earlier job (a lost job's late result, D5) counts in the
    stint in which it arrives, since the stint's cost is the total less the cost at its start;
  - the flag is the router's (R24, R34), with no other check: a missing flag only brings the limit's question back,
    and a wrong one only gives fresh limits on Christian's own reply. The factory's own questions (R7, R13, R17, R19b,
    R21a, R30, R35, R39) are never flagged.

  The word is "stint", not "round": a round is software-change's review round, a review and its fix (Christian, Nov
  13 2026).

## Requirements

### Start

- **R1** `python -m shibui_runtime.factory.orchestrator`, configured by `DATABASE_URL`, `AMQP_URL` (its user is
  `ORCHESTRATOR_USER`, contracts R4a) and `FACTORY_SWEEP_S` (default 30). At start: the store's migrations ([store](store.md) R4); it declares
  `factory.commands`, `factory.results` with `factory.results-in` bound to it, `factory.jobs.default`, `factory.events`
  and the dead letters (contracts R3);
  it gives every `running` job a fresh lease, now plus 5 × its `heartbeat_s` (D8); it publishes the jobs not yet
  published (R21); then it consumes `factory.commands` and `factory.results`, each with a prefetch of 1. M3: also
  `FACTORY_PLAYBOOKS_DIR` (the playbooks, loaded and checked before anything else, [playbooks](playbooks.md) R5),
  `FACTORY_ENV_FILE` (R40), `FACTORY_WORKSPACE_RULES` (R39, unset by default), `FACTORY_LINEAR_KEYS` (R36, default
  `GAM`) and `FACTORY_ROUTER_TIMEOUT_S` (R32, default 60); a playbook that fails its checks or a missing token exits
  non-zero; after the unpublished jobs, once the consumers run, the decisions due (R38, D29). Between the consumers and
  the decisions due it writes its ready file (R42).
- **R2** One change at a time (D1). Handling a command, a result message or a sweep is one unit: its transaction, then
  the jobs it publishes, then its events, then the message's acknowledgement. The next unit starts after it.

### Every message

- **R3** A message that doesn't validate as a `Command` or a `ResultMessage` (its model, `version`, type) is rejected
  without requeue and logged (contracts R8).
- **R4** Contracts R10: the unit's transaction inserts the message's ID (`command_id`, `message_id`) into `received`,
  with its body and its effect ([store](store.md) R9), as an insert that does nothing on a conflict, not by catching
  the unique violation, which D9 would dead-letter as a data error. An ID that is there already is a repeat: no
  change, and the message is acknowledged.
- **R5** The acknowledgement follows the commit (DESIGN.md "Orchestrator"). A database failure as D9 defines it: the
  message is rejected with requeue after 5 seconds. Any other error with a valid message, a data error included: it is
  rejected without requeue and logged (D9); `factory.dead-letters` keeps it.
- **R6** A command for a task without a row, or a result message for a job without one: recorded as `unknown`, no
  change, logged.
- **R6a** A refused `message` marks its message (its `user_message_id`) as refused ([store](store.md) R8), and a
  refused `task_created` the task's `prompt` message, so that the timeline shows it ([api](api.md) R8) and `srt reply
  --follow` ends ([clients](clients.md) R2). A refused `cancel` names no message (the contracts' `Cancel` carries
  none) and is recorded only in `received`; its task is cancelled already.

### Commands

- **R7** (M3) `task_created` (D21): when `FACTORY_WORKSPACE_RULES` is set, the workspace pin first (R39); then the
  task's first job, its playbook's `first` template rendered as [playbooks](playbooks.md) R7 to R9 give it (a playbook
  with `task_template` renders it from the task's job template, playbooks R4), with no decision: a new `job_id`,
  `attempt` 1, `created_at` now. It is stored `queued`, with its template's name, its spec and session, and published
  (R20); the task's phase becomes the template's (playbooks R10); events: `TaskStatus` (`running`, the phase) and
  `JobStatus` (`queued`). A first job that doesn't render or validate: the task waits with the question "The first job
  of playbook <name> couldn't be rendered: <error>.", which a reply hands to the router (R8). A `task_created` for a
  task that has a job already, or that isn't `running` (a cancel overtook it): `refused`.
- **R8** (M3) `message` (D12): a task in `done`, `failed` or `waiting`, with no job queued or running, no second run
  still going (R13) and no decision due: the message is the trigger of a decision (R30). The unit marks the decision
  due, marks the message taken ([store](store.md) R19), makes the task `running` and clears its question, with a
  `TaskStatus`; the decision follows (R30). When the task is `done` or `failed`, or its newest `question` message has
  `at_limit` (R34), the same unit starts a new stint (R41, D32): the task's stint start becomes the time the message is
  marked taken, and its stint's base its cost then ([store](store.md) R24), with no `TaskStatus` of its own. A task
  whose workspace pin failed (it has no job and no pin while `FACTORY_WORKSPACE_RULES` is set): the pin again, before
  the unit's transaction (R39), and, pinned, the first job as R7 starts it, rendered from the task's prompt alone
  (D29), the message taken; not pinned, the task waits again with R39's question, the message taken too (D29); either
  way no stint starts. Any other task: `refused`. (A job resuming the newest session a job of the task reported,
  passing over one a later job found missing (R8a), is how [playbooks](playbooks.md) R9 finds the session of a
  `resume` template.)
- **R8a** `session_restore` means that the transcript to resume isn't in S3 (worker R12, contracts' `FailureReason`),
  not that S3 failed: the worker sends it for a missing transcript only (`MissingObjectError`), and `setup` for any
  other storage error of the restore, so a passing S3 failure never makes R8 pass over a session that is there.
- **R9** (M3) `approval` (D15): a task in `waiting`, with no job queued or running and no second run still going,
  whose newest question names a job (R34's `approve_job`): the approval, or the rejection, is the trigger of a decision,
  as R8 handles a message, and the unit records that job as the one it approves ([store](store.md) R19). A task whose
  workspace pin failed (R8) refuses it: only a reply pins again. Any other task, one whose newest question names no job
  included: `refused` (R6a marks its message). Every question a task waits on, the factory's (R7, R13, R17, R19b,
  R21a, R30, R35, R39) and the router's (R34), is a `question` message ([store](store.md) R8), with an
  `approves_job_id` only when it names a job (R34's `approve_job`, R35's), so the task's newest `question` message is
  the one it waits on.
- **R10** (M3) `cancel` (D17): a task not yet cancelled becomes `cancelled` and ends, its decision due cleared, with a
  `TaskStatus` (`cancelled`), the event the worker of a queued or running job of the task listens for
  ([worker](worker.md) R30). The jobs' rows stay as they are until their final messages arrive (R15, R16). A cancelled
  task: `refused`.
- **R10a** A command's check reads the task as it is when the command arrives, not as the API saw it.

### Results

- **R11** A result message whose `attempt` isn't its job's current one: `stale_attempt`, no change (contracts R14): a
  late message of a retried job's attempt 1 (R29), or one made by hand.
- **R12** `started`, the first one of the attempt: a `queued` job becomes `running`, with the worker, its Claude Code
  version and `heartbeat_s`, the start time, and `lease_until` now plus 5 × `heartbeat_s` (D5); `JobStatus`
  (`running`). The first `started` of a job that ended already (it came late): `after_end`. M3: when the job's task
  is `cancelled`, the unit also publishes the task's `TaskStatus` (`cancelled`) once more, with the next `seq` and
  nothing else changed, so the job's worker, bound to its task's status events since before `started`, stops the job
  (D17).
- **R13** A second `started` for the same attempt (another `message_id`), contracts R15, of any job of the task: the job
  records the second worker, and its second run counts as going until a second final message of that attempt arrives
  (R17), or until no message of that attempt has arrived for 5 × `heartbeat_s` after the job ended, counted from the
  attempt's last message or the last fresh lease, whichever is later (R19b): a run that dies without a final message, as
  in DESIGN.md's own case (a worker that dies between the confirmed `started` and its acknowledgement), never sends one,
  and a run that is still going sends heartbeats until its final message is confirmed (worker R8). Unless it is
  cancelled, the task goes `waiting` with the question "Job <8 hex digits> attempt <n> was started twice, by <worker>
  and <worker>, and both runs write its session. Once both have ended, reply, or cancel the task. A run that ends
  without a final message is counted as ended at least 5 × <its heartbeat interval> after the last message of that
  attempt (later after an orchestrator restart or outage); `kubectl --context microk8s -n factory get pod <worker>`
  shows whether it still runs (a worker's name is its pod's name, k8s D11).", stored as a `question` message, with a
  `TaskStatus`. While the task waits, its jobs' ends leave it waiting (R15, R16). M3: the unit also clears a decision
  due of the task.
- **R14** `heartbeat` of a running job: `lease_until` is now plus 5 × `heartbeat_s`, and the last heartbeat is recorded.
  Of a job that isn't running: `after_end`, no other change (contracts R12). Every message of a job's current attempt
  records when it arrived, as the attempt's last message, after the job's end too (R19b).
- **R15** `finished` of a job that hasn't ended or is `lost` (D5): it becomes `finished`, with the result, the session
  ID, the cost, turns, duration, artifact keys and warnings, and its end; `JobStatus` (`finished`). M3: the task's spec
  follows the result when the job's template has a `spec_field`, unless a newer job of the task finished with a value
  of one ([playbooks](playbooks.md) D5, R10: the newest value; so a lost job's late result never puts back an older
  spec, and sets it when no newer job gave one; like its cost, R18, and unlike the task's state, D5). Then, when the
  job is the task's newest and the task is `running`, or `waiting` with no job of it whose second run is still going
  (a lost job's late result, D5, after the router asked about the loss): the message is the trigger of a decision
  (R30), marked due in the same unit, and the task is (or becomes) `running` with its question cleared. A `cancelled`
  task, a task waiting for a job started twice, a job that isn't the newest, or a task that is `done` or `failed`:
  recorded only.
- **R16** `failed` of a job that hasn't ended or is `lost`: it becomes `failed`, with the reason and the detail, the
  session ID and the cost when given, the artifact keys, and its end; `JobStatus` (`failed`). M3: then as R15, a
  decision due on the same conditions. A failure with the reason `cancelled` ([contracts](contracts.md) D7) is recorded
  like any other; its task is cancelled, so nothing follows.
- **R17** `finished` or `failed` of a job that is `finished` or `failed` already: `after_end`, no change, except the
  second final message of an attempt started twice (R13), recorded as `applied`: the job records that its second run
  ended, the run's cost is added to the job's and the task's (R18), and a waiting task gets the question "Both runs of
  job <8 hex digits> have ended. Reply, or cancel the task.", stored as a `question` message, with a `TaskStatus`. When
  R19b has counted that run as ended already, only its cost is added, with no question and no `TaskStatus`; a final
  message that then carries no cost changes nothing and is recorded as `after_end`. A reply to this question or R13's
  goes to the router (R8). The second run's cost is its own (R18, D30): both runs restored the same transcript, so it is
  its total less the same base as the first run's, computed again by R18 and not stored, at least 0; the job keeps the
  total of its first final message as `session_cost_usd`, or this run's when the first carried none.
- **R18** A job's cost is its own (D30). A `finished` or `failed` that carries a cost C (Claude Code's
  `total_cost_usd`, for a resume or a fork the session's running total, [worker](worker.md) R19) sets the job's
  `session_cost_usd` to C and its cost to C less its base, at least 0; a final message without a cost changes neither.
  The base, one rule for the orchestrator and [store](store.md) migration 0003:
  - a spec whose session is `new`: 0;
  - `resume` or `fork` of a session S: the `session_cost_usd` of the newest job of the same task, other than this one,
    created before it, whose reported session is S and whose `session_cost_usd` is set, whatever its template (a job
    that reported S without a cost is passed over, and its spend counts as the next job's own). Not the job the spec
    names (`resumes_job_id`): the worker restores S's newest upload ([worker](worker.md) R12), so a fork's base is its
    source job's total only while that job is S's newest reporter;
  - none such, while the job has `resumes_job_id` (R29's `resume` retry of a lost attempt 1 that was a fork, which
    resumes the copy nobody reported): the same on the session the `resumes_job_id` job reported, the fork's own base;
  - none otherwise: 0, with a warning that names the job, once (R17's second run warns only when the first carried no
    cost), except for R29's `resume` retry of a lost attempt 1 that wrote a new session (attempt 2, `resume`, no
    `resumes_job_id`), whose base is 0 by this rule. 0 can only overcount.

  Every error this rule accepts, the cases the clamp at 0 covers among them, and how a lost job's spend counts, are
  D30's. A task's cost is the sum of its jobs' own costs, each added with the final message that carries it, the
  second run's of R17 included, and of its router calls' costs (R32), each added when its call ends. It is the total
  across the task's stints (R41, D32): a new stint changes nothing of it.

### The sweep

- **R19** (M3) Every `FACTORY_SWEEP_S` seconds, as one unit (R2): each `running` job whose `lease_until` has passed
  becomes `lost` and ends, with a `JobStatus` (`lost`); then, unless its task is `cancelled` or `waiting`: attempt 1 of
  a template whose `retry` is `fresh` or `resume` is retried (R29), and any other lost job is the trigger of a decision
  (R30), marked due in the same unit. Then the jobs not yet published go out (R21), then the decisions due (R38).
- **R19a** When the broker connection is lost, or a unit hits a database failure (D9), the sweep stops, and it stays off
  until a unit that gave every `running` job a fresh lease, as at start, has committed. That unit is the orchestrator's
  own, tried every `FACTORY_SWEEP_S` seconds while the broker is up; or a message's unit, which then gives the fresh
  lease first (D8). So the sweep comes back without waiting for a message, and never without a fresh lease.
- **R19b** In the sweep, also: a job whose second run still counts as going (R13), that has ended, and whose attempt's
  last message (R14) is older than 5 × its `heartbeat_s`, records that its second run ended, and a waiting task gets
  R17's question, as a `question` message, with a `TaskStatus`. A fresh lease (R1, R19a) also sets the attempt's
  last-message time of every ended job whose second run still counts as going to now, whatever its age, since no message
  could arrive meanwhile, so an outage or a restart can't make a live second run look ended.

### Publishing

- **R20** A job is published after its unit's commit, persistent and with a confirm (contracts R6, R7), to
  `factory.jobs.<pool>`, and the confirm is recorded. Without the confirm it stays unpublished for the next sweep (D7).
- **R21** At start and in each sweep the `queued` jobs not yet published are published, oldest first.
- **R21a** Each of R21's jobs is validated as a `ClaudeJob` on its own. A stored spec that no longer validates (one an
  older image stored) isn't published: in one unit (R2), the job becomes `failed`, with its end, the `failure_reason`
  `invalid_spec` and as `failure_detail` the validation's errors, each one's dotted location and its message, joined
  with `; ` (as for a rendered spec that doesn't validate, [playbooks](playbooks.md) R8), and a `JobStatus`
  (`failed`); when its task is `running`, the task waits with the question "The <template> job <8 hex digits>
  couldn't be published: its stored spec no longer validates: <the errors>." ("The job <8 hex digits> …" for a job
  without a template), a `question` message that names no job, which a reply hands to the router (R8). A task in
  another state isn't asked: an ended one needs no question, and a waiting one keeps the question it waits on. The
  other jobs are published as R21 has it, and the start (R1) and the sweep (R19) go on (Christian, Nov 15 2026,
  GAM-282).
- **R22** Status events: a `JobStatus` for each change of a job's state (or attempt, R29), a `TaskStatus` for each
  change of a task's state, phase or question (and R12's repeat of `cancelled`), under `task.<task id>.status`
  (contracts R4), transient and without a confirm (contracts R7), after the commit. Each takes its `seq` from the
  task's `status_seq`, which the unit's transaction increments ([store](store.md) R15); an event lost in a crash leaves
  a gap.

### Deployment

- **R23** The StatefulSet `orchestrator` ([k8s](k8s.md) R3, D23): the runtime image with the entrypoint `python3 -m
  shibui_runtime.factory.orchestrator`, `DATABASE_URL` and `AMQP_URL`, with no ports. M3 (D19, which changes
  [api](api.md) D9 for the orchestrator): `tini --` first ([k8s](k8s.md) D18); the Secret `factory-env-docker-file`
  mounted read-only at `/home/richter/work/shibui/runtime/.env.docker`, which `FACTORY_ENV_FILE` names (R40), and no
  other of `.env.docker`'s variables; `FACTORY_LINEAR_KEYS=GAM`; `FACTORY_WORKSPACE_RULES=WORKSPACE_SHARED.md`, the
  shared file of Christian's split (D20). M5: `DATABASE_URL` with Postgres's password ([store](store.md) R23). k8s
  restarts it when it exits.

### M3: the router

- **R24** A decision (D23) validates as the router package's `Decision` model, whose JSON Schema is the call's
  `--json-schema`: `action` (`start_job`, `ask_user`, `complete` or `fail`) and `reason` (not empty), always; for
  `start_job`, `template`, `params` (an object, empty by default), `source_job` (a job's full ID, as R31's history gives
  it, for a template whose session is `fork`) and `notes`; for `ask_user`, `question`, `approve_job` (a job's full
  ID, when the question asks for an approval of it) and `at_limit` (a boolean, false by default: true when the router
  asks because a limit in `task.left` has been reached, R34, R41); for `complete`, `summary`. Fields another action
  uses are ignored.
- **R25** The router's prompt is a frame in the router package (`router/prompt.md`), the same for every playbook: that
  it picks the next step of one task; the four actions and their fields, `ask_user`'s `at_limit` with what Christian's
  reply then does (a new stint with fresh limits, R41); that it picks a template the playbook allows and fills its
  `params`, and that its own words reach a job only as `notes`; that it decides by the playbook's prose;
  then the input (R31) as JSON. The frame's SHA-256 is recorded with each decision, as the playbook's version is.
- **R26** Each call is recorded in `decisions` ([store](store.md) R17) once it ends: a broken call in a transaction of
  its own, an applied one in R34's. The row holds the task; the trigger (the received message, the reply or approval, or
  the lost job and its attempt); the call's number (1 or 2); the input as R31 builds it, structured, so that it can be
  rendered again; the playbook, its version and the frame's; the model and Claude Code's version (`claude --version`,
  read at start); the output (the decision) or the call's failure; the action, the reason and the verdict; the job or
  the question message it led to; its cost, duration and time.
- **R27** `srt replay` ([clients](clients.md) R12) runs a stored decision again: it renders the stored input with R25's
  frame and the playbooks it is given and makes R32's call on the host, with the router package's code, reading the
  stored decisions through the API ([api](api.md) R23), nothing from the store itself, and writing nothing.
- **R28** The router's own words reach a job only as `notes`, in the section [playbooks](playbooks.md) R8 appends, and
  Christian only as `question`; a decision changes the store only through R34 and R35.

### M3: a lost job

- **R29** The retry (D18): a job lost in R19 whose attempt is 1 and whose template's `retry` is `fresh` or `resume`
  becomes attempt 2 of the same job, in the sweep's unit: its spec is attempt 1's with `attempt` 2, `created_at` now,
  and the session `new` with a new ID (`fresh`), or `resume` of the session attempt 1 wrote to (`resume`: the session
  the job writes to: its row's `session_id`, the copy's for a fork); its row takes attempt 2, `queued`, the new spec and
  session, and loses attempt 1's publication, start, end, lease, heartbeat, worker, last message, second worker,
  `second_run_ended` and `second_final_at`; `JobStatus` (`queued`, attempt 2); it is published after the commit (R20);
  the task stays as it was. A message of attempt 1 that arrives afterwards is `stale_attempt` (R11). Attempt 2 lost, or
  a template whose `retry` is `none`: the loss is the trigger of a decision (R19).

### M3: a decision, step by step

- **R30** A change that calls for a decision (R8, R9, R15, R16, R19) marks it due on the task in its own transaction:
  `decision_due_at` and the trigger ([store](store.md) R18). After that unit's jobs, events and acknowledgement (R2),
  still holding the lock (D13), the orchestrator takes the decision: R31's input from a read of the store, R32's call,
  R33's guards, then R34 or R35. While a decision is due its task is `running` with no job queued or running, so a reply
  or an approval is refused (R8, R9; [api](api.md) R9, R10). The decisions due of the start and of a sweep follow R38.
  A database failure during a decision (D9) leaves its decision due set, counts as an outage (R19a), and R38 takes the
  decision up again. Any other error (its playbook no longer loaded, an input that can't be built): the task waits with
  the question "The router's decision failed: <error>. Reply, or cancel the task." (a `question` message, R9), and the
  decision due is cleared.
  The transaction that applies or ends a decision extends every running job's `lease_until` by the time the decision
  held the lock, the calls included (D13), and moves the attempt's last-message time of every ended job whose second
  run still counts as going (R13, R19b) by the same time, since no message of theirs could be taken meanwhile.
- **R31** The input (D14, D23), built from the store, as JSON:
  - the playbook: its name, version and prose, and each template it allows with its `description`, `params` and
    session mode (D27), a resume's naming the triggers it resumes on when it has `on` (`resume (plan) on reply`,
    [playbooks](playbooks.md) R3, D18); its limits and approvals;
  - the task: ID, repo, ref, spec, phase, state, cost (the total, R18), its stint's start (`stint_started_at`, null in
    the first stint) and cost (`stint_cost_usd`), and what is left of its limits in that stint (`left`: jobs in all,
    per template, cost; R41);
  - the history: each job, oldest first, with its ID, template, state, attempt, failure reason, cost, whether it
    reported a session, `created_at` (D27) and, of its result, its template's `router_fields`; the newest job's whole
    result;
  - the messages, oldest first, but those refused (D27): kind, text, source, `approved`, the job an approval, a
    rejection or a question approves (`approves_job_id`), and `created_at`; the task's first `prompt` message, when its
    text is longer than 2,000 characters, shows its first 2,000 characters, with `cut` saying so (D31);
  - the earlier decisions, oldest first: action, template, reason, verdict, and (D27) the trigger and the job it
    started;
  - the trigger: a result names its job by ID (its result is the history's newest, not repeated) and its failure if
    it failed; or the reply, the approval or rejection with its text, or the loss; and the MR guard's verdict on the
    task's newest result that has `mr_fields` (R36).

  At most 100,000 characters. While it is longer, in this order, each step to its end before the next: the older jobs
  lose their result fields, oldest first; the messages are cut to their first 500 characters, oldest first; the earlier
  decisions go, oldest first; the newest result's strings are cut to their first 2,000 characters; the task's spec is
  cut to its first 20,000 characters; the trigger's text (a reply's, an approval's) to its first 2,000; the newest
  result's JSON as a whole to its first 20,000 characters. Each step is noted in the input; a job's own prompt comes
  from the stored messages, not from this input ([playbooks](playbooks.md) R4). An input still longer is a failed call
  (`call: the input is above 100,000 characters`, R35). The stored input is what was sent.
- **R32** The call (D24): `claude -p --model <the playbook's router_model> --tools "" --json-schema <R24's schema>
  --no-session-persistence --strict-mcp-config --output-format json --settings '{"disableAllHooks": true, "env":
  {"CLAUDE_CODE_EFFORT_LEVEL": "low"}}' --effort low`, the prompt on stdin, in a new empty temporary directory that is
  removed afterwards, in an environment of `HOME`, `PATH`, `CLAUDE_CODE_OAUTH_TOKEN`,
  `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` and `DISABLE_AUTOUPDATER=1` only. `HOME` is a second new temporary directory
  holding only the image's onboarding state (`docker/claude.json` as `.claude.json`), so the image's
  `~/.claude/settings.json` (thinking, verbose) and plugins don't take part, and `srt replay` makes the same call
  ([clients](clients.md) R12). After `FACTORY_ROUTER_TIMEOUT_S` (60) it is stopped (SIGINT, then SIGKILL 5 seconds
  later). Its `result` message (the output: one JSON object with the temporary `HOME`, or, if Claude Code writes an
  array, its last element) gives the call's cost, `total_cost_usd`, added to the task's (R18), and the decision,
  `structured_output`. An exit other than 0, a timeout, no result, a subtype other than `success`, or no
  `structured_output`: the call failed, and its verdict is `call: <the detail>` (D22).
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
  5. `render` (`start_job`): the job renders, with the kind of the decision's trigger as [playbooks](playbooks.md) R9
     maps it (a template's session can depend on it, playbooks D18), validates and is at most 1 MiB (playbooks R7, R8);
  6. `mr` (`complete`): the task's newest result that has `mr_fields` passes the MR guard (R36).

  `ask_user` passes guards 3 to 6, and `fail` 2 to 6. A decision that passes all is `ok`.
- **R34** An `ok` decision is applied in one transaction with its record (R26), and the decision due is cleared:
  - `start_job`: the job as [playbooks](playbooks.md) R7 to R9 render it, `queued`, with its template's name, the
    decision's `params`, and the job it resumes or forks; the task `running`, its phase the template's, its question
    cleared; a trigger that is a reply or an approval records the job ([store](store.md) R8); `JobStatus` (`queued`);
    the job published after the commit (R20);
  - `ask_user`: a `question` message, the decision's `question` and, when the newest job's template has a `user_field`
    and its result a value there, a blank line and that value as it stands (D23, D26), with the decision's
    `approve_job` as the job it approves ([store](store.md) R19), and the decision's `at_limit` (R41,
    [store](store.md) R24); when it names one, a last line written by code, "/approve approves <template> job <8 hex
    digits>; /reject rejects it.", so Christian sees what his approval counts for whatever the router wrote; the task
    `waiting` with it;
  - `complete`: the task `done` and ended, the summary on the decision;
  - `fail`: the task `failed` and ended, the reason on the decision;

  each with a `TaskStatus` when the task's state, phase or question changed.
- **R35** A first call whose verdict isn't `ok` is recorded (R26), and a second call follows whose input adds the first
  decision and its verdict, with "Your decision broke a guard: <verdict>. Decide again." (R31's cap and its steps apply
  to that input as a whole). An `ok` second decision is applied (R34). A second broken one is recorded, and in the same
  transaction the task waits with the question "The router's decisions broke the guards twice: 1. <verdict>. 2.
  <verdict>. Reply with what to do, or cancel the task.", a `question` message, and the decision due is cleared. When
  the second verdict is `approval:`, the question also names as its `approve_job` the newest job of that rule's `after`,
  when it has finished, with R34's last line, so an approval can answer it; a first `approval:` verdict on another rule
  names nothing.
- **R36** The MR guard (D16, D25): each string value of a result's `mr_fields` is searched for
  `(?<![A-Za-z0-9])<KEY>-\d+(?!\d)`, for each key in `FACTORY_LINEAR_KEYS` (comma-separated), in any case, so
  `gam-12-fix`, `fix_gam-12` and `gam-12_fix` match (a `\b` would miss the last two: `_` is a word character). A match
  that isn't the task's own Linear issue (its `linear_issue`, compared in any case, [linear](linear.md) R42) is a
  violation, naming the field and the ID. The verdict on the task's newest result that has `mr_fields` goes into the
  router's input (R31) and refuses a `complete` (R33).
- **R37** A job's budget (D25): its `limits.max_budget_usd` is the smaller of its template's (when set) and the
  playbook's `max_cost_usd` less its stint's cost (R41: the task's cost, R18, its router calls' included, less the
  cost at the stint's start; [playbooks](playbooks.md) R8). A stint with nothing left is refused by guard 3 first.
- **R38** At start, after the unpublished jobs (R1), and in each sweep, after its unit (R19): every task with a decision
  due, oldest first, gets its decision (R30), each under the lock on its own, so a message waiting meanwhile goes in
  between, and none while the sweep is off (R19a, D29). Each is taken only if, when its turn comes, the task is still
  `running` with its decision due, no job queued or running and no second run going (a message in between may have
  changed it: R10 and R13 clear a decision due). A decision cut short by a crash or a stop (its decision due still set)
  is taken again from its first call; a first call it had recorded stays recorded.

### M3: the workspace and the credentials

- **R39** The workspace pin (D20): when `FACTORY_WORKSPACE_RULES` (the shared file's path in shibuihq) is set, R7's
  handling, under the lock and before its transaction, resolves shibuihq's `master` with `git ls-remote` against the
  worker's repo map's URL ([worker](worker.md) R9), `GITHUB_TOKEN` as the credential (never in a logged command line or
  error: a credential helper reads it from git's environment, D28), within 30 seconds. The task stores the commit and
  the path (`workspace`, [store](store.md) R18), and every job spec of the task carries `workspace` with the commit and
  the path ([contracts](contracts.md) D8). A failure: the task waits with the question "The workspace rules couldn't be
  pinned: <error>. Reply to try again, or cancel.", with no job; a reply pins again (R8). Unset: nothing is pinned, and
  job specs carry no `workspace`. The unit's transaction extends every running job's `lease_until`, and R19b's clock, by
  the time the pin held the lock, as R30 does.
- **R40** The credentials (D19): the orchestrator reads `FACTORY_ENV_FILE` (an env file, in which `.env.docker` is
  written: `NAME=value` lines, comments and blank lines, `envfile.parse_env`) for `CLAUDE_CODE_OAUTH_TOKEN`, required,
  and `GITHUB_TOKEN`, required when `FACTORY_WORKSPACE_RULES` is set, and for nothing else; it logs neither. The
  router's call gets the first (R32), `git ls-remote` the second, each with `HOME` and `PATH` and nothing else.

### The stints

- **R41** A task's playbook's limits ([playbooks](playbooks.md) R2) count per stint (D32). The first stint starts with
  the task; R8 starts a new one, and nothing else does. The task records its stint's start (`stint_started_at`, empty
  in the first stint) and its cost at that start (`stint_base_cost_usd`, 0 in the first) ([store](store.md) R24).
  - The stint's jobs are the task's jobs whose `created_at` is at or after its start, every job in the first stint.
  - The stint's cost is the task's cost (R18) less its base, so a cost that arrives in a stint counts in it, whatever
    job it is of.
  - Guard 3 (R33.3), `left` (R31), a job's budget (R37) and `srt replay`'s `left` ([clients](clients.md) R12) count
    the stint's jobs and cost; nothing else does. The router's history, the job's rendering context
    ([playbooks](playbooks.md) R7) and the task's cost (R18), which the API, the clients and Linear show, keep every
    job and the total.

### Readiness

- **R42** Once its start has succeeded (R1: the playbooks, the credentials, the migrations, the declarations, the
  fresh lease and the unpublished jobs, and the consumers), and before the decisions due (R38), the orchestrator
  writes `/tmp/ready`, an empty file, which k8s's readiness probe looks for ([k8s](k8s.md) D29). A start that fails
  writes none. Not after the decisions due: they catch their own errors and can take minutes in router calls, which
  would eat into the rollout's 5 minutes ([k8s](k8s.md) R11). The orchestrator never removes the file or writes it
  again, so a crash later on isn't caught (Christian, Nov 15 2026, GAM-281).

## Not in scope

- The router's own read-only tools (DESIGN.md "The router": later), and the Linear adapter (M4, [linear](linear.md)).
- A check of the real MR through GitLab's API, and a workers' GitLab token that can't merge (D16).
- Stopping a job whose cancel event was missed in a broker outage (D17).
- A RabbitMQ volume that is removed: its queued jobs are gone, while their rows stay `queued` and published. A
  recreated pod keeps them: its fixed name, `rabbitmq-0`, finds its node's data on its claim ([k8s](k8s.md) R3, D13).

## Open checks

M2's: none. M3's:

- **O1** Whether Haiku 5.5 takes `--effort low` and the effort in `--settings`: it does, on the host and in the image
  (I11, I13); R32 stands.
- **O2** Whether `--tools ""` with `--json-schema` keeps `StructuredOutput`, and `--no-session-persistence` gives
  `structured_output` and leaves nothing under `~/.claude/projects/`: all three hold (I11); R32 stands.
- **O3** How long a call takes with its input near the cap, against R32's 60 seconds and D13's bound: 3.6 to 11.0 s
  (I11 to I20, [playbooks](playbooks.md) I2); R32's default and R31's cap stand.

## Acceptance

Offline, in CI, with an in-memory store and the fake broker (`tests/factory_fakes.py`). A1 to A6 are M2's; M3 changes
those of the requirements it changes (R7 to R10, R12, R15, R16, R19), which then show M3's behaviour:

- **A1** Each command of R7 to R10 for each task state: the rows, the job published, the events, the effect in
  `received`.
- **A2** Each result message of R11 to R18 for each job state: a duplicate `started` (R13), a heartbeat after the end, a
  late `finished` of a lost job that is the newest and one that isn't (D5), a repeat by ID (R4) that changes nothing; a
  refused reply or `task_created` marks its message, a refused cancel is only in `received` (R6a); a job started twice:
  replies refused until its second run's final message, then the question changes and the run's cost is added (R13,
  R17), or until a lease without any message of the attempt (R19b); a resume that failed with `session_restore` is
  passed over (R8). A job's own cost (R17, R18, D30), the task's the sum of its jobs' own costs and its router calls':
  a new session's equal to its total; a resume's base the newest report of its session, also of another template (an
  implement after another implement resumed plan's session); a fork's base the newest reporter of its source session,
  the source job while it is that, a later resume of it once there is one; a reporter without a cost, a `failed` or a
  `finished` ([contracts](contracts.md) D10), passed over; R29's `resume` retry of a fork (the base through
  `resumes_job_id`) and of a new session (0, no warning); a resume after a job that failed after its upload; no base
  found (0, a warning naming the job); a base above the total, clamped to 0; R17's second run against the same base, and
  after a first final message without a cost; I2's eleven jobs, shape 1 to report, giving D30's table.
- **A3** The sweep: a lease that runs out gives `lost` and a failed task; heartbeats in time keep the job running; the
  unpublished jobs go out at start and in the sweep; an unconfirmed publish stays unpublished; the fresh lease at start
  (R1) and after a broker or database outage, with no sweep meanwhile and the sweep back without any message arriving
  (R19a), each one also restarting R19b's clock of an ended job whose second run counts as going; R17 after R19b adds
  only the cost.
- **A4** R2: a unit's events are published in `seq` order before the next unit starts, and the acknowledgement follows
  the commit; an invalid message is dead-lettered; a lost database connection requeues, a data error dead-letters (D9).
- **A5** The rendering: the `ClaudeJob` of R7 and of R8 validates and carries the template's fields; a resume names the
  latest job that reported a session, after a `finished` and after a `failed` with a session ID; with none (a setup
  failure, a lost job), the session is `new`.
- **A6** R8a, in the worker's tests: a restore that fails with a storage error other than a missing transcript fails
  the job with `setup`; a missing transcript with `session_restore`.

M3's, with the router's call stubbed (a stub `claude` that records its command line, environment and stdin and
returns a decision a test sets, as the worker's tests stub Claude Code) and `git` stubbed:

- **A7** R30 to R35: each action applied (the rows, the events, the published job, the phase); each guard of R33
  refusing in its case; the second call's input with the first verdict; a second broken decision putting the task into
  waiting with both verdicts; a failed call (a timeout, an exit code, no `structured_output`) counted as broken; each
  call recorded (R26) and its cost added to the task's (R18); the question with the job's `user_field` (R34).
- **A8** The triggers: R8 (the message taken, the task `running`, the decision due; the re-pin), R9 (an approval or a
  rejection to a waiting task whose newest question names a job; refused otherwise, one that names none included), R15
  and R16 for the newest job only, a lost job's late result (R15), R19's loss without a retry; a decision due left by a
  crash taken up at start and in the sweep (R38), and not taken for a task an R13 or a cancel changed in between; a
  reply during a decision refused; an error in a decision (its playbook gone) putting the task into waiting; the task's
  spec following a `spec_field` (R15); the router's cost in the task's (R18).
- **A9** The approval guard (R9, R33.2, R33.4, R34): an approval records the job its question named; a rejected plan is
  re-planned (the spec's approval still counts for `plan`) and its rejection keeps `implement` refused; a "yes" or a
  "no" to a question that named no job is refused, also while an older question that named one is in the history; a
  refused approval, an approval of an earlier plan, and a failed or lost newest plan count for nothing; an `ask_user`
  whose `approve_job` isn't the newest job of an approved template, or hasn't finished, is refused; R34's last line
  names the job; R35's question names the job the second `approval:` verdict lacked, and nothing for a first one only;
  no job of `after`: refused; an approval to a task whose pin failed: refused. The trigger a job renders with (R33.5,
  [playbooks](playbooks.md) R9, D18): a reply's decision starts a plan that resumes the newest plan's session, a
  rejection's decision one with a new session, and a trigger of a kind the mapping doesn't know renders a new session
  for a template with `on`. A reply that only asks a question ([playbooks](playbooks.md) R18, D26), through the guards
  as they are: while the task waits on the plan's approval, the reply's `ask_user` naming the same plan as
  `approve_job` passes guard 2, its question message names the plan, and `/approve` then starts implement; the same
  with an `ask` job forking the plan in between.
- **A10** R29: `fresh` and `resume` retries' specs and rows; attempt 2 lost goes to the router; a message of attempt 1
  after the retry is `stale_attempt`; `retry: none` goes to the router.
- **A11** R10 and R12: the cancel's `TaskStatus`; a `started` of a cancelled task's job repeats it with the next `seq`;
  a `failed` with the reason `cancelled` changes nothing more.
- **A12** R36 and R37: `GAM-12`, `gam-12-fix`, `fix_gam-12` and `gam-12_fix` in each of `mr_fields` refused, `UTF-8`,
  `SHA-256` and `XGAM-12` not; a job's budget the smaller value; R31's cap, its shrinking order, and an input that can't
  be shrunk enough as a failed call; R35's second input near the cap, shrunk by R31's steps as a whole. D31: a long
  first prompt cut to 2,000 characters with its `cut`, the spec and the replies whole; a prompt of 2,000 or fewer
  unchanged, without `cut`; the cut idempotent; R31's 500-character step keeps `cut`; an input like 9605a937's (a
  13,738-character prompt, an 18,072-character spec) about 11,700 characters shorter.
- **A13** R32's command line and environment, exactly (`HOME` a temporary directory holding only `.claude.json`), and
  its timeout; the lease extension by a decision's and a pin's hold (R30, R39), and R19b's clock moved with it; R32's
  output as one object and as an array; R39 with a stub `git`: the pin, the job specs' `workspace`, a failure's question
  and a reply that pins again; R40: only the two variables read, neither logged; R7 to R9 of [playbooks](playbooks.md)
  for the first job of each of M3's playbooks; R23's workload: [k8s](k8s.md) A2 (`tini --`, the env file read-only at
  the path `FACTORY_ENV_FILE` names, `FACTORY_WORKSPACE_RULES=WORKSPACE_SHARED.md`).
- **A14** (D32) R41, R8, R24, R34, R35: a reply to a `done` task and to a `failed` one, at all 20 jobs and $10 of
  `question`, starts a stint in R8's unit (its start the message's `taken_at`, after every earlier job, its base the
  task's cost then), the router's `start_job` passes guard 3, its input's `left` is whole beside `stint_cost_usd` 0
  and the total `cost_usd`, and the total goes on rising after it; the router's `ask_user` with `at_limit` stores the
  flag on its question, one without stores false, and a reply to the flagged question starts a stint and the start
  the cost limit refused passes; a reply to an unflagged newest question after a flagged one starts none and guard 3
  refuses both of the router's starts, and R35's question after those two `limit:` verdicts is unflagged; an approval,
  a refused message and the re-pin start none; a job's budget after a new stint is what is left of the stint's. In the
  router's tests, at software-change's limits (review 5 of 5, 40 jobs, $100): guard 3 refuses in the first stint and
  passes once a stint started after those jobs, `left` whole and the history whole; a base of $100 with the task at
  $100.5 gives $0.5 spent to guard 3, `left` and the budget at $99.5, and the input's `cost_usd` 100.5 beside
  `stint_cost_usd` 0.5; a job created at the stint's start is the stint's.
- **A15** R42, with the file's path under the test's directory: a start that fails (a playbook that fails its checks, a
  missing token) writes no file; a start that runs (the in-memory store, a broker connection that answers) has no file
  when the consumers start and has it when the decisions due are taken
  (`test_the_ready_file_once_the_consumers_run`).

Integration runs with Haiku, in Compose, with `srt` ([clients](clients.md)):

- **I1** A task to `done`: `srt submit` with M1's I1 job (read a file, a code word) as its template; the job goes from
  `queued` to `finished`, its lease moves with the heartbeats, `received` holds each message once, and the status
  events come in order, `seq` from 0.
- **I2** A reply resumes: `srt reply` to I1's task gives a second job that resumes the first's session; the model
  recalls the code word; the task is `done` again.
- **I3** A cancel: a task cancelled while its job runs is `cancelled` at once; the job runs to its end and is
  `finished`; the task stays `cancelled`, and a reply gets 409.
- **I4** A lost job: the worker's container killed (`docker kill`) during the run; after 5 × `heartbeat_s` the job is
  `lost`, the task `failed`, and the stream shows the `JobStatus`.
- **I5** A restart: the orchestrator stopped during a job for longer than its lease, and started after the job ended,
  renews the lease (R1), takes the results waiting in `factory.results`, each once, and the job is `finished`, never
  `lost`.
- **I6** Messages made by hand: a second `started` with a new `message_id` (contracts R15) after the job ended puts the
  task into waiting with R13's question; a reply gets 409; a second `finished` of that attempt, by hand, gives R17's
  question, and a reply then resumes the task; a second `started` without a final message is counted as ended after 5 ×
  `heartbeat_s` (R19b); a result with another `attempt` is `stale_attempt`, a heartbeat after the end `after_end`, a
  result for a job that doesn't exist `unknown`, each in `received` with no change.
- **I7** A command with `version` 2, published by hand, lands in `factory.dead-letters` (contracts R8).
- **I8** A failing job and a reply to it: a template whose schema the model can't satisfy (M1's I5) ends `failed`
  (`no_structured_output`) with a session; a reply resumes that session (R8).
- **I9** A setup failure and a reply to it: a template with a ref that doesn't exist ends `failed` (`setup`) without a
  session; a reply starts a `new` session (D10).
- **I10** An outage longer than a lease: RabbitMQ stopped for about 6 minutes after the `started` of a job that streams
  for at least 10 minutes ([clients](clients.md) I1's); no job becomes `lost` (R19a); once the broker is back, the
  heartbeats and the `finished` arrive and the task is `done`. I10b: a short job that ends during an outage of about
  8 minutes; its worker gives up its final message after 5 minutes (worker R21, exit 4); once the broker is back the
  job gets a fresh lease without any message arriving, is `lost` 5 minutes later, and its task `failed`.

M3's, in Compose on the image, with the test playbooks on Haiku ([playbooks](playbooks.md) R13, R14), recorded at the
time with their evidence:

- **I11** (O1, O2, O3) `test-flow` to `done`: `count`, the router asks for the approval of its count, `srt approve`,
  `confirm`, `complete`. Each decision recorded (action, reason, verdict `ok`, cost, duration); each job's template and
  the task's phase in the status stream; nothing under the orchestrator's `~/.claude/projects/`.
- **I12** GAM-214's second acceptance line: `test-guards` with the message "start forbidden": the router's start of a
  template the playbook doesn't allow is refused, then the second call's too, and the task waits with both verdicts.
- **I13** The MR guard: `test-guards` with "start mr with the title Fix GAM-1 in the test": `mr`'s result breaks the
  guard, a `complete` is refused twice, and the task waits; the router's input shows the violation.
- **I14** Approvals: an `srt approve` while `count` runs gets 409; the router's question names the `count` job (R34's
  last line), and `confirm` starts only after an approval of that job.
- **I15** A retry: `count`'s worker container killed (`docker kill`) during its run; after 5 heartbeats the job is
  lost, attempt 2 starts in a new session and finishes, and the task goes on.
- **I16** A cancel: a `job`-playbook task with M2's 40 × `sleep 15` template, cancelled while it runs; its worker stops
  within seconds, the job `failed` with `cancelled`, its session uploaded, the task `cancelled`. I16b: a task cancelled
  while its job waits in the queue (the starter's three slots taken by other sleep jobs): when the job starts, the
  repeated status stops it within seconds.
- **I17** A crash in a decision: the orchestrator killed (`docker kill`) during the router's call after `count`;
  restarted, it takes the decision due up, and one decision is applied.
- **I18** Replay: `srt replay` of I11's task with the image's playbooks gives the same actions; with `test-flow`'s prose
  changed in a worktree ("complete after count"), the decision after `count` differs.
- **I19** The workspace rules (D20): a `question` task in runtime asked for a rule that only the shared file holds (the
  market-cap floors of showcase queries) knows it, and one that only `WORKSPACE.md`'s host-only part holds (the scratch
  directories' table) doesn't; the task's `workspace` holds shibuihq's `master` at its creation, and every job spec of
  the task carries it.
- **I20** The small playbooks: `srt submit runtime '<a question>'` answers on Sonnet 5.5 and the task is `done`; `srt
  reply` resumes it; `srt submit --template` with M1's I1 job runs it through `job` to `done`.

GAM-214's first acceptance line is [playbooks](playbooks.md) I2. Records: the descriptions of !67 (I1 to I10b) and
!73 (I11 to I20, O1 to O3); on the host, `local_state/factory-design/runs/m2/` and `runs/m3/` (`RUNS.md`,
`router-check/`).

D30's, by hand on the host:

- **I21** A resume and a fork on Haiku, with a host-only `cost-check` playbook: `start` (new); `again`, a resume of it;
  `fork`, of `start` while `again` is the session's newest reporter. Each job's own cost equals the run's own cost in
  its result event (`model_usage_since_last_result`), and the fork's base is `again`'s total, as R18 says. Record:
  `local_state/factory-design/runs/own-cost/`.

## Stops

- A contract change beyond an added optional field, and beyond [contracts](contracts.md) D7 to D9.
- Orchestrator code that names a playbook, a template or a result field (DESIGN.md principle 7; GAM-214's third
  acceptance line).
- A guard the router's decision can get around, or a job that could widen what a later job may do (DESIGN.md
  "Security").
- An AWS change, or a change to shibuihq's `WORKSPACE.md` (Christian's, GAM-202).
