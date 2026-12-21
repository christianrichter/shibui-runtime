# Linear adapter

- **Milestone:** M4; M5 (the API's token, k8s); M9 (a task linked at the API's 201, and the gap until its record,
  D31); M12 (the repos' names from the API, D33).
- **Status:** its row in [README.md](README.md) ("The specs").
- **Code:** `src/shibui_runtime/factory/linear/` (`python -m shibui_runtime.factory.linear`), the workload `linear`
  ([k8s](k8s.md) R3), migrations `0004`, `0005`, `0007` and `0015` of the [store](store.md). It is a client of the
  [API](api.md). Every fact about Linear that a requirement rests on, from the spike of Nov 5 2026 and the open
  checks, is in this spec, since a job can't reach the host's records.

## The task

An issue delegated to the factory's Linear app becomes a `software-change` task, or a task of the playbook that a
`playbook:<name>` label on the issue names (D32). The conversation runs in Linear's agent session, the chat next to
the issue: the factory's questions, Christian's answers, his approvals and his stop. Each
job's result becomes a comment on the issue, and the MR names the issue, so that his merge closes it. The workload
`linear` is the only part of the factory that talks to Linear: it answers Linear's webhook, calls the API over
HTTP as `srt` does, and keeps a small record of its own: which session holds which task, and what it has posted.

## Decisions

Christian's seven for M4 (Nov 6 2026), final, numbered as he numbered them:

- **D1** Its own workload, `linear`. Funnel points only at it. It holds the Linear secrets (`.env.linear`, never
  `.env.docker`), answers the webhook, posts the first activity within 10 seconds (later behind another prompt's
  downloads, [inputs](inputs.md) D16), and calls the API over HTTP like `srt`. The API stays off the internet: no
  `/hooks/`, no Linear code, no Linear secret. This changes DESIGN.md, which put `/hooks/` on the API. D13 is the API's
  one addition.
- **D2** A sweep at start, on the cluster, where the Tailscale operator creates the Funnel by itself. The sweep finds
  sessions with no task, since Linear gives up after 3 retries over about 7 hours and may disable the webhook.
- **D3** A delegation starts `software-change`, or the playbook a `playbook:<name>` label names (D32), with the issue's
  title and description as the task text, and only sessions Christian started count. The repo comes from a
  `repo:<name>` label, else a choice of the target repos with buttons.
- **D4** Replaced by D24 (Nov 13 2026).
- **D5** A reply while a job runs is answered and dropped: a short note such as "a job is running, I'll ask when it's
  done". The API refuses it with a 409 anyway ([api](api.md) R9); no queue. Linear holds such a reply until the
  session's next `response` (O5), which a running task never posts, so the sweep finds it (R35), at most
  `FACTORY_LINEAR_SWEEP_S` after it was written, and the note goes out then; the reply's own delivery comes after the
  task's end, R6's key drops it, and R18b closes again the session it reopened (D22).
- **D6** A new session on an issue with an unfinished task (an `@factory` mention, a second delegation) gets "already
  running" and starts nothing. After the task is done it counts as D24's new task.
- **D7** The factory moves the issue to the first started state when the task starts, to In Review once a report has
  marked the MR ready (D29), never back from In Review, and never to Done. The MR names the issue, so Christian's merge
  closes it. That changes `implement`'s and `fix`'s prompts; D13 gives them, and the MR
  guard, the issue.

From the spike (Christian, Nov 5 2026):

- **D8** The chat is the only channel for talking to the factory: answers, approvals, buttons and stop go through the
  agent session. A reply to a result comment reaches nobody.
- **D9** Each job's result is a top-level issue comment, read-only, ending with a link to the chat. Of `shape` and
  `plan` only the approved version goes there, when its approval arrives; every other job's result when the job
  finishes. The versions in between stay in the chat, where each came with its approval question. A small per-template
  mapping renders them, with no playbook change.
- **D10** Questions are answered in free text, with no playbook change. Buttons appear only for choices the adapter
  knows: Approve and Reject, and the repo.
- **D11** Tokens by client credentials: fetched by the process that talks to Linear and again on a 401, never stored.
  The app was installed once by hand; no authorize click or refresh token afterwards. (The spike's proposal said "at its
  start"; R2 lets the service start without Linear, so it is the first call.)
- **D12** The app's webhook subscribes to Agent session events and Permission changes only. So removing Factory as
  delegate or changing a label does nothing: only "Stop session" cancels a task.

From this spec's writing:

- **D13** A task can name its Linear issue: `POST /tasks` gains an optional `linear_issue`, `tasks` a column for it, and
  the API's `Source` the value `linear`, which the contracts already have (Christian, Nov 6 2026). Without it an MR that
  names its issue breaks the guard, and the router starts a `fix` to remove the name. The field is optional: a task
  from `srt` goes on without one. No new endpoint, and no Linear code in the API.

Proposed with this spec and approved by Christian (Nov 6 2026), for what D1 to D7 left open:

- **D14 The record.** Tables of the adapter's own in the factory's Postgres (R38), which only it reads and writes, over
  its own connection; everything about a task itself goes through the API. It answers what the API can't: which session
  holds which task, which prompts were handled, what was posted. A session has many tasks (D24) and an issue many
  sessions (D6), and a session can wait for a repo with no task yet, so columns on `tasks` wouldn't do. So DESIGN.md's
  principle 5 gets one exception. The connection uses the shared `factory` login, so that the adapter keeps to its
  tables is a rule, not a permission: an accepted risk, since the service is reachable from the internet only through
  R4's signature check, and whoever passes it could call the unauthenticated API anyway (until M5; from then on the API
  asks for the token, which the adapter holds, D23).
- **D15 Following a task.** The adapter polls, and doesn't hold streams open. Events are never replayed (contracts R17),
  so a restart has to read the timeline anyway; reading the timeline is then the one path, live and after a restart,
  with no stream to reconnect and no event to miss. What gets posted follows from the timeline and the record (R28), and
  `status_seq` says when to read it (R30). A stored position, the `status_seq` last worked through, is the whole state:
  nothing marks a task as finished with, so a task that comes back after an `srt reply`, or a job that ends after its
  task was cancelled, is seen like any other change. The price is up to 5 seconds of lag (more while a prompt's files
  download, [inputs](inputs.md) D16), which suits a chat, no tool-level progress, and a limit: only the 500 newest
  tasks are looked at, and a linked one nothing of which was posted yet (D31). A `done` or `failed` task can come back
  later: by a reply while its issue is open (D24), or by `srt reply`. One that has left the 500 newest by then isn't
  followed (R30), so nothing of its new run reaches the chat.
- **D16 Not posting twice.** Every activity and comment but the ephemeral lines has a stable key, and from it a
  client-chosen Linear ID (`id` on `agentActivityCreate` and `commentCreate`, a UUID in v4 format). A crash between
  Linear's answer and the record makes the next try send the same ID, which Linear refuses (O1), and the adapter counts
  that as posted. The record alone would double a post in that window; the ID alone would cost a call per item per pass.
  API calls carry an ID since D25, so a call whose answer was lost is sent again with it, and the API takes it once
  (R10).
- **D17 Progress lines.** Three kinds. One ephemeral running line for what is going on now, replaced by the next
  activity, repeated every 10 minutes while a job runs so that the session doesn't go stale (30 minutes, recoverable); a
  job can run for three hours. One persistent job line per ended job, which leaves the history in the chat. Both are
  `thought`s, which never become comments. Short notes that answer Christian (D5). Nothing after a task's end: Linear
  takes a session's state from its last activity, so a `thought` would reopen a session the end closed (O3). Nothing at
  tool level: the timeline doesn't hold it (D15), and a job's tool-level output is its worker's log
  ([worker](worker.md) D52; until M11, `srt follow`'s).
- **D18 One worker.** As in the orchestrator (D1 there): one loop does one thing at a time, so that a prompt and a pass
  never race for a session, and one replica only, on the cluster too. The webhook handler only stores and answers.
- **D19 The cases D1 to D7 don't name.**
  - A reply after `failed` goes as one after `done` does, by D24: the API takes a reply to a failed task as to a done
    one. A reply after `cancelled` starts a new task, since the API refuses a reply to a cancelled task.
  - D6's rule holds whenever a prompt would start a task, in any session: an issue has at most one unfinished task
    through Linear. "Unfinished" is `running` or `waiting`. `srt reply` isn't held to it: with an older task brought
    back beside a newer one in a session, Linear's answers go to the newer (the session's task), and the older one is
    answered from `srt`. Only a deliberate `srt reply` gets there, so that is accepted.
  - A mention on an issue with no task counts as a delegation (D3 names only the delegation, D6 only a mention beside a
    task): the two differ only in the session's first prompt, and what it starts is `shape`, which costs about a dollar
    and goes no further without his approval. A session without an issue (a mention in a document or a project update;
    `AgentSession.issue` is nullable) gets a note and starts nothing.
  - A prompt is judged by what Christian could see when he wrote it, not by the task's state when it arrives: after an
    outage, or since Linear holds a prompt written while a session is busy (O5), a reply written during a job could
    otherwise answer a question he never saw, or an `/approve` approve a plan he never read. So one written before the
    task's newest question reached the chat, or before the task's end, is answered with a note and goes no further
    (R18a).
  - `/go` is no longer an approval: D28.
  - D24's new task, through `/new` or once the issue is closed, starts from `master`, like every task, and a merge not
    yet made isn't in it. A `done` task's end says that `/new` starts a new task from master (R29).
  - D7's move follows Linear's guidance: only from a state of the type `triage`, `backlog` or `unstarted`, so a state of
    the type `started`, `completed`, `canceled` or `duplicate` stays. A follow-up on a merged issue leaves it closed,
    and its own MR names the issue all the same.
  - The adapter never opens a session, and a task from `srt` doesn't show in Linear.
- **D20 The sweep.** D2's sweep also runs on a timer, not only at start: a sweep at start alone doesn't notice Funnel
  gone while the factory stays up. It reads prompts directly (`agentActivities`, R35), so nothing depends
  on which sessions changed. A prompt older than the adapter's first start doesn't count, such as the spike's sessions.
  The record keeps that time, and the time the next sweep reads from.

From M4's integration runs (Christian, Nov 9 2026, final):

- **D21 A typed `/stop`, and a Stop option.** Linear shows "Stop session" only while a session is `active`, so a task
  waiting on a question (an `elicitation` leaves the session `awaitingInput`, with no Stop) couldn't be stopped from the
  chat, against D8. So a body that starts with `/stop`, followed by white space or the end, is a stop, by R18's one rule
  for a button and for typing, and takes R16's path with everything R16 does; the rest of the body is ignored. It is a
  stop wherever a stop is special: before R17, and in R8's "a stop is never held back"; one predicate says so in both
  places. It matches as `/approve` does: anchored at the body's first character, case-sensitive, nothing stripped, so
  `/stopped`, `stop` and ` /stop` are replies. The options under a question that names a job gain a third, Stop, with
  the value `/stop` (R28 item 4); "Which repo?" keeps its repos only. Another user's `/stop` gets R13's note, as the
  signal does. This adds Stop and `/stop` to D10's buttons and to D12's "only Stop session cancels", whose texts stay as
  they were decided.
- **D22 A released reply closes its session again.** The `response` that ends a task releases a reply Linear held during
  a job: its `prompted` delivery is "stored already" by R6's key, so nothing answers it, and the session stays
  `pending`, "thinking" for a task that has ended (`agentSession(id) { status }`, read on Nov 9 2026). So a repeated
  `prompted` delivery of a handled prompt goes to the worker, and when the session has no `running` or `waiting` task
  and reads `pending`, one `response` closes it again (R18b): R18a's ended text, or, for a released stop, R16's "Nothing
  is running here." (Christian, Nov 9 2026: a `/stop` typed during a job is held as a reply is, the sweep brings it, and
  it cancels the task, so its release finds nothing left to stop). The IDs are kept in memory only, with no record
  change: after a restart between the delivery and the post the session stays `pending`, which is accepted.

From M5's spec:

- **D23** The adapter sends the API's token ([api](api.md) D16) on every call to the API, as `srt` does (Christian, Nov
  9 2026, [k8s](k8s.md) D3, which says why). A 401 from the API is a call that fails for now (R8), not a refusal: a
  wrong token is a mistake in the configuration, and the prompts wait until it is fixed rather than being answered as
  refused (proposed with this spec).

Christian's, Nov 13 2026:

- **D24 A reply to an ended task goes by the issue's state** (reverses D4, under which a reply after the task's end
  started a new task from master, with its own branch and MR, where a fix and a review on the open MR would have done).
  The adapter has no GitLab access and can't tell whether the MR was merged, but the issue's state tells a merge apart:
  the MR's `Closes` line (R43) moves the issue to Done when it merges. So:
  - a reply to a `done` or `failed` task goes by the type of the issue's state, read from Linear now with D7's read.
    Neither `completed` nor `canceled` (so `triage`, `backlog`, `unstarted`, `started`, and `duplicate` by the rule's
    letter): the reply goes to that task, as to a `waiting` one, on its branch and MR, and starts a new stint with fresh
    limits ([orchestrator](orchestrator.md) D32, R41). `completed` or `canceled`: R20 and a new task, its prompt R23's
    follow-up, as D4 had it;
  - (Christian, Dec 20 2026) such a reply goes on with the task for 7 days after its end: then the operator deletes its
    run ([operator](operator.md) D36), and the API answers the reply 409, "the run of task `<id>` is gone, so it takes
    no more input: start a new task" ([api](api.md) R28), which R19 posts as a note, as it posts any 409; `/new
    <request>` starts the new task;
  - D19's rule comes first: with an unfinished task of the issue, in whatever session, the reply gets R20's "Already
    running", and the state isn't read;
  - a `cancelled` task's reply starts a new task, with no read: the API refuses a reply to a cancelled task;
  - `/new <request>` always starts a new task (R18c), for an MR that was dropped while its issue stays open. R20 then
    refuses it as the spec's note, so that a session whose task runs or waits stays open, where R20's `response` would
    close it;
  - a new session on an issue whose task has ended still starts a new task (D6): continuing a task from another session
    would link one task to two sessions, which R38's one row per task doesn't hold;
  - a merge Linear's GitLab integration misses leaves the issue open, so a reply continues the merged task's branch;
    `/new` covers that case, and no guard checks for it.

Christian's, Nov 15 and 16 2026:

- **D25 Writes to the API repeat** (replaces D16's last part). Each write to the API carries an ID of its prompt's key,
  which the API takes as the new row's own ([api](api.md) D19, R25), so a write whose answer was lost, by a timeout, a
  dropped connection or a crash after the API acted, is sent again at the next try, and the API answers it as it
  answered the first (R10). The record no longer keeps what a prompt was about to send: one ID costs less than the
  machinery that avoided a repeat. One gap is accepted: a start whose answer was lost while another session of the issue
  starts a task before the retry; R20 then refuses the retry, and the first task stays unlinked ([inputs](inputs.md) R21
  accepts one more of its kind, a retry its downloads refuse). A second one is closed (Christian, Nov 16 2026: a stop
  must stop what exists): a stop in the session before the retry, which ends the start's prompt `ignored` (R16), cancels
  the task the start's ID names and links it to the session, at the cancel's 202, or at its 409 once the task reads
  `cancelled` (D31), so that its end is posted. The rollout's accepted windows are [store](store.md) R28's.
- **D26 A prompt that keeps failing is set aside.** A prompt whose handling raises a bug's exception is answered and
  set aside after three tries (R8), with an `error` activity whose text is Christian's: before, it was tried again at
  every tick and held back its session's later prompts for good. The count is in memory, so a restart gives the prompt
  three tries more.

Christian's, Nov 22 2026:

- **D27 The buttons again after a note.** A note while the task waits is an `elicitation` without options, and once
  one followed R28 item 4's options post, Linear showed no buttons any more (I3, Nov 22 2026: a reply with 21 files,
  refused by [inputs](inputs.md) R22); nobody has checked Linear's docs for the rule behind it. Christian then had to
  type `/approve` or `/stop`, and nothing in the chat said so. So such a note is followed by the options post again,
  when the buttons were shown before ("Words"). The note can't carry the options itself: Linear's thread shows only
  its own list for an elicitation with options (R28 item 4), so the note's text would be hidden. A typed `/approve` or
  `/stop` keeps working (R18, D21).

Christian's, Nov 23 2026:

- **D28 `/approve` only** (replaces D19's "`/go` counts as `/approve`"). `/go` is no longer an approval: a body that
  starts with `/go` is an ordinary reply (R19), like any other text, with no handling of its own. Why: the factory's
  record holds 98 Linear prompts starting with `/approve` from Nov 11 to Nov 23 2026 and none with `/go`, and on Nov 23
  2026 the router's question in a chat said "Send /go to approve it" above a footer that said "/approve approves shape
  job …".

Christian's, Nov 22 and 24 2026:

- **D29 The issue follows the MR to In Review.** An MR stays a draft until the report marks it ready
  ([playbooks](playbooks.md) D54), and the issue showed none of that: it stayed In Progress until the merge closed it.
  So:
  - report's result says whether it marked the MR ready: `ready`, true only when the job ran the ready command and the
    command succeeded, set the same way after `glab mr update B --ready` and after `gh pr ready B`
    ([playbooks](playbooks.md) D32, D54). A result without `ready`, from a report before D29, counts as not ready;
  - the adapter moves the issue to its team's In Review state once the task has ended (`done`, `failed` or `cancelled`,
    with `ended_at` set, as for its end, R28 item 5), when the task's newest `report` job finished with `ready` exactly
    true and no `implement` or `fix` job comes after it in the timeline's order: a fix makes the MR a draft at its start
    (D54). The move doesn't depend on the forge, and Done stays the merge's (D7);
  - In Review is the issue's team's workflow state of the type `started` whose name is exactly `In Review`
    (case-sensitive, nothing stripped), read with D7's `IssueState`; a team with none, or with two, is R26's error;
  - only forward: the issue moves from a state of the type `triage`, `backlog` or `unstarted`, or from one of its team's
    started states with a lower `position` than In Review's; In Review itself, a started state at or after it, and
    `completed`, `canceled` and `duplicate` stay. Nothing moves it back: a reply's stint after the report leaves it In
    Review while its fix makes the MR a draft again, which is accepted;
  - the move is keyed per report job (R28 item 6), so a later stint whose report marks the MR ready checks the issue
    again.
- **D30** Replaced by D31 (Dec 18 2026).

Christian's, Dec 18 2026:

- **D31 The gap until the task's record** (replaces D30). Since M9 the API answers `POST /tasks` (201), a reply, an
  approval and a cancel (202) before the orchestrator has recorded them ([api](api.md) D26, R29): about a second
  before, and up to two minutes while the orchestrator waits for a router call. So:
  - migration 0015 drops the three foreign keys to `tasks` ([store](store.md) R41), and a task is linked once: at the
    API's 201 (R21), or by a stop's link of a lost start at its cancel's 202, or its 409 once the task reads
    `cancelled` (R16). The key from `linear_tasks.session_id` to `linear_sessions` stays: a link whose session isn't
    recorded stays a bug's error;
  - a linked task the API answers with its own 404 (R8) has ended, its run refused or gone: the pass posts the API's
    reason once, as an `error` activity, and the task no longer counts as unfinished (the Words, R30);
  - the pass also reads a linked task the list leaves out while nothing of it was posted, since a refused run is never
    listed; once its 404 was posted, or its timeline worked through, it leaves it alone (R30);
  - after a reply or an approval the API took, the session's next reply, approval or `/new` waits until the first is
    on the task's timeline, taken or refused, at most 10 minutes after the first was sent, so that a deleted run can't
    block a session for good; a stop waits only where nothing would be cancelled (R10, R16);
  - a 409 to a stop's cancel is checked by reading the task again: `cancelled` counts as stopped, any other 409 is
    shown with the API's reason (R16);
  - every prompt that can't go on because the API doesn't answer, answers 5xx or refuses the token (401) says so once,
    with R21's notice, whatever the prompt is (R8, R48).

  Why: D30's link, refused until the task was recorded, ran a start twice, its issue read and its files downloaded and
  uploaded again with nothing in Linear meanwhile, while a prompt right after a reply was judged by the task's old state
  and lost or misjudged. Accepted, as with every migration: an image before 0015 doesn't start on the migrated database
  ([store](store.md) R3, [k8s](k8s.md) D9).

Christian's, Nov 10 and Dec 19 2026:

- **D32 A label chooses the playbook** (amends D3). A label `playbook:<name>` on the issue chooses the playbook of a
  task started from the issue, such as `small-change` ([playbooks](playbooks.md) D63); without one it is
  `software-change`. It is read each time a task is started from the issue, first or follow-up, whatever the earlier
  tasks' playbooks; a reply forwarded to an existing task doesn't read it, and a task that runs keeps its playbook.
  With two or more, no task starts, and the chat says to leave one and send the request again: nothing waits and
  nothing is stored. The adapter knows no list of playbooks: the API refuses a name that isn't one ([api](api.md) R5),
  and the chat shows its reason, as for any refused start (R21). Why: a task whose text already says what to change
  needs no spec and no plan, and whoever sets the label judges whether it suits the lighter playbook (R22a).

Christian's, Dec 20 2026, with M12's spec:

- **D33** (M12) The repos' names come from the API's `GET /repos` ([api](api.md) R35), asked each time R17 or R22
  needs them (R49), with nothing kept between two asks, no longer from `repos.toml`: so a repo added to a `Workspace`
  ([operator](operator.md) D37), or taken out of one, is among the next question's buttons without a restart
  (Christian, Dec 20 2026). Any answer but a 200 that reads as R35's fails for now (R8). From M12's step 3
  ([contracts](contracts.md) D36) the adapter reads no `repos.toml`, and its start doesn't ask for it; the chart
  mounts no file of a workspace into `linear` ([k8s](k8s.md) D54). Why: the adapter does everything about tasks
  through the API already, so the one pod the internet reaches (D1) needs no Kubernetes token for the `Workspace`s and
  reads no table but its own (D14); while the API is away, the adapter waits, as it does for everything else. Not
  taken: the adapter reading the resources or the tables.

## Requirements

Words: a **prompt** is an `agentActivity` of content type `prompt`, which is what Christian's delegation, mention, reply
or stop arrives as. A **post** is anything the adapter sends Linear. **The owner** is the user `LINEAR_OWNER_ID` names,
Christian. An issue's tasks and a session's are those linked to it in the record (R38), but a task whose read is the
API's own 404 (R8), which has ended (D31). **The session's task** is its
newest task that is `running` or `waiting`, or else its newest. `<8 hex>` is an ID's first 8 digits (store D2). Every
call to the API carries `source` `linear`. A **note** is a short answer to a prompt that changes nothing, and its type
follows from the session's task, so that the session's state does too: a persistent `thought` while the task is
`running`; an `elicitation` while it is `waiting` or the session waits for a repo, which keeps the session waiting for
Christian; a `response` otherwise, which closes the session, where a `thought` would leave it open with nothing to come
(D17). A note posted as an `elicitation` while the session's task is `waiting`, whatever it says, is followed by R28
item 4's options post again, keyed `options-again:<activity id>` (R25), when the task's newest question Q has an
`approves_job_id` and `options:<Q>` is recorded, so the buttons were shown before (D27).

### Start

- **R1** `python -m shibui_runtime.factory.linear`, configured by `DATABASE_URL`, `FACTORY_API_URL`, `LINEAR_CLIENT_ID`,
  `LINEAR_CLIENT_SECRET`, `LINEAR_WEBHOOK_SECRET`, `LINEAR_OWNER_ID`, from M5 `FACTORY_API_TOKEN` (R48) (all
  required), `FACTORY_LINEAR_PORT` (default
  8010), `FACTORY_LINEAR_POLL_S` (default 5) and `FACTORY_LINEAR_SWEEP_S` (default 60, D5). A missing required variable
  exits non-zero and names it. No secret, token or request body is logged.
- **R2** At start: the store's migrations ([store](store.md) R4), then the endpoint (R4) and the worker (R7). Neither
  Linear nor the API has to answer: a delivery is stored without them. Postgres not answering fails the start, as in
  store R4.
- **R3** `GET /health`: 200 when Postgres answers, 503 otherwise. Linear's and the API's state are logged, not reported
  here: the webhook has to be answered while either is away.

### The webhook

- **R4** `POST /hooks/linear` takes the raw body, at most 1 MiB (413 above), and checks in this order:
  1. `Linear-Signature` equals the hex HMAC-SHA256 of the raw body, keyed with `LINEAR_WEBHOOK_SECRET` as Linear shows
     it, its `lin_wh_` prefix included, compared in constant time; otherwise 401, with nothing parsed. Saving the
     app's webhook form can give the webhook a new signing secret, and Linear doesn't retry a delivery refused with
     401 (none came 6 hours later, Nov 9 2026), so until the secret is replaced only R35's sweep brings prompts in;
  2. the body is a JSON object whose `webhookTimestamp` (milliseconds) is within 60 seconds of now; otherwise 400. It is
     the send time, so a genuine retry passes.
- **R5** A `type` other than `AgentSessionEvent` (Permission changes), or an `action` other than `created` or
  `prompted`: logged, 200, no other effect.
- **R6** `created` or `prompted`: the prompt is stored (R38), with its activity's ID as the key and nothing done on a
  conflict, the worker is woken, and the answer is 200. Nothing else happens before the answer: Linear counts a delivery
  as failed after 5 seconds, and any answer but 200 as failed too. So a delivery repeated by Linear, whatever its
  `Linear-Delivery`, which Linear's docs don't promise for a retry, changes nothing, but that a repeated `prompted`
  delivery also hands its activity's ID to the worker, after the insert's transaction and with no call to Linear or
  the API: it may be Linear's release of a held prompt, which R18b closes again (D22). A database failure answers 503,
  and Linear retries after 1 minute, 1 hour and 6 hours.

  What is stored comes from the payload: `agentActivity.id`, `.createdAt`, `.userId`, `.signal` and `.content.body`;
  `agentSession.id`, `.url`, `.creatorId`, `.issue.id` and `.issue.identifier`. The URL and the issue's two may be
  empty, for a session without an issue. A `created` or `prompted` delivery whose prompt lacks a field R6 needs (one of
  the four IDs, `agentActivity.id`, `.userId`, `agentSession.id` and `.creatorId`, each a non-empty string; or
  `agentActivity.createdAt`, an ISO time with its offset), or has one of the wrong type (a signal, a body or a URL
  that isn't a string; an issue whose `id` or `identifier` isn't one), is logged with the fields' paths, stores
  nothing, and is answered 200 (`prompt_rows.prompt_row`); an absent signal, body or URL, or a null issue, is stored as
  such.

### The worker

- **R7** One loop (D18) does one thing at a time: the prompts not yet handled, oldest first by their `createdAt`; every
  `FACTORY_LINEAR_POLL_S` seconds a pass (R30); at start and every `FACTORY_LINEAR_SWEEP_S` seconds a sweep (R35). A
  pass or a sweep stops to handle waiting prompts between any two calls, so that a long catch-up doesn't hold back a
  first activity, and every call to Linear or the API times out after 5 seconds, so that a hung one can't either (a
  write with files has 10 minutes, and the loop does nothing else while a prompt's files download, [inputs](inputs.md)
  R21).
- **R8** A call that fails for now (no answer, a 5xx, a 429 or a GraphQL error whose `extensions.code` is `RATELIMITED`,
  a 401 after a new token, a token request that fails, R24; M5: the API's 401, R48; D31: a 404 that isn't the API's own,
  and a prompt's wait, R10; M12: any answer to `GET /repos` but a 200 that reads as [api](api.md) R35's, R49) leaves its
  prompt unhandled, or its post unposted, and the loop tries again at the next pass. The API's own 404 for a task (D31)
  is a 404 whose body is JSON with a string `detail` that is `no task <id>` or starts with `task <id>: `, `<id>` the
  full ID of the task the request named ([api](api.md) R29): to a task's read, and to a stop's cancel (R16), it says
  that the task has ended, its run refused or gone; any other 404 there fails for now. A prompt that can't go on because
  the API doesn't answer, answers 5xx or refuses the token (R48), met directly, in a read of a task or in R49's read of
  the repos, gets R21's notice once, whatever its rule (D31); a 404 that isn't the API's own (among them `GET /repos`'
  from an API before M12's step 3), an answer that isn't a timeline or a list of repos, Linear, the database, R18b's
  check, D26's setting aside and the pass get none. A prompt that fails holds back the later prompts of its session, to
  keep their order, and no other session's; a stop, the signal or a typed `/stop` (R16, D21), is never held back. A
  database failure is the same for every prompt and post: the loop waits 5 seconds and goes on, as the orchestrator's D9
  has it, while R3 and R6 say so to the outside. A prompt whose handling raised a bug's exception, anything but these
  failures, is tried again at the next tick too, and counted, per prompt and in memory since the start (D26); these
  failures neither count nor reset the count. On the third, instead of a fourth try, the prompt gets an `error`
  activity, keyed `failed:<activity id>`, "The adapter failed three times on this message and set it aside, so nothing
  came of it. Its log has the error.", and ends `refused`, so that its session's later prompts are handled. The post is
  a prompt's own: Linear's error (R26) is logged and the prompt still ends; a post that fails for now leaves the prompt
  for the next tick, which goes straight to the post; any other exception while posting it is logged, and the prompt
  ends `refused` all the same. R18b's released IDs keep their own handling of a bug. R10 says how a write to the API is
  repeated, and R25 keeps a post from doubling.
- **R9** A prompt is handled when its outcome (R38) is written, one of: `started`, `forwarded`, `noted` (a note was the
  whole answer), `refused` or `ignored`. Every path of R10 to R22 ends with one but R15, which goes on, and R8's, which
  comes back.
- **R10** (D25) Each write to the API carries, as its `request_id` ([api](api.md) R25), the ID R25 derives from a key
  of its prompt: `api-task:<activity id>` for R21's task, `api-reply:<activity id>` for R19's reply,
  `api-approval:<activity id>` for R18's approval or rejection, and `api-cancel:<activity id>:<task id>` for each of a
  stop's cancels (R16). A write whose outcome isn't known, one that timed out or lost its connection after connecting,
  fails for now (R8), as one that couldn't connect, got a 5xx or the API's 401 (R48) does: the prompt stays
  unhandled, and its next try, at the next tick or after a restart, runs the prompt's rules again and sends the same
  write with the same ID (with files, downloaded again, [inputs](inputs.md) R21), which the API answers as it answered
  the first. The record keeps nothing of a write before
  its answer. A reply that landed makes its task `running` within seconds, so before R18a's check and R19's state
  rules a reply and an approval look for a message whose ID is their own on the timelines of the session's tasks,
  which the handling reads anyway; when it is there, the prompt ends `forwarded`, followed by the ephemeral "Got
  it.", with no call. A stop looks for its own cancels the same way (R16). R21's link always comes from an answer.

  The wait (D31): the API takes a reply or an approval before the orchestrator records it, and a message not yet
  recorded isn't on the timeline ([api](api.md) D26). So after that check of its own write, and before R18a and every
  rule that judges a task's state, an approval (R18), `/new` with a request (R18c) and a reply (R19) wait for the
  session's newest prompt that ended `forwarded` and isn't a stop (R16): for its message, whose ID is this
  requirement's, `api-approval:<activity id>` when its body is R18's approval or rejection and `api-reply:<activity
  id>` otherwise. While no timeline of the session's tasks holds that ID, taken or refused, and the adapter's clock is
  before that prompt's handling time plus 10 minutes, the prompt waits: it stays unhandled and posts nothing, holds back
  its session's later prompts as R8's failures do (a stop is never held back), isn't counted as a bug (D26), and is
  tried again at the next tick, not on a wake; R8's line is at INFO. A stop waits only where R16 would post "Nothing is
  running here.".

### A prompt

Applied in this order; the first that fits decides, but for R15, which adds a post and goes on. The session is recorded
(R38) with its first prompt.

- **R11** A prompt older than the adapter's first start (D20): `ignored`, with no post.
- **R12** A session without an issue (D19): a `response`, "The factory works on issues only.", `noted`.
- **R13** Only the owner counts (D3). A prompt in a session another user started, or from another user in the owner's
  session, its stop included, gets a note, "The factory takes work only from its owner.", and is `noted`. A mention's
  prompt carries the mentioner as its activity's `userId` and its session's `creatorId` (O4).
- **R14** Removed (cut while this spec was a draft, Nov 6 2026).
- **R15** A session's first prompt gets a persistent `thought` within 10 seconds (later behind another prompt's
  downloads, [inputs](inputs.md) D16), "Received, looking at `<issue>`.", before anything else, whether or not the API
  answers (D1). Linear shows a session as unresponsive without it.
- **R16** A stop: `signal` `stop` (D12), or a body that starts with `/stop`, followed by white space or the end, the
  rest of it ignored (D21), typed or put into the reply box by the Stop option (R28 item 4): `POST /tasks/{id}/cancel`,
  with the reason "Stopped in Linear" and R10's ID, at once, for each of the session's tasks that is `running` or
  `waiting`; the session's older unhandled prompts end, `ignored`, and a session waiting for a repo stops waiting. A
  task whose timeline holds this stop's own cancel, by its ID, was cancelled by it on a try whose answer was lost
  (R10; Christian, Nov 16 2026). An older prompt other than an approval (R18), which starts no task, may be a
  start whose answer was lost, its task linked nowhere (D25): before the older prompts end, the stop sends the same
  cancel, with its own ID, to the task whose ID is each one's `api-task:<activity id>` ID (R10). A 202, or a 409 whose
  task reads `cancelled` (below), says the task is there: the stop links it to the session, in the transaction that
  ends the older prompts, whether or not the orchestrator has recorded it (D31), so that it counts as a task to cancel
  and the pass posts its end (Christian, Nov 16 2026); the API's own 404 (R8) means there is no such task, and another
  4xx is a refusal, as below, and links nothing. A 409 to any of the stop's cancels reads the task again, a fresh `GET
  /tasks/{id}` (D31): `cancelled` counts as stopped, as a 202 does; any other state makes the 409's `detail` a refusal,
  as below; the API's own 404 means there is nothing to cancel; a read that fails for now is R8's. A cancel answered
  with the API's own 404 has nothing to cancel, and any other 404 fails for now (R8). With a task stopped, or one
  cancelled so: `forwarded`, and the pass posts the end (R29). A cancel that fails for now (R8) leaves the stop
  unhandled, and its next try cancels again, each with its own ID, the tasks that still run or wait; one whose cancel
  landed gets its first 202 back. A cancel refused with another 4xx (R48's 401 fails for now) gets, once the stop's
  other cancels went, R18's text, "The factory refused it: `<the API's detail>`", as a `response`, keyed `note:`
  (R25), which takes the session out of `stopping`, and the stop is `refused`. With none of these, once the stop has
  waited as R10 says (D31): a `response`, "Nothing is running here.", `noted`, since a session left in `stopping`
  waits for a `response`.
- **R17** A session waiting for a repo (R22): a body that, stripped, is one of the repos' names (R49, read for this
  body) goes to R20 with that repo, and the request stays the one R22 stored; any other body gets R22's `elicitation`
  again, with the names read for it, the request unchanged, `noted`. A read that fails for now (R8) leaves the body
  unhandled, the wait and the request as they are.
- **R18** A body that starts with `/approve` or `/reject`, each followed by white space or the end, is an
  approval, or a rejection, by the one rule for a button and for typing: a click puts the option's value into the reply
  box, verbatim. The rest of the body, stripped, is its text. `/stop`, by the same rule, is R16's (D21); `/new`, by the
  same rule, is R18c's. It first waits, after R10's check of its own write, as R10 says (D31).
  - With a task in the session: `POST /tasks/{id}/approvals` on the session's task, `forwarded`, followed by an
    ephemeral `thought`, "Got it.". A 409 gets a note with the API's `detail`, `noted`; another 4xx the same, `refused`.
  - Without one: a note, "There is nothing to approve here.", `noted`.
- **R18a** Before R18's call and R19's (D19): a prompt older than what it would answer gets a note, `noted`, and goes no
  further. Older means that the key of what Christian had to see isn't recorded, or was recorded after the prompt's
  `createdAt`. For a `waiting` task, that is `question:<Q>` of its newest question: "Written before the factory's latest
  question, so not passed on." For a `done`, `failed` or `cancelled` task, `end:<task>:<ended_at>`: "Written before the
  task's end reached you, so not passed on. Send it again if it still holds." Either way the link's `seen_seq` goes back
  to −1, so that the next pass reads the task and posts what is missing, whether or not `status_seq` moved (R32).
- **R18b** A released prompt (D22), which no rule above handles again: a `prompted` delivery of a prompt stored
  already hands its activity's ID to the worker (R6), which keeps it in memory and checks it at the end of each round,
  after the prompts (R7). The prompt's outcome stays as it is. In this order:
  - an unhandled prompt is left to the rounds, which handle it as any other, and the ID goes;
  - with `released:<activity id>` recorded, nothing is read or posted, and the ID goes, so a third delivery posts
    nothing;
  - a session with a `running` or `waiting` task gets nothing, and the ID goes;
  - a session that still owes its own answer keeps the ID, so that this doesn't overtake it: a prompt of the session
    not yet handled, one the round held back (R8) or one stored while the check ran, or a task of the session that
    ended and whose end (R28 item 5) isn't posted yet, such as the end a stop's cancel leads to (R16), which a delivery
    Linear repeats can come before;
  - otherwise the session's status is read, `agentSession(id) { status }`: anything but `pending` gets nothing; a
    `pending` session that still owes no answer gets one `response`, keyed `released:<activity id>` (R25), "Nothing is
    running here." (R16) when the prompt is a stop (D21), and otherwise R18a's "Written before the task's end reached
    you, so not passed on. Send it again if it still holds." The ID goes, whether the post went out, Linear held its
    ID, or it got R26's error.

  A read, Linear's or the API's, or the post that fails for now (R8), and a bug's exception, keep the ID, tried again
  at the next tick and not on a wake. Linear's error on the read (R26) drops it, logged. A restart forgets the IDs: the
  session then stays `pending`.
- **R18c** A body that starts with `/new`, followed by white space or the end, is a new task (D24), by R18's rule:
  anchored at the body's first character, case-sensitive, nothing stripped first, so `/news`, `/new-ish idea`,
  `/new.`, ` /new` and `/New` are replies (R19). The rest of the body, stripped, is the request.
  - With a request: once it has waited as R10 says (D31), R20, whatever the session's task, and R21; R23 gives the
    first task's prompt or the follow-up's, as the issue's tasks say, and R21's repo rule holds. R20's refusal is the
    spec's note here, not a `response`: a `thought` while the session's task is `running`, an `elicitation` while it is
    `waiting`, so that the session stays open; a `response` otherwise.
  - Without one: a note, "Add the request after `/new`, as in `/new <request>`.", `noted`.

  It takes no R18a check, since it answers nothing, and R8's "never held back" stays a stop's. A session waiting for a
  repo gets R22's question again (R17 comes first).
- **R19** Any other body, after R10's check of its own write and its wait (D31), by the state of the session's task,
  read from the API; its uploads go with its write as files ([inputs](inputs.md) R18 to R22):
  - `waiting`: `POST /tasks/{id}/messages`, `forwarded`, followed by the ephemeral "Got it.". A 409 or another 4xx as in
    R18.
  - `running`: a note, "A job is running, I'll ask when it's done.", `noted`, and the reply is dropped (D5).
  - `done` or `failed` (D24): first, with an unfinished task of the issue, in whatever session, R20's `response`,
    `noted`, and no further. Otherwise the type of the issue's state is read from Linear now, with D7's read (R28 item
    1). Neither `completed` nor `canceled`: as for `waiting`, `POST /tasks/{id}/messages` on that task, `forwarded`,
    followed by "Got it.", a 409 or another 4xx as in R18. `completed` or `canceled`: R20, the body the request (R23). A
    read that fails for now is R8's: the prompt stays unhandled and holds back its session's later prompts; R26's error
    refuses it (R26's third case).
  - `cancelled`, or no task in the session: R20, with no read of the issue's state. The body is the request (R23).
- **R20** The gate before any task (D3, D6, D19, D24). A task whose read is the API's own 404 isn't one of the issue's
  tasks (the Words, D31). With an unfinished task of the issue, in whatever session, the prompt gets a `response`,
  "Already running in `<that session's URL>`, task <8 hex>. Nothing was started.", `noted`, and the session stops
  waiting for a repo; for `/new`, the spec's note instead (R18c). Otherwise R21 starts the task.

### Starting a task

- **R21** A task is started with `POST /tasks`: `playbook` R22a's, `repo`, `ref` `master`, `prompt`,
  `linear_issue` the issue's identifier, `source` `linear`, and the uploads of the description and the request as files
  ([inputs](inputs.md) R18 to R22). The repo is R17's when the prompt chose one, or else the issue's newest task's
  (D24), or else R22's. The answer's ID is linked in the record in the transaction that writes the prompt's outcome,
  `started`, and the session stops waiting for a repo, whether or not the orchestrator has recorded the task yet
  (D31). A 4xx is an `error` activity with the API's
  `detail`, and the prompt is `refused`. When the session waits for a repo (R22), the wait ends and the stored request
  goes, in the transaction that writes the outcome, and the `error` activity's text ends with " The request is dropped;
  send a new one." A call that fails for now (R8) leaves the wait and the request as they are, and the next try sends
  the same request with the same ID (R10). An API that can't be reached, whose answer was lost, that answers 5xx or
  that refuses the token (401, R48) gets one persistent `thought`, keyed `api-down:<activity id>`, "The factory's API
  doesn't answer. I'll keep trying.", and R8 applies; from D31 every prompt gets this notice so, whatever its rule
  (R8).
- **R22** The repo of an issue with no task before: the issue's labels are read from Linear, then the repos' names
  (R49); exactly one repo named by labels of the form `repo:<name>`, the name one of those names in any case, is the
  repo. Linear gives a label by its own name, not its group's: a label `runtime` in a group `repo` comes back as
  `runtime` and names no repo, so a repo label is a label of its own named `repo:<name>`. Otherwise the session waits
  for a repo: it stores the request, and an `elicitation`, "Which repo?", goes out with `signal` `select` and
  `signalMetadata` `{"options": [{"label": <name>, "value": <name>}, ...]}`, one option per name of that read, sorted,
  the prompt `noted`. A read that fails for now (R8) leaves the prompt unhandled, no wait begun.
- **R22a** The playbook (D32), read in R21's start from the issue as R21 reads it, right after that read: before R22's
  repo, so that no wait for a repo begins, and before the uploads are fetched ([inputs](inputs.md) R19). A label whose
  name starts with `playbook:`, in any case, names the rest of its name, in lower case; a label of exactly `playbook:`
  names nothing. A label in a group comes back by its own name, so the label is one of its own named
  `playbook:<name>`, as a repo label is (R22). The distinct names named:
  - none: `software-change`;
  - one: that name, as `playbook` in `POST /tasks`, sent as it is, so that a name that isn't a playbook is the API's
    4xx, refused as R21 says;
  - two or more: no `POST /tasks`, and R21's refusal: an `error` activity naming the labels and saying to leave one and
    send the request again, the prompt `refused`; a session that waits for a repo stops waiting, and its stored request
    goes, in the transaction that writes the outcome.

  It is read for every task started from the issue, first or follow-up, whatever the earlier tasks' playbooks; a reply
  forwarded to an existing task (R19) doesn't read it.
- **R23** The prompt, for a task with a task of the issue before it, or without (D3, D24). The request is the body of
  the prompt that starts the task, or the one R22 stored:
  - a first task's: the issue's title, its description, its identifier and URL, and the request, which for a mention
    is the comment's text without its leading `@factory` (the app's label, as the mention's body starts, in any case)
    and the white space after it (O4: only a mention picked from the editor's list opens a session; a typed
    "@Factory" stays plain text);
  - a follow-up's, which holds what the new task can't see: the request; that it follows task <8 hex>, the issue's
    newest, with a branch and an MR of its own; that task's state; the issue's title and description; the URLs of the
    MRs of the issue's tasks; and the spec of the issue's newest task that has one, since a task stopped during its
    first shape has none.

  A follow-up's request loses a leading `@factory` and the white space after it as a first task's does: a mention on
  an issue whose task has ended starts a follow-up (D6, D24). The request is stripped when the prompt is rendered, so
  R22 stores the body as it came; a `@factory` anywhere else in the text stays.

  The issue is read from Linear when the task starts, not taken from the payload. Each upload's URL in the description
  and the request is replaced by its input's path before the cut ([inputs](inputs.md) R21). Above 64 KiB of UTF-8
  ([api](api.md) R5), the earlier spec is cut first, then the description, each with a line that says so.

### Talking to Linear

- **R24** Calls go to `https://api.linear.app/graphql`, with `Authorization: Bearer <token>`. The token comes from `POST
  https://api.linear.app/oauth/token` with `grant_type=client_credentials`,
  `scope=read,write,app:assignable,app:mentionable` and the client ID and secret as HTTP Basic auth, at the first call
  and again on a 401, one retry; it is kept in memory only (D11). A new token revokes the app's earlier ones (seen Dec
  9 2026): another client of the app's credentials, such as a script on a host, costs the adapter one 401 and a new
  token. A restart disturbs nothing: the adapter's one pod is gone before the new one fetches its token.
- **R25** An activity is `agentActivityCreate` with `agentSessionId`, `content` `{"type": <type>, "body": <text>}` and,
  as a requirement says, `ephemeral`, `signal` and `signalMetadata`; a comment is `commentCreate` (R28). A post with a
  key (D16): when the record holds the key, nothing. Otherwise the call is made, and on success, or on Linear's answer
  that the ID exists, the key is recorded. That answer is HTTP 200 with a GraphQL error whose message starts with
  `conflict on insert of`, and its code `INPUT_ERROR` (O1). An activity or a comment carries the key's ID: the UUID v5
  of the key in a namespace fixed in the code, with its version bits set to 4, since Linear asks for the v4 format.
  `agentSessionUpdate` and `issueUpdate` take no ID, and repeat harmlessly: a second `addedExternalUrls` with one URL
  leaves one link (O1). The keys are R28's, R30's `gone:<task>` (D31) and, for a prompt's own posts, `<name>:<activity
  id>`, one name per post of R8, R10 to R22 and R26. Ephemeral lines have no key, no chosen ID and no record, and one
  that fails is dropped.
- **R26** A call Linear answers with a GraphQL error that is neither R8's nor R25's answer that the ID exists:
  - a post of R28, its reading of the issue's state included, is logged and tried again every 5 minutes (the time in
    memory, so a restart tries at once), and never given up: the error can pass, as it would for activities on a webhook
    Christian has to enable again (O3), and a result once dropped would never come back. R28's later posts go on
    meanwhile, so that one bad post can't hide a question; `seen_seq` stays until it is through;
  - a prompt's own post is an answer of the moment: logged and not tried again, and the prompt goes on;
  - a read that a prompt needs (R19's issue state, R22, R23): the prompt is `refused`, with a note that gives Linear's
    message, and Christian can send it again.
- **R27** No text goes out longer than 50,000 characters, the length shown to work for a question: a longer one is cut
  with a line that says so and names `srt show <8 hex>`; R29's chat link stays last.

### What a task posts

- **R28** The posts of a task follow from its timeline ([api](api.md) R8), and for its end from its decisions
  ([api](api.md) R23), in this order, each with its key; R25 skips what was posted:
  1. the issue's move (D7), `started:<task>`: when the issue's state, read from Linear now, is of the type `triage`,
     `backlog` or `unstarted`, `issueUpdate` to the workflow state of the type `started` with the lowest `position` in
     the issue's team, which the app may do although its user is in no team (O4). The key is recorded either way. The
     adapter sets no other state than this one and item 6's In Review, through the one `issueUpdate` of both;
  2. for each job, oldest first, once it has ended:
     - its comment (D9), `comment:<job>`: a `commentCreate` with the issue's ID, no session and no parent, from R29's
       mapping. A `finished` job's when it is neither `shape` nor `plan`; a `finished` `shape` or `plan` job's once a
       message of kind `approval`, `approved` true, not refused, has it as its `approves_job_id`. A failed or lost job
       has none: the router's question names it;
     - its job line (D17), `line:<job>:<attempt>`: a persistent `thought`, `<template> job <8 hex>: <state>`, its cost,
       and for `review` its `counts`, for `fix` its `outcome`, for a failed job its reason. Not once the key of the
       task's current end is recorded (item 5): a job a cancel didn't reach ends after it;
  3. the MR's link, `mr:<url>`: for each finished `implement` job with an `mr_url`, an `agentSessionUpdate` with
     `addedExternalUrls` `[{"label": "MR", "url": <url>}]`, so that the session's earlier MRs stay;
  4. while the task is `waiting`, its newest `question` message Q, and no older one, which nobody is waiting on any
     more:
     - `question:<Q>`: an `elicitation` with Q's text. When Q's `approves_job_id` is a `shape` job, its `spec` follows:
       the chat is where a spec is read before its approval (D9);
     - `options:<Q>`, when Q has an `approves_job_id` and `question:<Q>` is recorded: a second `elicitation`, "Approve
       it?", with `signal` `select` and the options `{"label": "Approve", "value": "/approve"}`, `{"label": "Reject",
       "value": "/reject"}` and `{"label": "Stop", "value": "/stop"}` (D21), in that order. Linear's thread shows only
       its own list for an elicitation with options, so the text has to go first, on its own. A note while the task
       waits is followed by this post again (Words, D27);
  5. the task's end, once it is `done`, `failed` or `cancelled`, R29's, `end:<task>:<ended_at>`, so that a task that
     ends again after a reply says so again;
  6. the issue's move to In Review (D29), `in-review:<report>`, the task's newest `report` job: once the task is
     `done`, `failed` or `cancelled` with an `ended_at`, when that report finished with `ready` exactly true and no
     `implement` or `fix` job comes after it. When the issue's state, read from Linear now, is of the type `triage`,
     `backlog` or `unstarted`, or one of its team's started states with a lower `position` than In Review's,
     `issueUpdate` to its team's started state named exactly `In Review`; any other state stays. The key is recorded
     either way, and listed whether or not the end's key is recorded. A team with no such state, or two, is R26's
     error, as a team without a started state is for item 1.
- **R29** The texts:

  | Template | Its comment |
  |---|---|
  | `shape` | `reply`, then `spec` |
  | `plan` | `summary` |
  | `implement` | the MR (`mr_title`, `mr_url`), `checks` (each command and exit code), `handoff`, `questions` |
  | `review` | `counts`, `extraction`, `reviewed`, `findings` (file, line, kind, summary, failure scenario), `suppressed` |
  | `fix` | `outcome`, `commit`, `checks`, `dispositions` (finding, file, disposition, evidence), `questions` |
  | `report` | `note` |
  | `research` | `answer`, `sources` |
  | `ask` | `answer` |
  | any other | the result as a JSON code block |

  Each starts with a line naming the template, the task and the job (`<8 hex>`), and ends with "Reply in the agent chat:
  `<the session's URL>`" (D8). A field that is absent, empty, or not of its schema's type is left out, so that no result
  fails the pass. A job whose template is null takes the "any other" row, and a `finished` job whose result is null has
  its job line and no comment. The ends:
  - `done`: a `response` with the `summary` of the newest applied `complete`, its MR's URL, and the line "For 7 days,
    while the issue is open, a reply here goes on with this task, on its branch and MR; `/new <request>` starts a new
    task from master." (D19, D24).
    The summary is the `output.summary` of the newest decision whose `action` is `complete` and whose verdict is `ok`
    ([orchestrator](orchestrator.md) R34), read from `GET /tasks/{id}/decisions` only while the task's end isn't
    recorded; without one, "Done.". Its MR is the newest of the task's finished `implement` jobs' `mr_url`s, and the
    MR line is left out when there is none;
  - `cancelled`: a `response`, "Stopped.", and, for a cancel from outside Linear, its reason when it has one: the text
    of the newest `cancel` message whose `source` isn't `linear`, when it isn't empty;
  - `failed`: an `error` activity with the newest decision's `reason`, and the line "For 7 days, while the issue is
    open, a reply here goes on with this task; `/new <request>` starts a new one." (D24). Without a decision that has a
    reason, the reason is the newest failed or lost job's `failure_reason`, and without that there is no reason line.

### Following

- **R30** A pass (D15): `GET /tasks?limit=500`, newest first. Each linked task listed with a `status_seq` other than its
  link's `seen_seq` (−1 when linked) is read with `GET /tasks/{id}`, R28's posts are made in order, and only when none
  is left for later (R8, R26) the timeline's `status_seq` becomes `seen_seq`. A task the API doesn't answer for ends the
  pass (R8).

  D31: a timeline with `status_seq` 0, a task not yet recorded ([api](api.md) R29), makes no keyed post, so no issue
  move either, and writes no `seen_seq`; R34's running line may go out, which records nothing. A read answered with the
  API's own 404 (R8), a task whose run was refused or is gone, gets one `error` activity in the task's session, keyed
  `gone:<task>` and recorded with the task's ID, "The factory refused the task: `<the API's detail>`", which R25 and R26
  treat as they treat R28's posts; it doesn't end the pass, and `seen_seq` stays. Any other 404 is R8's.

  The links are taken oldest first. A linked task the list leaves out is read while its link's `seen_seq` is −1 and the
  record holds no post with its ID, since a task not yet recorded, or whose run was refused, is never listed (D31);
  any other is ignored, so also one whose `seen_seq` R18a reset to −1 and that has posts. The worker's checkpoint (R7)
  runs before every call to the API or Linear. A post is left for later as R26 says, or when the key it requires isn't
  recorded when the pass reaches it: `options:<Q>` requires `question:<Q>`, so that the options never go out alone and
  are never passed over in the pass that posts the question. The task's later posts go on meanwhile. A post that fails
  for now (R8) ends the pass, as a read does. `seen_seq` is written in one transaction, at the turn's end, after R34's
  running line, and only when the link's `seen_seq` is still the value read before the timeline and no round of
  prompts ran during the task's turn: such a round may have reset it to −1 (R18a), and that reset stays for the next
  pass, even when the value read was −1 already. A round that runs at a checkpoint of the turn after its first (before
  the decisions' read, before a post, before R34's running line) ends the turn there, since it may have changed the
  task (a reply taken, a question answered): no further post and no running line go out, `seen_seq` stays, and the
  next pass reads the task again and builds what is left, so no stale question is posted.
- **R31** So a post that failed is tried again, at the next pass (R8) or after 5 minutes (R26), and after a restart a
  pass catches up by itself, however long the adapter was away: no step of its own, and R28's list leaves out a question
  nobody waits on any more. A task that comes back, or a job that ends after its task's end, changes `status_seq` like
  anything else (D15).
- **R32** A `status_seq` change shows all R28 needs: a job's end and result, a question, a task's end, and an approval
  taken, each written with a status event ([orchestrator](orchestrator.md) R9, R22, R34). A gap in the events doesn't
  matter: only the number is read. A question that repeats the one the task waits on writes none (a status event comes
  only with a change, orchestrator R22): R18a's reset posts it.
- **R33** Removed (cut while this spec was a draft, Nov 6 2026).
- **R34** While a task is `running`, one ephemeral `thought`, the running line, says what it is doing (D17): `<template>
  is queued`, `<template> is running, <n> min`, with the attempt when it is above 1, or `Deciding what comes next` when
  no job is queued or running. It goes out when its template or state changes, and every 10 minutes since the session's
  last activity (later while a prompt's files download, [inputs](inputs.md) D16), from a timeline R30 read or read for
  this. A pass that reads the task in another state forgets what its
  line showed, so that a task that comes back gets the line at once. The times are in memory, so the first pass after a
  start reads every running linked task once and posts the line again, which does no harm.

### The sweep

- **R35** At start and every `FACTORY_LINEAR_SWEEP_S` seconds, the adapter reads what deliveries may have missed: Funnel
  down, the endpoint down, a retry given up (D20). `agentActivities`, filtered on `type` `prompt` and `createdAt` from
  `sweep_from`, ordered by `createdAt`, all pages, with `id`, `createdAt`, `signal`, `user`, the prompt's `body`, and
  `agentSession`'s `id`, `url`, `creator`, `appUser` and `issue` (`id`, `identifier`). Each whose session's `appUser` is
  `viewer` is stored as R6 stores it, nothing done on a conflict, and marked `sweep`, all of them in one transaction
  after the last page, so that R7's order holds across pages. `orderBy: createdAt` returns the newest first, so the
  sweep sorts them oldest first by `(createdAt, id)` before it stores them. A node that lacks a field R6 needs, or has
  one of the wrong type, as R6 says, is logged by its ID and the fields' paths, and skipped (`sweep.node_row`). A
  prompt Linear holds (O5: `queued`, no `sentAt`) is among them, since the filter is on `type` and `createdAt` alone,
  and nothing in the adapter leaves it out: D5's note depends on it. The worker handles them like any other, so a
  session with such a prompt and no task gets one this way.
- **R36** After a complete sweep `sweep_from` becomes the sweep's start less 10 minutes, never before the first start; a
  failed one leaves it. The overlap costs nothing: R6's key drops what is stored already.
- **R37** At the first start, with no record of one, the first start and `sweep_from` are set to now, so nothing from
  before counts (D20). A sweep that stores a prompt no delivery brought logs it, which is the sign of a webhook that
  fails. A disabled webhook also stops Linear from opening sessions at all ("Agent sessions are not enabled for this
  application"), which no sweep can see: re-enabling it is by hand.

### The record

- **R38** Migration `0005_linear.sql` creates, in the store's package and under the runner's rules ([store](store.md) R1
  to R3):
  - `linear_sessions`: its Linear ID, the issue's ID and identifier and the session's URL (empty for R12's), its
    creator, whether it waits for a repo and the request stored for it (R22), when it was recorded;
  - `linear_tasks`, the link: the task's ID (a foreign key to `tasks` until `0015_linear_no_task_keys.sql` drops it,
    with those of `linear_prompts.task_id` and `linear_posts.task_id`, [store](store.md) R41, D31), the session, the
    issue's ID, `seen_seq`, when it was linked. One row per task; a session has any number; an issue's tasks are found
    by its ID;
  - `linear_prompts`: the activity's ID (the key), R6's fields, how it came (`webhook` or `sweep`), when it arrived,
    when it was handled, its outcome (R9), the task it started; `0007_linear_no_sending.sql` drops the column that held
    what a prompt was about to send, which D25 made unneeded ([store](store.md) R28);
  - `linear_posts`: the key, the session, the task when it has one, the ID Linear holds it under, when it was posted;
  - `linear_state`: the first start and `sweep_from`.

  Only the adapter reads or writes them, and it touches no other table: the one exception to [store](store.md) D4, R13
  and R14, which say so, as [store](store.md) R4 names the adapter among those that run the runner.
  No row is deleted (store R12). Each of a prompt's changes commits on its own; R21's link and outcome commit together.
  [store](store.md) R25 and R26 apply to the record: its updates' `LookupError`, and in memory a link's session checked.

### A task's issue (D13)

- **R39** See [store](store.md) R21.
- **R40** See [api](api.md) R4, R5, R7 and R8, and [clients](clients.md) R2.
- **R41** See [playbooks](playbooks.md) R7 and D34.
- **R42** See [orchestrator](orchestrator.md) D16 and R36.
- **R43** See [playbooks](playbooks.md) D34 and R17. A `Closes <the issue>` line at the end of a pull request's
  description closes the issue at its merge on GitHub too (Nov 6 2026), as an MR's does on GitLab.
- **R44** See [playbooks](playbooks.md) D34.

### Deployment

- **R45** The StatefulSet `linear` ([k8s](k8s.md) R3, D23), which exists when the chart's `linear.enabled` is on
  ([k8s](k8s.md) D36): the runtime image with the entrypoint `python3 -m
  shibui_runtime.factory.linear` after `tini --` ([k8s](k8s.md) D18), the port 8010, all of the Secret
  `factory-env-linear` (R46), `DATABASE_URL` with Postgres's password ([store](store.md) R23),
  `FACTORY_API_URL=http://api:8000` and, M5, `FACTORY_API_TOKEN` (R48), the password and the token from the Secret
  `factory-env` ([k8s](k8s.md) R10), ready once its port listens ([k8s](k8s.md) D24). No `.env.docker`, and no broker
  URL: it never connects to RabbitMQ.
- **R46** `.env.linear` (gitignored, mode 600, outside the image: `.dockerignore` is an allowlist) holds
  `LINEAR_CLIENT_ID`, `LINEAR_CLIENT_SECRET`, `LINEAR_WEBHOOK_SECRET` and `LINEAR_OWNER_ID`. A worktree Claude creates
  gets a copy through `.worktreeinclude`. The deployment makes the Secret `factory-env-linear` from it ([k8s](k8s.md)
  R9).
- **R47** The public route is the operator's Funnel Ingress `factory-hooks` ([k8s](k8s.md) R7), which exists when the
  chart's `linear.enabled` is on ([k8s](k8s.md) D36): only `/hooks/linear` is public; `/health` isn't. The setup from
  scratch: `docs/RUNTIME.md`, "The Linear adapter's setup".

### M5: the API's token

- **R48** (M5) Every call to the API carries `Authorization: Bearer <FACTORY_API_TOKEN>` (D23). A 401 from the API is
  logged as an error that names `FACTORY_API_TOKEN` and not its value, and fails for now (R8): the prompt or post
  waits for the next pass. It fails for now as a 5xx does, and the next try sends the same write with the same ID
  (R10); it is never one of the 4xx that end a prompt `refused` or `noted` (R16, R18, R19, R21). A prompt answered 401
  gets R21's notice once, as a 5xx does (R8, D31); the pass posts nothing on a 401, ends there and leaves `seen_seq` as
  it is (R30).

### M12: the repos from the API

- **R49** (M12, D33) The repos' names: `GET /repos` ([api](api.md) R35), with R48's header and R7's 5 seconds, made
  each time R17 or R22 needs the names, once per prompt's try, and kept for that try alone: the `name` of each entry
  of its `repos`, in the answer's order (sorted by name); its `workspace` isn't read. A 200 whose body isn't an
  object with a list `repos` of objects, each with a string `name`, and any other answer, fails for now (R8): the
  prompt stays unhandled and holds back its session's later prompts, with R21's notice for an API that doesn't answer,
  answers 5xx or refuses the token. An empty list is an answer: no label names a repo, and "Which repo?" has no
  option. Nothing else of the adapter reads the repos; `repos.toml` isn't read (D33).

## Not in scope

- The project or a router choosing the playbook (D32), and changing the playbook of a task that runs.
- How a result of another playbook's own templates looks in Linear: R29's per-template mapping (D9) stays as it is.
- **A task started outside Linear that pulls an issue** ("pull linear issue GAM-…", Christian's idea, Nov 6 2026): a job
  has no Linear token and its MCP catalog holds no Linear server, so shape couldn't read the issue. It would need a
  client that reads the issue and sets `linear_issue` (`srt submit --linear-issue`), or a read-only Linear server in the
  catalog. D13's field is what either would set, and without the adapter's link such a task doesn't show in Linear.
- Mirroring a task from `srt` into Linear; the adapter opening sessions (D19).
- Comments and issue events (D12): a reply to a result comment, a label change, removing the delegate.
- The session's `plan` checklist, tool-level progress (D17).
- A guard that the MR really names the issue (R43), and reading the MR's state from GitLab (D19).
- A Postgres login of the adapter's own (D14).
- (M12) The repos' workspaces: which workspace a repo is in doesn't change a prompt's handling, and the chat names
  none (R49).
- A deployment (M5): the StatefulSet, the operator's Funnel Ingress and the Secrets are [k8s](k8s.md)'s. The adapter's
  needs stay one replica, `DATABASE_URL`, the API's URL and token, and the four variables.
- Rendering the mapping generically from marked template fields (D9): a playbook change, deferred.

## Open checks

- **O1** Answered: see R25.
- **O2** Answered: see R35.
- **O3** Answered in part: see D17. Still open, by hand on a test session, each with what its answer
  changes:
  - whether an ephemeral `thought` keeps a session from `stale`, and how an activity brings it back (31 minutes of
    silence): if an ephemeral line doesn't count, R34's 10-minute line becomes persistent;
  - whether a prompt in a session in `error` arrives as `prompted` (post an `error` activity, then reply): if an
    `error` session takes no prompt, the `error` activities of R21 and R29 become `response`s;
  - whether a `thought` moves a session out of `stopping`: if a `thought` doesn't move a session out of `stopping`,
    R13's note to another user's stop leaves it so until its next `response`: acceptable, since the task runs on;
  - whether `agentActivityCreate` fails while the app's webhook is disabled, as `agentSessionCreateOnIssue` does:
    activities refused on a disabled webhook are what R26 waits out.
- **O4** Answered: see R6, R23, R28 and D19.
- **O5** Answered: see R35, R18b, D5 and D22.

## Acceptance

Offline, in CI: a fake Linear (httpx's mock transport, which records every mutation, enforces `id`s and can fail or
answer 429), the API's client over a fake transport, and an in-memory record. As in [store](store.md), one suite runs
against the in-memory record in CI and against Postgres in I1.

- **A1** `tests/test_factory_linear_webhook.py`, `tests/test_factory_linear_service.py`,
  `tests/test_factory_linear_released.py`: R1 to R6 and D22, offline.
- **A2** `tests/test_factory_linear_worker.py`, `tests/test_factory_linear_prompts.py`: R7 to R10, D21, D25 and D26,
  offline.
- **A3** `tests/test_factory_linear_prompts.py`, `tests/test_factory_linear_follow.py`,
  `tests/test_factory_linear_released.py`: R11 to R20, R22, R26, D6, D21, D22, D24 and D27, offline.
- **A4** `tests/test_factory_linear_start.py`, `tests/test_factory_linear_prompts.py`: R17 and R21 to R23, and D31: a
  start whose task isn't recorded yet, a task the API answers 404, the wait and the notice; R22a and D32: no playbook
  label, one, one in capitals, one beside a `repo:` label, two (also while the session waits for a repo), an unknown
  name, and a second task of the issue; offline.
- **A5** `test_factory_linear_client.py`, `test_factory_linear_follow.py`, `test_factory_linear_prompts.py` and
  `test_factory_linear_service.py` in `tests/`: R24 to R27, offline.
- **A6** `tests/test_factory_linear_render.py`, `tests/test_factory_linear_follow.py`,
  `tests/test_factory_linear_client.py`: R26, R28, R29, D7, D21 and D29, offline.
- **A7** `tests/test_factory_linear_follow.py`: R30 to R32 and R34, offline.
- **A8** `tests/test_factory_linear_sweep.py`: R11 and R35 to R37, offline.
- **A9** `test_factory_linear_record.py`, `test_factory_store.py`, `test_factory_api.py`, `test_factory_srt.py`,
  `test_factory_orchestrator.py` and `test_factory_playbooks.py` in `tests/`: R38 to R44, offline and on Postgres in CI;
  and D31 on Postgres in CI: a link, an outcome and a post that name a task `tasks` doesn't hold are written, while a
  link whose session isn't recorded stays a bug's error ([store](store.md) R41).
- **A10** `tests/test_factory_linear_service.py`, `tests/test_factory_k8s.py`: R45, R46 and [k8s](k8s.md) A2, A6,
  offline.
- **A11** `tests/test_factory_linear_token.py`, `tests/test_factory_linear_service.py`,
  `tests/test_factory_linear_webhook.py`: R48, D23 and D31's notice on the API's 401, offline.
- **A12** (M12) `tests/test_factory_linear_start.py`, `tests/test_factory_linear_prompts.py`, with
  `tests/factory_linear.py`'s fake API serving `GET /repos`: R49, D33 and R8's, R17's and R22's M12 parts (the names
  and the buttons from `GET /repos`, a list that changes between two prompts, none read from `repos.toml`; a 5xx, a
  401, a 404 and a body that doesn't read failing for now, the notice on the first two kinds alone), offline.

Integration runs, on a test issue, by an interactive session on the host: a job has no `.env.linear`, no Funnel and no
Linear app. M4's three acceptance lines are I2, I3 and I4:

- **I1** The record's suite against Postgres (`FACTORY_TEST_DATABASE_URL`) runs in CI, as [store](store.md) I2;
  migrations 0004 and 0005 on the factory's own volume, after a `pg_dump`, stay with this interactive session.
- **I2** One task, retries included: a delivery that fails (the service stopped for over a minute) and Linear's retry,
  with the sweep in between: exactly one task, one first `thought`.
- **I3** A whole task: delegation, a `repo:` label and without one (the buttons), shape's questions answered in the
  chat, Approve and Reject on spec and plan, implement, the review loop, the report. Each result a comment, shape's and
  plan's once, the approved version; the MR in the session's header; the session `complete` at the end. Costs are a real
  task's: use a small change.
- **I4** A forged, a stale and a repeated delivery by hand (curl from outside, through Funnel) are refused or change
  nothing; `/health` isn't reachable through Funnel; the factory's own activities start nothing.
- **I5** A restart: the service stopped during a job and started after it ended, and after a question was asked; each
  post arrives once, and the session goes on.
- **I6** The sweep: a delegation while Funnel is down, with the retries left to run out or the delivery lost by hand;
  the next sweep starts the task.
- **I7** Stop during a job: the job stops, the task is `cancelled`, the session `complete` and still so after the job
  ended. D5, a reply during a job (O5): its note within `FACTORY_LINEAR_SWEEP_S`, and no second answer when the task's
  end releases it. D6, a mention during a task, and after it. D24, a reply after done with the issue open: it goes on
  with the task, on its MR; and `/new <request>`: a new task, its prompt holding the spec, its own MR.
- **I8** The merge: the MR's description names the issue, the guard passes, the issue moved to the first started state
  when the task started, to In Review when the report marked the MR ready (D29), and to Done only by Christian's
  merge.
- **I9** (M12) After M12's step 3 ([contracts](contracts.md) D36): a delegation on a test issue without a `repo:` label
  gets "Which repo?" with one button per name `GET /repos` lists; after the switch, a repo added to a test `Workspace`
  alone is among the buttons of the next delegation, and a `repo:` label naming it chooses it, with no pod restarted
  (R22, R49).

## Stops

- An API change beyond D13, D25 and D33's `GET /repos`, or a Linear secret or call in any process but `linear`.
- A connection to RabbitMQ, or a read or write of a table that isn't `linear_*` (D14), but for R2's migrations.
- O4 or O5 answered in a way their own text doesn't provide for.
- A Linear call that sets an issue's state to anything but the first started one (D7) or In Review (D29), merges, or
  approves.
- A playbook change beyond R43 and R44 (D9), and D29's `ready` in report's result.
- A contract change beyond D13.
