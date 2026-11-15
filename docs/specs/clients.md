# Clients

- **Milestone:** M2, Linear GAM-213; M3 (playbooks, decisions, `srt replay`), GAM-214; M4 (a task's Linear issue in
  `srt show`, [linear](linear.md) R40); M5 (the API's token), GAM-206; GAM-264 (`srt replay`'s `left` per stint,
  R12); GAM-278 (a tool's result in the stream, D16).
- **Status:** its row in [README.md](README.md) ("The specs"); what was built when is in [HISTORY.md](../HISTORY.md).
- **Code:** `src/shibui_runtime/factory/client/`: `cli.py` (`srt`, the console script in `pyproject.toml`), `api.py`
  (HTTP and SSE), `follow.py` (a task's stream, `srt show`), `replay.py` (`srt replay`), `checkout.py` (the checkout
  and, M5, the API's token, D14) and `tui/`, whose input widget and display helpers are ported from
  `945bbc7:src/shibui_runtime/client/tui/` (`widgets.py`, `format.py`). The API they use: [api.md](api.md).

## The task

Clients talk only to the API (DESIGN.md, principle 5). `srt` is the command line and the TUI the interactive view;
both are HTTP and SSE clients of the API and run on the host.

## Decisions

- **D1** `srt` replaces M1's dev tool (`devtool.py`, deleted with its tests), and `srt session pull` takes over its
  `session pull` ([worker](worker.md) R26) (Christian, Nov 2 2026).
- **D2** `srt session pull` downloads with the host's AWS profile `richter`, not through the API ([api](api.md) D5)
  (Christian, Nov 2 2026).
- **D3** The TUI keeps the old TUI's layout and the commands that still apply; workflows, tags, `/advance` and deleting
  tasks go (Christian, Nov 2 2026).
- **D4** The TUI polls `GET /tasks` every 5 seconds for its table and streams only the selected task. A line with
  `#<repo>` starts a task; other text replies to the selected one (proposed with this spec; Christian, Nov 2 2026).
- **D5** The default template, for a plain prompt: read-only (`disallowed_tools` Edit, Write and NotebookEdit), the
  result `{"answer": string}`, effort `medium`, 30 minutes, 50 turns (proposed with this spec; Christian, Nov 2 2026).
  Replaced in M3 by the `question` playbook, which names its model ([playbooks](playbooks.md) D7, R11).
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
  names one and `#<repo>` alone names none, so the API's default applies ([api](api.md) R4); `/go` is `/approve`; `srt
  show` and the detail pane list the decisions (proposed with this spec; Christian, Nov 3 2026).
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
- **D12** The TUI stops its own work when it begins to quit, before Textual removes the screens: its poll timer
  stopped, every worker of the App cancelled, and no new worker started from then on (Christian, Nov 4 2026). !77
  kept late writes off the panes with a check in `_pane` alone, while `_stream_item` and `run_command` still started
  workers after the shutdown had begun (!77's review, job f52a2c08, finding 1; its fix job 9dc9c70e left it as a
  follow-up).
  - The hook: `FactoryTui` overrides `App._shutdown`, calling its stop first and then Textual's. In Textual 8.2.8 `run`
    ends the message loop, cancels the App's workers and stops its timers before it calls `_shutdown`; `run_test`
    calls `_shutdown` directly, which removes the screens before the workers and the timers stop. The start of
    `_shutdown` is the one point both pass before the screens go: `exit()` isn't on `run_test`'s path, and the App's
    `on_unmount` comes after the screens are removed. Overriding a private method doesn't change Textual; uv.lock pins
    8.2.8, and a test pins the order.
  - One check, not one per call site: every worker the TUI starts (`poll_now`, `load_detail`, `follow`,
    `run_command`) goes through a wrapper around Textual's `work` that starts none once the stop has run, which covers
    `_stream_item`'s status branch, `select_task`, the end of `run_command` and the input's submission.
  - The check in `_pane` stays as a second line, and `on_unmount` still cancels the workers, saves the history and
    closes the API client.
- **D13** The TUI's detail pane renders what `srt show` prints as plain lines (Christian, Nov 8 2026). Every message's
  text (the kinds `prompt`, `reply`, `approval`, `cancel` and `question`) is Markdown, under its header line. The spec
  under the task's header is left out of the pane, since a job's result shows it. A dim rule without a title, as wide
  as the pane when the detail is written, comes before each message's block and each job's result block; job and
  decision lines get none, nor does a job without a result. `srt show` prints exactly what it printed before: `show_lines` joins the lines of
  `show_entries`, which the pane writes one entry at a time. The header's `question:` line and the notices stay plain
  lines.
  - Plain text still reads as plain text: outside code blocks, each single line break becomes a hard break (two
    trailing spaces), so plain lines stay lines, and headings, numbered lists, tables and fenced code still render.
    Lost and accepted: a line's leading indentation, and `*word*` or `_word_` turning into emphasis.
  - Rich's Markdown drops `<tag>` as inline HTML, so outside code spans and code blocks `<` is escaped as `\<`, and
    `task <8 hex>` and `<name>` keep their brackets; inside code it is left as it is.
  - Both apply to a result's Markdown fields too (`write_result`), the spec among them. One helper, `format.markdown`,
    does both. The code blocks are the fenced and indented ones that the parser Rich renders with (markdown-it, through
    `Markdown.parsed`) finds, in a blockquote or a list item too, parsed with `<` escaped as Rich gets it; their lines
    are kept as they are. A line is read from the left as CommonMark reads it: a backslash escapes the next character,
    so a `<` the author escaped (`\<`) stays as it is and an escaped backtick opens no code span; a code span is a
    backtick run closed by a run as long within the line, and a backslash in it escapes nothing. Blank lines get no
    hard break. A backslash that ends a line before a hard break (a shell command's continuation) gets three trailing
    spaces instead of two, so it shows: on its own it would be CommonMark's hard break and vanish, and an escape (`\\`)
    would show as a second backslash in a code span that goes on to the next line. Outside a code span, backslashes
    before it that escape each other show one per pair (`x \\\` shows `x \\`); in a code span that goes on to the next
    line every backslash shows, and the trailing spaces and the line ending show as spaces (four after an odd run).
    So, as plain text reads as plain text (the first point above), a backslash an author meant as CommonMark's hard
    break shows too.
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
  from the network starts again, a comment's too; every other request keeps `DEFAULT_TIMEOUT` (30 seconds, a read 60).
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

## Requirements

### srt

- **R1** The console script `srt` (`[project.scripts]` in `pyproject.toml`), installed on the host with `uv tool
  install` from the checkout; from M5 an editable install (`uv tool install --editable .`, as CLAUDE.md has it), since
  `srt` finds the checkout's `docker/.env` (D14), as `srt replay` finds its `.env.docker` (R12), by the package's own
  path, which is the checkout's only in an editable install. It talks to the global `--api-url`, or else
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
    ([linear](linear.md) R40); a task without one shows as before.
  - (M3) `srt submit [<repo> <prompt>] [--playbook <name>] [--template <file>] [--ref <ref>] [--follow]`: with
    `--template`, a task of the `job` playbook from the template file (any template field, [api](api.md) R4), the
    arguments overriding the file; otherwise a task of `--playbook` with the repo, the prompt and the ref, and without
    `--playbook` a task of the API's default playbook ([api](api.md) R4: `srt` names none). `--playbook` other than
    `job` with `--template` is a usage error. It prints the task's ID; with `--follow`
    it then follows it.
  - `srt follow <id> [--forever]`: the task's stream ([api](api.md) R15): the `state` as a summary, then the deltas
    inline and every other event on its own line, a tool's result as D16's line. It ends when the task leaves
    `running`, with the exit code of its state (D7, R4): at a `TaskStatus` that isn't `running`, or at once when the
    `state` shows a task that isn't `running`; never with `--forever`. A dropped connection, or an answer of 500 or
    above, is opened again after 2 seconds, and the new `state` printed (contracts R17); a stream that brings nothing
    for 45 seconds counts as a dropped connection (D15); a stream that never opened ends with 3 (R4). A `state` that
    fails anywhere in its handling (not JSON, not an object, without `state` or `status_seq`, failing to print, or a
    `state` value with no exit code) ends that read with `[error] <the exception's repr>; again in 2 s`, and the stream
    is opened again as after a drop. A gap in a stream's `seq` is named.
  - `srt reply <id> <text> [--follow]` (`-` reads stdin), `srt approve <id> [<text>]`, `srt reject <id> [<text>]`, `srt
    cancel <id> [<reason>]`. `submit --follow` and `reply --follow` don't end at a `state` from before their command
    reached the orchestrator. `submit --follow` follows as `follow` does: the API creates the task `running`, so a
    `state` that shows it ended came after the orchestrator or a cancel (D8). `reply --follow` first waits, asking `GET
    /tasks/{id}` every second for up to 180 seconds (the orchestrator takes a message only between decisions, each up to
    about two minutes, [orchestrator](orchestrator.md) D13), until its message is taken (its `taken_at`,
    [store](store.md) R19), then follows as `follow` does: the orchestrator takes it and makes the task
    `running` in one transaction, so every `state` and `TaskStatus` from then on comes after the reply; a reply the
    orchestrator refused ([orchestrator](orchestrator.md) R6a) ends with 1 and says so; a reply that has neither after
    that time ends with 4, saying it may still run (the orchestrator may be down). In that wait, a `GET` the API doesn't
    answer, or answers with 500 or above, prints `[disconnected] <the error>; again in 2 s` and is asked again after 2
    seconds, within the same 180 seconds; its 401 (R13) and its other refusals end the command as before.
  - `srt queues`: [api](api.md) R14.
  - `srt session pull <session id> <repo> [--bucket <bucket>] [--profile <profile>] [--region <region>]`:
    [worker](worker.md) R26, from `--bucket` or else `FACTORY_S3_BUCKET` (neither: a usage error), with `--profile`
    (default `richter`, D2) in `--region` (default `AWS_REGION`, or else `eu-central-1`); its failures end with R4's 9
    and 10 (D11).
  - `srt tui`: R5.
  - (M3) `srt replay <id>... [--playbooks <dir>] [--model <model>]`: R12.
- **R3** An `<id>` is a full ID or a unique prefix ([store](store.md) D2); a prefix that matches no task, or several,
  fails and names the matches.
- **R4** Exit codes: 0 done (and, for a command that follows, the task `done`); 1 the API or the orchestrator refused,
  with the reason (an answer from 400 to 499, or R2's refused reply); 2 a usage error; 3 the API doesn't answer, or
  answers 500 or above (it is there but fails, without its database for example); 4 `reply --follow`'s reply not
  taken in time (R2); for a command that follows (D7): 5 the task `failed`, 6 `cancelled`, 7 `waiting`; M3: 8
  `srt replay` found a decision whose action or template changed; 9 `srt session pull` found no transcript for the
  session in the bucket, 10 it failed on S3 or AWS (D11); 130 a command other than `srt tui` stopped with Ctrl-C.

### The TUI

- **R5** `srt tui`, in Textual: the task table (a state icon, the 8 hex digits, repo, state, age, cost, the question;
  M3: the playbook and the phase), the stream of the selected task (a tool's result as D16's line), its detail (the timeline as `srt show` gives it,
  but without the spec under the header, which a job's result shows, each message's text as Markdown, and each message
  and each job's result after a horizontal rule (D13); a result's top-level fields one by one; M3: the decisions), the
  queue depths in the footer ([api](api.md) R14, every 5 seconds), and the input (`HistoryTextArea`, ported;
  Ctrl+Enter submits; the history in `~/.srt_history`).
- **R6** The table comes from `GET /tasks` every 5 seconds (D4). A poll out of turn (at the start, after a status
  event, after a command) cancels an earlier one still in flight, so that an older answer never replaces a newer one
  in the table; the 5-second poll isn't one of them. The selected task's stream (`GET /tasks/{id}/events`)
  opens when it is selected and closes when another one is. A dropped stream, one that never opened, or an answer of
  500 or above is opened again after 2 seconds, as R2's `follow` opens a dropped one; a stream that brings nothing for
  45 seconds counts as dropped (D15). While its task is selected, the TUI's stream doesn't end at a final state; only
  the API's refusal (404: no such task; 401: the token, R13) ends it.
  Quitting closes the stream. When the TUI begins to quit, before its screens are removed, it stops its poll timer,
  cancels its workers and starts no new one (D12); no worker or poll writes to a pane from then on, and the pane check
  stays as a second line once the TUI shuts down.
- **R7** (M3) The input: `#<repo> <prompt>` starts a task of the API's default playbook (the TUI names none),
  `#<repo>/<playbook> <prompt>` one of that playbook (`#runtime/software-change …`); other text replies to the selected
  task; `/approve [<text>]`, its other name `/go [<text>]`, `/reject [<text>]`, `/cancel [<reason>]` and `/help`. The
  API's refusals (a reply or an approval while a job runs, an approval of a question that names no job: 409) show in
  the detail pane. The TUI sends `source` `tui`.
- **R8** The display helpers (`format.py`: the icons, the age, a result's fields) and the input widget are ported with
  their tests; nothing refers to the old `TaskEnvelope`, its workflows or its stages.

### Replay (M3)

- **R12** `srt replay <id>... [--playbooks <dir>] [--model <model>]` (D9): for each task, its decisions with their
  inputs ([api](api.md) R23). Each decision's stored input, with its playbook part (the prose, the templates, the
  limits, the approvals) taken from `<dir>`'s playbook of the same name (default: the checkout's `playbooks/`, the one
  `srt` is installed from), the task's `left` computed again from that playbook's limits and the stored input alone
  (per stint, [orchestrator](orchestrator.md) R41: the history items whose `created_at` is at or after the task's
  `stint_started_at`, and its `stint_cost_usd`; for an input without a stint's start, the whole history and the task's
  `cost_usd`), and its first prompt cut as [orchestrator](orchestrator.md) R31 cuts it ([orchestrator](orchestrator.md)
  D31: its first 2,000 characters, with `cut`; so a decision stored before that cut shows it too), is shrunk by
  [orchestrator](orchestrator.md) R31's cap as the orchestrator shrinks it (one still above the cap is a failed call,
  not sent), rendered with the router's frame and sent in the router's call ([orchestrator](orchestrator.md) R27, R32)
  on the host, with `--model` or the playbook's `router_model`. The call runs as the orchestrator's does:
  [orchestrator](orchestrator.md) R32's flags and environment,
  with `HOME` a new temporary directory holding the image's onboarding state (the checkout's `docker/claude.json` as
  `.claude.json`), so neither the host's `~/.claude/` (Christian's CLAUDE.md, settings, plugins, login) nor its memory
  takes part, and `CLAUDE_CODE_OAUTH_TOKEN` from the checkout's `.env.docker` (`FACTORY_ENV_FILE`, as the orchestrator
  reads it). It prints per decision its task, number and trigger, the stored action and template, the new ones, whether
  they differ, and whether the new decision passes guards 1 and 2 against the new playbook (the others need the store);
  then the Claude Code version that made each stored decision ([store](store.md) R17) and the host's, and the calls'
  cost. It writes nothing. Exit codes (R4): 0 all the same, 8 any differs, 2 when the checkout's `docker/claude.json` or
  the token is missing, or a playbook it replays is missing or fails its checks (a usage error), 1 and 3 as for the
  other commands.

### M5: the token

- **R13** Every request of `srt` and the TUI to the API, `srt replay`'s and the event streams included, carries
  `Authorization: Bearer <the token>`, the token as D14 finds it. Without one, a command that calls the API stops before
  it does, with "FACTORY_API_TOKEN is neither set nor in docker/.env" and exit code 2 (R4: a usage error); `srt session
  pull`, which doesn't call the API, doesn't need it. A 401 is reported as "the API refused the token
  (FACTORY_API_TOKEN)", exit code 1 (R4), and the TUI shows it in its status line and goes on. The token is never
  printed or logged.

### The dev tool

- **R9** D1: there is no dev tool, so nothing but the orchestrator consumes `factory.results` (the dev tool's `follow`
  acknowledged every message there); `srt` reads a task's events only through the API.

## Not in scope

- A web UI; the Linear adapter, which has [a spec of its own](linear.md); a token stored anywhere but the environment
  and the checkout's `docker/.env` (D14).
- Tags, workflows and deleting tasks (D3).

## Open checks

- **O1** Contracts O1: whether one event per delta is too chatty with two clients on a long run (a client missing an
  event, lagging more than a second behind the worker's `sent_at`, or the API above 20 % of a core): it isn't (I1), so
  worker R16 and contracts R18 stay.

## Acceptance

Offline, in CI, with a fake API (httpx's mock transport):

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
  after a dropped connection it reconnects and prints the new `state`.
- **A3** The TUI: the ported helpers and widget; the stream pane's writer, a `tool_result` as D16's line, dim, and red
  when `is_error`; the input's parsing (`#<repo>`, the slash commands); the table from a `GET /tasks` answer
  (Textual's test pilot, offline); once the TUI has stopped, a `state` from the stream, the detail,
  a notice and the table's and the footer's polls write to no pane and raise nothing (R6,
  `test_nothing_writes_to_a_pane_once_the_tui_has_stopped`). D12: the stop stops the poll timer (no poll after it)
  and cancels the running workers; after it, inside `run_test` and after `run_test` has shut the app down, a status
  event through `_stream_item` (`JobStatus` and `TaskStatus`), the return of a command whose API call finishes after
  the quit (a submit and a reply) and `select_task` start no worker and write to no pane; `_shutdown` calls the stop
  before the screens are removed.
- **A4** The `question` playbook's checks ([playbooks](playbooks.md) A1): in M3 it replaced D5's default template.
- **A5** (M3) `submit`'s requests per playbook, with none (no `playbook` sent) and with `--template`; `--playbook` with
  `--template` a usage error; `show` with decisions; `reply --follow` waiting up to 180 seconds for `taken_at`; R12's
  environment (a temporary `HOME` with `.claude.json`, the token from the env file, nothing else); R12 with a fake API
  and a stub `claude`: the same decision exits 0, a changed one 8, the playbook part taken from `--playbooks`, `left`
  from that playbook, from the stint's start (an item at the start included) and cost or, without them, from the whole
  history and the task's cost, an input above the cap not sent, a stored whole prompt cut before the shrink
  ([orchestrator](orchestrator.md) D31's `cut` kept through [orchestrator](orchestrator.md) R31's 500-character step); a
  stored `fork` decision whose source job reported no session fails guard 2; `show`'s decision right before the job or
  question it led to; the TUI's `#<repo>/<playbook>` and `/go`.
- **A6** (D13) The TUI's detail pane, in `tests/test_factory_tui.py`. `srt show`'s lines for a task with every part are
  those it printed before, and its entries join into them (`test_show_entries_are_srt_shows_lines_in_parts`);
  `markdown`'s hard breaks, escapes and fences
  (`test_markdown_makes_line_breaks_hard_and_escapes_angle_brackets_outside_code`), an escaped `<` kept, an escaped
  backtick opening no code span, a backslash before a code span's closing backtick escaping nothing, and a backslash
  that ends a line shown, the line still broken, with a run of three showing two outside a code span and all three in
  a code span that goes on to the next line
  (`test_markdown_keeps_escapes_and_a_backslash_that_ends_a_line`), and code blocks in a
  blockquote, in a nested list item and indented, and a fence after a `<div>` line, kept as they are
  (`test_markdown_keeps_the_code_blocks_rich_parses_as_they_are`). With a recording log: each
  message's text as Markdown; no `spec:` line and none of the spec's lines above the timeline, while the spec shows in
  its job's result; a rule right before each message block and each result block and nowhere else; the other header
  lines, the job lines and the decision lines as before; a message without text with its rule and header line and no
  Markdown (`test_write_detail_writes_each_messages_text_as_markdown`, `..._leaves_out_the_spec_under_the_header`,
  `..._rules_come_before_each_message_and_result_only`, `..._writes_the_header_job_and_decision_lines_as_before`,
  `..._a_message_without_text_has_no_markdown`). Through a Rich console without colour, 80 columns wide, for a message
  and for a long result field (`write_result`): a three-line plain text shows as three lines; a heading, a numbered
  list, a table and fenced code render as Markdown; `task <8 hex>` and `<name>` in prose keep their brackets;
  `` `srt show <8 hex>` `` and fenced code holding `<x>` show unchanged, without a backslash
  (`test_text_renders_as_markdown_*`). The rule spans the pane (`test_the_detail_panes_rule_spans_the_pane`).
  `tests/test_factory_srt.py` passes unchanged.
- **A7** (M5) R13: every request `srt`, `srt replay` and the TUI make carries the header with the token, from the
  variable when it is set and from the checkout's `docker/.env` otherwise; without either a command that calls the API
  exits 2 before any request, and `srt session pull` runs; a 401
  exits 1 with R13's message, and the TUI goes on; the token is in no output.
- **A8** (M5) D15, on a socket, since httpx's mock transport enforces no timeout: `tests/factory_http.py`'s `serve`
  (uvicorn on 127.0.0.1) serves a stream that sends its `state` and then nothing. With the read timeout set small,
  `srt follow` opens it again, with one `[disconnected]` line naming `ReadTimeout`, and prints the new `state`
  (`test_follow_opens_a_silent_stream_again`), and the TUI writes the new `state` to its stream pane after the
  `[disconnected]` line (`test_a_silent_stream_is_opened_again`, its other requests on the fake API). A stream whose
  headers don't come makes `srt follow` exit 3 (`test_follow_exits_3_when_the_streams_headers_do_not_come`). The
  stream's request asks for D15's read timeout of 45 seconds and `GET /tasks` for `DEFAULT_TIMEOUT`'s 60
  (`test_only_the_event_stream_has_d15s_read_timeout`).

Integration runs with Haiku, in Compose, recorded in the descriptions of !67 (I1 to I3) and !73 (I4) (on the host:
`local_state/factory-design/runs/m2/` and `runs/m3/`):

- **I1** Two clients stream the same job independently (GAM-213's first acceptance line; O1): `srt follow` and the TUI,
  or two `srt follow`, on one job that streams for at least 10 minutes (for example, a summary of each file of a repo
  in turn). Both get every event of the attempt (`seq` without gaps) and the same status events; the lag from each
  event's `sent_at` to each client, and the API's CPU, are measured against O1's limits.
- **I2** `srt` end to end: `submit`, `follow`, `show`, `reply`, `approve`, `cancel`, `queues`, and `session pull`,
  whose transcript opens with `claude -r` on the host.
- **I3** The TUI by hand: a task started with `#runtime`, followed, replied to, approved and cancelled; the table and
  the queue depths change as it goes.
- **I4** (M3) `srt replay`: [orchestrator](orchestrator.md) I18. The TUI with a playbook, `/go` and `/approve`:
  [playbooks](playbooks.md) I2.
- **I5** (M5) `srt` and the TUI on tp2 against x500 with the token: [k8s](k8s.md) I2 and I8.

## Stops

- A TUI or `srt` feature that needs an endpoint [api.md](api.md) doesn't have.
- O1 found too chatty.
