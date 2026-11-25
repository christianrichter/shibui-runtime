# Clients

- **Milestone:** M2, Linear GAM-213; M3 (playbooks, decisions, `srt replay`), GAM-214; M4 (a task's Linear issue in
  `srt show`, [linear](linear.md) R40); M5 (the API's token), GAM-206.
- **Status:** its row in [README.md](README.md) ("The specs").
- **Code:** `src/shibui_runtime/factory/client/`: `cli.py` (`srt`, the console script in `pyproject.toml`),
  `follow.py` (a task's stream), `show.py` (`srt show`'s timeline and the helpers both clients share: `short`,
  `clock`, the age), `replay.py` (`srt replay`), `checkout.py` (the checkout
  and, M5, the API's token, D14) and `tui/`, its input widget in `widgets.py` and its display helpers in `format.py`;
  and `src/shibui_runtime/factory/api_client.py` (HTTP and SSE, shared with the Linear adapter). The API they use:
  [api.md](api.md).

## The task

Clients talk only to the API (DESIGN.md, principle 5). `srt` is the command line and the TUI the interactive view;
both are HTTP and SSE clients of the API and run on the host.

## Decisions

- **D1** Removed (Nov 15 2026, GAM-283); `srt session pull` is R2's, and R9 holds the rest.
- **D2** `srt session pull` downloads with the host's AWS profile `richter`, not through the API ([api](api.md) D5)
  (Christian, Nov 2 2026).
- **D3** The TUI keeps the old TUI's layout and the commands that still apply; workflows, tags, `/advance` and deleting
  tasks go (Christian, Nov 2 2026).
- **D4** The TUI polls `GET /tasks` every 5 seconds for its table and streams only the selected task. A line with
  `#<repo>` starts a task; other text replies to the selected one (proposed with this spec; Christian, Nov 2 2026).
- **D5** Replaced by the `question` playbook (Nov 3 2026; [playbooks](playbooks.md) D7, R11).
- **D6** httpx for HTTP and SSE, Textual for the TUI (proposed with this spec; Christian, Nov 2 2026).
- **D7** A command that follows a task ends with an exit code per final state, so that a script can tell them apart: 0
  done, 5 failed, 6 cancelled, 7 waiting (after the spec check; Christian, Nov 2 2026).
- **D8** `submit --follow` also ends at a `state` that shows the task ended: the API creates a task `running`, so such
  a state came after the orchestrator or a cancel, and its `TaskStatus` may have gone by before the stream opened
  (taken while implementing, by the implementing session, Nov 2 2026).
- **D9** (M3) `srt replay` runs stored decisions again on the host, with the playbooks of a local checkout or
  worktree, and prints which actions changed; it writes nothing (DESIGN.md "The router": replayed before a change goes
  live) (proposed with this spec; Christian, Nov 3 2026).
- **D10** (M3) `srt submit --playbook` names a playbook, and `--template` means `job`; in the TUI `#<repo>/<playbook>`
  names one and `#<repo>` alone names none, so the API's default applies ([api](api.md) R4); `/approve` is the only
  approval (D17); `srt show` and the detail pane list the decisions (proposed with this spec; Christian, Nov 3 2026).
- **D11** `srt session pull`'s failures end with one line `srt: <what>` on stderr, nothing on stdout, and a code of
  their own (R4), so a script tells them from usage errors and the API's codes: 9 when the bucket holds no transcript
  for the session, 10 when S3 or AWS fails (the profile missing, no or expired credentials, access denied, a bucket
  that doesn't answer, the network, a local write under `~/.claude/projects/`). The bucket is checked first (HeadBucket,
  as [worker](worker.md) R2's check), so a 404 on the transcript after it means the session isn't there; that message
  names `s3://<bucket>/<key>` and points at `srt show`, which lists the session each job reported. The restore wraps
  its failures of S3, AWS, the network and the disk (botocore's `BotoCoreError` and `ClientError`, boto3's
  `Boto3Error`, s3transfer's `S3DownloadFailedError`, `OSError`) in `StorageError`, and nothing else, so a bug still
  shows; a missing transcript stays `MissingObjectError`, and the worker's outcomes ([worker](worker.md) R12) are
  unchanged. A pull that fails after writing files leaves them and says it is incomplete and that running it again
  overwrites them (Christian, Nov 3 2026).
- **D12** Textual's own quit stops the TUI's work (Christian, Nov 15 2026; it replaces Nov 4's hook, an override of
  `App._shutdown` with a stop and a wrapper around Textual's `work`, which guarded only the order `run_test` takes).
  On the production path, `run_async` (which `App.run` and `srt tui` take), Textual 8.2.8's message loop ends by
  cancelling the App's workers, setting `is_running` False and stopping its timers, and only then calls `_shutdown`,
  which removes the screens; uv.lock pins 8.2.8, and a test quits through that path. The TUI's workers use Textual's
  `work`; every write to a pane goes through `_pane`, which finds none once `is_running` is False; `on_unmount`
  cancels the workers, saves the history and closes the API client. `run_test` calls `_shutdown` directly, which
  removes the screens before the workers stop, so a test that starts workers cancels them before it leaves
  `run_test`.
- **D13** The TUI's detail pane renders what `srt show` prints as plain lines (Christian, Nov 8 2026). Every message's
  text (the kinds `prompt`, `reply`, `approval`, `cancel` and `question`) is Markdown, under its header line. The spec
  under the task's header is left out of the pane, since a job's result shows it. A dim rule without a title, as wide
  as the pane when the detail is written, comes before each message's block and each job's result block; job and
  decision lines get none, nor does a job without a result. `srt show` prints exactly what it printed before: `show_lines` joins the lines of
  `show_entries`, which the pane writes one entry at a time. The header's `question:` line and the notices stay plain
  lines.
  - A message's text and a result's Markdown fields (`write_result`, the spec among them) go through
    `format.PaneMarkdown`, a small subclass of Rich's `Markdown`: parsed by markdown-it with HTML off, so `<name>` and
    `task <8 hex>` keep their brackets, and with each soft line break rendered as a hard one, so plain lines stay lines
    (Christian, Nov 15 2026; it replaces Nov 8's hand-written helper). Lost and accepted: a backslash at the end of a
    line (a shell command's continuation) disappears in the detail pane, as CommonMark's hard break; `srt show` is
    unaffected.
  - The rule is written with `expand=True`: RichLog measures a Rule 1 column wide and would draw it at its 78-column
    `min_width`, not across the pane. Like every line of a RichLog, a rule is rendered once, when the detail is
    written, and no narrower than that `min_width`: a pane narrower than 78 columns scrolls sideways with or without
    the rules, and after a resize the rules keep their width until the detail is written again (at a selection, a
    status event, a `state` from the stream, or a command the API takes).
- **D14** (M5) `srt` and the TUI send the API's token ([api](api.md) D16), taken from `FACTORY_API_TOKEN` in their
  environment when it is set, and otherwise from that variable's line in the checkout's `docker/.env`, the file it is
  made in (RUNTIME.md), as `srt replay` reads the router's token from the checkout's `.env.docker` (R12). Nothing has to
  export it: an exported token would be in the environment of every Claude Code session started from that shell, and
  an `env` there would put it into the session's transcript. x500's API takes it from the same file, through its
  Secret ([k8s](k8s.md) R9), and `srt` reaches that API on the tailnet ([k8s](k8s.md) R7) (Christian, Nov 9 2026: a
  bearer token; where the clients read it, proposed with this spec).
- **D15** (M5) A task's event stream that brings nothing for 45 seconds, not even one of [api](api.md) R18's
  keep-alive comments, counts as dropped: three of the 15-second comments missed (Christian, Nov 13 2026). A client
  host that loses its network without the connection closing (a laptop that sleeps, a tailnet that goes down) would
  leave the stream waiting silently for as long as nothing reaches it, possibly for good: the client only reads, so
  TCP's retransmission limit (about 15 minutes on Linux), which applies to data sent and not acknowledged, never ends
  its connection, and httpx sets no TCP keepalive on its sockets. The client is the side that can tell, since the API
  keeps such a stream ([api](api.md) D18, [k8s](k8s.md) O2). `ApiClient.events` opens the stream
  with a read timeout of `EVENTS_READ_TIMEOUT_S` (45 seconds; connect, write and pool stay at 30), which every read
  from the network starts again, a comment's too; every other request keeps `DEFAULT_TIMEOUT` (30 seconds, a read 60),
  but a write with files, whose timeouts are 10 minutes ([inputs](inputs.md) R16).
  httpx's `ReadTimeout` is a transport error, so it becomes the dropped stream's `ApiUnavailableError`, and `srt
  follow` (R2) and the TUI (R6) open the stream again after 2 seconds and print the new `state`, as after any drop.
  The timeout also bounds the wait for the stream's response headers: a stream whose headers don't come within 45
  seconds counts as one that never opened, so `srt follow` exits 3 (R2, R4) and the TUI opens it again after 2 seconds
  (R6).
- **D16** A `tool_result` event ([contracts](contracts.md) D13) is one line in both clients: `[tool_result #<seq>]
  <name> <text>`, where `<text>` is the preview's first 300 characters with their line breaks shown as the two
  characters `\n`, so that the line stays one line, as a `tool_use`'s JSON does (`follow.py`'s `tool_result_line`).
  `srt follow` prints it as a plain line; the TUI's stream pane writes it dim, and red when its `is_error` is true.
  `srt follow`'s line has no error marker (Christian, Nov 15 2026, GAM-278, the one-line rule proposed in shaping).
- **D17** `/approve` is the TUI's only approval command: `/go`, its other name under D10, goes, as in the Linear adapter
  ([linear](linear.md) D28). A typed `/go` is an unknown command like any other `/<word>` (R7), "unknown command /go;
  /help lists the commands", with no handling of its own (Christian, Nov 23 2026, GAM-335). Why: the factory's record
  holds 98 Linear prompts starting with `/approve` from Nov 11 to Nov 23 2026 and none with `/go`, and two names made
  the chat contradict itself: the router's question said "Send /go to approve it" above a footer that said `/approve`.

## Requirements

### srt

- **R1** The console script `srt` (`[project.scripts]` in `pyproject.toml`), installed on the host with `uv tool
  install` from the checkout; from M5 an editable install (`uv tool install --editable .`, as the repo's root README
  has it), since `srt` finds the checkout's `docker/.env` (D14), as `srt replay` finds its `.env.docker` (R12), by the
  package's own path, which is the checkout's only in an editable install. It talks to the global `--api-url`, or else
  `FACTORY_API_URL` (default `http://127.0.0.1:8000`), and sends `source` `api`.
- **R2** The commands:
  - `srt tasks [--state <state>]... [--limit <n>]`: a line per task, newest first, at most `--limit` (1 to 500, default
    50, [api](api.md) R7; another value is a usage error): its 8 hex digits, state, repo, age, cost, and its question
    when it waits.
  - `srt show <id>`: the task's timeline ([api](api.md) R8): each job with its state, its two sessions labelled (the one
    its spec writes to, and the one it reported, which `session pull` can fetch), cost, result (indented JSON) and
    failure; the messages. M3: also the playbook, the phase and the spec, each job's template, the job a question,
    an approval or a rejection approves (its 8 hex digits and template), and the decisions in order among the jobs and
    messages, each right before the job or question it led to: the action, the template, the reason, the verdict and
    the cost. M4: the task's Linear issue, `linear issue <ID>` right after the playbook line, only when it has one
    ([linear](linear.md) R40); a task without one shows as before. Each only when there is one: a job's `params <JSON>`,
    `resumes job <id>`, `worker <name>, Claude Code <version>`, `started twice: second worker <name>`, its started,
    ended and lease times on one line, and a `warning: <text>` line per warning; a message's inputs
    ([inputs](inputs.md) R17).
  - (M3) `srt submit [<repo> <prompt>] [--playbook <name>] [--template <file>] [--ref <ref>] [--attach <file>]...
    [--follow]` (`--attach`: [inputs](inputs.md) R16): with
    `--template`, a task of the `job` playbook from the template file (any template field, [api](api.md) R4), the
    arguments overriding the file; otherwise a task of `--playbook` with the repo, the prompt and the ref, and without
    `--playbook` a task of the API's default playbook ([api](api.md) R4: `srt` names none). `--playbook` other than
    `job` with `--template` is a usage error. It prints the task's ID; with `--follow`
    it then follows it.
  - `srt follow <id> [--forever]`: the task's stream ([api](api.md) R15): the `state` as a summary, then the deltas
    inline and every other event on its own line, a tool's result as D16's line. It ends when the task leaves
    `running`, with the exit code of its state (D7, R4): at a `TaskStatus` that isn't `running`, or at once when the
    `state` shows a task that isn't `running`; never with `--forever`. A dropped connection, or an answer of 500 or
    above, is opened again after 2 seconds, and the new `state` printed (contracts R17); a silent stream counts as a
    dropped connection (D15); a stream that never opened ends with 3 (R4). A broken `state` (not JSON, not an object,
    without `state` or `status_seq`, a `state` value that isn't a task state, or one its summary fails on) ends that
    read with `[error] <the exception's repr>; again in 2 s`, and the stream is opened again as after a drop; the TUI
    has the same rule (R6), through the same loop (`follow.py`'s `stream`), which both clients only render.
    `overflow` ([api](api.md) R17) is named with `[overflow] the stream fell too far behind and was closed` and ends
    that read with `[the stream ended] again in 2 s`, and the stream is opened again. The connection of a read that a
    broken `state` or `overflow` ends is closed before the line that ends the read; when the client closes the stream
    early (`stream`'s `aclose`, through `contextlib.aclosing`), before that `aclose` returns. A gap in a stream's `seq`
    is named.
  - `srt reply <id> <text> [--attach <file>]... [--follow]` (`-` reads stdin; `--attach`: [inputs](inputs.md) R16),
    `srt approve <id> [<text>]`, `srt reject <id> [<text>]`, `srt cancel <id> [<reason>]`. `submit --follow` and `reply --follow` don't end at a `state` from before their command
    reached the orchestrator. `submit --follow` follows as `follow` does (D8). `reply --follow` first waits, asking `GET
    /tasks/{id}` every second for up to 180 seconds (the orchestrator takes a message only between decisions, each up to
    about two minutes, [orchestrator](orchestrator.md) D13), until its message is taken (its `taken_at`,
    [store](store.md) R19), then follows as `follow` does: the orchestrator takes it and makes the task
    `running` in one transaction, so every `state` and `TaskStatus` from then on comes after the reply; a reply the
    orchestrator refused ([orchestrator](orchestrator.md) R6a) ends with 1 and says so; a reply that has neither after
    that time ends with 4, saying it may still run (the orchestrator may be down). In that wait, a `GET` the API doesn't
    answer, or answers with 500 or above, prints `[disconnected] <the error>; again in 2 s` and is asked again after 2
    seconds, within the same 180 seconds; its 401 (R13) and its other refusals end the command as before.
  - `srt queues`: [api](api.md) R14.
  - `srt session pull <session id> <repo> [--bucket <bucket>] [--profile <profile>] [--region <region>]`: a job's
    session pulled to the host: its transcript and its directory, downloaded as [worker](worker.md) R12 restores them,
    to `~/.claude/projects/<project_dir_name(repo path)>/`, the repo path in the host's layout,
    `/home/richter/work/shibui/<repo>` (`cli.py`'s `WORK_ROOT`), where `claude -r <session id>` run in that directory
    looks for it. The job recorded the session at `/home/factory/work/<repo>`; whether `claude -r` opens it on the host
    is untested. From `--bucket` or else `FACTORY_S3_BUCKET` (neither: a usage error), with the host's AWS profile,
    `--profile` (default `richter`, D2), not the workers' identity ([worker](worker.md) R28), in `--region` (default
    `AWS_REGION`, or else `eu-central-1`); its failures end with R4's 9 and 10 (D11).
  - `srt tui`: R5.
  - (M3) `srt replay <id>... [--playbooks <dir>] [--model <model>]`: R12.
- **R3** An `<id>` is a full ID or a unique prefix ([store](store.md) D2); a prefix that matches no task, or several,
  fails and names the matches.
- **R4** Exit codes: 0 done (and, for a command that follows, the task `done`); 1 the API or the orchestrator refused,
  with the reason (an answer from 400 to 499, or R2's refused reply); 2 a usage error, and a prefix that matches no
  task, or several (R3); 3 the API doesn't answer, or
  answers 500 or above (it is there but fails, without its database for example); 4 `reply --follow`'s reply not
  taken in time (R2); for a command that follows (D7): 5 the task `failed`, 6 `cancelled`, 7 `waiting`; M3: 8
  `srt replay` found a decision whose action or template changed; 9 `srt session pull` found no transcript for the
  session in the bucket, 10 it failed on S3 or AWS (D11); 130 a command other than `srt tui` stopped with Ctrl-C.

### The TUI

- **R5** `srt tui`, in Textual: the task table (a state icon, the 8 hex digits, repo, state, age, cost, the question;
  M3: the playbook and the phase), the stream of the selected task (a tool's result as D16's line), its detail (the
  timeline as `srt show` gives it, rendered as D13 says; a result's top-level fields one by one; M3: the decisions),
  the queue depths in the footer ([api](api.md) R14, every 5 seconds), and the input (`HistoryTextArea`; Ctrl+Enter
  submits; the history in `~/.srt_history`).
- **R6** The table comes from `GET /tasks` every 5 seconds (D4). A poll out of turn (at the start, after a status
  event, after a command) cancels an earlier one still in flight, so that an older answer never replaces a newer one
  in the table; the 5-second poll isn't one of them. The selected task's stream (`GET /tasks/{id}/events`)
  opens when it is selected and closes when another one is. A dropped stream, one that never opened, or an answer of
  500 or above is opened again after 2 seconds, as R2's `follow` opens a dropped one; a silent stream counts as dropped
  (D15); a broken `state` ends the read and the stream is opened again, by R2's rule. A `state` that the detail pane
  fails to show is named in the stream pane, `[error] <the exception's repr>`, and the stream goes on. While its task
  is selected, the TUI's stream doesn't end at a final state; only the API's refusal (404: no such task; 401: the
  token, R13) ends it, and an exception the loop doesn't name, written as `[error] <the exception's repr>`, so that a
  bug in one stream doesn't end the TUI; selecting another task and then this one opens it again.
  Quitting closes the stream. As the TUI quits, before its screens are removed, Textual stops its poll timer and
  cancels its workers (D12); no worker or poll writes to a pane from then on.
- **R7** (M3) The input: `#<repo> <prompt>` starts a task of the API's default playbook (the TUI names none),
  `#<repo>/<playbook> <prompt>` one of that playbook (`#runtime/software-change …`); other text replies to the selected
  task; `/approve [<text>]`, `/reject [<text>]`, `/cancel [<reason>]` and `/help`. The
  API's refusals (a reply or an approval while a job runs, an approval of a question that names no job: 409) show in
  the detail pane. The TUI sends `source` `tui`.
- **R8** The display helpers (`format.py`: the icons, a result's fields; `show.py`: the age) and the input widget have
  their tests; nothing refers to the old `TaskEnvelope`, its workflows or its stages.

### Replay (M3)

- **R12** `srt replay <id>... [--playbooks <dir>] [--model <model>]` (D9): for each task, its decisions with their
  inputs ([api](api.md) R23). Each decision's stored input, with its playbook part (the prose, the templates, the
  limits, the approvals) taken from the playbook of the same name in `<dir>`, the built-in playbooks (default: the
  checkout's `playbooks/`, the one `srt` is installed from), or in the workspace's directory,
  `$FACTORY_CONF_DIR/playbooks` when that variable is set, else the checkout's `conf/playbooks/`
  ([playbooks](playbooks.md) R1; a missing one holds none; a name in both is refused, naming both folders, as
  [playbooks](playbooks.md) R5 refuses it at start, and a name in neither names both directories), the task's `left`
  computed again from that playbook's limits and the stored input alone, per stint ([orchestrator](orchestrator.md)
  R41; for an input without a stint's start, the whole history and the task's `cost_usd`), its first prompt cut as
  [orchestrator](orchestrator.md) D31 cuts it, and its newest result's
  `router_fields` put first, in the order of that playbook's template, as [orchestrator](orchestrator.md) D33 orders
  the live input, is shrunk by [orchestrator](orchestrator.md) R31's cap as the orchestrator shrinks it (one still
  above the cap is a failed call, not sent), rendered with the router's frame and sent in the router's call
  ([orchestrator](orchestrator.md) R27, R32) on the host, with `--model` or the router's model
  ([orchestrator](orchestrator.md) R32). The call runs as the orchestrator's does ([orchestrator](orchestrator.md) R32),
  its `HOME`'s onboarding state the checkout's `docker/claude.json`, so neither the host's `~/.claude/` (Christian's
  CLAUDE.md, settings, plugins, login) nor its memory takes part, and `CLAUDE_CODE_OAUTH_TOKEN` from the checkout's
  `.env.docker` (`FACTORY_ENV_FILE`, as the orchestrator reads it). A change to a template's `router_fields` can't be
  replayed for the older jobs: the stored history was already cut with the stored playbook's fields; the newest
  result's order follows the given playbook ([orchestrator](orchestrator.md) D33). It prints per decision its task,
  number and trigger, the stored action and template, the new ones, whether they differ, and whether the new decision
  passes guards 1 and 2 against the new playbook (the others need the store); then the Claude Code version that made
  each stored decision ([store](store.md) R17) and the host's, and the calls' cost. It writes nothing. Exit codes (R4):
  0 all the same, 8 any differs, 2 when the checkout's `docker/claude.json` or the token is missing, or a playbook it
  replays is in neither directory or in both, or fails its checks (a usage error), 1 and 3 as for the other commands.
  One that stops on an error after at least one decision was replayed prints `stopped after N decision(s): M changed,
  the calls cost $X`, without the Claude Code line, and exits with the error's own code, not 8.

### M5: the token

- **R13** Every request of `srt` and the TUI to the API, `srt replay`'s and the event streams included, carries
  `Authorization: Bearer <the token>`, the token as D14 finds it. Without one, a command that calls the API stops before
  it does, with "FACTORY_API_TOKEN is neither set nor in docker/.env" and exit code 2 (R4: a usage error); `srt session
  pull`, which doesn't call the API, doesn't need it. A 401 is reported as "the API refused the token
  (FACTORY_API_TOKEN)", exit code 1 (R4), and the TUI shows it in its status line and goes on. The token is never
  printed or logged.

### Who reads the results queue

- **R9** Nothing but the orchestrator consumes `factory.results`; `srt` reads a task's events only through the API.

## Not in scope

- A web UI; the Linear adapter, which has [a spec of its own](linear.md); a token stored anywhere but the environment
  and the checkout's `docker/.env` (D14).
- Tags, workflows and deleting tasks (D3).

## Open checks

- **O1** Answered: see [contracts](contracts.md) R18.

## Acceptance

Offline, in CI, with a fake API (httpx's mock transport, `tests/factory_client_api.py`, which both clients' suites
share) that parses every write's body with the API's own request model (`api_models`), answers one that fails it with
422 as the API does, and fails the test when a client sent one:

- **A1** Each `srt` command's requests, output and exit code, each final state's code included (D7); prefix
  resolution (R3). `session pull`'s failures (D11), each one `srt:` line, no traceback, nothing on stdout: a missing
  transcript 9; a bucket that doesn't answer, the profile missing, no credentials (found by the HeadBucket),
  credentials that fail while the client is built (a failing `credential_process`), a failing listing (the transcript
  stays, the pull called incomplete), a failing session file and a local write error 10. The restore wraps only D11's
  error classes; a missing transcript is still `session_restore` in a job, a failing listing or file `setup`.
- **A2** `follow`: a stream with `state`, deltas and status events prints as expected; a `tool_result` prints D16's
  line, its line breaks as `\n`, cut at 300 characters; a gap in `seq` is named; it ends when the task leaves
  `running`, and `reply --follow` doesn't end at a first `state` of `done`, waits until its message is taken (its
  `taken_at`; a job alone doesn't do), ends with 1 on a refused reply and with 4 after R2's 180 seconds without either;
  after a dropped connection it reconnects and prints the new `state`; for successive connections that bring every
  kind of item, its whole output, exactly. The one loop (`stream`), on its own: each kind of line it names (a gap, an
  invalid event, `overflow` and the stream opened again, a stream that ended, a drop and a 5xx once it had opened),
  each broken `state` of R2 (the read ended, the stream opened again), a stream that never opened raised or opened
  again as its client asks, the API's 401 and 404 raised after the stream had opened, any other exception raised
  unchanged, and a read's connection closed as R2 says when a broken `state` or `overflow` ends it or its client
  leaves.
- **A3** The TUI: the display helpers and the input widget; the stream pane's writer, a `tool_result` as D16's line,
  dim, and red when `is_error`; for the connections of A2 that bring every kind of item, the stream pane's lines and
  their styles, exactly; a `state` the detail pane fails on named while the stream goes on; another exception named
  and the stream ended, the TUI going on, and the stream opened again when the task is selected again; the input's
  parsing (`#<repo>`, the slash commands); the table from a `GET /tasks` answer (Textual's test pilot, offline); once
  the TUI has stopped, a `state` from the stream, the detail, a notice and the table's and the footer's polls write to
  no pane and raise nothing (R6, `test_nothing_writes_to_a_pane_once_the_tui_has_stopped`). D12, on the production
  path: `run_async` with a stream held open and the poll's timer running, quit through `exit()`, returns without an
  exception, and afterwards no worker of the app runs, no poll reaches the API but one already in flight, and nothing
  was written to a pane once `is_running` went False; the `run_test` tests cancel their workers before they leave it.
- **A4** The `question` playbook's checks ([playbooks](playbooks.md) A1): in M3 it replaced D5's default template.
- **A5** (M3) `submit`'s requests per playbook, with none (no `playbook` sent) and with `--template`; `--playbook` with
  `--template` a usage error; `show` with decisions; `reply --follow` waiting up to 180 seconds for `taken_at`; R12's
  environment (a temporary `HOME` with `.claude.json`, the token from the env file, nothing else); R12 with a fake API
  and a stub `claude`: the same decision exits 0, a changed one 8, the playbook part taken from `--playbooks` or from
  the workspace's directory (its default, a playbook found there, none without it, a name in both refused naming both
  folders, a name in neither naming both directories), `left`
  from that playbook, from the stint's start (an item at the start included) and cost or, without them, from the whole
  history and the task's cost, an input above the cap not sent, a stored whole prompt cut before the shrink
  ([orchestrator](orchestrator.md) D31's `cut` kept through [orchestrator](orchestrator.md) R31's 500-character step), a
  stored newest result in the database's key order sent with its `router_fields` first ([orchestrator](orchestrator.md)
  D33), the stored decision unchanged; a stored `fork` decision whose source job reported no session fails guard 2;
  `show`'s decision right before the job or question it led to; the TUI's `#<repo>/<playbook>`, and `/go` as an
  unknown command (D17).
- **A6** (D13) The TUI's detail pane. `srt show`'s lines for a task with every part are those it printed before, and its
  entries join into them; through `PaneMarkdown`, code blocks in a blockquote, in a nested list item and indented, and
  a fence after a `<div>` line, render as code, `<a>` and `<div>` keeping their brackets. With a recording log: each
  message's text as Markdown; no `spec:` line and none of the spec's lines above the timeline, while the spec shows in
  its job's result; a rule right before each message
  block and each result block and nowhere else; the other header lines, the job lines and the decision lines as
  before; a message without text with its rule and header line and no Markdown. Through a Rich console without colour,
  80 columns wide, for a message and for a long result field (`write_result`): a three-line plain text shows as three
  lines; a heading, a numbered list, a table and fenced code render as Markdown; `task <8 hex>` and `<name>` in prose
  keep their brackets; `` `srt show <8 hex>` `` and fenced code holding `<x>` show unchanged, without a backslash. The
  rule spans the pane.
- **A7** (M5) R13: every request `srt`, `srt replay` and the TUI make carries the header with the token, from the
  variable when it is set and from the checkout's `docker/.env` otherwise; without either a command that calls the API
  exits 2 before any request, and `srt session pull` runs; a 401
  exits 1 with R13's message, and the TUI goes on; the token is in no output.
- **A8** (M5) D15, on a socket, since httpx's mock transport enforces no timeout: a server on 127.0.0.1 serves a stream
  that sends its `state` and then nothing; both clients' other requests go to the fake API. With the read timeout set
  small, `srt follow` opens it again, with one `[disconnected]` line naming `ReadTimeout`, and prints the new `state`,
  and the TUI writes the new `state` to its stream pane after the `[disconnected]` line. A stream whose headers don't come
  makes `srt follow` exit 3. The stream's request asks for D15's read timeout, and `GET /tasks` for D15's
  `DEFAULT_TIMEOUT`.

Integration runs with Haiku:

- **I1** Two clients stream the same job independently (GAM-213's first acceptance line): `srt follow` and the TUI,
  or two `srt follow`, on one job that streams for at least 10 minutes (for example, a summary of each file of a repo
  in turn). Both get every event of the attempt (`seq` without gaps) and the same status events; the lag from each
  event's `sent_at` to each client, and the API's CPU, are measured against these limits: no client misses an event or
  lags more than a second behind the worker's `sent_at`, and the API stays below 20 % of a core, or one event per
  delta is too chatty ([worker](worker.md) R16, [contracts](contracts.md) R18).
- **I2** `srt` end to end: `submit`, `follow`, `show`, `reply`, `approve`, `cancel`, `queues`, and `session pull`,
  whose transcript opens with `claude -r` on the host.
- **I3** The TUI by hand: a task started with `#runtime`, followed, replied to, approved and cancelled; the table and
  the queue depths change as it goes.
- **I4** (M3) `srt replay`: [orchestrator](orchestrator.md) I18. The TUI with a playbook, `/go` and `/approve`:
  [playbooks](playbooks.md) I2.
- **I5** (M5) `srt` and the TUI on tp2 against x500 with the token: [k8s](k8s.md) I2 and I8.

## Stops

- A TUI or `srt` feature that needs an endpoint [api.md](api.md) doesn't have.
- One event per delta found too chatty (I1).
