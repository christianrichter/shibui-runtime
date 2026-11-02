# Clients

- **Milestone:** M2, Linear GAM-213.
- **Status:** implemented, Nov 2 2026 (the code with !66; R2's `srt show` of a failed job fixed, I1 to I3 and O1
  with !67 the same day). The draft of that day was checked by a fresh session, its findings fixed.
- **Code:** `src/shibui_runtime/factory/client/`: `srt` (the console script in `pyproject.toml`), the TUI,
  whose input widget and display helpers are ported from `945bbc7:src/shibui_runtime/client/tui/` (`widgets.py`,
  `format.py`), and the default template. They replace the dev tool, `src/shibui_runtime/factory/devtool.py` (worker
  R26). The API they use: [api.md](api.md).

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
- **D6** httpx for HTTP and SSE, Textual for the TUI (proposed with this spec; Christian, Nov 2 2026).
- **D7** A command that follows a task ends with an exit code per final state, so that a script can tell them apart: 0
  done, 5 failed, 6 cancelled, 7 waiting (after the spec check; Christian, Nov 2 2026).
- **D8** `submit --follow` also ends at a `state` that shows the task ended: the API creates a task `running`, so such
  a state came after the orchestrator or a cancel, and its `TaskStatus` may have gone by before the stream opened
  (taken while implementing, by the implementing session, Nov 2 2026).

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
    failure; the messages.
  - `srt submit [<repo> <prompt>] [--template <file>] [--ref <ref>] [--follow]`: a task from a template file (any
    template field, [api](api.md) R4), or from the default template (D5); the arguments override the file. It prints
    the task's ID; with `--follow` it then follows it.
  - `srt follow <id> [--forever]`: the task's stream ([api](api.md) R15): the `state` as a summary, then the deltas
    inline and every other event on its own line (the dev tool's `Printer`, ported). It ends when the task leaves
    `running`, with the exit code of its state (D7, R4): at a `TaskStatus` that isn't `running`, or at once when the
    `state` shows a task that isn't `running`; never with `--forever`. A dropped connection, or an answer of 500 or
    above, is opened again after 2 seconds, and the new `state` printed (contracts R17); a stream that never opened
    ends with 3 (R4). A gap in a stream's `seq` is named.
  - `srt reply <id> <text> [--follow]` (`-` reads stdin), `srt approve <id> [<text>]`, `srt reject <id> [<text>]`,
    `srt cancel <id> [<reason>]`. `submit --follow` and `reply --follow` don't end at a `state` from before their
    command reached the orchestrator. `submit --follow` follows as `follow` does: the API creates the task `running`,
    so a `state` that shows it ended came after the orchestrator or a cancel (D8). `reply --follow` first waits, asking
    `GET /tasks/{id}` every second for up to 30 seconds, until its message records a job, then follows as `follow`
    does: the orchestrator records that job and makes the task `running` in one transaction, so every `state` and
    `TaskStatus` from then on comes after the reply; a reply the orchestrator refused
    ([orchestrator](orchestrator.md) R6a) ends with 1 and says so; a reply that has neither after 30 seconds ends with
    4, saying it may still run (the orchestrator may be down).
  - `srt queues`: [api](api.md) R14.
  - `srt session pull <session id> <repo>`: as the dev tool's (worker R26), with the profile `richter` (D2).
  - `srt tui`: R5.
- **R3** An `<id>` is a full ID or a unique prefix ([store](store.md) D2); a prefix that matches no task, or several,
  fails and names the matches.
- **R4** Exit codes: 0 done (and, for a command that follows, the task `done`); 1 the API or the orchestrator refused,
  with the reason (an answer from 400 to 499, or R2's refused reply); 2 a usage error; 3 the API doesn't answer, or
  answers 500 or above (it is there but fails, without its database for example); 4 `reply --follow`'s reply not
  taken within 30 seconds; for a command that follows (D7): 5 the task `failed`, 6 `cancelled`, 7 `waiting`.

### The TUI

- **R5** `srt tui`, in Textual: the task table (a state icon, the 8 hex digits, repo, state, age, cost, the question),
  the stream of the selected task, its detail (the timeline as `srt show` gives it, a result's top-level fields one by
  one), the queue depths in the footer ([api](api.md) R14, every 5 seconds), and the input (`HistoryTextArea`,
  ported; Ctrl+Enter submits; the history in `~/.srt_history`).
- **R6** The table comes from `GET /tasks` every 5 seconds (D4). The selected task's stream (`GET /tasks/{id}/events`)
  opens when it is selected and closes when another one is. A dropped stream, one that never opened, or an answer of
  500 or above is opened again after 2 seconds, as R2's `follow` opens a dropped one. While its task is selected, the
  TUI's stream doesn't end at a final state; only the API's refusal (404: no such task) ends it.
- **R7** The input: `#<repo> <prompt>` starts a task with the default template; other text replies to the selected
  task; `/approve [<text>]`, `/reject [<text>]`, `/cancel [<reason>]` and `/help`. The API's refusals (a reply while a
  job runs: 409) show in the detail pane. The TUI sends `source` `tui`.
- **R8** The display helpers (`format.py`: the icons, the age, a result's fields) and the input widget are ported with
  their tests; nothing refers to the old `TaskEnvelope`, its workflows or its stages.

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
  resolution (R3).
- **A2** `follow`: a stream with `state`, deltas and status events prints as expected; a gap in `seq` is named; it ends
  when the task leaves `running`, and `reply --follow` doesn't end at a first `state` of `done`, waits for its message's
  job, ends with 1 on a refused reply and with 4 after 30 seconds without either; after a dropped connection it
  reconnects and prints the new `state`.
- **A3** The TUI: the ported helpers and widget; the input's parsing (`#<repo>`, the slash commands); the table from a
  `GET /tasks` answer (Textual's test pilot, offline).
- **A4** The default template validates as [api](api.md) R4's template.

Integration runs with Haiku, in Compose:

- **I1** Two clients stream the same job independently (GAM-213's first acceptance line; O1): `srt follow` and the TUI,
  or two `srt follow`, on one job that streams for at least 10 minutes (for example, a summary of each file of a repo
  in turn). Both get every event of the attempt (`seq` without gaps) and the same status events; the lag from each
  event's `sent_at` to each client, and the API's CPU, are recorded; O1 is answered.
- **I2** `srt` end to end: `submit`, `follow`, `show`, `reply`, `approve`, `cancel`, `queues`, and `session pull`,
  whose transcript opens with `claude -r` on the host.
- **I3** The TUI by hand: a task started with `#runtime`, followed, replied to, approved and cancelled; the table and
  the queue depths change as it goes.

## Stops

- A TUI or `srt` feature that needs an endpoint [api.md](api.md) doesn't have.
- O1 found too chatty.
