# Store

- **Milestone:** M2; M3 (migration 0002: the router's table, a task's playbook); M4 (a task's Linear issue, migration
  0004, [linear](linear.md) R39; the Linear adapter's record, migration 0005, [linear](linear.md) R38); M5 (Postgres's
  password, k8s); M7 (a job's publication is its `FactoryJob`'s creation, a `queued` job's lease); M8 (migration
  0012, the lease's columns go at M8's cleanup); M9 (migration 0013: the status events and a task's run; the API writes
  no row of a task with a run, D16); M10 (migration 0014: the playbooks' versions and a workspace's current ones, the
  version on each task and job, D17); M9's follow-up (migration 0015: the Linear adapter's foreign keys to `tasks`
  dropped, D18); M12 (migration 0016: the workspaces' versions and the current ones, the workspace on each task and
  job, D20).
- **Status:** its row in [README.md](README.md) ("The specs").
- **Code:** `src/shibui_runtime/factory/store/`: the migrations `migrations/NNNN_<name>.sql` (the tables'
  one home), the runner, the queries the API and the orchestrator share, and `database.py`, the Postgres base and the
  memory base that the store's two backends and the Linear adapter's record's two build on (D11). Who uses it:
  [api.md](api.md), [orchestrator.md](orchestrator.md), and the Linear adapter for the bases, the runner and its own
  tables (R22). Contracts: [contracts.md](contracts.md).

## The task

Postgres is the only record of where a task stands (DESIGN.md, principle 1). This spec says which tables there are, how
the schema is created and changed, and who writes what. The exact columns and types live in the migration files, as
the messages' fields live in `contracts.py`; this document holds what the tables must hold and the rules the SQL can't
express.

## Decisions

- **D1** asyncpg and plain SQL, no ORM; the schema is numbered SQL files applied by a small runner. SQLAlchemy and
  Alembic stay possible later: Alembic can take over an existing schema (Christian, Nov 2 2026: six tables and about
  one migration per milestone, queries that are Postgres-specific anyway, and Alembic's autogenerate needs a live
  database, which the offline suite doesn't have).
- **D2** UUIDs for tasks, jobs and messages, as the contracts use; clients show the first 8 hex digits and accept a
  unique prefix (proposed with this spec; Christian, Nov 2 2026).
- **D3** The tables in M2: `tasks`, `jobs` (one row per job, `attempt` its current attempt), `messages`, `received`
  (every command and result message, by its ID) and `outbox` (the API's commands until the broker has them). The
  router's `decisions` comes with M3's migration (proposed with this spec; Christian, Nov 2 2026).
- **D4** The API inserts a new task, a message and the command that goes with it, in one transaction; every later
  change of a task or a job is the orchestrator's, which owns every state change (DESIGN.md "Orchestrator") (proposed
  with this spec; Christian, Nov 2 2026). The one exception, the Linear adapter's tables, is R14's. From M9 the API
  writes no row of a task with a run, and since M9's cleanup none at all (R36).
- **D5** The factory's Postgres has the database and user `factory` (Christian, Nov 2 2026; the names proposed with this
  spec).
- **D6** Removed (Nov 16 2026): `jobs.second_final_at` went with the second run's tracking (R29; orchestrator R13).
- **D7** M3's migration, `0002`, adds the router's `decisions` and what a task's playbook needs: on `tasks` the
  playbook, the spec, the pinned workspace (its commit and path, dropped by 0009, R30) and the decision due; on `jobs`
  the decision's parameters; on `messages` when the orchestrator took a reply. `tasks.template` stays, for the `job`
  playbook. None of it is specific to a workflow (DESIGN.md principle 7): a workflow's data stays in its jobs' results
  (proposed with this spec; Christian, Nov 3 2026).
- **D8** Migration `0003` records a job's own cost ([orchestrator](orchestrator.md) R18, D30): `jobs.cost_usd` becomes
  the job's own cost, a new column `jobs.session_cost_usd` (double precision, empty until the job reports one) keeps
  the running total its final message reported, and the jobs and tasks recorded before are computed again, in one
  transaction (R1) that data the rule doesn't cover stops (Christian, Nov 4 2026). 0003's rule: a job's
  own cost is its total less its base, at least 0; a new session's base is 0, and a resume's or a fork's the total of
  the newest job of the task before it that reported its source session with a total, or failing that, for a retried
  fork, the same for the session its `resumes_job_id` job reported, or else 0; a job started twice adds each run's own
  cost against the same base; a task's cost is its jobs' own costs and its router calls'. The migration's comments hold
  the detail. Since orchestrator D30 of Nov 15 2026 the worker reports the own cost, and nothing computes a base.
- **D9** (M5) Postgres gets a password of its own, `FACTORY_POSTGRES_PASSWORD` from `docker/.env`: on k8s every pod
  reaches Postgres, a job's included, since the cluster enforces no NetworkPolicy ([k8s](k8s.md) D1). The user and the
  database stay `factory` (Christian, Nov 9 2026: tokens, users and passwords instead of networks; the variable proposed
  with this spec).
- **D10** Migration `0006` records a task's stint ([orchestrator](orchestrator.md) R41, D32): one start and one cost
  base per task, read where the limits are counted, and a flag on a question the router asked at a limit, which
  migration 0011 drops (R32) (Christian, Nov 13 2026). No table of stints, and no stint on a job: a stint's jobs are
  those created since its start, and its cost the task's less its base, so the task's cost stays the one total that
  every client shows.
- **D11** The store and the Linear adapter's record each keep an in-memory backend beside the Postgres one, both built
  on one Postgres base and one memory base (`database.py`), and the memory backends behave like Postgres wherever a
  caller can tell the difference (R25 to R27) (Christian, Nov 15 2026: about 360 tests run offline on them, and they
  are test tools too, `log` ordering commits against publishes and `unavailable` standing for an outage).
- **D12** An update of a row that isn't there raises `LookupError` in all four backends (R25) (Christian, Nov 15
  2026: they disagreed, `PgStore` doing nothing, `MemoryStore` raising `KeyError`, the Linear records `LookupError`).
- **D13** The API reads a task and its timeline in one read-only `REPEATABLE READ` transaction (R27) (Christian, Nov 15
  2026: at `READ COMMITTED` each read sees another moment, so a timeline could mix two states of the task).
- **D14** Migration 0003's data tests go, by R3a; the file stays (Christian, Nov 15 2026: 0003 has run on every
  database, and none older than it exists).
- **D15** A decision's trigger is one typed model, `Trigger` (`base.py`), in `decisions.trigger` and
  `tasks.decision_trigger` alike: its kind and the IDs it names (R18) (Christian, Nov 16 2026: the review of Nov 15
  found three trigger vocabularies, two mappers between them and an untyped dict built in four places). Migration
  0008 rewrites the kinds stored before it (R29).
- **D16** (M9) Migration `0013_runs.sql` adds `status_events` (R34) and `tasks.run_uid` (R35). From M9 the
  orchestrator writes a task that has a run, its messages and their inputs, and every status event; the API writes no
  row (R36). `outbox` and `received` stay, unused since M9's cleanup ([contracts](contracts.md) D29), the record of the
  commands before it (Christian, Dec 10 2026). It amends D4 for a task with a run. Why: the
  orchestrator is the record's only writer once a task is a resource ([orchestrator](orchestrator.md) D45), the status
  stream reads Postgres ([api](api.md) D27), and no component deletes a row (R12), so the two tables keep what they
  hold.
- **D17** (M10) Migration `0014_playbooks.sql` creates `playbook_versions` (R37), every version of a playbook the
  orchestrator loaded, with its files, and `playbooks` (R38), each workspace playbook's current version, and adds
  `tasks.playbook_version` and `jobs.playbook_version` (R39) (Christian, Dec 15 2026). Why: from M10 every version a
  task, a job or a decision names keeps its files in the record, whole, since no row is deleted (R12); a workspace
  playbook's current version is the record's, which the orchestrator loads at its start ([orchestrator](orchestrator.md)
  R62) and the API reads ([api](api.md) D31), so neither needs a ConfigMap. Not taken: one table of the current versions
  alone, updated in place, which leaves an older version's files to Git.
- **D18** Migration `0015_linear_no_task_keys.sql` drops the Linear adapter's three foreign keys to `tasks` (R41)
  (Christian, Dec 18 2026, [linear](linear.md) D31). Why: the adapter links a task at the API's 201, before the
  orchestrator records it ([api](api.md) D26), and a run the orchestrator refuses is never recorded, so a key to
  `tasks` refused the link. It amends R22 and R26 on the record's keys.
- **D19** Every connection of a component's pool limits each statement to 60 seconds, a constant with no setting or
  variable, while the migrations and the wait for their advisory lock at a start keep no limit (R5) (Christian, Dec 18
  2026). Why: the pool's `timeout=10` limited only connecting, so a connection that died without a word (the
  database's node losing its network) held a statement for ever, inside the orchestrator's one lock
  ([orchestrator](orchestrator.md) D1), and nothing else moved. With 60 seconds, one silent transaction holds that lock
  for at most about 2 minutes, the statement's limit and then the rollback's, so a decision whose router calls
  ([orchestrator](orchestrator.md) D13) come before such a transaction stays under the 5 minutes the operator waits for
  a sync call's answer (`SyncCall.TIMEOUT`). Not taken: a setting or an environment variable for it; a limit on the
  migrations, or on the wait for their lock, which a start may rightly need longer than that.
- **D20** (M12) Migration `0016_workspaces.sql` creates `workspace_versions` (R42), every version of a workspace the
  orchestrator took, with its spec, and `workspaces` (R43), each workspace's current version, and adds
  `tasks.workspace`, `tasks.workspace_version`, `jobs.workspace` and `jobs.workspace_version` (R44) (Christian, Dec 20
  2026). Why: as D17 for the playbooks: every version a task or a job names keeps its spec in the record, whole, since
  no row is deleted (R12); a workspace's current version is the record's, which the orchestrator loads at its start
  ([orchestrator](orchestrator.md) R69) and the API reads ([api](api.md) D37), so neither needs a ConfigMap; and a task
  and a job each name their workspace too, since a repo can move from one workspace to another while a task runs.

## Requirements

### The schema

- **R1** A migration is a file `migrations/NNNN_<name>.sql` in the package: four digits from `0001`, without gaps. The
  runner applies the files not yet applied, in order, each in its own transaction together with its row in
  `schema_migrations` (the number, the name, the file's SHA-256, when it was applied).
- **R2** The runner holds a Postgres advisory lock, with one fixed key, while it checks and applies, so the API and the
  orchestrator can both run it at start.
- **R3** An applied migration never changes. The runner compares each applied file's SHA-256 with its row; a mismatch,
  or a row whose file is missing, stops the component's start with an error that names the file. A change to the
  schema is a new file.
- **R3a** An applied migration's data tests go once it has run on every database that held older data; the file stays
  (R3).
- **R4** The API, the orchestrator and the Linear adapter ([linear](linear.md) R2) run the runner at start, before they
  serve or consume anything. A database that doesn't answer within 60 seconds fails the start; k8s restarts the
  component ([k8s](k8s.md) R3).
- **R5** The connection comes from `DATABASE_URL` (`postgresql://factory:<R23's password>@postgres/factory`), as an
  asyncpg pool. The worker never gets it (worker R25). (D19) Every connection of the pool limits each statement,
  `BEGIN`, `COMMIT` and `ROLLBACK` included, to 60 seconds (asyncpg's `command_timeout`, `STATEMENT_TIMEOUT_S` in
  `database.py`, a constant that no setting or variable changes): a statement without an answer by then fails with a
  `TimeoutError`, a database failure ([orchestrator](orchestrator.md) D9); when its connection has gone silent, asyncpg
  drops that connection, so the next transaction gets a new one. The migrations (R1 to R3) run on a connection of their
  own without the limit, made with the pool within R4's 60 seconds and closed after them: neither a migration nor the
  wait for its lock has one.

### The tables

M2's first migration creates them. Each holds at least:

- **R6** `tasks`: its ID (the `task_id` of every message about it), repo and ref, its template (the job template of
  [api](api.md) R4, as JSON), its state (contracts' `TaskState`), its phase (the `phase` of its newest job's template,
  [playbooks](playbooks.md) R10), its question while it waits, `status_seq` (the next `seq` of the task's status stream,
  contracts R16), its cost (the sum of its jobs' own costs and of its router calls', [orchestrator](orchestrator.md)
  R18, the total across its stints), where it came from (the command's `source`), and when it was created, last
  changed and ended; from 0006 its stint's start and cost base (R24); from 0014 its playbook's version (R39); from
  0016 its workspace and that workspace's version (R44).
- **R7** `jobs`: its ID and task, its kind (`claude`), its template (the name of its playbook's template,
  [playbooks](playbooks.md) R3; `job` for the jobs M2 wrote, R18), its state (contracts' `JobState`), its current
  attempt, its spec (the `ClaudeJob` as published, as JSON), the session it writes to and the job whose session it
  resumes, the session it reported (the `session_id` of its `finished`, or of its `failed`, which the worker sends only
  when the transcript exists), when it was published (from M7, when its `FactoryJob` was created,
  [orchestrator](orchestrator.md) R20; nothing writes it from Dec 18 2026, [orchestrator](orchestrator.md) R51),
  started and ended, the worker, its Claude Code version, its result (JSON), its
  failure's reason and detail, its cost (its own, [orchestrator](orchestrator.md) R18) and from 0003
  `session_cost_usd`, the running total it reported (D8), its turns and duration, its artifact keys (`[]`, the
  column's default, for a job that ends from Dec 18 2026, whose outcome no longer carries them,
  [contracts](contracts.md) D19) and warnings, and the second worker of a job started twice before M8's cleanup (R33),
  which nothing reads from Dec 18 2026 and the API no longer shows ([api](api.md) R8); from 0014 the version of the
  playbook its spec was rendered from (R39); from 0016 the workspace and the version its spec's `workspace` holds
  (R44).
- **R8** `messages`: its ID (the `user_message_id` of a command), its task, its kind (`prompt`, the task's first;
  `reply`; `approval`; `cancel`; `question`, which the factory asked), its text, whether an approval approves, where it
  came from (its `source`, or `factory` for a question), the job it started, whether the orchestrator refused it
  ([orchestrator](orchestrator.md) R6a), and when it was written.
- **R9** `received`: every command the orchestrator took, keyed by its ID (`command_id`; before M8's cleanup also
  every result message, by its `message_id`): the queue, the type, the task, job and attempt it names, its body
  (JSON), its effect, and when it arrived. The effect is `applied`, or why it changed nothing: `stale_attempt`
  (contracts R14), `after_end`, `unknown` (no such task or job) or `refused` (a command the task's state doesn't
  allow). Nothing writes it since M9's cleanup ([contracts](contracts.md) D29); its rows stay (R12, R36).
- **R10** `outbox`: each command the API accepted: its `command_id`, task and type, its body (the command's JSON), when
  it was written and when the broker confirmed it. Nothing writes it since M9's cleanup ([contracts](contracts.md) D29);
  its rows stay (R12, R36).
- **R11** `jobs`, `messages` and `outbox` refer to their task by a foreign key; `inputs` its task and its message
  ([inputs](inputs.md) R8). Indexes serve the queries the specs name: tasks by creation, jobs by task, queued jobs not
  yet published (from M7, without a `FactoryJob`), and outbox rows not yet published.
- **R12** No component deletes a row.
- **R12a** A NUL character, which Postgres refuses in `text` and as `\u0000` in `jsonb`, is replaced by U+FFFD in every
  text, JSON value and JSON key before it is written: a worker's failure detail can carry one from Claude Code's stderr
  (`decode(errors='replace')` keeps it). So is a lone surrogate, every code point from U+D800 to U+DFFF in a Python
  `str`, which Postgres refuses in both too: a worker's result can hold one half of a surrogate pair as its JSON escape
  (`\ud83d` alone). `json.loads` joins an escaped pair into one character, so a whole emoji is written as it is; two
  surrogate code points next to each other in one `str` become two U+FFFD. Both stores and the Linear adapter's
  record, on both backends, replace them. The orchestrator's in-memory copy of a row it wrote holds the text as
  written, the same replacement made, so a status event never carries a NUL or a lone surrogate the record doesn't
  hold.

### Who writes what

- **R13** The API writes no row ([api](api.md) D24, R36): it creates a task and its inputs as resources, which the
  orchestrator records. Before M9's cleanup it wrote a task without a run, its messages with their commands in
  `outbox`, and their `inputs` rows; those rows stay (R12). R14's exception holds here too.
- **R14** Everything else is the orchestrator's: the jobs, every change of a task, the questions, and from M9 a task
  with a run, its messages and their inputs, and `status_events` (R36), from M10 `playbook_versions`, `playbooks`
  and the versions on tasks and jobs (R40), and from M12 `workspace_versions`, `workspaces` and the workspace on tasks
  and jobs (R45); `received`, which it wrote before M9's cleanup, nothing writes any more
  (R9). The one exception is the Linear adapter's tables, the `linear_*` ones (R22): only the
  adapter reads or writes them, and it touches no other ([linear](linear.md) D14).
- **R15** The orchestrator takes a status event's `seq` from the task's `status_seq` and increments it in the
  transaction of the change the event reports ([orchestrator](orchestrator.md) R22); from M9 it writes the event into
  `status_events` in that transaction (R34).

### Deployment

- **R16** The StatefulSet `postgres` (`postgres:16`, [k8s](k8s.md) R3, R5) has its data on a claim on the node of
  its `nodeSelector` ([k8s](k8s.md) D13), the database and user `factory`, the password R23's, and a readiness probe
  (`pg_isready`).

### M3: migration 0002

- **R17** `decisions` ([orchestrator](orchestrator.md) R26): its ID, its task (a foreign key), the trigger (R18's), the
  call's number (1 or 2), the input (JSON), the playbook's
  name and version and the frame's version, the model and the Claude Code version that ran the call, the output (JSON)
  or the call's failure (text), the action, the reason, the verdict, the job or the question message it led to, its
  cost, its duration and when it was written. Indexes: by task and time.
- **R18** `tasks` gains `playbook` (text, not null; the rows M2 wrote get `job`, whose template they carry, and their
  jobs get the template name `job`, so a reply to an M2 task resumes its session, [playbooks](playbooks.md) R9), `spec`
  (text), `workspace` (JSON: the orchestrator's workspace pin, which 0009 drops, R30), `decision_due_at` (a time,
  empty when none is due) and `decision_trigger` (JSON); `template` may be empty (a task whose playbook has no
  `task_template`, [playbooks](playbooks.md) R2). An index on the tasks with a decision due. A trigger (D15) is a JSON
  object with its `kind` and, as text, the IDs it names, and no key for one it doesn't name: `reply` (R8 of the
  orchestrator), `approval` or `rejection` (orchestrator R9, by the message's `approved`), each with `message_id`
  (orchestrator R50); `result` (orchestrator R15, R16) with `job_id` and `attempt` (orchestrator R44); `lost`
  (orchestrator R44) with `job_id` and `attempt`. A trigger stored before M9's cleanup may also carry `received_id`,
  the command or result message that brought it, which nothing writes any more ([contracts](contracts.md) D29); from
  Dec 18 2026 the trigger's model has no such field, so such a trigger loads without it, and the API's answer about
  its decision no longer shows it.
- **R19** `messages` gains `taken_at`, when the orchestrator took a reply or an approval as a decision's trigger
  ([orchestrator](orchestrator.md) R8, R9), so a client can tell a taken reply from one not yet taken
  ([clients](clients.md) R2), and `approves_job_id`, the job a question asks Christian to approve, and that an approval
  or a rejection answering it approves ([orchestrator](orchestrator.md) R9, R34). `jobs` gains `params` (JSON), the
  decision's parameters.
- **R20** The orchestrator writes `decisions` and the new columns; the API only reads them (R13, R14). No component
  deletes a decision.

### M4: migration 0004

- **R21** `0004_linear_issue.sql` adds `tasks.linear_issue` ([linear](linear.md) R39, D13): the task's Linear issue,
  text, empty by default, with no check; the API checks its form ([api](api.md) R5). It changes no row: every task
  before it reads empty, and a nullable column without a default rewrites none. It is written with the new task, by the
  orchestrator (R36), and nothing changes it afterwards: neither store's update of a task takes it.

### M4: migration 0005

- **R22** `0005_linear.sql` creates the Linear adapter's tables, the `linear_*` ones; their content's one home is
  [linear](linear.md) R38. 0015 drops their foreign keys to `tasks` (R41).

### M5: the password

- **R23** (D9) The StatefulSet `postgres` takes `POSTGRES_PASSWORD`, and every `DATABASE_URL` carries it
  (`postgresql://factory:$(FACTORY_POSTGRES_PASSWORD)@postgres/factory`), from the Secret `factory-env`, made from
  `docker/.env`'s `FACTORY_POSTGRES_PASSWORD` ([k8s](k8s.md) R3, R9, R10); `factory` is not the password.
  `POSTGRES_PASSWORD` applies only to an empty volume: a new password is set in the running database first (`ALTER
  USER factory PASSWORD …`, `docs/RUNTIME.md`). By hand, the suites' database (I2) takes the same login, so
  `FACTORY_TEST_DATABASE_URL` carries the password too, on a deployment's Postgres; in CI it takes
  the service's own login (I2).

### Migration 0006: a task's stint

- **R24** (D10) `0006_stints.sql` adds `tasks.stint_started_at` (a time, empty for the first stint, which counts from
  the task's start), `tasks.stint_base_cost_usd` (double precision, not null, default 0: the task's cost when its stint
  started) and `messages.at_limit` (boolean, not null, default false: a question the router asked at a limit, until
  0011 drops it, R32). It changes no row: every task is in its first stint with base 0, and every question is
  unflagged. The orchestrator writes the stint's two ([orchestrator](orchestrator.md) R8, R41); the API's views and the
  clients leave them out.

### The backends (D11)

- **R25** (D12) In the store and in the Linear adapter's record, on Postgres and in memory, every write that changes a
  row by its key raises `LookupError`, naming the table and the key, when the row isn't there: the store's
  `update_task`, `update_job`, `update_message` and `next_status_seq`, and the record's updates ([linear](linear.md)
  R38). An update with no fields does nothing and checks no row. `is_db_failure` doesn't count a `LookupError`
  ([orchestrator](orchestrator.md) D9).
- **R26** The memory backends hold what Postgres would. On every insert and update, after R12a's replacement, each
  JSON column (each dict and list of a row: the store's JSON columns) goes through
  `json.dumps(..., allow_nan=False)` and `json.loads`: an integer key reads back as text and a tuple as a list, each
  object's keys come back in the order `jsonb` gives them, at every depth (the shorter first by its length in UTF-8
  bytes, then by its bytes), and a value `json` can't encode (a UUID, a datetime), NaN or ±Infinity raises a
  `ValueError` naming the column, where asyncpg or Postgres refuses it. The memory store checks the foreign keys: a
  row's task (R11, R17) and a decision's job and message on insert, and `messages.job_id`, R19's `approves_job_id` and
  `jobs.resumes_job_id` on insert and on update; an input's task and message, and its name once per task, on insert
  ([inputs](inputs.md) R8). The memory record checks a link's session (`linear_tasks.session_id`); from 0015 no column
  of the record refers to `tasks` (R41), so it holds no tasks. The rows of the store and of the record hold the columns
  the migrations create and add, less those they drop.
- **R27** (D13) A transaction is read-only with `read_only=True`, on both bases. On a pool it is `REPEATABLE READ` and
  read-only: it reads one snapshot, and Postgres refuses a write in it. On the suites' one connection (I2) it is a
  savepoint, as every transaction there is: a savepoint can't set its own isolation, and one connection sees nothing
  concurrent. In memory, a read-only transaction that changed the tables raises `ValueError` at its end and commits
  nothing. A read-write transaction on Postgres runs at `READ COMMITTED`, each statement seeing what was committed
  before it began, and its writes commit together; in memory one transaction runs at a time, so every one is serial.
  The API reads `GET /tasks/{id}` and the event stream's `state` in one read-only transaction ([api](api.md) R8).

### Migration 0007: a column of the Linear record dropped

- **R28** `0007_linear_no_sending.sql` drops `linear_prompts.sending`, in one statement: the Linear adapter keeps
  nothing of a write to the API before its answer ([linear](linear.md) R10, D25, R38). Postgres drops a column in its
  catalog only: no row is rewritten, and its `ACCESS EXCLUSIVE` lock lasts a moment. Accepted (Christian, Nov 16
  2026): during the rollout, an adapter pod of the image before it, still running after another applied 0007, names
  the dropped column in its inserts, so its deliveries answer 500 until it is gone, and Linear retries them, or the
  sweep finds them ([linear](linear.md) R6, R35). Accepted too, and the deploy's order stays (Christian, Nov 16 2026):
  a deploy rolls the `api` Deployment and the `linear` StatefulSet together, so a new adapter pod may call an
  API pod of the image before it, which refuses `request_id` ([api](api.md) R25) on a reply, an approval and a cancel
  with a 422, so that the prompt ends `refused` with that error, and ignores it on a new task, so that a start whose
  answer is lost in that window may start a second task on its retry ([linear](linear.md) R10).

### Migration 0008: one typed trigger, no second runs

- **R29** `0008_triggers_and_second_runs.sql`, in one transaction (R1):
  - rewrites the kind of every stored trigger (D15, R18), in `decisions.trigger` and `tasks.decision_trigger`: a
    `message` becomes `reply`, and an `approval` whose message (its `message_id`, compared as text with
    `messages.id`, so that no cast can fail) has `approved` false becomes `rejection`; every other key stays;
  - drops `jobs.second_run_ended`, `jobs.second_final_at` and `jobs.last_message_at`, each in one statement
    ([orchestrator](orchestrator.md) R13 to R17: a second run's end is no longer tracked). Postgres drops a column in
    its catalog only: no row is rewritten, and its lock lasts a moment.

  Accepted (Christian, Nov 16 2026, as R28's window for 0007): until the orchestrator pod of the image before it has
  stopped, a new `api` or `linear` pod may apply 0008 under it. That pod's writes of `jobs.last_message_at` then fail as
  a data error, so each result message it takes in that window is dead-lettered ([orchestrator](orchestrator.md) D9)
  and the job may end `lost`; and it reads the new kinds as unknown, so a plan renders in a new session and a reply
  records no job. Christian merges when no job is running, so no result message falls into that window.

### Migration 0009: the workspace pin's column dropped

- **R30** `0009_no_workspace_pin.sql` drops `tasks.workspace`, in one statement: the orchestrator pins no workspace
  rules any more ([orchestrator](orchestrator.md) R39, removed; [worker](worker.md) D35), and nothing reads or writes
  the column. Postgres drops a column in its catalog only: no row is rewritten, and its lock lasts a moment. The pins of
  earlier tasks go with it; each of their jobs' `context.json` in S3 still records its own. Accepted (Christian, Nov 18
  2026), as R28's window for 0007: until the pods of the image before it have stopped, a new pod may apply 0009 under
  them. An `api` pod of the old image names the dropped column in its insert of a new task, so that task's creation
  answers 500 (the Linear adapter retries it, [linear](linear.md) R8, R10); an `orchestrator` pod of the old image fails
  when it stores a pin, with SQLSTATE 42703, which isn't a database failure, so a `task_created` it takes in that window
  is dead-lettered ([orchestrator](orchestrator.md) D9) and its task stays without a first job. A `linear` pod of the
  old image can't read the new API's task, whose `workspace` the old image's task model requires, so its reads of a
  timeline fail for now and its prompts wait for the next try ([linear](linear.md) R8, R10) until it is replaced.
  Christian merges when no task is being created, no job is running and no task waits on the pin's question, whose
  reply would now go to the router ([orchestrator](orchestrator.md) R8) instead of pinning again.

### Migration 0010: a task's inputs

- **R31** `0010_inputs.sql` creates `inputs`, the files attached to a task; its content's one home is
  [inputs](inputs.md) R8.

### Migration 0011: a question's limit flag dropped

- **R32** `0011_no_limit_flag.sql` drops `messages.at_limit`, in one statement: every reply starts a new stint
  ([orchestrator](orchestrator.md) R8, R41; [playbooks](playbooks.md) D57), and nothing reads or writes the flag.
  Postgres drops a column in its catalog only: no row is rewritten, and its lock lasts a moment. Accepted (Christian,
  Nov 25 2026), as R28's window for 0007 and R29's for 0008: until the pods of the image before it have stopped, a new
  `api` or `linear` pod may apply 0011 under them. Every message is inserted with all of `MessageRow`'s columns
  (`postgres.py`'s `insert_message`, `row.model_dump()`), so an `orchestrator` pod of the old image fails on the
  dropped column for every question it asks in that window, and an `api` pod of the old image answers 500 to every
  message it writes: a new task's prompt, a reply, an approval and a cancel, which the Linear adapter retries
  ([linear](linear.md) R8, R10). No other task runs while the task that brings this change runs, and none during its
  deploy: Christian merges after that task has ended.
- **R33** (M8's cleanup, [contracts](contracts.md) D20) `0012_no_lease.sql` drops `jobs.lease_until`, and with it the
  index `jobs_running_by_lease`, `jobs.last_heartbeat_at` and `jobs.heartbeat_s`, in one `ALTER TABLE`: no job has a
  lease or heartbeats from then on ([orchestrator](orchestrator.md) D42). `jobs.second_worker` stays, the record of the
  jobs started twice before it. Accepted, as R32's window for 0011: until the pods of the image before it have stopped,
  a new pod may apply 0012 under them. An `orchestrator` pod of the old image then fails every unit that records a job
  (`insert_job` writes every column of `JobRow`) or reads or writes a lease: a `task_created`, a `started` or a
  heartbeat is dead-lettered (an undefined column is no database failure, [orchestrator](orchestrator.md) D9), so a task
  created in that window stays `running` without a job and is cancelled by hand; a reply or an approval is taken; while
  the sweep is off ([orchestrator](orchestrator.md) R19a) every message's unit gives the fresh leases first and is
  dead-lettered, a reply's, an approval's and a cancel's included, so such a task is replied to, approved or cancelled
  again by hand; every decision due in that window, a reply's, an approval's, a final message's or a report's, or one
  due already, fails whatever its action, its router call's cost unrecorded, since [orchestrator](orchestrator.md) R30's
  transaction extends the leases first, and so does [orchestrator](orchestrator.md) R30's error path, so the decision
  stays due and the cleanup's orchestrator takes it at its start ([orchestrator](orchestrator.md) R1, R38). An `api` pod
  of the old image reads jobs with `SELECT *` and is unaffected. The cleanup is merged while no job runs
  ([contracts](contracts.md) D20).

### Migration 0013: runs (M9)

- **R34** (D16) `0013_runs.sql` creates `status_events`: its task (a foreign key), its `seq`, the event (a
  `task_status` or a `job_status`, the contracts' `Event`, as JSON) and when it was written; unique on the task and the
  `seq`, which serves [api](api.md) R30's read of a task's rows from a `seq` on. The orchestrator inserts one row for
  each status event, in the transaction of the change it reports, with the `seq` R15 takes
  ([orchestrator](orchestrator.md) R54); the API only reads it ([api](api.md) R30); no row changes (R12). The status
  events before it aren't in it. The memory store behaves as Postgres does (D11): it refuses a task's `seq` twice and
  checks the row's task on insert, as R26 checks the other foreign keys.
- **R35** (D16) `0013_runs.sql` adds `tasks.run_uid`: the `metadata.uid` of the task's `PlaybookRun`
  ([operator](operator.md) R23), a UUID, empty for a task without a run (every task before it, and one that came as a
  command before M9's cleanup). The orchestrator writes it with the task ([orchestrator](orchestrator.md) R48), and
  nothing changes it afterwards: neither store's update of a task takes it. 0013 changes no row: every task before it
  reads empty. Pods of the image before it are unaffected: their rows ignore a column they don't know (`extra='ignore'`
  in `base.py`), and their inserts leave it empty.
- **R36** (D16) Who writes from M9: the orchestrator writes a task (with a run, its `run_uid` set), its prompt and its
  later messages, with their `inputs` rows ([orchestrator](orchestrator.md) R48, R50; [inputs](inputs.md) R8), and
  every row of `status_events` (R34). The API writes no row ([api](api.md) D24, R13), and nothing writes `outbox` or
  `received`, whose rows stay (R12) ([contracts](contracts.md) D29).

### Migration 0014: playbooks (M10)

- **R37** (D17) `0014_playbooks.sql` creates `playbook_versions`: a playbook's `name`, a `version`
  ([playbooks](playbooks.md) R6's SHA-256, in hex), `files` (`jsonb`: an object of each file's name to its text, the
  files the version was taken of, [playbooks](playbooks.md) D60's dot entries left out) and `recorded_at`; its primary
  key the name and the version. The orchestrator inserts a version that isn't there yet: a `Playbook`'s valid version
  ([orchestrator](orchestrator.md) R59), and until Dec 18 2026 at its start each built-in playbook's, the image's
  ([orchestrator](orchestrator.md) R62), whose versions stay; a version already there is left as it is, and no row
  changes (R12). A `Playbook`'s file holds no NUL character, since [orchestrator](orchestrator.md) R58 refuses one, so
  its recorded files give its version again.
- **R38** (D17) `0014_playbooks.sql` creates `playbooks`: a `Playbook`'s `name`, its primary key; its current
  `version`, empty once its `Playbook` was deleted, `name` and `version` a foreign key to `playbook_versions`; and
  `changed_at`. It holds one row per name a `Playbook` ever brought a valid version for, from
  [orchestrator](orchestrator.md) D55 a built-in playbook's name too, whose `Playbook` the chart installs. The
  orchestrator inserts the row or sets its `version` when a valid version isn't the current one
  ([orchestrator](orchestrator.md) R59), and empties `version` for a deleted `Playbook` ([orchestrator](orchestrator.md)
  R61); nothing deletes the row (R12). The memory store behaves as Postgres does (D11): it checks the foreign key on
  insert and on update, as R26 checks the others.
- **R39** (D17) `0014_playbooks.sql` adds `tasks.playbook_version` and `jobs.playbook_version`, text, empty for the rows
  before it: the version of the task's playbook when the task was recorded, and the version of the playbook a job's
  spec was rendered from ([orchestrator](orchestrator.md) R63). The orchestrator writes a task's with the task
  ([orchestrator](orchestrator.md) R48) and a job's with the job ([orchestrator](orchestrator.md) R7, R34); a retry
  keeps it ([orchestrator](orchestrator.md) R29), and nothing changes either afterwards: neither store's update of a
  task or a job takes it. No foreign key: a job names no playbook of its own, and every version the orchestrator writes
  is in `playbook_versions` (R37). 0014 changes no row. Pods of the image before it are unaffected: their rows ignore a
  column they don't know (`extra='ignore'` in `base.py`), and their inserts leave it empty, so a task or a job an
  orchestrator of that image records during the rollout has no version.
- **R40** (D17) Who writes from M10: the orchestrator writes `playbook_versions`, `playbooks` and the two columns
  (R37 to R39); the API reads `playbooks` and `playbook_versions` ([api](api.md) R33) and writes no row (R13).

### Migration 0015: the Linear adapter's keys to `tasks` dropped

- **R41** (D18) `0015_linear_no_task_keys.sql` drops `linear_tasks_task_id_fkey`, `linear_prompts_task_id_fkey` and
  `linear_posts_task_id_fkey`, 0005's foreign keys to `tasks` under Postgres's default names, one `ALTER TABLE … DROP
  CONSTRAINT` each, and nothing else: no row changes, and no column, row or constraint of `tasks`. Dropping a key also
  drops Postgres's internal triggers on `tasks`, and its lock lasts a moment. The key from `linear_tasks.session_id` to
  `linear_sessions` stays ([linear](linear.md) R38). Accepted, as with every migration: a pod of an image before it
  doesn't start on the migrated database (R3, [k8s](k8s.md) D9).

### Migration 0016: workspaces (M12)

- **R42** (M12, D20) `0016_workspaces.sql` creates `workspace_versions`: a workspace's `name`, a `version`
  ([orchestrator](orchestrator.md) R66's SHA-256, in hex), `spec` (`jsonb`: the spec as the orchestrator's check read
  it, each absent optional field given its empty value, the object its version was taken of) and `recorded_at`; its
  primary key the name and the version. The orchestrator inserts a `Workspace`'s valid version that isn't there yet
  ([orchestrator](orchestrator.md) R66); a version already there is left as it is, and no row changes (R12). A
  version's spec holds no NUL character, since [orchestrator](orchestrator.md) R65 refuses one, so R12a changes none of
  it. Nothing computes a version again from a recorded spec: `jsonb` may give a number back in another form than the
  one its version was taken of, and the version stands beside it.
- **R43** (M12, D20) `0016_workspaces.sql` creates `workspaces`: a `Workspace`'s `name`, its primary key; its current
  `version`, empty once its `Workspace` was deleted, `name` and `version` a foreign key to `workspace_versions`; and
  `changed_at`. It holds one row per name a `Workspace` ever brought a valid version for. The orchestrator inserts the
  row or sets its `version` when a valid version isn't the current one ([orchestrator](orchestrator.md) R66), and
  empties `version` for a deleted `Workspace` ([orchestrator](orchestrator.md) R68); nothing deletes the row (R12). The
  memory store behaves as Postgres does (D11): it checks the foreign key on insert and on update, as R26 checks the
  others.
- **R44** (M12, D20) `0016_workspaces.sql` adds `tasks.workspace` and `tasks.workspace_version`, the workspace that had
  the task's repo as a target when the task was recorded and its version then, and `jobs.workspace` and
  `jobs.workspace_version`, the name and the version of the job spec's `workspace` ([contracts](contracts.md) R25);
  text, all four empty for the rows before it and, until M12's cleanup, for a task or a job whose repo came from the
  mounted files ([orchestrator](orchestrator.md) D60). The orchestrator writes a task's with the task
  ([orchestrator](orchestrator.md) R48, R71) and a job's with the job ([orchestrator](orchestrator.md) R7, R34, R71); a
  retry keeps them ([orchestrator](orchestrator.md) R29), and nothing changes any of them afterwards: neither store's
  update of a task or a job takes them. No foreign key, as R39: every version the orchestrator writes is in
  `workspace_versions` (R42), and a task or a job recorded during the rollout by an orchestrator of the image before it
  has none. 0016 changes no row. Running pods of the image before it are unaffected: their rows ignore a column they
  don't know (`extra='ignore'` in `base.py`), and their inserts leave it empty; one of them that starts again on the
  migrated database doesn't start, as with every migration (R3, [k8s](k8s.md) D9).
- **R45** (M12, D20) Who writes from M12: the orchestrator writes `workspace_versions`, `workspaces` and the four
  columns (R42 to R44); the API reads `workspaces` and `workspace_versions` ([api](api.md) R34, R35) and writes no row
  (R13).

## Not in scope

- Pruning old tasks; scheduled backups: by hand for now, later the deployment's infrastructure's.
- Testing only against Postgres: the other suites use the in-memory store (D11, DESIGN.md "S3"); CI runs I2, the
  API's scenarios ([api](api.md)'s acceptance) and the orchestrator's main scenarios ([orchestrator](orchestrator.md)'s
  acceptance) on Postgres against its service.

## Open checks

None.

## Acceptance

Offline, in CI: A1's runner tests against a fake connection; A3's suite against the in-memory store and, as I2,
against Postgres in CI; the others on the migrations' texts, the manifests and the Linear adapter's record:

- **A1** `tests/test_factory_store.py`: R1 to R3, offline.
- **A2** `tests/test_factory_store.py`: R6 to R10, offline.
- **A3** `tests/test_factory_store.py`: R12a (a NUL and a lone surrogate), R15, R18, R19, R25 to R27 (R26's key order
  among them) and D8, offline and on Postgres in CI; R4's start, R5's statement limit and D19 on Postgres in CI, over
  a pool of their own.
- **A4** `tests/test_factory_store.py`: R17 to R19, offline.
- **A5** Removed Nov 15 2026 by R3a (D14).
- **A6** `tests/test_factory_store.py`: R21, offline and on Postgres in CI.
- **A7** `tests/test_factory_linear_record.py`: R22 and [linear](linear.md) A9, offline and on Postgres in CI.
- **A8** `tests/test_factory_k8s.py`: R23 and [k8s](k8s.md) A6, offline.
- **A9** `tests/test_factory_store.py`: R24 and D10, offline and on Postgres in CI.
- **A10** `tests/test_factory_linear_record.py`: R26 and R28, offline and on Postgres in CI.
- **A11** `tests/test_factory_store.py`: R26, R29 and D15, offline and on Postgres in CI.
- **A12** `tests/test_factory_store.py`: R26 and R30, offline and on Postgres in CI.
- **A13** `tests/test_factory_store.py`: R31 and [inputs](inputs.md) A2, offline and on Postgres in CI.
- **A14** `tests/test_factory_store.py`: R26 and R32, offline and on Postgres in CI.
- **A15** (M8's cleanup) `tests/test_factory_store.py`: R26 and R33, offline and on Postgres in CI.
- **A16** (M9) `tests/test_factory_store.py`: R26, R34 to R36 and D16, offline and on Postgres in CI.
- **A17** (M10) `tests/test_factory_store.py`: R26, R37 to R40 and D17, offline and on Postgres in CI.
- **A18** `tests/test_factory_linear_record.py`: R26, R41 and D18, offline and on Postgres in CI.
- **A19** (M12) `tests/test_factory_store.py`: R26, R42 to R45 and D20, offline and on Postgres in CI.

Integration runs:

- **I1** From an empty volume, with the API and the orchestrator started together: `0001` is applied once (one row in
  `schema_migrations`, no error in the other component's log); `\d` shows the tables, foreign keys and indexes of R6
  to R11; a restart applies nothing; an applied file edited by hand stops the start with R3's error.
- **I2** A3's suite against Postgres, and with it the Linear adapter's record's suite (A7, [linear](linear.md) I1) and
  the orchestrator's main scenarios ([orchestrator](orchestrator.md)'s acceptance): a database of its own,
  `factory_test`, which the suites drop and create once per run, before the first test that needs it, and migrate with
  the runner (`tests/factory_pg.py`), named by `FACTORY_TEST_DATABASE_URL`. CI's `test` job runs it on every pipeline
  against a `postgres:16` service with a CI-only login; in CI (`CI` set) the suites fail without the URL instead of
  skipping that side, as they do elsewhere. By hand it is only for a run against a deployment's Postgres. The suites
  refuse a URL whose database isn't `factory_test`, so the factory's own is never touched. Each test runs in a
  transaction that is rolled back, so no test sees another's rows; a test over a pool of its own (R5, R27) commits
  nothing.
- **I3** (M3) `0002` on the factory's own volume, which holds M2's tasks: applied once at the first start of M3's
  image; M2's tasks show as playbook `job` with their templates and their jobs as template `job`, `srt show` still
  reads them, and a reply to one resumes its newest session; I2 again with M3's suite.
- **I4** `0003` on the factory's own volume, after a `pg_dump` of its database: applied once at the first start of the
  image that carries it; the jobs of [playbooks](playbooks.md) I2 get the own costs D8's rule gives from their recorded
  totals, and the task's cost is their own costs and its router calls'; `srt show` reads the task; I2 again.

## Stops

- A table or a column that belongs to one workflow (DESIGN.md, principle 7).
- Anything that needs the old volume's data.
