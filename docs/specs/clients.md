# Clients

- **Milestone:** M2, Linear GAM-213; M3 (playbooks, decisions, `srt replay`), GAM-214.
- **Status:** implemented, Nov 2 2026 (the code with !66; R2's `srt show` of a failed job fixed, I1 to I3 and O1 with
  !67 the same day). The draft of that day was checked by a fresh session, its findings fixed. M3's part (D9, D10, R12,
  and the requirements marked "M3") implemented, Nov 3 2026 (the code with !71; I4 with !73 the same day). The TUI's
  workers and its poll kept off its panes once it shuts down (R6, A3), Nov 4 2026. `srt replay` cutting a stored
  input's first prompt as the orchestrator does (R12, [orchestrator](orchestrator.md) D31), Nov 4 2026. The TUI
  stopping its own work when it begins to quit (D12; R6 and A3 changed), Nov 4 2026.
- **Code:** `src/shibui_runtime/factory/client/`: `srt` (the console script in `pyproject.toml`), the TUI, whose input
  widget and display helpers are ported from `945bbc7:src/shibui_runtime/client/tui/` (`widgets.py`, `format.py`), and
  the default template (M2; the `question` playbook replaces it in M3). They replace the dev tool,
  `src/shibui_runtime/factory/devtool.py` (worker R26). The API they use: [api.md](api.md).

## The task

Clients talk only to the API (DESIGN.md, principle 5). `srt` is the command line and the TUI the interactive view;
both are HTTP and SSE clients of the API and run on the host. They replace M1's dev tool.

## Decisions

- **D1** `srt` replaces the dev tool. The MR that adds `srt` deletes `devtool.py` and its tests and marks worker R26 as
  replaced; `srt session pull` takes over the dev tool's (Christian, Nov 2 2026).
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

## Requirements

### srt

- **R1** The console script `srt` (`[project.scripts]` in `pyproject.toml`), installed on the host with `uv tool
  install` from the checkout. It talks to `FACTORY_API_URL` (default `http://127.0.0.1:8000`) and sends `source`
  `api`.
- **R2** The commands:
  - `srt tasks [--state <state>]...`: a line per task: its 8 hex digits, state, repo, age, cost, and its question when
    it waits.
  - `srt show <id>`: the task's timeline ([api](api.md) R8): each job with its state, its two sessions labelled (the one
    its spec writes to, and the one it reported, which `session pull` can fetch), cost, result (indented JSON) and
    failure; the messages. M3: also the playbook, the phase and the spec, each job's template, the job a question,
    an approval or a rejection approves (its 8 hex digits and template), and the decisions in order among the jobs and
    messages, each right before the job or question it led to: the action, the template, the reason, the verdict and
    the cost.
  - (M3) `srt submit [<repo> <prompt>] [--playbook <name>] [--template <file>] [--ref <ref>] [--follow]`: with
    `--template`, a task of the `job` playbook from the template file (any template field, [api](api.md) R4), the
    arguments overriding the file; otherwise a task of `--playbook` with the repo, the prompt and the ref, and without
    `--playbook` a task of the API's default playbook ([api](api.md) R4: `srt` names none). `--playbook` other than
    `job` with `--template` is a usage error. It prints the task's ID; with `--follow`
    it then follows it.
  - `srt follow <id> [--forever]`: the task's stream ([api](api.md) R15): the `state` as a summary, then the deltas
    inline and every other event on its own line (the dev tool's `Printer`, ported). It ends when the task leaves
    `running`, with the exit code of its state (D7, R4): at a `TaskStatus` that isn't `running`, or at once when the
    `state` shows a task that isn't `running`; never with `--forever`. A dropped connection, or an answer of 500 or
    above, is opened again after 2 seconds, and the new `state` printed (contracts R17); a stream that never opened
    ends with 3 (R4). A gap in a stream's `seq` is named.
  - `srt reply <id> <text> [--follow]` (`-` reads stdin), `srt approve <id> [<text>]`, `srt reject <id> [<text>]`, `srt
    cancel <id> [<reason>]`. `submit --follow` and `reply --follow` don't end at a `state` from before their command
    reached the orchestrator. `submit --follow` follows as `follow` does: the API creates the task `running`, so a
    `state` that shows it ended came after the orchestrator or a cancel (D8). `reply --follow` first waits, asking `GET
    /tasks/{id}` every second for up to 30 seconds (M3: 180, since the orchestrator takes a message only between
    decisions, each up to about two minutes, [orchestrator](orchestrator.md) D13), until its message is taken (M3: its
    `taken_at`, [store](store.md) R19), then follows as `follow` does: the orchestrator takes it and makes the task
    `running` in one transaction, so every `state` and `TaskStatus` from then on comes after the reply; a reply the
    orchestrator refused ([orchestrator](orchestrator.md) R6a) ends with 1 and says so; a reply that has neither after
    that time ends with 4, saying it may still run (the orchestrator may be down).
  - `srt queues`: [api](api.md) R14.
  - `srt session pull <session id> <repo>`: as the dev tool's (worker R26), with the profile `richter` (D2); its
    failures end with R4's 9 and 10 (D11).
  - `srt tui`: R5.
  - (M3) `srt replay <id>... [--playbooks <dir>] [--model <model>]`: R12.
- **R3** An `<id>` is a full ID or a unique prefix ([store](store.md) D2); a prefix that matches no task, or several,
  fails and names the matches.
- **R4** Exit codes: 0 done (and, for a command that follows, the task `done`); 1 the API or the orchestrator refused,
  with the reason (an answer from 400 to 499, or R2's refused reply); 2 a usage error; 3 the API doesn't answer, or
  answers 500 or above (it is there but fails, without its database for example); 4 `reply --follow`'s reply not
  taken in time (R2); for a command that follows (D7): 5 the task `failed`, 6 `cancelled`, 7 `waiting`; M3: 8
  `srt replay` found a decision whose action or template changed; 9 `srt session pull` found no transcript for the
  session in the bucket, 10 it failed on S3 or AWS (D11).

### The TUI

- **R5** `srt tui`, in Textual: the task table (a state icon, the 8 hex digits, repo, state, age, cost, the question;
  M3: the playbook and the phase), the stream of the selected task, its detail (the timeline as `srt show` gives it, a
  result's top-level fields one by one; M3: the decisions), the queue depths in the footer ([api](api.md) R14, every 5
  seconds), and the input (`HistoryTextArea`, ported; Ctrl+Enter submits; the history in `~/.srt_history`).
- **R6** The table comes from `GET /tasks` every 5 seconds (D4). The selected task's stream (`GET /tasks/{id}/events`)
  opens when it is selected and closes when another one is. A dropped stream, one that never opened, or an answer of
  500 or above is opened again after 2 seconds, as R2's `follow` opens a dropped one. While its task is selected, the
  TUI's stream doesn't end at a final state; only the API's refusal (404: no such task) ends it. Quitting closes the
  stream. When the TUI begins to quit, before its screens are removed, it stops its poll timer, cancels its workers
  and starts no new one (D12); no worker or poll writes to a pane from then on, and the pane check stays as a second
  line once the TUI shuts down.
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
  `srt` is installed from), the task's `left` computed again from that playbook's limits, and its first prompt cut as
  [orchestrator](orchestrator.md) R31 cuts it (D31: its first 2,000 characters, with `cut`; so a decision stored
  before that cut shows it too), is shrunk by R31's cap as the orchestrator shrinks it (one still above the cap is a
  failed call, not sent), rendered with the router's frame and sent in the router's call
  ([orchestrator](orchestrator.md) R27, R32) on the host, with `--model` or the playbook's `router_model`. The call runs
  as the orchestrator's does: R32's flags and environment, with `HOME` a new temporary directory holding the image's
  onboarding state (the checkout's `docker/claude.json` as `.claude.json`), so neither the host's `~/.claude/`
  (Christian's CLAUDE.md, settings, plugins, login) nor its memory takes part, and `CLAUDE_CODE_OAUTH_TOKEN` from the
  checkout's `.env.docker` (`FACTORY_ENV_FILE`, as the orchestrator reads it). It prints per decision its task, number
  and trigger, the stored action and template, the new ones, whether they differ, and whether the new decision passes
  guards 1 and 2 against the new playbook (the others need the store); then the Claude Code version that made each
  stored decision ([store](store.md) R17) and the host's, and the calls' cost. It writes nothing. Exit codes (R4): 0 all
  the same, 8 any differs, 2 when the checkout's `docker/claude.json` or the token is missing, or a playbook it replays
  is missing or fails its checks (a usage error), 1 and 3 as for the other commands.

### The dev tool

- **R9** D1: `srt` and the orchestrator come in the same MR, which deletes `devtool.py` and
  `tests/test_factory_devtool.py`, marks worker R26 as replaced by this spec, and rewrites CLAUDE.md's "Running the
  factory worker" for `docker compose up` and `srt`. Once the orchestrator consumes `factory.results`, the dev tool's
  `submit --follow` and `follow` would take its messages: they acknowledge every one (`devtool.py`).

## Not in scope

- A web UI; the Linear adapter (M4); clients on another host (M4, M5: the API's token).
- Tags, workflows and deleting tasks (D3).

## Open checks

- **O1** Contracts O1: whether one event per delta is too chatty with two clients on a long run. It is if a client
  misses an event, lags more than a second behind the worker's `sent_at`, or the API takes more than 20 % of a core.
  Measured in I1. If it is, that's a stop: batching changes worker R16 and contracts R18. **Answered (I1, Nov 2 2026,
  Haiku): it isn't.** Two `srt follow` on one job that streamed for 771 s (4,543 events, 5.9 per second on average,
  up to 55 in a second) both got every event, `seq` without a gap; the lag from `sent_at` to each client was 2.3 ms at
  the median and 9 ms at most; the API used 2.1 % of a core on average and 5 % at most. Worker R16 and contracts R18
  stay as they are.

## Acceptance

Offline, in CI, with a fake API (httpx's mock transport):

- **A1** Each `srt` command's requests, output and exit code, each final state's code included (D7); prefix
  resolution (R3). `session pull`'s failures (D11), each one `srt:` line, no traceback, nothing on stdout: a missing
  transcript 9; a bucket that doesn't answer, the profile missing, no credentials (found by the HeadBucket),
  credentials that fail while the client is built (a failing `credential_process`), a failing listing (the transcript
  stays, the pull called incomplete), a failing session file and a local write error 10. The restore wraps only D11's
  error classes; a missing transcript is still `session_restore` in a job, a failing listing or file `setup`.
- **A2** `follow`: a stream with `state`, deltas and status events prints as expected; a gap in `seq` is named; it ends
  when the task leaves `running`, and `reply --follow` doesn't end at a first `state` of `done`, waits for its message's
  job, ends with 1 on a refused reply and with 4 after 30 seconds without either; after a dropped connection it
  reconnects and prints the new `state`.
- **A3** The TUI: the ported helpers and widget; the input's parsing (`#<repo>`, the slash commands); the table from a
  `GET /tasks` answer (Textual's test pilot, offline); once the TUI has stopped, a `state` from the stream, the detail,
  a notice and the table's and the footer's polls write to no pane and raise nothing (R6,
  `test_nothing_writes_to_a_pane_once_the_tui_has_stopped`). D12: the stop stops the poll timer (no poll after it)
  and cancels the running workers; after it, inside `run_test` and after `run_test` has shut the app down, a status
  event through `_stream_item` (`JobStatus` and `TaskStatus`), the return of a command whose API call finishes after
  the quit (a submit and a reply) and `select_task` start no worker and write to no pane; `_shutdown` calls the stop
  before the screens are removed.
- **A4** The default template validates as [api](api.md) R4's template. M3: replaced by the `question` playbook's
  checks ([playbooks](playbooks.md) A1).
- **A5** (M3) `submit`'s requests per playbook, with none (no `playbook` sent) and with `--template`; `--playbook` with
  `--template` a usage error; `show` with decisions; `reply --follow` waiting up to 180 seconds for `taken_at`; R12's
  environment (a temporary `HOME` with `.claude.json`, the token from the env file, nothing else); R12 with a fake API
  and a stub `claude`: the same decision exits 0, a changed one 8, the playbook part taken from `--playbooks`, `left`
  from that playbook, an input above the cap not sent, a stored whole prompt cut before the shrink (D31's `cut` kept
  through R31's 500-character step); a stored `fork` decision whose source job reported no session
  fails guard 2; `show`'s decision right before the job or question it led to; the TUI's `#<repo>/<playbook>` and
  `/go`.

Integration runs with Haiku, in Compose:

- **I1** Two clients stream the same job independently (GAM-213's first acceptance line; O1): `srt follow` and the TUI,
  or two `srt follow`, on one job that streams for at least 10 minutes (for example, a summary of each file of a repo
  in turn). Both get every event of the attempt (`seq` without gaps) and the same status events; the lag from each
  event's `sent_at` to each client, and the API's CPU, are recorded; O1 is answered.
- **I2** `srt` end to end: `submit`, `follow`, `show`, `reply`, `approve`, `cancel`, `queues`, and `session pull`,
  whose transcript opens with `claude -r` on the host.
- **I3** The TUI by hand: a task started with `#runtime`, followed, replied to, approved and cancelled; the table and
  the queue depths change as it goes.
- **I4** (M3) `srt replay`: [orchestrator](orchestrator.md) I18. The TUI with a playbook, `/go` and `/approve`:
  [playbooks](playbooks.md) I2.

## Stops

- A TUI or `srt` feature that needs an endpoint [api.md](api.md) doesn't have.
- O1 found too chatty.
