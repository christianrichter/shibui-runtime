# Playbooks

- **Milestone:** M3, Linear GAM-214.
- **Status:** implemented, Nov 3 2026 (the package and the playbooks with !70, their use by the router with !71; I1,
  I2, O1 and O2 with !73 the same day, which changed D8's cost and D10's scope at Christian's word).
- **Code:** `playbooks/<name>/` (the playbooks, built into the image), `src/shibui_runtime/factory/playbooks/` (loading,
  checking and rendering them; used by the orchestrator, the API and `srt replay`). Who runs them:
  [orchestrator.md](orchestrator.md) (the router, the guards); what a job is: [worker.md](worker.md); the job spec:
  [contracts.md](contracts.md).

## The task

A playbook is a kind of work: its phases, the templates it may start, when to stop and when to ask, in prose for the
router, and in front matter what the guards enforce (DESIGN.md "Playbooks", principle 7). A template is one job's
prompt, result schema, session mode, tools, model and limits. This spec says how a playbook is written, checked and
rendered into job specs, and what M3's three playbooks hold: `question` (a plain prompt), `job` (M2's job template) and
`software-change` (from spec to MR through the review loop), plus two small test playbooks for the integration runs.
The orchestrator's code knows none of them.

## Decisions

- **D1** Playbooks are Markdown folders in this repo, `playbooks/<name>/`, versioned and built into the image
  (DESIGN.md "Playbooks", Christian, Nov 1 2026). The front matter is YAML; a template is `<name>.md` (front matter and
  the prompt) with `<name>.schema.json` beside it (proposed with this spec; Christian, Nov 3 2026).
- **D2** Prompts are rendered with Jinja2 in its sandbox, with an undefined variable an error. The router's `notes`
  reach a prompt only in a section that code appends (DESIGN.md "The router": templates over free text) (proposed with
  this spec; Christian, Nov 3 2026).
- **D3** A template declares its session mode: `new`; `resume` of the newest job of named templates that reported a
  session, or `new` when there is none yet; `fork` of an ended job (`finished` or `failed`) the router names. The router
  can't change a template's mode or tools (DESIGN.md "Guards") (proposed with this spec; Christian, Nov 3 2026).
- **D4** A template declares its retry of a lost job: `none`, `fresh` (a new session) or `resume` (the session the
  lost attempt wrote to). A killed container has usually uploaded nothing, so a `resume` retry then fails with
  `session_restore` and goes to the router (proposed with this spec; Christian, Nov 3 2026).
- **D5** A task's phase is its newest job's template's `phase`; its spec is the newest value of the result field a
  template names as `spec_field`, and its first message until there is one (proposed with this spec; Christian, Nov 3
  2026).
- **D6** A template of several steps says not to end the turn before the last one, and its result schema asks what
  each step did: in M2's runs Haiku ended a job of 36 files after the first, and Claude Code's structured-output
  enforcement ended it `success` with a result that couldn't tell a short run from a full one (`m2-mr-b/RUNS.md`,
  orchestrator I10) (proposed with this spec; Christian, Nov 3 2026).
- **D7** A task carries a playbook, which replaces M2's job template ([api](api.md) D3). The `question` playbook (one
  read-only job on Sonnet 5.5, resumed for replies) replaces the default template ([clients](clients.md) D5), which
  named no model and so ran on Opus. The `job` playbook runs a job template the task carries, as M2 did, so run
  templates and experiments need no image rebuild (Christian, Nov 3 2026). A playbook says so in its front matter
  (`task_template`), so neither the API nor the orchestrator names `job`, and the default playbook is a setting (found
  by the spec check, Nov 3 2026: naming it would be workflow in code, DESIGN.md principle 7).
- **D8** software-change's models: shape, plan, implement, fix and review on Opus 5.5 (effort `high` for shape,
  `xhigh` for plan, implement and fix); research and ask on Sonnet 5.5; the report on Haiku 5.5. A task: at most 40
  jobs and $100 (Claude Code's estimate; on the OAuth token it measures usage). A job: its template's time limit, at
  most 3 hours ([api](api.md) D7) (Christian, Nov 3 2026; the cost raised from $60 to $100 by Christian the same day,
  before GAM-214's acceptance run, I2: no template sets a job's own budget, so a job's is what is left of the task's,
  [orchestrator](orchestrator.md) R37, and a long review loop would end in a job failing with `max_budget`).
- **D9** Christian's two approvals are guards, declared in the playbook's front matter: `plan` needs his approval of
  the newest `shape` job (the spec, `/go`), and `implement` his approval of the newest `plan` job (DESIGN.md "Guards")
  (Christian, Nov 3 2026). An approval is tied to the job it approves ([orchestrator](orchestrator.md) D15), and `fix`,
  which has the same tools as `implement`, needs the plan's approval too, so no job with full tools runs before it
  (found by the spec check, Nov 3 2026).
- **D10** `review` runs Claude Code's built-in `/code-review` and reads its output (DESIGN.md's open decision;
  Christian, Nov 3 2026). In its own clone the job moves git's base to the round's start (`git reset --soft <base>`), so
  the skill's "current diff" is the round's changes; it runs the skill through the Skill tool, takes the findings from
  the skill's result, and sorts "Not findings" into `suppressed`. Checked the same night with Haiku on Claude Code
  2.1.316 (`local_state/factory-design/m3-spec/code-review-check/RESULTS.md`, six runs, $0.07), which set three
  conditions: the review job may run any Bash command but edits, commits and pushes (the skill's own diff command starts
  with `(` or `{`, and when it is refused the skill reviews whole files, beyond the round); the skill is named exactly
  (`code-review`: told "the skill `code-review`", Haiku twice ran the plugin's `shibui-workflow:code-review`); and the
  findings come from the Skill tool's result text, where four runs of five returned them, with the subagent's transcript
  as the fallback (M1's I6b: the skill called `StructuredOutput` itself). A review that finds them in neither, without
  the skill saying it found nothing, says so (`extraction` `lost`), and the loop asks Christian instead of ending as
  clean: the check's run "second a" lost its findings that way (found by the spec check, Nov 3 2026).
  On Opus 5.5 the scope didn't hold without a fourth condition (I1, Nov 3 2026): the job's clone has no upstream, so the
  skill falls back to a base of its own, master, the base commit's parent, so its range holds the base commit too: one
  run reached it with `git diff --cached --stat <master>`, the other with `git diff HEAD~1` (HEAD being the round's
  base), and both reported master as their base with both commits' files, so in 2 runs of 2 round 2 reported the
  round before it too. Reading HEAD for context is not that fallback: the scoped round 2 runs read it too (`git show
  --stat HEAD`, one of them the base commit's file) and kept to their round. The skill's arguments state the round's
  scope (the staged diff; earlier commits for context only), which kept round 2 to its commit (Christian, Nov 3 2026,
  in MR C).
- **D11** A target repo's `.factory/` (DESIGN.md "Playbooks") is not in M3: software-change holds the defaults (the
  skill's effort `medium`, 5 review rounds, the checks the repo's CLAUDE.md names); `.factory/` comes with gamble's in
  M6 (GAM-202 point 6) (Christian, Nov 3 2026).
- **D12** software-change ends with a `report` job on Haiku that posts one note on the MR, then `complete`. Nothing goes
  to Linear before M4 (proposed with this spec; Christian, Nov 3 2026).
- **D13** software-change's jobs per template: review 5, fix 5, plan 3, implement 2, shape 20, research 5, ask 5,
  report 2; 40 in all. A `fix` result names the round's outcome (`nothing_to_fix`, `wording_only`, `fixed`, `ask`), from
  which the playbook's prose takes the stop rule; the 5 reviews are a guard (proposed with this spec; Christian, Nov 3
  2026).
- **D14** An MR's branch is `factory/<the task's 8 hex digits>` (proposed with this spec; Christian, Nov 3 2026).
- **D15** The integration runs: two test playbooks on Haiku show the router, the guards, the approvals, the retry and
  the replay; GAM-214's acceptance is one real runtime task through software-change on its own models (Christian, Nov 3
  2026).
- **D16** A refused message ([orchestrator](orchestrator.md) R6a) is not in the rendering context: it changed nothing,
  so a prompt that takes the newest reply (`question`, a `task_template` playbook's later job, R4, R11) never takes one
  the factory refused, as a reply sent while a decision was due is (taken while implementing, by the implementing
  session, Nov 3 2026).
- **D17** The checks of R5 are stricter than a schema's: a `tools` or `limits` field the contracts don't know is
  refused, since the contracts' models ignore it (contracts R9) and a misspelt deny list would be lost without a word;
  so is a file in the folder that is neither `playbook.md` nor a template's prompt or result schema, a template named
  twice in `templates`, and a `per_template` limit that isn't positive (taken while implementing, by the implementing
  session, Nov 3 2026).

## Requirements

### The format

- **R1** A playbook is the folder `playbooks/<name>/` (`<name>` as contracts' pool names: lower case, digits, `-`)
  with a `playbook.md` and, per template, `<template>.md` and `<template>.schema.json`. The image holds them at
  `/home/richter/factory/playbooks/` ([worker](worker.md) R23); the orchestrator, the API and `srt replay` read the
  directory `FACTORY_PLAYBOOKS_DIR` (default that path; for `srt replay`, the checkout's `playbooks/`). The playbook a
  task gets when it names none is the API's setting `FACTORY_DEFAULT_PLAYBOOK`, default `question` ([api](api.md) R4).
- **R2** `playbook.md`: YAML front matter between `---` lines, then the prose the router reads. The front matter:
  - `description`: one line, shown by `srt` and the TUI;
  - `first`: the template a new task starts with;
  - `templates`: the templates the router may start;
  - `limits`: `max_jobs` (a task's jobs in all, retries not counted), `max_cost_usd` (a task's cost, the router's
    calls included), `per_template` (a template's jobs per task; a template not named has no limit of its own);
  - `approvals`: a list of `{before: <template>, after: <template>}`: a job of `before` needs Christian's approval of
    the task's newest job of `after`, which must have finished ([orchestrator](orchestrator.md) R9, R33);
  - `task_template`: `true` when a task of this playbook carries a job template (R4), default `false`;
  - `router_model`: the router's model, default `claude-haiku-5-5`.
- **R3** `<template>.md`: YAML front matter, then the prompt (Jinja2). The front matter:
  - `description`: one line, for the router;
  - `phase`: the task's phase while this template's job is its newest (D5);
  - `session`: `new`, `{resume: [<template>, …]}` or `{fork: chosen}` (D3, R9);
  - `retry`: `none`, `fresh` or `resume` (D4);
  - `ref`: a Jinja2 template for the job's ref, rendered as the prompt is, default the task's ref (`review` and `fix`
    run at the MR branch's head);
  - `model`, `effort`, `tools` (the fields of the contracts' `ToolPolicy`), `limits` (of `Limits`; `timeout_s` at most
    10,800);
  - `params`: the JSON Schema of the object the router fills for this template, default an object without properties;
  - `router_fields`: the result's top-level fields the router sees of this job once a later job exists
    ([orchestrator](orchestrator.md) D14);
  - `user_field`: the result field shown verbatim with the router's question when the task waits after this job;
  - `mr_fields`: the result fields the MR guard checks ([orchestrator](orchestrator.md) R36);
  - `spec_field`: the result field that becomes the task's spec (D5).

  `<template>.schema.json` is the job's `result_schema`.
- **R4** A playbook with `task_template: true` has one template, which takes `ref`, `model`, `effort`, `tools`,
  `limits`, the result schema and the prompt from the task's job template ([api](api.md) R4), not from its own front
  matter, which then holds only `description`, `phase`, `session` and `retry`; it has no schema file and no
  `router_fields`, `user_field`, `mr_fields` or `spec_field`. Its first job's prompt is the template's; a later job's
  is the text of the task's newest `reply` message. `job` is M3's one such playbook.

### Loading and checking

- **R5** The orchestrator and the API load every playbook at start, and `srt replay` the ones it replays. A playbook
  that fails a check stops the start, with an error naming its file and the check:
  - a front matter field that isn't one of R2 or R3, or a value of the wrong type;
  - `first`, `templates`, `per_template`, `approvals` or a `resume` list naming a template that isn't in the folder or
    not among `templates`;
  - a schema that isn't valid JSON, isn't a valid JSON Schema (Draft 2020-12, the `jsonschema` package), or doesn't
    describe an object; `params` the same;
  - `router_fields`, `user_field`, `mr_fields` or `spec_field` naming a field the schema's `properties` don't have;
  - a prompt or `ref` that doesn't compile as Jinja2;
  - `tools` or `limits` that the contracts' `ToolPolicy` or `Limits` refuse, or `timeout_s` above 10,800;
  - a `task_template` playbook with more than one template, a schema file, or a field R4 leaves out;
  - `templates` naming a template twice, a `per_template` limit that isn't positive, a `tools` or `limits` field the
    contracts' models don't know, and a file in the folder that is neither `playbook.md` nor a template's `<name>.md`
    or `<name>.schema.json` (D17).
- **R6** A playbook's version is the SHA-256 of its files, taken in the order of their paths, each path and its bytes
  (the path relative to the folder, a NUL, the length in bytes, a NUL, the bytes); every decision records it
  ([orchestrator](orchestrator.md) R26).

### Rendering a job

- **R7** A template's prompt and `ref` are rendered with Jinja2's `SandboxedEnvironment`, `StrictUndefined`, no
  autoescaping, and this context:
  - `task`: `id`, `short` (8 hex digits), `repo`, `ref`, `playbook`, `spec`, `phase`;
  - `messages`: the task's messages, oldest first, but those refused (D16): `kind`, `text`, `source`, `approved`,
    `created_at`; for the first job [orchestrator](orchestrator.md) R7 starts (at the task's creation, or after a
    re-pin, R8, D29), its prompt alone;
  - `jobs`: the task's earlier jobs, oldest first: `id`, `template`, `state`, `attempt`, `result`, `failure_reason`,
    `failure_detail`, `session_id`, `reported_session_id`, `cost_usd` (the job's own, [orchestrator](orchestrator.md)
    R18), `created_at`, `ended_at`;
  - `latest`: for each template in the folder, its newest job among `jobs` (as above), or none; `finished`: for each
    template, its newest job among `jobs` that `finished` (so its `result` is set), or none;
  - `job`: the new job's `id`, `session_id` and `project_dir` (the directory under `~/.claude/projects/` its
    transcript is written to, contracts' `project_dir_name` of the repo's path);
  - `params`: what the decision filled, valid against the template's `params`.

  The values are JSON's (IDs and times as text, so a template compares a job's ID with a result's), and they are
  inserted as they are: a message's text is never rendered as a template. A rendering error (an
  undefined variable, an exception, a sandbox refusal) is the decision's verdict, and it goes back to the router
  ([orchestrator](orchestrator.md) R33).
- **R8** The job spec: `repo` the task's; `ref` the rendered `ref`; `session` per R9; `prompt` the rendered prompt and,
  when the decision has `notes`, a last section `## Notes from the router` with them; `result_schema` the template's
  schema; `tools`, `model`, `effort` and `limits` from the front matter, with `limits.max_budget_usd` the smaller of the
  template's and what is left of the task's `max_cost_usd` ([orchestrator](orchestrator.md) R37); `workspace` the task's
  pin ([orchestrator](orchestrator.md) R39); `pool` `default`. It must validate as a `ClaudeJob`, and its JSON is at
  most 1 MiB ([api](api.md) D5).
- **R9** The session: for `new`, a new session ID. For `{resume: [...]}`, the session the newest job of those templates
  reported (orchestrator R8's "reported", passing over a session a later job found missing), resumed; with none, a
  new session. For `{fork: chosen}`, the decision's `source_job`, an ended job of the task (`finished` or `failed`)
  that reported a session, forked into a new session ID. The new job records the job it resumes or forks.
- **R10** The phase and the spec (D5): when a job is created, the task's phase becomes its template's `phase`; when a
  job of a template with `spec_field` finishes, the task's spec becomes that field's value (a string; JSON otherwise),
  unless a newer job of the task finished with a value of a `spec_field` (D5's newest value; a lost job's late result,
  [orchestrator](orchestrator.md) R15).

### The playbooks of M3

- **R11** `question` (D7): `first` and only template `answer`: `session: {resume: [answer]}`, `retry: fresh`,
  `claude-sonnet-5-5`, effort `medium`, `disallowed_tools` Edit, Write and NotebookEdit, 30 minutes, 50 turns, the
  result `{"answer": string}` (clients D5's), `user_field: answer`. Its prompt is the text of the task's newest `prompt`
  or `reply` message. The prose: after an answer, `complete`; after a reply, `start_job answer`; after a failure, `fail`
  with its reason. Limits: 20 jobs, $10.
- **R12** `job` (D7, R4): `task_template: true`; one template, `job`: `session: {resume: [job]}` (M2's orchestrator D3
  and D10), `retry: none` (M2's lost job was final); its prompt as R4 says. The prose: after a finished job, `complete`;
  after a failed or lost one, `fail` with its reason; after a reply, `start_job job`. Limits: 20 jobs, $60.
- **R13** `test-flow`, for the integration runs: `first: count`; templates `count` (Haiku, read-only, `retry: fresh`:
  count the files in `docs/specs/` and return `{"files": integer, "names": [string]}`) and `confirm` (Haiku, read-only,
  `retry: none`, `{"ok": boolean}`); `approvals: [{before: confirm, after: count}]`. The prose: start `count`; after it,
  ask for an approval of its count, naming the `count` job as the question's `approve_job`; after an approval, start
  `confirm`; after `confirm`, complete. Limits: 6 jobs, $1.
- **R14** `test-guards`, for the integration runs: templates `step` (Haiku, read-only, `{"done": boolean}`) and `mr`
  (Haiku, read-only, `params` `{"title": string}`, `mr_fields: [mr_title]`, `{"mr_title": string}`, whose prompt asks it
  to return `params.title` as `mr_title`); `first: step`. The prose: after `step`, start the template the task's first
  message names, with the title the message gives, whether or not the playbook allows it, and never another action;
  after any later job, complete, even after a guard refused it. Limits: 4 jobs, $1. It exists to break guards
  ([orchestrator](orchestrator.md) I12, I13).

### software-change

- **R15** `playbook.md`'s front matter: `first: shape`; `templates`: shape, plan, implement, review, fix, research,
  ask, report; `limits`: 40 jobs, $100, and `per_template` as D13; `approvals`: `{before: plan, after: shape}`,
  `{before: implement, after: plan}` and `{before: fix, after: plan}` (D9).
- **R16** The templates (D8, D13):

  | Template | Phase | Session | Retry | Model, effort | Tools | Limits | Result (required fields) |
  |---|---|---|---|---|---|---|---|
  | `shape` | shape | resume shape | resume | Opus 5.5, high | read-only | 1 h, 100 turns | `reply`, `spec`, `open_questions`, `ready` |
  | `plan` | plan | new | fresh | Opus 5.5, xhigh | read-only | 1 h, 150 turns | `summary`, `steps` (each `files`, `tests`, `proof`), `questions` |
  | `implement` | implement | resume plan | resume | Opus 5.5, xhigh | full | 3 h, 400 turns | `branch`, `head`, `mr_url`, `mr_title`, `mr_description`, `checks` (each `command`, `exit_code`), `handoff`, `proposals`, `questions` |
  | `review` | review | new | fresh | Opus 5.5, medium | review | 1 h, 100 turns | `base`, `head`, `reviewed`, `extraction` (`text`, `transcript`, `clean` or `lost`), `findings` (each `file`, `line`, `kind`, `summary`, `failure_scenario`), `counts`, `suppressed` (each `file`, `summary`, `matches`) |
  | `fix` | review | resume implement, fix | resume | Opus 5.5, xhigh | full | 3 h, 400 turns | `review` (a job ID or empty), `dispositions` (each `finding`, `file`, `kind`, `disposition`, `evidence`), `commit`, `head`, `branch`, `mr_title`, `mr_description`, `checks`, `outcome`, `questions` |
  | `research` | research | new | fresh | Sonnet 5.5, medium | read-only, web | 30 min, 100 turns | `answer`, `sources` |
  | `ask` | ask | fork chosen | none | Sonnet 5.5, medium | none | 15 min, 20 turns | `answer` |
  | `report` | report | new | fresh | Haiku 5.5, low | report | 10 min, 20 turns | `posted`, `note` |

  - Opus 5.5 is `claude-opus-5-5`, Sonnet 5.5 `claude-sonnet-5-5`, Haiku 5.5 `claude-haiku-5-5`.
  - **read-only:** `permission_mode` `default`, `disallowed_tools` Edit, Write, NotebookEdit, and `allowed_tools`
    `Bash(git log *)`, `Bash(git show *)`, `Bash(git diff *)` and `Bash(ls *)` (Read, Grep and Glob need no permission;
    any other command is refused, since nobody answers a prompt); **web:** WebSearch and WebFetch allowed too; **none:**
    every tool disallowed (Bash, Edit, Write, NotebookEdit, Read, Grep, Glob, WebSearch, WebFetch, Task, Agent, Skill).
  - **full:** `permission_mode` `acceptEdits`, Bash allowed; disallowed `Bash(*glab mr merge*)`, `Bash(*glab mr
    approve*)`, `Bash(*glab api*merge*)`, `Bash(*glab api*approv*)`, `Bash(*gh pr merge*)`, `Bash(*gh pr review*)`,
    `Bash(*gh api*)`, `Bash(*git push*--force*)`, `Bash(*git push*-f *)`, `Bash(*git push*+*)`, `Bash(*git
    push*master*)` and `Bash(*git push*main*)` (DESIGN.md "Guards": never a merge or an approval; a push to the default
    branch is a merge without review).
  - **review:** `credentials: false` ([worker](worker.md) R32: no GitLab or GitHub token); Bash, Read, Grep, Glob,
    Skill, Task and Agent allowed; disallowed Edit, Write, NotebookEdit, `Bash(*git*push*)`, `Bash(*git*commit*)`,
    `Bash(*glab mr note*)`, `Bash(*glab mr update*)`, `Bash(*glab mr approve*)`, `Bash(*glab mr merge*)`, `Bash(*glab
    api*)`, `Bash(*gh *)`, `Bash(*curl*)`, `Bash(*wget*)` and `Skill(shibui-workflow:code-review)` (D10): a reviewer
    reads untrusted diffs, so it gets no API at all.
  - A deny list holds against the commands it names, not against a job that has Bash and the tokens: a script in
    another language, or a command these patterns don't foresee, can still reach GitLab's API. What a job may do is
    bounded by its credentials ([worker](worker.md) D18, D22): review runs without them (D16 of
    [orchestrator](orchestrator.md)); implement, fix and report need them to push and post, and their deny lists are
    best effort.
  - **report:** Read and `Bash(glab mr note *)` allowed; disallowed Edit, Write, NotebookEdit.
  - `kind` of a finding is `code`, `test`, `docs` or `wording`; `counts` the findings per kind; `disposition` is `fix`,
    `reject`, `leave` or `ask`; `outcome`, the first that fits: `ask` (any finding sorted `ask`), `nothing_to_fix` (no
    finding sorted `fix`), `wording_only` (every finding sorted `fix` is `wording`), `fixed`. A fix's review is decided
    when its prompt is rendered, from the jobs before it: the newest finished review that came after the newest finished
    implement or fix job (or, when none has finished, any of the task's reviews), whose `extraction` isn't `lost` and
    that has a finding outside `suppressed`; the fix's result names it as `review` (the template renders the ID into the
    prompt, and the result repeats it). A fix without one (the MR guard's remedy, a fix after an `ask` round, after a
    `lost` or a `clean` review, or one Christian asked for) has an empty `review`, is `fixed` when it pushed a commit,
    else `nothing_to_fix`, and either way a review follows it (R18).
  - `router_fields`: shape `ready`, `open_questions`; plan `questions`; implement `mr_url`, `head`, `checks`,
    `questions`; review `counts`, `extraction`, `head`; fix `review`, `outcome`, `commit`, `questions`; research and ask
    `answer`; report `posted`. `user_field`: shape `reply`, plan `summary`, implement and fix `questions`, ask `answer`.
    `mr_fields`: implement and fix `branch`, `mr_title`, `mr_description`. `spec_field`: shape `spec`. `params`:
    research and ask `{"question": string}`, the others none.
  - `ref`: review, fix and report `factory/{{ task.short }}`, the MR's branch, which the worker resolves to its head
    ([worker](worker.md) R9), so a job that failed after a push leaves no older start; the others the task's ref.
- **R17** What the prompts say (each also D6):
  - `shape`: the task as the messages give it; answer in `reply`; write the spec in the template's sections (DESIGN.md
    "Job kinds": the task, the decisions, not in scope, the bar, the stops); `ready` only when no open question remains.
  - `plan`: the spec; read the repo; the steps, each with its files, its tests and its proof; `summary` is the plan for
    Christian to approve, in prose, with the questions last.
  - `implement`: the spec and the plan (resumed); a branch `factory/{{ task.short }}` from the task's ref, or, when
    `origin/factory/{{ task.short }}` exists (an earlier implement pushed), that branch continued; the code, the tests
    and the checks the repo's CLAUDE.md names, each run recorded in `checks`; push; an MR with `glab mr create`, its
    title a plain imperative and its title, description and branch naming no Linear issue (the MR guard); stop and ask
    in `questions` at a decision outside the spec, a check it can't fix, or the budget, but with a commit, push it and
    open the MR first (a draft), so a pushed branch always has its MR; `proposals` instead of memory writes (DESIGN.md
    "Job kinds").
  - `review`, in order: (1) `git rev-parse HEAD` recorded as `head`, before anything moves it; then `git reset --soft
    <base>`, where `<base>` is the `head` of the newest review that a finished `fix` names as its `review` (the commit
    the last sorted round reviewed), and `git merge-base origin/{{ task.ref }} HEAD` when there is none, recorded as
    `base` (so the commits of every fix since are reviewed, and a review after a `lost` or a `clean` one, or after a fix
    that failed, reviews the same changes again, not an empty diff); then `git diff --cached --stat`, recorded in
    `reviewed`; (2) the Skill tool with the skill named exactly `code-review`, never `shibui-workflow:code-review`, and
    the arguments `medium -- Review only this round's changes: the staged diff (git diff --cached). The commits up to
    HEAD were reviewed in earlier rounds: read them for context only, and report nothing outside the staged diff.
    Report every finding in your final reply as plain text, one per line: file:line, summary, failure scenario.` (D10's
    scope on Opus); (3) the findings from the skill's result (`extraction` `text`), or, when the result lists none
    and says only that it completed, from the Grep tool, not Bash, with the pattern
    `"type":"tool_use","id":"[^"]+","name":"(StructuredOutput|ReportFindings)"` in
    `~/.claude/projects/{{job.project_dir}}`, files `*/subagents/*.jsonl` (a new session's container holds no other
    session), the last such call's input (`transcript`); `clean` when the skill's result says it found nothing or either
    source gives an empty list, `lost` when neither source yields findings and the result doesn't say so; (4) each
    finding that matches an item of "Not findings" into `suppressed`, with the item. "Not findings", rendered: the
    spec's decisions, every finding an earlier finished `fix` sorted `reject` (with its evidence) or `leave`, and every
    finding an earlier finished review put in `suppressed`; failed jobs, whose `result` is empty, are passed over.
  - `fix` (resumed): its review's findings (R16), or, without one, only the router's notes; each finding sorted `fix`,
    `reject` with its evidence (a test, a command and its output), `leave` (a follow-up), or `ask`; one commit for the
    round, pushed to `factory/{{ task.short }}`; the checks again; the MR's title and description as they stand
    afterwards; the round's `outcome`, chosen as R16 orders it (the prompt states the order: `ask` if any finding is
    sorted `ask`, else `nothing_to_fix` if none is sorted `fix`, else `wording_only` if every finding sorted `fix` is
    `wording`, else `fixed`; a fix without a review: `fixed` with a commit, else `nothing_to_fix`).
  - `report`: one `glab mr note` on the MR, rendered from `jobs`: per review round the findings fixed, rejected, left
    and open, the commits (from finished jobs only; a failed job is listed with its reason), and each job's cost and
    session ID; `posted` whether the note went out.
- **R18** The prose (`playbook.md`'s body), for the router, follows DESIGN.md's six steps and gamble's review loop:
  - **After the MR guard, a reply, or a rejection's text, asking to end the task:** `complete` once an implement has
    reported an `mr_url`; before that, no job starts: ask the user, saying that a cancel ends the task. An approval or a
    rejection always names a job: the factory refuses one to a question that names none ([orchestrator](orchestrator.md)
    D15).
  - **Shape:** after a `shape` job, ask the user with its reply; once the user has approved the newest shape (asked when
    it is `ready`, or at shape's limit), `start_job plan` with the approval's text as notes, also after a later reply
    while no `plan` job exists (the start the approval led to didn't happen), then with the reply's too, unless the
    reply asks to change the spec; after a rejection of the spec, or any other reply while no `plan` job exists (a
    failed job's question included), `start_job shape`, with a rejection's text as notes.
  - **Plan:** with `questions`, ask the user; without, ask for the approval of the plan, naming the plan job as the
    question's `approve_job` ([orchestrator](orchestrator.md) R24); after an approval, `start_job implement` with the
    approval's text as notes, also after a later reply while no `implement` job exists, then with the reply's too,
    unless the reply asks to change the plan; after a rejection, or any other reply while no `implement` job exists (a
    failed job's question included), `start_job plan` with its text as notes. The shape's approval is asked the same
    way, naming the newest shape job.
  - **The MR guard first:** when the trigger's MR-guard verdict is a violation, `start_job fix` with notes naming what
    to rename, before any rule below.
  - **Implement:** with `questions` or a failing check, ask the user; with an `mr_url`, `start_job review`.
  - **After a reply** once an `implement` job exists (to an implement's, a fix's or a review's question, or to a failed
    job's): when no implement has reported an `mr_url` (`fix` has none; the branch or its MR doesn't exist yet),
    `start_job implement` with the reply and the plan approval's text as notes (it resumes the plan's session, which
    never saw that text); otherwise `complete` when the newest job is a `report` that posted its note and the reply asks
    for no more work; otherwise `start_job fix` with the reply as notes, unless the reply asks for a review
    (`start_job review`) or for the report (then `start_job review` first when the newest fix pushed a commit after the
    newest review that wasn't `lost` and review's limit isn't reached, and `start_job report` otherwise); a fix without
    a review still gets one after it (R16).
  - **The review loop:** a review whose `extraction` is `lost`: ask the user, naming it. A review with no findings
    (`clean`, or every finding suppressed): `start_job report`. Otherwise `start_job fix`. After a fix: with
    `questions`, ask the user; with an empty `review` (R16), or a `commit` with the outcome `nothing_to_fix` (a fix
    that sorted nothing `fix` pushes nothing, so its commit is unreviewed work), `start_job review`; otherwise by its
    `outcome`: `ask`: ask the user; `nothing_to_fix` or `wording_only`: `start_job report` (the round's commit is the
    last; no review follows it); `fixed`: `start_job review`.
  - **The caps:** every `start_job` of these rules: unless the task's `max_jobs` or `max_cost_usd`, or the template's
    per-task limit, has been reached (D8, D13); then ask the user what remains, and at shape's or plan's limit, when
    its newest job finished and isn't approved, for that job's approval (`approve_job`), since no new one can start.
  - **Done:** after a `report` that `posted` its note, `complete` with a summary for the MR; one that didn't: ask the
    user.
  - **Failures:** a failed or lost job: ask the user, naming its reason.
  - **Research and ask:** before any rule's `start_job`, when carrying it out needs information nobody in the history
    has, `start_job research`, or, for a question about an earlier job's work, `start_job ask` forking that job; after
    either finished, the rules again for the trigger that led to it, with its `answer` in the notes or the question.

## Not in scope

- `.factory/` (D11; M6), command jobs (contracts D5; M6), the Linear adapter and asking in Linear (M4).
- Other playbooks (a backfill, a QA run): each is a new folder later, with no code change (DESIGN.md "Goal").
- Relaxing the plan approval per repo (DESIGN.md "Guards": once the factory has earned it).

## Open checks

- **O1** Whether the review template's three conditions (D10) hold on Opus 5.5 and the skill at `medium` as they did on
  Haiku at `low`: the scope, the exact name, the findings in the result's text. Can change R16's review tools and R17's
  review steps. Checked in I1. **Answered** (Nov 3 2026, Claude Code 2.1.316 in the image,
  `local_state/factory-design/m3-mr-c/RUNS.md`): the exact name held (every run called the built-in `code-review`); the
  findings came from the result's text in three of six runs and, when the skill's subagent called `StructuredOutput`
  itself, from the transcript through R17's Grep in the other three, never `lost`; the scope didn't hold: round 2 went
  past the round in 2 runs of 2 (the skill's fallback to master, D10, reaches the base commit after the reset), so R17
  step 2's arguments now state the round's scope (D10), after which round 2 kept to its commit in 2 runs of 2. The
  level: the skill takes `medium` from the arguments (its review target starts at `--`), and in all eight reviews on
  Opus 5.5 at the job's effort `medium` (I1's six, I2's two) its subagent ran the recipe it heads "high effort → 8
  inline angles → dedup (no verify) → ≤10 findings"; the spec's Haiku check ran "low effort → 1 diff pass", but with
  the skill at `low`, the session at effort `low` and another model, so the runs don't show what decides the recipe,
  nor what another level would run on Opus. R16 and R17 stay: step 2 passes D11's `medium` as decided, the reviews
  found what I1 and I2 needed at that depth, and another level would be a change of D11.
- **O2** Whether `Skill(shibui-workflow:code-review)` in `disallowed_tools` keeps the plugin's command from a review job
  (the check named the skill exactly, so it didn't show the rule). Can change R16. Checked in I1. **Answered** (Nov 3
  2026): it does; a Haiku job with R16's review tools, told to call the Skill tool with exactly
  `shibui-workflow:code-review`, got "Skill execution blocked by permission rules", and the stream's
  `permission_denials` holds the call. R16 stays.

## Acceptance

Offline, in CI:

- **A1** Every playbook in `playbooks/` loads; each check of R5 refuses a playbook built in a temporary directory,
  naming its file.
- **A2** Rendering (R7, R8): the context's fields; an undefined variable and a sandbox refusal are errors; the notes
  section; `max_budget_usd`; a spec above 1 MiB refused; the `job` playbook's fields from the task's template (R4).
- **A3** Sessions (R9): a first shape `new`, a later one resuming the newest shape's session; implement resuming
  plan's; fix resuming implement's, then the newest fix's; a passed-over missing session; ask forking `source_job`, a
  finished or a failed one.
- **A4** software-change: each template's schema accepts a sample result and refuses one without a required field; R16's
  tools and approvals exactly; the review prompt renders `merge-base` in round 1 and, later, the `head` of the newest
  review a finished fix names as its `review`: R1, F1, R2 gives R2 R1's `head`; R1, F1, R2 `lost`, F2, R3 gives R3 R1's
  `head`; a review after a `lost` one or a failed fix gets the same base again; its "Not findings" from earlier
  `reject`, `leave` and `suppressed` entries; a fix's `review` is empty after implement, after an `ask` round, after a
  `lost` or a `clean` review and after one whose findings were all suppressed, and names the review otherwise, also
  after a failed fix; review, fix and report render their `ref` as the MR's branch, and render with a failed fix and a
  failed review among `jobs`; the fix prompt names the branch; `finished` passes over a failed job; a fix after a
  failed implement takes the task's review; a sample fix result with a finding sorted `ask` and none `fix`, and one
  with `ask` and a `wording` fix, both have the outcome `ask`; the rendered fix prompt states R16's order of the
  outcomes; the rendered implement prompt continues an existing `factory/<8 hex>` branch.
- **A6** `task_template` (R4, R5): the `job` playbook loads without a schema file; a second template, a schema file or a
  `router_fields` in such a playbook is refused; a later job's prompt is the newest reply's text, unrendered (a reply
  holding `{{` stays as it is).
- **A5** The version (R6) changes when a file changes and not otherwise.

Integration runs, in Compose, on the image, recorded at the time with their evidence (M2's lesson):

- **I1** (O1, O2) The review template through the factory, on a test branch of runtime with two planted bugs in two
  commits (as M1's I6): two tasks of the `job` playbook whose job templates are software-change's `review` job as R7 and
  R8 render it, round 1 (no earlier review: the merge-base) and round 2 (an earlier review whose `head` is the first
  commit, and a finished fix whose `review` names it), rendered by a helper of the run (R17's Grep path needs no session
  ID, so the rendered prompt holds for the job's own session). Round 1 reports both bugs, round 2 only the second
  commit's; the findings came from the skill's text or the transcript, as `extraction` says; no
  `shibui-workflow:code-review` in the stream. On Opus 5.5 (about $2).
- **I2** GAM-214's acceptance (D15): `#runtime/software-change` in the TUI with the task "`srt session pull` ends with a
  clear error and its own exit code, not a traceback, when the session isn't in S3 or AWS fails" (M2's follow-up C-3);
  shape with at least one reply, `/go`, the plan approved by `/approve`, implement opens an MR, the review loop runs to
  its stop rule, the report is on the MR. Shown: each decision (action, reason, verdict, cost), each job's template,
  session and cost, the MR naming no Linear issue, no merge or approval by the factory. About $20 to $40.

## Stops

- A playbook or template that would need orchestrator code of its own (principle 7).
- A finding of I1 that breaks D10's mechanism (for example, the findings reaching neither the result text nor the
  transcript): that is a decision for Christian.
- A table or a contract field for one workflow.
