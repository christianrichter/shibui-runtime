# Linear adapter

- **Milestone:** M4, Linear GAM-203; M5 (the API's token, k8s), GAM-206.
- **Status:** its row in [README.md](README.md) ("The specs").
- **Code:** `src/shibui_runtime/factory/linear/` (`python -m shibui_runtime.factory.linear`), the workload `linear`
  ([k8s](k8s.md) R3), migrations `0004`, `0005` and `0007` of the [store](store.md). It is a client of the
  [API](api.md). Every fact about Linear that a requirement rests on, from the spike of Nov 5 2026 and the open
  checks, is in this spec, since a job can't reach the host's records.

## The task

An issue delegated to the factory's Linear app becomes a `software-change` task. The conversation runs in Linear's agent
session, the chat next to the issue: the factory's questions, Christian's answers, his approvals and his stop. Each
job's result becomes a comment on the issue, and the MR names the issue, so that his merge closes it. The workload
`linear` is the only part of the factory that talks to Linear: it answers Linear's webhook, calls the API over
HTTP as the TUI does, and keeps a small record of its own: which session holds which task, and what it has posted.

## Decisions

Christian's seven for M4 (Nov 6 2026), final, numbered as he numbered them:

- **D1** Its own workload, `linear`. Funnel points only at it. It holds the Linear secrets (`.env.linear`, never
  `.env.docker`), answers the webhook, posts the first activity within 10 seconds (later behind another prompt's
  downloads, [inputs](inputs.md) D16), and calls the API over HTTP like the TUI. The API stays off the internet: no
  `/hooks/`, no Linear code, no Linear secret. This changes DESIGN.md, which put `/hooks/` on the API. D13 is the API's
  one addition.
- **D2** A sweep at start, on x500's cluster ([k8s](k8s.md) D30), where the Tailscale operator creates the Funnel by
  itself. The sweep finds sessions with no task, since Linear gives up after 3 retries over about 7 hours and may
  disable the webhook.
- **D3** A delegation starts `software-change`, with the issue's title and description as the task text, and only
  sessions Christian started count. The repo comes from a `repo:<name>` label, else a choice of the target repos with
  buttons. A `question` playbook can come later.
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
  from `srt` or the TUI goes on without one. No new endpoint, and no Linear code in the API.

Proposed with this spec and approved by Christian (Nov 6 2026), for what D1 to D7 left open:

- **D14 The record.** Tables of the adapter's own in the factory's Postgres (R38), which only it reads and writes, over
  its own connection; everything about a task itself goes through the API. It answers what the API can't: which session
  holds which task, which prompts were handled, what was posted. A session has many tasks (D24) and an issue many
  sessions (D6), and a session can wait for a repo with no task yet, so columns on `tasks` wouldn't do. New endpoints
  would go against D1, and a file on a volume would be a second record to back up and to move in M5. So DESIGN.md's
  principle 5 gets one exception. The connection uses the shared `factory` login, so that the adapter keeps to its
  tables is a rule, not a permission: an accepted risk, since the service is reachable from the internet only through
  R4's signature check, and whoever passes it could call the unauthenticated API anyway (until M5; from then on the API
  asks for the token, which the adapter holds, D23).
- **D15 Following a task.** The adapter polls, and doesn't hold streams open. Events are never stored (contracts R17),
  so a restart has to read the timeline anyway; reading the timeline is then the one path, live and after a restart,
  with no stream to reconnect and no event to miss. What gets posted follows from the timeline and the record (R28), and
  `status_seq` says when to read it (R30). A stored position, the `status_seq` last worked through, is the whole state:
  nothing marks a task as finished with, so a task that comes back after an `srt reply`, or a job that ends after its
  task was cancelled, is seen like any other change. The price is up to 5 seconds of lag (more while a prompt's files
  download, [inputs](inputs.md) D16), which suits a chat, no
  tool-level progress, and a limit: only the 500 newest tasks are looked at, about five weeks of work at today's rate,
  far longer than a task runs. A `done` or `failed` task can come back later: by a reply while its issue is open
  (D24), or by `srt reply`. One that has left the 500 newest by then isn't followed (R30), so nothing of its new run
  reaches the chat.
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
  tool level: the timeline doesn't hold it (D15), and a job's stream stays `srt follow`'s.
- **D18 One worker.** As in the orchestrator (D1 there): one loop does one thing at a time, so that a prompt and a pass
  never race for a session, and one replica only, on x500 too. The webhook handler only stores and answers.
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
  - The adapter never opens a session, and a task from `srt` or the TUI doesn't show in Linear.
- **D20 The sweep.** D2's sweep also runs on a timer, not only at start: a sweep at start alone doesn't notice Funnel
  gone while the factory stays up. It reads prompts directly (`agentActivities`, R35), so nothing depends
  on which sessions changed. A prompt older than the adapter's first start doesn't count, such as the spike's sessions.
  The record keeps that time, and the time the next sweep reads from.

From M4's integration runs (Christian, Nov 9 2026, final):

- **D21 A typed `/stop`, and a Stop option.** Linear shows "Stop session" only while a session is `active`. After an
  `elicitation` (the router's question, "Approve it?", "Which repo?") the session is `awaitingInput`, with no Stop,
  and the adapter cancelled only on `signal` `stop`, so a task waiting on a question couldn't be stopped from the
  chat, against D8. So a body that starts with `/stop`, followed by white space or the end, is a stop, by
  R18's one rule for a button and for typing, and takes R16's path with everything R16 does; the rest of the body is
  ignored. It is a stop wherever a stop is special: before R17, and in R8's "a stop is never held back"; one
  predicate says so in both places. It matches as `/approve` does: anchored at the body's first character,
  case-sensitive, nothing stripped, so `/stopped`, `stop` and ` /stop` are replies. The options under a question that
  names a job gain a third, Stop, with the value `/stop` (R28 item 4); "Which repo?" keeps its repos only. Another
  user's `/stop` gets R13's note, as the signal does. This adds Stop and `/stop` to D10's buttons and to D12's "only
  Stop session cancels", whose texts stay as they were decided.
- **D22 A released reply closes its session again.** The `response` that ends a task releases a reply Linear held
  during a job: its `prompted` delivery is "stored already" by R6's key, so nothing answers it, and the session stays
  `pending`, "thinking" for a task that has ended: `agentSession(id) { status }`, read with the app's token, gave
  `pending` for it, while Linear's retries of a delivery left a session `awaitingInput` or `complete` (Nov 9 2026). So a
  repeated `prompted` delivery of a handled prompt
  goes to the worker, and when the session has no `running` or `waiting` task and reads `pending`, one `response`
  closes it again (R18b): R18a's ended text, or, for a released stop, R16's "Nothing is running here." (Christian, Nov 9
  2026: a `/stop` typed during a job is held as a reply is, the sweep brings it, and it cancels the task, so its
  release finds nothing left to stop, which is what R16 tells a stop with no task). The IDs are kept in memory only,
  with no record change: after a restart between the delivery and the post the session stays `pending`, which is
  accepted.

From M5's spec (GAM-206):

- **D23** The adapter sends the API's token ([api](api.md) D16) on every call to the API, as `srt` does (Christian, Nov
  9 2026, [k8s](k8s.md) D3, which says why). A 401 from the API is a call that fails for now (R8), not a refusal: a
  wrong token is a mistake in the configuration, and the prompts wait until it is fixed rather than being answered as
  refused (proposed with this spec).

From GAM-265 (Christian, Nov 13 2026):

- **D24 A reply to an ended task goes by the issue's state** (reverses D4). Under D4 a reply after the task's end
  started a new task from master, with its own branch and MR, while `srt reply` continued the task on its branch and
  MR; the adapter has no GitLab access and can't tell whether the MR was merged. A follow-up written as a reply then
  cost a new task and MR where a fix and a review on the open MR would have done. The issue's state tells
  a merge apart: the MR's `Closes` line (R43) moves the issue to Done when it merges. So:
  - a reply to a `done` or `failed` task goes by the type of the issue's state, read from Linear now with D7's read.
    Neither `completed` nor `canceled` (so `triage`, `backlog`, `unstarted`, `started`, and `duplicate` by the rule's
    letter): the reply goes to that task, as to a `waiting` one, on its branch and MR, and starts a new stint with
    fresh limits ([orchestrator](orchestrator.md) D32, R41). `completed` or `canceled`: R20 and a new task, its prompt
    R23's follow-up, as D4 had it;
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

From GAM-291 (Christian, Nov 15 and 16 2026):

- **D25 Writes to the API repeat** (replaces D16's last part). Each write to the API carries an ID of its prompt's
  key, which the API takes as the new row's own ([api](api.md) D19, R25), so a write whose answer was lost, by a
  timeout, a dropped connection or a crash after the API acted, is sent again at the next try, and the API answers it
  as it answered the first (R10). The record no longer keeps what a prompt was about to send, and with it go the
  resume after a restart, the note "This may not have gone through", the stop's recorded list of tasks to cancel and
  the task R10 left without a link: one ID costs less than the machinery that avoided a repeat. One gap is accepted:
  a start whose answer was lost while another session of the issue starts a task before the retry; R20 then refuses
  the retry, and the first task stays unlinked ([inputs](inputs.md) R21 accepts one more of its kind, a retry its
  downloads refuse). A second one is closed (Christian, Nov 16 2026: a stop must stop what
  exists): a stop in the session before the retry, which ends the start's prompt `ignored` (R16), cancels the task the
  start's ID names and links it to the session, so that its end is posted. The rollout's accepted windows are
  [store](store.md) R28's.
- **D26 A prompt that keeps failing is set aside.** A prompt whose handling raises a bug's exception is answered and
  set aside after three tries (R8), with an `error` activity whose text is Christian's: before, it was tried again at
  every tick and held back its session's later prompts for good. The count is in memory, so a restart gives the prompt
  three tries more.

From GAM-325 (Christian, Nov 22 2026):

- **D27 The buttons again after a note.** A note while the task waits is an `elicitation` without options, and once
  one followed R28 item 4's options post, Linear showed no buttons any more (I3, Nov 22 2026: a reply with 21 files,
  refused by [inputs](inputs.md) R22); nobody has checked Linear's docs for the rule behind it. Christian then had to
  type `/approve` or `/stop`, and nothing in the chat said so. So such a note is followed by the options post again,
  when the buttons were shown before ("Words"). The note can't carry the options itself: Linear's thread shows only
  its own list for an elicitation with options (R28 item 4), so the note's text would be hidden. A typed `/approve` or
  `/stop` keeps working (R18, D21).

From GAM-335 (Christian, Nov 23 2026):

- **D28 `/approve` only** (replaces D19's "`/go` counts as `/approve`"). `/go` is no longer an approval, here or in the
  TUI ([clients](clients.md) D17): a body that starts with `/go` is an ordinary reply (R19), like any other text, with
  no handling of its own. Why: the factory's record holds 98 Linear prompts starting with `/approve` from Nov 11 to
  Nov 23 2026 and none with `/go`, and on Nov 23 2026 the router's question in a chat said "Send /go to approve it"
  above a footer that said "/approve approves shape job …".

From GAM-333 (Christian, Nov 22 and 24 2026):

- **D29 The issue follows the MR to In Review.** An MR stays a draft until the report marks it ready
  ([playbooks](playbooks.md) D54), and the issue showed none of that: it stayed In Progress until the merge closed it
  (runtime !172 and shibui-workflow #90, Nov 23 2026). So:
  - report's result says whether it marked the MR ready: `ready`, true only when the job ran the ready command and the
    command succeeded, set the same way after `glab mr update B --ready` and after `gh pr ready B`
    ([playbooks](playbooks.md) D32, D54). A result without `ready`, from a report before D29, counts as not ready;
  - the adapter moves the issue to its team's In Review state once the task has ended (`done`, `failed` or
    `cancelled`, with `ended_at` set, as for its end, R28 item 5), when the task's newest `report` job finished with
    `ready` exactly true and no `implement` or `fix` job comes after it in the timeline's order: a fix makes the MR a
    draft at its start (D54). The move doesn't depend on the forge, and Done stays the merge's (D7);
  - In Review is the issue's team's workflow state of the type `started` whose name is exactly `In Review`
    (case-sensitive, nothing stripped), read with D7's `IssueState`; a team with none, or with two, is R26's error;
  - only forward: the issue moves from a state of the type `triage`, `backlog` or `unstarted`, or from one of its
    team's started states with a lower `position` than In Review's; In Review itself, a started state at or after
    it, and `completed`, `canceled` and `duplicate` stay. Nothing moves it back: a reply's stint after the report
    leaves it In Review while its fix makes the MR a draft again, which is accepted;
  - the move is keyed per report job (R28 item 6), so a later stint whose report marks the MR ready checks the issue
    again.

  A review request on the MR and Linear's magic words were considered and not taken.

## Requirements

Words: a **prompt** is an `agentActivity` of content type `prompt`, which is what Christian's delegation, mention, reply
or stop arrives as. A **post** is anything the adapter sends Linear. **The owner** is the user `LINEAR_OWNER_ID` names,
Christian. An issue's tasks and a session's are those linked to it in the record (R38). **The session's task** is its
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
- **R8** A call that fails for now (no answer, a 5xx, a 429 or a GraphQL error whose `extensions.code` is
  `RATELIMITED`, a 401 after a new token, a token request that fails, R24; M5: the API's 401, R48)
  leaves its prompt unhandled, or its post unposted, and the loop tries again at the next pass. A prompt that fails
  holds back the later prompts of its session, to keep their order, and no other session's; a stop, the signal or a
  typed `/stop` (R16, D21), is never held back. A database failure is the same for every prompt and post: the loop
  waits 5 seconds and goes on, as the orchestrator's D9 has it, while R3 and R6 say so to the outside. A prompt whose
  handling raised a bug's exception, anything but these failures, is tried again at the next tick too, and counted,
  per prompt and in memory since the start (D26); these failures neither count nor reset the count. On the third,
  instead of a fourth try, the prompt gets an `error` activity, keyed `failed:<activity id>`, "The adapter failed three
  times on this message and set it aside, so nothing came of it. Its log has the error.", and ends `refused`, so that
  its session's later prompts are handled. The post is a prompt's own: Linear's error (R26) is logged and the prompt
  still ends; a post that fails for now leaves the prompt for the next tick, which goes straight to the post; any
  other exception while posting it is logged, and the prompt ends `refused` all the same. R18b's released IDs keep
  their own handling of a bug. R10 says how a write to the API is repeated, and R25 keeps a post from doubling.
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
  cancel, with its own ID, to the task whose ID is each one's `api-task:<activity id>` ID (R10). A 202 or a 409 says
  the task is there: the stop links it to the session, in the transaction that ends the older prompts, so that it
  counts as a task to cancel and the pass posts its end (Christian, Nov 16 2026); a 404 means there is no such task,
  and another 4xx is a refusal, as below, and links nothing. With a task to cancel or one cancelled so: `forwarded`,
  and the pass posts the end (R29); a 409 counts, since it means the task is cancelled already. A cancel that fails
  for now (R8) leaves the stop unhandled, and its next try cancels again, each with its own ID, the tasks that still
  run or wait; one whose cancel landed gets its first 202 back. A cancel refused with another 4xx (R48's 401 fails for
  now) gets, once the stop's other cancels went, R18's text, "The factory refused it: `<the API's detail>`", as a
  `response`, keyed `note:` (R25), which takes the session out of `stopping`, and the stop is `refused`. With none of
  these: a `response`, "Nothing is running here.", `noted`, since a session left in `stopping` waits for a
  `response`.
- **R17** A session waiting for a repo (R22): a body that, stripped, is one of `REPO_URLS` goes to R20 with that repo,
  and the request stays the one R22 stored; any other body gets R22's `elicitation` again, the request unchanged,
  `noted`.
- **R18** A body that starts with `/approve` or `/reject`, each followed by white space or the end, is an
  approval, or a rejection, by the one rule for a button and for typing: a click puts the option's value into the reply
  box, verbatim. The rest of the body, stripped, is its text. `/stop`, by the same rule, is R16's (D21); `/new`, by the
  same rule, is R18c's.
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
  - With a request: R20, whatever the session's task, and R21; R23 gives the first task's prompt or the follow-up's, as
    the issue's tasks say, and R21's repo rule holds. R20's refusal is the spec's note here, not a `response`: a
    `thought` while the session's task is `running`, an `elicitation` while it is `waiting`, so that the session stays
    open; a `response` otherwise.
  - Without one: a note, "Add the request after `/new`, as in `/new <request>`.", `noted`.

  It takes no R18a check, since it answers nothing, and R8's "never held back" stays a stop's. A session waiting for a
  repo gets R22's question again (R17 comes first).
- **R19** Any other body, by the state of the session's task, read from the API; its uploads go with its write as
  files ([inputs](inputs.md) R18 to R22):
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
- **R20** The gate before any task (D3, D6, D19, D24). With an unfinished task of the issue, in whatever session, the
  prompt gets a `response`, "Already running in `<that session's URL>`, task <8 hex>. Nothing was started.", `noted`,
  and the session stops waiting for a repo; for `/new`, the spec's note instead (R18c). Otherwise R21 starts the task.

### Starting a task

- **R21** A task is started with `POST /tasks`: `playbook` `software-change`, `repo`, `ref` `master`, `prompt`,
  `linear_issue` the issue's identifier, `source` `linear`, and the uploads of the description and the request as
  files ([inputs](inputs.md) R18 to R22). The repo is R17's when the prompt chose one, or else the
  issue's newest task's (D24), or else R22's. The answer's ID is linked in the record in the transaction that writes the
  prompt's outcome, `started`, and the session stops waiting for a repo. A 4xx is an `error` activity with the API's
  `detail`, and the prompt is `refused`. When the session waits for a repo (R22), the wait ends and the stored request
  goes, in the transaction that writes the outcome, and the `error` activity's text ends with " The request is dropped;
  send a new one." A call that fails for now (R8) leaves the wait and the request as they are, and the next try sends
  the same request with the same ID (R10). An API that can't be reached, or whose answer was lost, gets one persistent
  `thought`, "The factory's API doesn't answer. I'll keep trying.", and R8 applies.
- **R22** The repo of an issue with no task before: the issue's labels are read from Linear; exactly one repo named by
  labels of the form `repo:<name>`, the name one of `REPO_URLS` in any case, is the repo. Linear gives a label by its
  own name, not its group's: a label `runtime` in a group `repo` comes back as `runtime` and names no repo, so a repo
  label is a label of its own named `repo:<name>`. Otherwise the session waits for a repo: it stores the request, and an
  `elicitation`, "Which repo?", goes out with `signal` `select` and `signalMetadata`
  `{"options": [{"label": <name>, "value": <name>}, ...]}`, one option per name of `REPO_URLS`, sorted, the prompt
  `noted`.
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
  and again on a 401, one retry; it is kept in memory only (D11). Tokens side by side stay valid, so a restart doesn't
  disturb anything.
- **R25** An activity is `agentActivityCreate` with `agentSessionId`, `content` `{"type": <type>, "body": <text>}` and,
  as a requirement says, `ephemeral`, `signal` and `signalMetadata`; a comment is `commentCreate` (R28). A post with a
  key (D16): when the record holds the key, nothing. Otherwise the call is made, and on success, or on Linear's answer
  that the ID exists, the key is recorded. That answer is HTTP 200 with a GraphQL error whose message starts with
  `conflict on insert of`, and its code `INPUT_ERROR` (O1). An activity or a comment carries the key's ID: the UUID v5
  of the key in a namespace fixed in the code, with its version bits set to 4, since Linear asks for the v4 format.
  `agentSessionUpdate` and `issueUpdate` take no ID, and repeat harmlessly: a second `addedExternalUrls` with one URL
  leaves one link (O1). The keys are R28's and, for a prompt's own posts, `<name>:<activity id>`, one name per post of
  R8, R10 to R22 and R26. Ephemeral lines have no key, no chosen ID and no record, and one that fails is dropped.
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
  - `done`: a `response` with the `summary` of the newest applied `complete`, its MR's URL, and the line "While the
    issue is open, a reply here goes on with this task, on its branch and MR; `/new <request>` starts a new task from
    master." (D19, D24).
    The summary is the `output.summary` of the newest decision whose `action` is `complete` and whose verdict is `ok`
    ([orchestrator](orchestrator.md) R34), read from `GET /tasks/{id}/decisions` only while the task's end isn't
    recorded; without one, "Done.". Its MR is the newest of the task's finished `implement` jobs' `mr_url`s, and the
    MR line is left out when there is none;
  - `cancelled`: a `response`, "Stopped.", and, for a cancel from outside Linear, its reason when it has one: the text
    of the newest `cancel` message whose `source` isn't `linear`, when it isn't empty;
  - `failed`: an `error` activity with the newest decision's `reason`, and the line "While the issue is open, a reply
    here goes on with this task; `/new <request>` starts a new one." (D24). Without a decision that has a reason, the
    reason is the newest failed or lost job's `failure_reason`, and without that there is no reason line.

### Following

- **R30** A pass (D15): `GET /tasks?limit=500`, newest first. Each linked task listed with a `status_seq` other than its
  link's `seen_seq` (−1 when linked) is read with `GET /tasks/{id}`, R28's posts are made in order, and only when none
  is left for later (R8, R26) the timeline's `status_seq` becomes `seen_seq`. A task the API doesn't answer for ends the
  pass (R8).

  The links are taken oldest first, and a linked task the list leaves out is ignored. The worker's checkpoint (R7) runs
  before every call to the API or Linear. A post is left for later as R26 says, or when the key it requires isn't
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
  - `linear_tasks`, the link: the task's ID (a foreign key to `tasks`), the session, the issue's ID, `seen_seq`, when it
    was linked. One row per task; a session has any number; an issue's tasks are found by its ID;
  - `linear_prompts`: the activity's ID (the key), R6's fields, how it came (`webhook` or `sweep`), when it arrived,
    when it was handled, its outcome (R9), the task it started; `0007_linear_no_sending.sql` drops the column that held
    what a prompt was about to send, which D25 made unneeded ([store](store.md) R28);
  - `linear_posts`: the key, the session, the task when it has one, the ID Linear holds it under, when it was posted;
  - `linear_state`: the first start and `sweep_from`.

  Only the adapter reads or writes them, and it touches no other table: the one exception to [store](store.md) D4, R13
  and R14, which say so, as [store](store.md) R4 names the adapter among those that run the runner.
  No row is deleted (store R12). Each of a prompt's changes commits on its own; R21's link and outcome commit together.

### A task's issue (D13)

- **R39** See [store](store.md) R21.
- **R40** See [api](api.md) R4, R5, R7 and R8, and [clients](clients.md) R2.
- **R41** See [playbooks](playbooks.md) R7 and D34.
- **R42** See [orchestrator](orchestrator.md) D16 and R36.
- **R43** See [playbooks](playbooks.md) D34 and R17. A `Closes <the issue>` line at the end of a pull request's
  description closes the issue at its merge on GitHub too (Nov 6 2026), as an MR's does on GitLab.
- **R44** See [playbooks](playbooks.md) D34.

### Deployment

- **R45** The StatefulSet `linear` ([k8s](k8s.md) R3, D23): the runtime image with the entrypoint `python3 -m
  shibui_runtime.factory.linear` after `tini --` ([k8s](k8s.md) D18), the port 8010, all of the Secret
  `factory-env-linear` (R46), `DATABASE_URL` with Postgres's password ([store](store.md) R23),
  `FACTORY_API_URL=http://api:8000` and, M5, `FACTORY_API_TOKEN` (R48), the password and the token from the Secret
  `factory-env` ([k8s](k8s.md) R10), ready once its port listens ([k8s](k8s.md) D24). No `.env.docker`, and no broker
  URL: it never connects to RabbitMQ.
- **R46** `.env.linear` (gitignored, mode 600, outside the image: `.dockerignore` is an allowlist) holds
  `LINEAR_CLIENT_ID`, `LINEAR_CLIENT_SECRET`, `LINEAR_WEBHOOK_SECRET` and `LINEAR_OWNER_ID`. A worktree Claude creates
  gets a copy through `.worktreeinclude`, which copies `.env.docker`, `.env.linear`, `.env.x500` and `docker/.env`.
  `make -C k8s secrets env=x500` makes the Secret `factory-env-linear` from it, and refuses a missing file
  ([k8s](k8s.md) R9).
- **R47** The public route is the operator's Funnel Ingress `factory-hooks` ([k8s](k8s.md) R7): only `/hooks/linear` is
  public; `/health` isn't. The setup from scratch: `docs/RUNTIME.md`, "The Linear adapter's setup".

### M5: the API's token

- **R48** (M5) Every call to the API carries `Authorization: Bearer <FACTORY_API_TOKEN>` (D23). A 401 from the API is
  logged as an error that names `FACTORY_API_TOKEN` and not its value, and fails for now (R8): the prompt or post
  waits for the next pass. It fails for now as a 5xx does, and the next try sends the same write with the same ID
  (R10); it is never one of the 4xx that end a prompt `refused` or `noted` (R16, R18, R19, R21).

## Not in scope

- `question` tasks from Linear (D3), a label or the project choosing the playbook.
- **A task started outside Linear that pulls an issue** ("pull linear issue GAM-…", Christian's idea, Nov 6 2026): a job
  has no Linear token and its MCP catalog holds no Linear server, so shape couldn't read the issue. It would need a
  client that reads the issue and sets `linear_issue` (`srt submit --linear-issue`), or a read-only Linear server in the
  catalog. D13's field is what either would set, and without the adapter's link such a task doesn't show in Linear.
- Mirroring a task from `srt` or the TUI into Linear; the adapter opening sessions (D19).
- Comments and issue events (D12): a reply to a result comment, a label change, removing the delegate.
- The session's `plan` checklist, tool-level progress (D17).
- A guard that the MR really names the issue (R43), and reading the MR's state from GitLab (D19).
- A Postgres login of the adapter's own (D14).
- x500 (M5): the StatefulSet, the operator's Funnel Ingress and the Secrets are [k8s](k8s.md)'s. The adapter's needs
  stay one replica, `DATABASE_URL`, the API's URL and token, and the four variables.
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

- **A1** R1 to R6: each missing variable exits non-zero and names it; the service starts and takes a delivery with
  Linear and the API down; `/health` with Postgres up and down; a valid delivery is stored and answered 200 without a
  call to Linear or the API; a wrong, missing or body-altered signature 401; a stale and a future timestamp 400; above 1
  MiB 413; a repeat with another `Linear-Delivery` stores nothing new; a `PermissionChange` 200 with no effect; a
  payload without an issue, its `url` null, stored; a database failure 503; no secret in the logs. D22's part: a
  repeated `prompted` delivery answered 200 without a call to Linear or the API, its activity's ID handed to the
  worker, and a repeated `created` one's, or one the database failed, not; the service's app handing it to its worker.
- **A2** R7 to R10: prompts oldest first; a failing prompt holds back its session's later ones and no other session's; a
  stop, the signal and a typed `/stop` (D21), goes past a failing prompt and ends it; a pass stops for a waiting
  prompt; a call that hangs times out; a 429 fails for now; a database failure and the loop going on; R10, with the
  fake transport raising httpx's real errors: a call that can't connect and a 5xx tried again, across a restart too,
  with the same ID; a write whose answer was lost (`ReadTimeout`, `RemoteProtocolError`), before or after the API
  acted, and a crash after the API acted, sent again at the next try with the same ID, the outcome as if the first
  answer had arrived: one task, linked, `started`, and a reply and an approval found on the timeline, `forwarded` with
  "Got it." and no second call; each write's ID that of its key; a stop whose cancel timed out sends it again with its
  ID and takes a 409 as done; a stop whose cancel landed, its answer lost or a crash after it, finds it on the
  timeline, sends no second cancel and ends `forwarded` with no note, the end "Stopped." alone, and with two tasks
  cancels the one left; another stop's cancel isn't its own; a stop after a start whose answer was lost cancels the
  task the start's ID names, with its own ID, links it to the session and ends `forwarded` with no note, the start
  `ignored`, the end "Stopped." alone, and that cancel timing out is sent again with the same ID, the task linked once;
  an older prompt whose ID names no task (404), or whose cancel is refused (422, the stop `refused`), leaves nothing
  linked, and an older approval's ID isn't sent. D26: a prompt whose handling raises a bug's exception at three ticks
  running, a stop too, gets the `error` activity and ends `refused`, its session's next prompt handled at that tick; a
  failure for now between them neither counts nor resets the count, and neither does a database failure, which
  reaches the loop: database failures during a prompt's handling at three ticks running leave the next good tick to
  start the task; the post failing for now goes out at the next tick with no fourth handling; Linear's error or a bug
  on the post, the prompt `refused` all the same; a bug in its outcome's write, the next tick setting it aside,
  another session's prompt handled meanwhile.
- **A3** R11 to R20, a table test of every row: a prompt from before the first start; a session without an issue;
  another creator's session; another user's reply and stop, and the note in a session waiting for a repo; the first
  `thought` before any API call, with the API down and hung; stop for each state of the session's tasks, an older task
  brought back by `srt reply` among them, a 409, a 422 and one of two cancels refused, each with the refusal's
  `response`, `refused`, and with none; a repo reply, valid and not, a stop while waiting, and D6's refusal of a repo
  reply when another session started a task; `/approve`, `/reject` with and without text, `/go` and `/approved` as
  replies, a 409, a 422, and with no task; R18a, an approval and a reply written during a job and handled
  once the task waits on a question not yet posted, and one after that question was posted, a reply written after a
  task's end and before that end was posted, for a `done`, a `failed` and a `cancelled` task, the next pass then posting
  it; a repeated question that moved no `status_seq`, reaching the chat through R18a's reset; a note's type for each
  task state; a reply for each task state, a 422; D6's refusal in a new session and in an old one, D24 after it, the
  issue closed and open, a new session on an ended task; a mention with no task. R18a's link's `seen_seq` back to −1;
  a stop `forwarded` with no post, and the end a pass posts after it. D21:
  a typed `/stop`, alone and with text, for a `running` and a `waiting` task, with none, while the session waits for a
  repo, and from another user; `/stopped`, `/stops`, `stop`, ` /stop` and `/Stop` as replies; the Stop option's value
  a stop. R18b, through the webhook and the worker: a released reply and a released stop (D22) closing a
  `pending` session with one `response` each, a third delivery posting nothing; a session `complete`, `awaitingInput`
  or `active`, a repeated `created` delivery, and a session with a `running` or `waiting` task, getting nothing; a
  read or the post failing for now, posted at the next tick and not on a wake; Linear's error on either dropping the
  ID; a session held back by a failing prompt, one with a prompt stored while the check reads, and a stop's repeat
  before its end is posted, keeping it; an unhandled prompt's ID dropped; a bug keeping it. D24: a reply to a `done`
  and to a `failed` task forwarded to it while the issue is `triage`, `backlog`, `unstarted`, `started` or
  `duplicate`, and starting a new task with the follow-up's prompt once it is `completed` or `canceled`; a `cancelled`
  task's reply and a new session's prompt starting a new task with no read of the issue's state; the read failing for
  now (a 5xx, a 429), the prompt unhandled and its session's next prompt held back, both forwarded
  at the next tick; R26's error on the read refusing the prompt; the issue's unfinished task in another session
  refusing the reply with no read; R18a's note for a reply written before the end was posted, with no read. R18c:
  `/new <request>` after a `done` task with the issue open, and with no task, starting a task whose request is the
  rest, stripped; `/new` and `/new   ` getting the note; `/news`, `/new-ish idea`, `/new.`, ` /new` and `/New` as
  replies; `/new x` while the session's task is `running` and `waiting`, R20's text as a `thought` and as an
  `elicitation`, nothing started, and a `response` for another session's task; R22's question again while the session
  waits for a repo; another user's `/new`, R13's note. D27: with the task waiting on a question that names a job and
  its options posted, a reply's 409, `/new x`, another user's reply and a reply with 21 uploads each get their note,
  then the options again under `options-again:`, and the outcome as before, as does R18a's note once the options were
  posted; no options after the note when the question names no job, before the options were posted (R18a's note
  included), while the task runs, once it has ended, or while the session waits for a repo; a repeat of the prompt,
  after the options went out or with the options failing for now, posting them once and the note once; and Linear's
  error on the options logged, the outcome as without them.
- **A4** R21 to R23: the request, from the starting prompt and from R22's store; the repo from one label, in any case,
  from none, two and an unknown name, from R17, and the newest task's; the options; the follow-up's prompt with the spec
  and the MR, and after a task with no spec, carrying the issue's newest spec and its MRs; the 64 KiB cut; a 4xx; a 4xx
  while the session waits for a repo, which ends the wait and drops the request, and a failed write before its outcome,
  which changes neither, the next try asking the API again; a call whose answer was lost while it waits, before or
  after the API acted, which keeps both, and the next try that sends the same request with the same ID, one task
  linked; the API down, then back, with its one notice.
- **A5** R24 to R27: a token at the first call, none in the logs, a 401 refreshing once; R25's ID derived and stable, a
  v4 by its bits; a key recorded posts nothing; a repeat refused by ID counts as posted; two posts of one prompt have
  two keys; a post with a GraphQL error tried again after 5 minutes and at a restart, never dropped, the next post going
  out and `seen_seq` held, and posted once it passes; a read's error refusing its prompt; a prompt's own post with such
  an error dropped, the prompt going on; the ID's answer not counted as such an error; a 50,001-character text cut, the
  chat link last.
- **A6** R28 and R29, from a timeline as data: each row of the mapping, from `tests/factory_samples.py`'s results;
  `shape` and `plan` held back until an approval names them, a rejected one never posted, a shape approved after a
  rejection once; a failed job with a line and no comment; two MRs in a session both kept; only the newest question,
  only while `waiting`; the spec with a `shape` approval; the options, Approve, Reject and Stop (D21), after the text;
  each end; a task that ends twice;
  the issue's move from each of Linear's state types, `duplicate` included, its key recorded either way; no call
  anywhere that sets a state other than `started`'s. D29: the move to In Review from each of the fixture team's states
  (Triage, Backlog, Todo, In Progress, In Review, Done, Canceled, Duplicate), moving only forward, its key recorded
  either way and a second try `already` with no call; no In Review state, two, or only a near name, R26's error, held
  and posted after 5 minutes once the team has one; the move listed only after the end, for the newest report finished
  with `ready` exactly true and no implement or fix after it, for `done`, `failed` and `cancelled`, not while the task
  runs or waits, not for `ready` false or absent nor a failed report, and a second stint's ready report under its own
  key; over a whole task, the issue Todo, In Progress at the start, In Review at the end, and a reply's stint leaving
  it there.
- **A7** R30 to R32, R34: an unchanged `status_seq` makes R30 read no timeline; a failed post leaves `seen_seq`, and the
  next pass posts it and nothing else; a restart after each step posts nothing twice; a catch-up over a whole task, its
  answered questions left out; a task that came back and ended between two passes; a job that ends after its task's
  cancel, with its comment and MR link and no `thought` after the end; the running line's text, its 10-minute repeat,
  none while `waiting`, its return after a restart with `status_seq` unchanged, and a task that comes back getting its
  running line at once.
- **A8** R35 to R37, R11: the first start's times; a missed prompt starts a task; a prompt stored already, one before
  `sweep_from`, and another app's do nothing; a late delivery of a prompt from before the first start is `ignored`;
  `sweep_from` moves after a complete sweep, never before the first start, and not after a failed one; a session's reply
  and its delegation on two pages are handled in order.
- **A9** R38: the migrations' texts (0007's: [store](store.md) A10), and the rows holding what they leave; the record's
  suite (above). [store](store.md) R25 and R26 apply to the record: its updates' `LookupError`, and in memory a link's
  session checked; the suite checks the `LookupError` and the link's session on both records. R39 to R44: 422 on a
  bad `linear_issue`, the field in R7 and R8 of [api](api.md), `srt show` printing it, `source` `linear`;
  `mr_verdict` passed the task's issue, so that a `Closes` line passes and another issue doesn't; the prompts with and
  without one,
  `test_no_playbook_names_a_linear_issue` still passing. No CI test checks that a task without an issue gets every
  prompt it got before: [playbooks](playbooks.md) D34 records how that was shown.
- **A10** R46: `.env.linear` under `.gitignore` and not in `.dockerignore`'s allowlist. R45's workload:
  [k8s](k8s.md) A2, A6.
- **A11** (M5) R48: every call to the API carries the token; the API's 401 leaves the prompt unhandled and the post
  unposted, logged without the token, and the next pass tries again, a write with the same ID; a stop's cancel
  answered 401 is sent again and not taken as answered; the start fails without the variable.

Integration runs, on a test issue, by an interactive session on the host: a job has no `.env.linear`, no Funnel and no
Linear app. GAM-203's three acceptance lines are I2, I3 and I4:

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

## Stops

- An API change beyond D13 and D25, or a Linear secret or call in any process but `linear`.
- A connection to RabbitMQ, or a read or write of a table that isn't `linear_*` (D14), but for R2's migrations.
- O4 or O5 answered in a way their own text doesn't provide for.
- A Linear call that sets an issue's state to anything but the first started one (D7) or In Review (D29), merges, or
  approves.
- A playbook change beyond R43 and R44 (D9), and D29's `ready` in report's result.
- A contract change beyond D13.
