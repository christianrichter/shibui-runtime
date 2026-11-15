# Playbooks

- **Milestone:** M3, Linear GAM-214; M4 (a task's Linear issue in implement's and fix's prompts, D34,
  [linear](linear.md) R41, R43, R44); GAM-247 (the review loop's prose stop and test gaps, D35 to D37); GAM-253
  (build the least that meets the spec, D38 to D41); GAM-264 (the limits per stint, D42); GAM-270 (the repo's MCP
  servers in every job, D43).
- **Status:** its row in [README.md](README.md) ("The specs"); what was built when is in [HISTORY.md](../HISTORY.md).
- **Code:** `playbooks/<name>/` (the playbooks, built into the image), `src/shibui_runtime/factory/playbooks/` (loading,
  checking and rendering them; used by the orchestrator, the API and `srt replay`),
  `src/shibui_runtime/factory/template.py` (a task's job template, which the `job` playbook renders, R4;
  [api](api.md) D3). Who runs them: [orchestrator.md](orchestrator.md) (the router, the guards); what a job is:
  [worker.md](worker.md); the job spec: [contracts.md](contracts.md).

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
  can't change a template's mode or tools (DESIGN.md "Guards") (proposed with this spec; Christian, Nov 3 2026). A
  `resume` may name the triggers it resumes on (`on`); on any other trigger its job gets a new session, which code
  decides from the kind of the decision's trigger, not the router (D18; Christian, Nov 4 2026).
- **D4** A template declares its retry of a lost job: `none`, `fresh` (a new session) or `resume` (the session the
  lost attempt wrote to). A killed container has usually uploaded nothing, so a `resume` retry then fails with
  `session_restore` and goes to the router (proposed with this spec; Christian, Nov 3 2026).
- **D5** A task's phase is its newest job's template's `phase`; its spec is the newest value of the result field a
  template names as `spec_field`, and its first message until there is one (proposed with this spec; Christian, Nov 3
  2026).
- **D6** A template of several steps says not to end the turn before the last one, and its result schema asks what
  each step did: in M2's runs Haiku ended a job of 36 files after the first, and Claude Code's structured-output
  enforcement ended it `success` with a result that couldn't tell a short run from a full one (!67, orchestrator I10)
  (proposed with this spec; Christian, Nov 3 2026).
- **D7** A task carries a playbook, which replaces M2's job template ([api](api.md) D3). The `question` playbook (one
  read-only job on Sonnet 5.5, resumed for replies) replaces the default template ([clients](clients.md) D5), which
  named no model and so ran on Opus. The `job` playbook runs a job template the task carries, as M2 did, so run
  templates and experiments need no image rebuild (Christian, Nov 3 2026). A playbook says so in its front matter
  (`task_template`), so neither the API nor the orchestrator names `job`, and the default playbook is a setting (found
  by the spec check, Nov 3 2026: naming it would be workflow in code, DESIGN.md principle 7).
- **D8** software-change's models: shape, plan, implement, fix and review on Opus 5.5 (effort `high` for shape,
  `xhigh` for plan, implement and fix); research and ask on Sonnet 5.5; the report on Haiku 5.5. A stint (D42,
  [orchestrator](orchestrator.md) R41): at most 40 jobs and $100 (Claude Code's estimate; on the OAuth token it
  measures usage). A job: its template's time limit, at most 3 hours ([api](api.md) D7) (Christian, Nov 3 2026; per
  stint, Nov 13 2026). No template sets a job's own budget, so a job's is what is left of the stint's
  ([orchestrator](orchestrator.md) R37).
- **D9** Christian's two approvals are guards, declared in the playbook's front matter: `plan` needs his approval of
  the newest `shape` job (the spec, `/go`), and `implement` his approval of the newest `plan` job (DESIGN.md "Guards")
  (Christian, Nov 3 2026). An approval is tied to the job it approves ([orchestrator](orchestrator.md) D15), and `fix`,
  which has the same tools as `implement`, needs the plan's approval too, so no job with full tools runs before it
  (found by the spec check, Nov 3 2026).
- **D10** `review` runs Claude Code's built-in `/code-review` and reads its output (Christian, Nov 3 2026). In its own
  clone the job moves git's base to the round's start (`git reset --soft <base>`), so the skill's "current diff" is the
  round's changes; it runs the skill through the Skill tool, takes the findings from the skill's result, and sorts "Not
  findings" into `suppressed`. A check with Haiku on Claude Code 2.1.316
  (`local_state/factory-design/runs/m3/code-review-check/RESULTS.md`) set three conditions: the review job may run any
  Bash command but edits, commits and pushes (the skill's own diff command starts with `(` or `{`, and when it is
  refused the skill reviews whole files, beyond the round); the skill is named exactly (`code-review`: told "the skill
  `code-review`", Haiku ran the plugin's `shibui-workflow:code-review`); and the findings come from the Skill tool's
  result text, with the subagent's transcript as the fallback ([worker](worker.md) I6b: the skill called
  `StructuredOutput` itself). A review that finds them in neither, without the skill saying it found nothing, says so
  (`extraction` `lost`), and the loop asks Christian instead of ending as clean (found by the spec check, Nov 3 2026). A
  fourth condition, found in I1 on Opus 5.5: the skill's arguments state the round's scope (the staged diff; earlier
  commits for context only), since the job's clone has no upstream, so the skill falls back to a base of its own,
  master, the base commit's parent, and its range then holds the base commit too (Christian, Nov 3 2026). The plugin
  left the image on Nov 6 2026 ([worker](worker.md) D26; D33); the skill's exact name stays a condition. Since D37
  the job's Bash also edits: it applies the mutations of step 4 and undoes each, its only edits, so a deny rule for
  edits through Bash would disable that step.
- **D11** A target repo's `.factory/` (DESIGN.md "Playbooks") is not in M3: software-change holds the defaults (the
  skill's level by round (D31), 5 review rounds, the checks the repo's CLAUDE.md names); `.factory/` comes with gamble's
  in M6 (GAM-202 point 6) (Christian, Nov 3 2026).
- **D12** software-change ends with a `report` job on Haiku that posts one note on the MR, then `complete`. Nothing goes
  to Linear before M4 (proposed with this spec; Christian, Nov 3 2026).
- **D13** software-change's jobs per template: review 5, fix 5, plan 3, implement 2, shape 20, research 5, ask 5,
  report 2; 40 in all; each per stint since D42. A `fix` result names the round's outcome (`nothing_to_fix`,
  `prose_only`, `fixed`, `ask`; `wording_only` until D36), from which the playbook's prose takes the stop rule; the 5
  reviews are a guard (proposed with this spec; Christian, Nov 3 2026).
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
- **D18** plan resumes its own session when a reply starts it (Christian, Nov 4 2026; found in I2, where plan 2 started
  over in a new session after a one-line "yes" and read the repo again, while resumed jobs cost little).
  - A template's `resume` may name the triggers it resumes on, `on` (R3); on any other trigger, or none, its job gets a
    new session. Without `on`, a resume resumes on every trigger: shape, implement, fix, question's `answer` and job's
    `job`. plan's is `{resume: [plan], on: [reply]}`.
  - A plan job the router starts because of a reply resumes the session of the newest plan job that reported one. A
    reply is a message of kind `reply` (`srt reply`, or plain text in the TUI), never `/approve` or `/reject`: an
    answer to plan's questions, a reply to the approval's question that asks for changes, or a reply to the router's
    question about a failed plan job.
  - Every other start of plan gets a new session: the first plan (after the shape's approval, or after a reply while
    no plan job has reported a session), a rejection of a plan, a decision after a job's result (a `research` a reply
    led to included) or after a loss, and [orchestrator](orchestrator.md) R29's `fresh` retry of a lost plan.
  - The router still can't choose a session mode (D3, DESIGN.md "Guards"): code decides from the kind of the
    decision's trigger, a generic fact (R9's mapping), and no code names a playbook or a template (DESIGN.md
    principle 7).
  - The chain: a resumed job writes to the session it resumes, so after a second reply plan 3 resumes plan 2's
    session, which holds plan 1. After a rejection the next plan starts a new session, and later replies resume that
    one. implement resumes the newest plan's session. Accepted, with no rule of its own: when every plan job
    after a rejected plan failed without reporting a session (a setup failure, or lost twice), a reply resumes the
    rejected plan's session, the newest plan that reported one.
  - The resumed prompt (R17) opens with Christian's newest reply and asks for the whole plan again, not a diff, since
    the approval's question shows `summary`; when the job whose session it resumes failed, it says so and asks it to
    finish the plan. It ends with the spec and the plan being revised, for a session that doesn't hold them: a lost
    resumed plan's retry (`fresh`, unchanged) runs that rendered prompt in a new session.
  - PyYAML reads YAML 1.1, in which an unquoted `on` is the boolean `true`, so `{resume: [plan], on: [reply]}` would
    load with the key `True` and be refused. The front matter is read with YAML 1.2's booleans only, `true` and
    `false`, so `on`, `off`, `yes` and `no` stay strings (found by the planning session, Nov 4 2026).
- **D19** implement and fix don't wait for the branch's pipeline, and the report reads it once (Christian, Nov 4
  2026; found in task 80ce1032, !74, where fix 1's own wait never matched its poll's output and ran until Claude Code's
  10-minute Bash limit).
  - After the push, implement and fix don't wait for or poll the branch's pipeline, whatever the repo's CLAUDE.md says
    about a green pipeline before a merge. They run the checks the repo's CLAUDE.md names (for runtime `make check`,
    the CI `test` job's command).
  - The report reads the pipeline of the MR's head, the `head` of the newest finished implement or fix, once:
    `glab ci get --branch factory/<8 hex> --output json` (glab 1.128.0 is in the image; the command only reads, and
    its JSON has the pipeline's `id`, `status` and `sha`), with no second call and no wait. It states it in its
    result's `pipeline` and in the note's `Pipeline:` line (R16, R17). For a branch without a pipeline glab exits 1
    with "no pipeline found for branch …" (checked in the image while implementing), which counts as `none`.
  - Without a finished implement or fix there is no head: the report runs no command, `pipeline` is `none`, and the
    note says that no implement or fix reported a head.
  - The router's rules don't read the pipeline: the task completes after a posted note, whatever the pipeline's
    status, and Christian sees the pipeline on the MR before he merges. Neither `playbook.md` nor the router's frame
    names it.
- **D20** Three prompt lines (Christian, Nov 4 2026; found in task 80ce1032's streams, !74). The tools stay as R16 has
  them, but for report's `Bash(glab ci get *)` (D19).
  - implement and fix stop every background command they started before returning the result (`TaskStop`, or
    `kill`): a background command's notice starts another turn after the result, the worker kills that turn, and the
    next resume's total leaves that run out, so that resume is undercounted ([orchestrator](orchestrator.md) D30).
  - implement and fix read the MR with `glab mr view` and change its title and description with `glab mr update`,
    never `glab api`: R16's `Bash(*glab api*merge*)` refuses every `glab api` call on an MR's URL, which holds
    `merge_requests`.
  - shape and plan read files with Read, Grep and Glob, which need no permission, and run Bash only for `git log`,
    `git show`, `git diff` and `ls`, in their checkout (no `git -C`). The line stands in the part of the prompt the
    new and the resumed render share. D24 adds `grep`, `head`, `tail` and `wc`, and what makes a call refused.
- **D21** implement's and fix's `checks` show the state of the pushed head (Christian, Nov 4 2026, on !75 before its
  review). They list only the checks the repo's CLAUDE.md names (for runtime `make check`), each run once after the
  final commit; earlier runs while the job worked, and other commands (probes such as `glab ci get`, single test
  files), don't go in. A final run that fails means the work isn't done: the job fixes it and runs it again, or stops
  and asks in `questions`, the MR a draft. Found in tasks 80ce1032 and 9605a937 (!74, !75): with every run recorded,
  failing ones among them, R18's implement rule (a check whose `exit_code` isn't 0) gave the same data two different
  decisions. The rule stands: with `checks` holding only the final runs, a failing one means the head fails.
  - The final run comes after the commit and before the push, in the step that commits (implement's 4, fix's 3); the
    earlier step's runs are the job's own: a prompt that asked for the run in the step before the commit had it
    recorded for a tree that wasn't yet the commit (found in !75's review).
  - fix keeps one commit per round, so a failing final run is fixed in that commit before the push: `git commit
    --amend` on the round's own, unpushed commit, and a new commit when the round had nothing to commit, since its
    head is then an earlier round's pushed commit, whose amend couldn't be pushed without force. The router's rules
    after a fix read its `questions`, not its `checks` (R18), so a fix that stops on a failing final check pushes its
    commit, then marks the MR a draft (`glab mr update --draft`), and names it in `questions`; a round without a
    commit pushes nothing, checks the branch's head, and marks the draft at once. A job that stops pushes once, then
    makes the MR a draft and names the failing check in `questions`: implement opens the MR as one (step 5), or, when
    it continues a branch whose MR exists (step 1), marks it one with `glab mr update --draft`, as fix does (found in
    !75's review).
  - Each implement and each fix round runs the checks once more on its final commit, even when its last working run
    saw the same tree: the rule as Christian decided it (found in !75's review). Recording that last working run
    when nothing changed since is a follow-up for him.
  - implement's draft and ready commands stand in one step, its MR step (5), which steps 4 and 6 point to, so "mark it
    a draft" stands once. An MR is marked ready (`glab mr update --ready`) when the work is done, the final checks
    passing and `questions` empty: implement's existing MR in its step 5, fix's in its step 4. A fix that asks for
    another reason with passing checks leaves the MR as it was (Christian, Nov 4 2026, in !75's review).
- **D22** A fix round fixes only what breaks something written down (Christian, Nov 4 2026). It reproduces every finding
  first, then sorts it: `fix` when it holds and breaks the task's spec or decisions, a requirement, decision or
  acceptance item of the repo's specs, the repo's CLAUDE.md, a check, what the MR's own change says it does, the
  workspace file's rule *Build the least that meets the spec* (code that does something the spec doesn't ask for,
  D41), or a text that disagrees with the code or the record, with the reproduction and the change as its evidence;
  `leave` when it holds but breaks nothing written down (an edge case on a path no requirement names, a refactor, a
  cleanup, a text that could read better, a test that could be stronger); a `wording` finding is `fix` only where the
  text is false or contradicts the spec. `reject` and `ask` as R17 has them; D13's stop rule and caps stay. Found in
  tasks 80ce1032 and 9605a937 (!74, !75): with `fix` meaning "it holds", neither review loop ended before its caps,
  since fixing true but minor points added code or prose the next round found new points in, and each review of the
  same code samples different edge cases. D36 makes a `precision` finding that holds `fix`, D37 adds the sort of a
  surviving mutation, and D41 the workspace file's rule and the sort of over-building.
- **D23** The front matter's approvals decide when the router asks for one (Christian, Nov 4 2026). R18's rules 2, 3
  and 7 ask for a shape's or a plan's approval only when an approval rule of the front matter names that template as
  its `after`; without one, rule 2 starts the plan, rule 3 the implement, and rule 7 asks what remains. A variant
  playbook, or later a repo's `.factory/` (D11), drops an approval with one front-matter line and no prose of its own;
  guard 2 refuses an `approve_job` of a template no rule names, and guard 4 still holds the rules that stand
  ([orchestrator](orchestrator.md) R33). software-change keeps its three approvals (R15); relaxing its plan approval is
  Christian's call. No code names a playbook or a template (DESIGN.md principle 7); the condition is prose the router
  reads against the input's `playbook.approvals`. The templates' prompts still say that Christian approved
  (implement's first line, for example), so a variant that drops an approval rewords those prompts itself.
- **D24** shape and plan run read-only `grep`, `head`, `tail` and `wc` in Bash too, and their prompts say plainly what
  makes a Bash call refused (Christian, Nov 4 2026; found in task f05e585f, !77, where plan's compound commands were
  refused, each refusal a turn on Opus at `xhigh`). The tools line names the eight commands, in the checkout (no
  `git -C`): one command per Bash call, or a pipe of allowed commands; a `;`, `&&`, a loop, a `cd` or a variable
  assignment makes the whole call refused; to search many patterns, the Grep tool once per pattern. research keeps
  R16's read-only tools plus web, and ask keeps none. D28 adds `git grep`, and names Read, Grep and Glob in
  `allowed_tools`.
- **D25** implement and fix keep scratch files under `local_state/` in the clone, never under `/tmp` (Christian, Nov 4
  2026; found in task f05e585f, !77). Their permission mode, `acceptEdits`, covers only the clone, so their Read and
  Write outside it are refused. Bash can write to `/tmp`, but Read and Write then can't reach what it wrote. Every
  target repo's `.gitignore` ignores `local_state` (a workspace rule), so the files are never committed (checked on
  each master, Nov 5 2026: runtime line 14, gamble line 19, gamble2sql line 25, shibuihq line 30; Nov 13 2026:
  gamble-infra line 6, shibui-workflow line 3, steve-screener line 9, caddy-jsonrpc-matcher line 3). The worker creates
  `local_state/` in every clone ([worker](worker.md) R9, D24; Nov 5 2026): in task 85a45370, implement 59ad1850's
  `make check > local_state/make-check-final.log 2>&1` failed with "no such file or directory" until it ran `mkdir -p
  local_state`. implement's and fix's scratch line says the worker creates it. implement's list of the host's rules
  that don't apply leaves out `local_state/`, so the two lines don't contradict each other.
- **D26** A reply that only asks a question is answered, and the gate kept (Christian, Nov 4 2026; found in task
  4fa35e2b, !78, where the router answered such a question from the plan's `summary` and named the plan again as
  `approve_job` on its own judgment, while rule 3 said `start_job plan`). A rule read two ways gives the same data two
  decisions, as rule 4 did before D21.
  - A paragraph of `playbook.md` after the one about a reply that asks to end the task, before rule 2: a message of
    kind `reply` that only asks a question and asks for no change (about a job's result, the spec, the plan, a finding
    or the router's own question). A rejection's or an approval's text, a reply that asks for a change or mixes a
    question with a change, and an answer to a job's questions that also asks something follow the rules as before
    (for a plan, `start_job plan`, which resumes its session, D18).
  - When the input holds the answer: `ask_user`, the answer taken only from the input and saying where it comes from.
    When it doesn't: `start_job ask`, with the question as `params.question` and as `source_job` the job the question
    is about (for the spec the newest finished `shape`, for the router's question about a failed job that job,
    otherwise the job the question names, or the newest job), one that ended and reported a session (guard 2); without
    one, or at ask's or the stint's limits (rule 7, D42), `ask_user` saying so. After that `ask` job: `ask_user` with
    its `answer`, never a second `ask` for the same question, or naming its failure, so applying the rules again after
    it (the introduction) can't loop.
  - Every `ask_user` of the paragraph names the job the task's newest `question` message names (`approves_job_id`) as
    `approve_job`, and none when it names none, so `/approve` and `/reject` still answer the open approval
    ([orchestrator](orchestrator.md) R9). Guard 2 accepts it: the job is still the newest finished job of its
    template, also after an `ask` job in between ([orchestrator](orchestrator.md) R33). Rules 2, 3 and 5 point back to
    the paragraph, as rule 5 does for a reply asking to end the task.
  - It is prose only: neither the router's frame, the guards nor the orchestrator has code for it.
- **D27** shape and plan run without the GitLab and GitHub tokens, `credentials: false`, as review does (Christian, Nov
  4 2026). D24's `grep`, `head`, `tail` and `wc` let them print files outside the clone, the global git config where
  the tokens sit among them ([worker](worker.md) R4), and they need no token: they neither push nor open an MR (the
  risk found by !78's plan).
  - In the worker, [worker](worker.md) R32 makes a full clone with the token, removes the token from the
    global git config, then runs `make init` and Claude Code without `GITLAB_TOKEN` and `GITHUB_TOKEN`. Since Nov 14
    2026 (GAM-273) the global git config holds no token ([worker](worker.md) R4, D32): git reads the tokens from the
    environment, which these jobs lack, and R32 removes nothing but checks the config for a token before `make init`.
    A full clone costs a few seconds ([worker](worker.md) D9, R9). runtime's `make init` needs no token (`uv sync`, no
    git sources in `pyproject.toml`); the other target repos' first shape job shows theirs.
  - Their new prompts' intro sentence says the checkout has no GitLab or GitHub credentials, as review's does; the
    resumed prompts don't repeat it, since their session saw the intro.
  - implement, fix and report keep their tokens: implement creates the branch, commits, pushes and opens the MR
    (`glab mr create`); fix pushes each round's commit and updates the MR (`glab mr update`); report posts its note
    (`glab mr note create`) and reads the pipeline (`glab ci get`). Their front matter sets no `credentials`, which
    defaults to `true` (contracts' `ToolPolicy`). research and ask keep their tools and credentials.
- **D28** shape's and plan's `allowed_tools` name `Read`, `Grep` and `Glob`, and `Bash(git grep *)` (Christian, Nov 5
  2026; found in task 85a45370, the first task outside runtime: gamble2sql's "Remove the k8s deployment", on the image
  of Nov 4 from 302bc87, Claude Code 2.1.316). Their prompts promised Grep and Glob, but the jobs didn't have them.
  - The evidence: the init event's `tools` of both shape jobs (40d1a756, 0c04fba4), both plan jobs (172e4f11,
    a978cd19) and implement 59ad1850 list `Read` but neither `Grep` nor `Glob`; review a3d6f4a8, whose `allowed_tools`
    are `[Bash, Read, Grep, Glob, Skill, Task, Agent]`, lists both and called Grep (R17's path, extraction
    `transcript`). Plan 172e4f11 got "Error: No such tool available: Grep. Grep is not available in this session —
    search file contents with `grep` via the Bash tool instead." The shape and plan jobs of the cancelled task
    6ecaa5a0 showed the same, and so did the shape job of the task that wrote this decision (Nov 5 2026). Inferred:
    Claude Code 2.1.316 offers Read without its being named, but Grep and Glob only when `--allowedTools` names them.
  - plan 172e4f11's `git grep` was refused, and it fell back to `grep -r` for the task's proof that nothing was left.
  - The list, the same in both templates: `Read`, `Grep`, `Glob`, `Bash(git log *)`, `Bash(git show *)`, `Bash(git
    diff *)`, `Bash(git grep *)`, `Bash(ls *)`, `Bash(grep *)`, `Bash(head *)`, `Bash(tail *)`, `Bash(wc *)` (R16's
    read-only plus). The prompts' "Read files with Read, Grep and Glob, which need no permission" and "use the Grep
    tool once per pattern" stay, and are now true; their list of Bash commands names `git grep` too, still in the
    checkout (no `git -C`) (R17).
  - No other template's tools change. review allows Grep and Glob already, and ask disallows them; implement, fix,
    report, research and `question`'s `answer` don't promise them. research, which has R16's read-only tools, has Read
    and neither Grep nor Glob, as it had in fact.
  - Read, Grep and Glob, once allowed, can read outside the checkout in the `default` permission mode, and `git grep
    --no-index` can as `grep` can: no worse than D24's `grep` and `head`.
  - But `git grep -O<cmd>` (`--open-files-in-pager=<cmd>`) runs `<cmd>`, with the matching files as its arguments, so
    `Bash(git grep *)` lets shape and plan run any program, writes included, which nothing they could run before did
    (found in !81's review, Nov 5 2026: with git 2.43.0, `git grep -O'touch <file>'` created the file, and a bundled
    `-nO<cmd>` and an abbreviated `--open=<cmd>` ran their commands too, so a deny list naming `-O` and
    `--open-files-in-pager` wouldn't hold). Christian kept `Bash(git grep *)` as it is, with no deny entry (Nov 5
    2026): shape and plan run without tokens (D27), but can read, and with `git grep -O` use, what
    [worker](worker.md) D18 says a job's commands can read (the worker's own `/proc/<pid>/environ`).
- **D29** shape's and plan's prompts name the MR's branch, `factory/{{ task.short }}` (D14), fixed by the factory
  (Christian, Nov 5 2026; found in task 85a45370, where plan 172e4f11's first step created `remove-k8s-deployment`
  and Christian's reply corrected it to `factory/85a45370`). implement names the branch, and review, fix and report
  clone it, but shape.md and plan.md never mentioned one, and implement resumes plan's session, so it would see both
  names.
  - The paragraph, the same in both: "The MR's branch is `factory/{{ task.short }}`, fixed by the factory; implement
    creates it. A spec or a plan names no other branch, and a plan's steps create none." It stands in the part the
    new and the resumed renders share (R17): in shape.md after the new/resumed split, before "Work through these
    steps"; in plan.md under "## The steps".
  - The intros' "(worktrees, `local_state/`) don't apply here" stays: shape and plan write nothing.
  - Nothing outside the prompts changes: no guard, no MR-guard check, no router prose. A check of the branch implement
    or fix reports was left out (Christian, Nov 5 2026): it would name a result field and software-change's branch
    convention in `router/guards.py`, against DESIGN.md principle 7; a wrong branch already fails loudly at review's
    clone, before Claude starts; and the prompts now remove the cause.
- **D30** report writes its note to a file in `local_state/` and posts it from stdin (Christian, Nov 5 2026; found in
  task b676f939, !81, merged as 2b1679a, whose note never reached the MR). The note stood inside the Bash command (as
  `--message` with a heredoc), and to match a command against `Bash(glab mr note *)` Claude Code parses it first and
  refuses a command it can't parse.
  - The evidence: both of b676f939's report jobs, 683260f6 and bd27b335, with notes of 10,208 and 10,293 characters,
    were refused with "Parser aborted (timeout, resource limit, or over-length)", which used up report's limit of 2
    (D13). The earlier tasks' notes, of 1,204, 2,173 and 4,080 characters, were posted.
  - Christian's probes, with Haiku 5.5 on the image from 2b1679a (Claude Code 2.1.316):

    | Probe | Outcome |
    |---|---|
    | the note inside the command, 6,245 characters | ran |
    | the note inside the command, 10,010 characters | refused: the parser aborted |
    | the same with and without backticks in the note | no difference |
    | `--message "$(cat <file>)"` | refused, whatever is allowed |
    | `glab mr note create <MR> < <file>` | passed |
    | the Write tool without an `Edit(...)` rule | refused ("you haven't granted it yet") |

    Their four conclusions: length alone aborts the parser; `--message "$(cat file)"` is refused whatever is allowed;
    a redirect from a file passes; the Write tool needs an `Edit(...)` rule.
  - glab 1.128.0 (D19) reads the note's body from stdin when `--message` is absent (`glab mr note create 123 <
    plan.md`, the help's example; checked with `glab mr note create --help` in the image while implementing, where
    the editor opens only for a command without the redirect). `local_state/` exists in every clone since 2b1679a
    ([worker](worker.md) R9, D24) and is never committed (D25).
  - The decision: report writes the note with the Write tool to `local_state/factory-note.md` in the clone, as one file
    holding the note and nothing else (from its `## The factory's report` line to its end; with a head, the token
    `FACTORY_PIPELINE` replaced first, D19), then posts it with exactly `glab mr note create factory/{{ task.short }} <
    local_state/factory-note.md`, nothing added. `posted` is whether that command succeeded, and `note` the text
    posted, or the note and the command's error. One sentence of the prompt says why: Claude Code refuses a Bash
    command it can't parse, and a note inside the command fails that check once it is long. The rendered prompt names
    neither `--message` nor the heredoc's delimiter, not even to forbid them. Without a head, "run no other command"
    stays: the Write call is a tool call, not a command.
  - The tools (R16): Read, `Edit(local_state/**)`, `Bash(glab mr note *)` and `Bash(glab ci get *)` allowed, in this
    order, and NotebookEdit disallowed. Edit and Write left the deny list: a deny rule wins over an allow rule, so a
    bare `Edit` or `Write` there could refuse the Write call that `Edit(local_state/**)` allows. A write anywhere else
    matches no allow rule, and in a headless job an unmatched call is refused (the probe above). `permission_mode`
    stays `default`, without `acceptEdits`, and `credentials` stays true (D27).
  - Unchanged: the note's text and rendering, step 1's `glab ci get` (D19), report's result schema and
    `router_fields`, and the other templates: implement's and fix's `glab mr create` and `glab mr update` with long
    inline text allow `Bash` as a whole. The note is neither shortened nor split, and b676f939's missing note isn't
    posted again. Shown once an image is built from this change: the next software-change task's report runs `glab mr
    note create factory/<8 hex> < local_state/factory-note.md` (its `stream.jsonl`), and `posted` is true.
- **D31** review's step 2 passes the built-in `code-review` skill the level `high` for a round over the whole MR and
  `medium` for a round over fix commits, chosen from the same base as the round's diff (R17); the job's own effort in
  the template's front matter (R16) is `high` in every round; D11 had `medium` for both (Christian, Nov 6 2026).
  Everything else about the review stays: its rounds (D13), its limits, model, tools and result schema (R16), fix's rule
  (D22), and what a round reviews, round 1 the whole MR and a later round the changes since the previous reviewed round
  (whole-diff rounds rarely come back clean, so every task would run to review's limit); never `max` or `ultra`
  (DESIGN.md "Job kinds").
  - At `medium`, up to Nov 6 2026: 23 finished review jobs, on average 1.6 minutes, $0.85 and 2.0 code findings a round.
    Together they cost $19.63 of about $198 of software-change job costs, the cheapest step of the loop after `report`.
  - At `high`, on MR !83 (worker isolation; an interactive session, not a factory run): 5 rounds, 15 to 22 minutes and
    240,000 to 310,000 tokens each, 11 to 14 findings a round. Round 1 found that a job could get a forged task status
    past the broker's permissions, which every test passed.
  - The limits: it is one MR and a security change; those rounds reviewed the whole diff, not the fix commits; and there
    is no dollar figure for a `high` round yet. If most of the new findings get rejected or left over the next tasks,
    the setting goes back to `medium`.
  - Why not `high` in every round (Christian, Nov 6 2026): a later round reviews only fix commits, and round 1 is the
    only look at the whole MR, so depth pays there. Task 8cdae01e's review reported that the skill's `high` recipe aims
    for at least 5 findings and also surfaces unverified candidates, which fits !83's rounds, each with 11 to 14
    findings. At `high`, even a small fix commit could draw findings, and tasks would run to the limit of 5 rounds.
    `medium` lets the loop end.
- **D32** software-change works on GitHub repos as it does on GitLab repos (Christian, Nov 6 2026: in the end the
  factory works with both). implement, fix and report named only `glab`, so a task on shibuihq, the one target repo on
  github.com, ran shape, plan and implement, pushed its branch, and failed at the MR step. Christian approved the
  decisions below, proposed in the shaping sessions, the schema's two descriptions and the two test edits, on Nov 6
  2026. D32 extends D19 to D30 to GitHub; they stay as written.
  - `task.forge` (R7) is `github` or `gitlab`, from the host of the repo's URL in the worker's `REPO_URLS`
    (`github.com`, `gitlab.com`; `forge()` in `worker/repo.py`). An unknown repo or host raises, and never defaults to
    GitLab; a render for it is a `RenderError` naming the repo, the decision's verdict. There is no setting, no
    `.factory/`, no task field and nothing in the contracts: a new repo needs only its table in `repos.toml`.
  - implement, fix and report hold each forge's commands in `{% if task.forge == 'github' %}` branches inside their
    steps. The GitLab text stands in the `else` branches, so a task on a GitLab repo gets the prompts it got before,
    byte for byte. Shown by rendering the three templates for runtime on every path the tests render (implement new
    and resumed; fix with a review and without one, resumed and not; report with a head and without one), with fixed
    IDs and clock, once with master's code and playbooks and once with this change's: the diff is empty.
  - The words stay: `mr_url`, `mr_title`, `mr_description`, `mr_fields`, `playbook.md`'s prose, the router's frame and
    "the MR" in the prompts. On GitHub, one sentence of implement's and fix's intro says that "the MR" is the pull
    request of the branch. Results keep their fields, types and `required`.
  - Not through shibui-workflow's `submit` skill: it only creates the MR, targets the default branch rather than the
    task's ref, and prefixes commits with `auto:`. The prompts go on saying that the skill doesn't apply.
  - The commands: on GitHub each takes the place of the GitLab one, in the same step (B is `factory/{{ task.short }}`,
    R the task's ref).

    | GitLab | GitHub |
    |---|---|
    | `glab mr create --source-branch B --target-branch R` | `gh pr create --head B --base R --title <t> --body-file local_state/factory-pr.md` |
    | `glab mr create --draft …` | `gh pr create --draft …` |
    | `glab mr list --source-branch B` | `gh pr list --head B --json url,title,isDraft` |
    | `glab mr update B --draft` | `gh pr ready B --undo` |
    | `--ready` in `glab mr update` | `gh pr ready B`, after `gh pr edit`, only when `isDraft` is true |
    | `glab mr update` (title, description) | `gh pr edit B --title <t> --body-file local_state/factory-pr.md` |
    | `glab mr view B` | `gh pr view B` (with `--json url,title,body,isDraft` where the job needs fields) |
    | `glab mr note create B < local_state/factory-note.md` | `gh pr comment B --body-file local_state/factory-note.md` |
    | never `glab api` on the MR | never `gh api`: the job's deny list refuses it |

    The PR's description is written with the Write tool to `local_state/factory-pr.md` and passed with `--body-file`,
    as report's note is (D30): a long text inside a command fails Claude Code's parser. The probe example of
    implement's step 4 and fix's step 3 (D21) is `gh pr checks`. implement's and fix's deny lists already named `gh pr
    merge`, `gh pr review` and `gh api`, and don't change.
  - Drafts: the organisation is on GitHub's free plan and shibuihq is private, so GitHub may refuse a draft; none of
    its 139 PRs was ever one. When `gh pr create --draft` is refused, the job opens a normal PR whose title starts with
    `Draft: `; when `gh pr ready B --undo` is refused, it keeps the PR and makes its title start with `Draft: ` (`gh pr
    edit B --title`). Only marking the MR ready removes that prefix: until then the `gh pr edit` that keeps the title
    current keeps a `Draft: ` prefix the title has, the job's own or an earlier job's. implement's step 5 takes an
    earlier job's title from the `gh pr list` it runs to find the MR (`gh pr view` exits 1 on a branch without one, as
    a first implement's is); fix's step 4, after step 3 set it, reads the title first with `gh pr view B --json
    title,isDraft` (found in !86's reviews 95a37055, d1221bdb and 07210696). Marking it ready removes the prefix in that
    `gh pr edit`, then runs `gh pr ready B` only when `gh pr view B --json isDraft` says it is a draft. Which of the
    two happened goes into implement's `handoff` or fix's `questions`, and `mr_title` is the title as the PR holds it,
    the prefix included. D21's placement holds: implement's draft and ready commands only in its step 5, fix's draft
    only in step 3 and its ready only in step 4.
  - report on GitHub reads once, with no second call and no wait, `gh pr view factory/{{ task.short }} --json
    headRefOid,statusCheckRollup`: `gh pr checks` exits 1 on a PR with no checks, `gh pr view` exits 0 with an empty
    `statusCheckRollup`. Then the first case that fits: `headRefOid` is the head and `statusCheckRollup` is empty, or
    `headRefOid` is another commit: `pipeline` `none`, the text `none for commit <12 hex>`; `headRefOid` is the head,
    with checks: `failure` when any check failed, `success` when all passed, otherwise `pending`, the text `<pipeline>,
    commit <12 hex>`; any other error: the error, the text `not read: <the error's first line>`. An entry with a
    `conclusion` (a check run) passed on `SUCCESS`, `NEUTRAL` or `SKIPPED`, and failed on `FAILURE`, `TIMED_OUT`,
    `CANCELLED`, `ACTION_REQUIRED` or `STARTUP_FAILURE`; an entry with a `state` (a status context) passed on
    `SUCCESS`, and failed on `FAILURE` or `ERROR`; anything else, a check run without a conclusion yet included, is
    pending. It posts the note with exactly `gh pr comment factory/{{ task.short }} --body-file
    local_state/factory-note.md`, in a flush-left block, nothing added. The note's text, its `Pipeline:` line and the
    token `FACTORY_PIPELINE` included, is the same for both forges.
  - report's tools (R16): front matter isn't rendered per task, so `allowed_tools` holds both forges' commands. This
    changes the GitLab job's tool policy, not its prompt. report's result schema changes only the descriptions of
    `posted` and `pipeline`, which name neither `glab` nor `gh`; implement's and fix's schemas don't change.
  - Checked by hand on Nov 6 2026, in the image `shibui-runtime` with the job's `GITHUB_TOKEN` (a job can't check
    them): gh 2.103.3 and glab 1.128.0 are in the image; the token is a classic PAT with the scopes `notifications`,
    `read:org` and `repo`, admin on `Shibui-Finance/shibuihq`, and may open PRs (a POST with a head that doesn't exist
    answers 422 `head invalid`, not 403); shibuihq's default branch is `master`, not protected, and it has no GitHub
    Actions workflows, so its report says `Pipeline: none` for now; glab on a GitHub remote exits 1. The flags of the
    table exist in gh 2.103.3 (also checked with `--help` while implementing).
  - Not in scope: branch protection, CI or any setting on shibuihq (the token can merge; as on GitLab, deny lists are
    best effort, [orchestrator](orchestrator.md) D16); a `--repo` flag or `gh repo set-default`, a follow-up only if
    the run below shows that gh can't find the repo from `origin`; a forge other than these two.
  - Shown by hand after the merge, once an image is built: one small software-change task on shibuihq opens its PR,
    shows what GitHub does with a draft, posts report's comment with `Pipeline: none`, and gh finds the repo from
    `origin` after git's `insteadOf` rewrite.
- **D33** review's guard against the plugin's command goes with the plugin, which left the image ([worker](worker.md)
  D26) (Christian, Nov 6 2026): `Skill(shibui-workflow:code-review)` left review's `disallowed_tools` (R16), and the
  sentence "Never use `shibui-workflow:code-review`: that is a different command." left step 2 of its prompt (R17). The
  skill is still named exactly `code-review` (D10), and the review's other tools, its limits and the rest of its prompt
  stay as they were.
- **D34** A task's Linear issue reaches implement's and fix's prompts ([linear](linear.md) D7, D13, R41, R43, R44;
  Christian, Nov 6 2026), so that the MR names the issue and Christian's merge closes it, while the MR guard takes it
  as the task's own ([orchestrator](orchestrator.md) R36).
  - R7's `task` gains `linear_issue`, none without one, so a template tests it under `StrictUndefined`.
  - implement's step 5 and fix's step 4, in both the `gh` and the `glab` branch (D32): with an issue, the MR's title
    and description name no Linear issue but the task's, the branch and the commits none, and the description ends
    with the line `Closes <the issue>`; fix's keeps that line when `glab mr update` or `gh pr edit` keeps the MR
    current. GitLab has always closed the issues an MR names on its merge; on GitHub the line was shown to do it on
    Nov 6 2026 ([linear](linear.md) R43). No guard requires the line: a job that forgets it costs a click.
  - Without an issue the sentence stands as before, in the `else` branch of `{% if task.linear_issue %}`, its
    whitespace control set so that the prompt is the same, byte for byte. The closing line "never change a Linear
    issue" stays, and no playbook file holds a literal issue ID: an example belongs in the tests.
  - software-change's rule 1 says "a Linear issue other than the task's own" ([linear](linear.md) R44); nothing else of
    its prose changes.
  - Tested on both forges (Christian, Nov 6 2026): `tests/factory_prompts.py` renders, with fixed IDs and times and
    for runtime (GitLab) and shibuihq (GitHub), every template that renders a prompt (software-change's on the paths a
    task takes; question, test-flow and test-guards; not `job`, which runs its task's template unrendered). With an
    issue, implement new and resumed, and fix with a review and without one, resumed and not, hold the line's
    instruction once, in their MR step, name no other issue, and change nothing outside that step; every other
    template renders as without one. Without an issue, every case was rendered for both repos once with master's code
    and playbooks and once with this change's: the diff is empty (shown in !89's description, as for D32). Christian
    chose this one render over golden files checked in CI (Nov 6 2026), so CI doesn't check it.
- **D35** A finding's kind is one of five, each defined in review's prompt (proposed with GAM-247's spec; Christian,
  Nov 10 2026). Found in task 1da9f90d (M5's first MR, $41.28): its last two review rounds were about how one spec
  decision words the token header's parsing, findings about spec text, which the review sorted `docs` whether they were
  contradictions or matters of precision. `wording_only` (D13) counted only `wording`, so the loop didn't end, and
  review's limit of 5 ended it with the last fix's commit unreviewed.
  - The kind is `code`, `test`, `docs`, `precision` or `wording`, in this order, in review's `findings` and in fix's
    `dispositions`; `counts` requires all five. `precision` is a kind, not a field on `docs`: the enum stays flat;
    `counts` shows precision per round, for the router, the report and Linear; fix copies it as it copies `kind`; and
    no conditional schema (`if kind == docs then required …`) is needed, which Claude Code's `--json-schema` might not
    enforce.
  - `docs` keeps its name, narrowed: a text (a spec, CLAUDE.md, a README, a docstring, a comment, the MR's
    description) that disagrees with the code or the record, or states something false.
  - review's sort (step 5; step 6 since D41) defines each kind in one line, where it only listed them: `code`, the
    code does something wrong, or something the spec doesn't ask for; `test`, a test is missing or wrong, or a change
    to the code would pass every test (D37); `docs`, as above; `precision`, a text that is true but could be said more
    exactly; `wording`, how a text reads (a typo, grammar, phrasing), its meaning unchanged.
  - fix keeps the review's kind. The one exception: when its reproduction shows that a `precision` or `wording` finding
    is a contradiction, it raises the kind to `docs` and says so in `evidence`. It never lowers a kind, so a
    relabelling can't end the loop (D36).
- **D36** A round whose fixed findings are all `wording` or `precision` ends after its fix, with the report: the
  outcome `wording_only` becomes `prose_only` (the rule Christian's, Nov 10 2026; the rename and the rest proposed with
  GAM-247's spec; Christian, Nov 10 2026).
  - fix's outcomes, the first that fits: `ask` (a finding sorted `ask`), `nothing_to_fix` (no finding sorted `fix`),
    `prose_only` (every finding sorted `fix` is `wording` or `precision`), `fixed` (otherwise). A fix without a review
    stays `fixed` with a commit and `nothing_to_fix` otherwise.
  - Rule 6 (R18): after a fix, `nothing_to_fix` or `prose_only` leads to `start_job report` (the round's commit is the
    last; no review follows it), and `fixed` to `start_job review`. Code, test and contradiction (`docs`) fixes keep
    the loop going, as before. The rule reads the fix's sorting, as `wording_only` did: a `code` finding sorted
    `reject` or `leave` beside a fixed `precision` finding still ends the loop, since a `leave` alone never kept it
    going (D22).
  - No compatibility branch for `wording_only`: rule 6 reads a fix's outcome only in the decision right after that
    fix, so no task in flight is decided on an old value.
  - fix sorts a `precision` finding that holds as `fix` (Christian, Nov 10 2026: "a precision finding is real but
    cheap: one fix settles it"): the text is made exact, and nothing else changes. This amends D22's `leave` for "a
    text that could read better", for `precision` only. `wording` stays as D22 has it, `fix` only where the text is
    false or contradicts the spec; `docs` is `fix` under D22's "a text that disagrees with the code or the record".
  - `extraction` is about the skill only, and rule 6 decides a review on its `counts`: all 0 leads to `start_job
    report`, whether the skill found nothing (`clean`) or every finding is suppressed; a review whose skill was `clean`
    but whose own step found a gap (D37) leads to `start_job fix`, and that fix takes it as its review (R16, which asks
    for a finding outside `suppressed`, not an `extraction`). `lost` still asks Christian first.
  - report's counts line names all five kinds ("… docs, … precision, … wording") and sums them. A review result
    without `counts.precision` (one from a task still running when the image changes) renders 0, with `| default(0)`.
- **D37** Every review round looks for test gaps by naming mutations and running a few (Christian, Nov 10 2026: in
  software-change's review, and later in the lighter playbook's; the details proposed with GAM-247's spec; Christian,
  Nov 10 2026). Found in task 1da9f90d: replacing `strip(_OWS)` with a plain `strip()` in the API's token check passes
  every test, and none of its five review rounds found it.
  - Where: a step of the review job itself, step 4, in every round (`high` and `medium`, D31), after the skill's
    findings are taken (step 3) and before the sort (step 5; step 6 since D41). It is not part of the skill's
    arguments: the rendered prompt holds it and the tests check it, while the skill's recipe is Claude Code's.
  - What: for each behaviour the round's staged diff changes, a change to the code that the tests wouldn't catch: a
    changed operator or constant, a dropped branch or call, `strip(_OWS)` to `strip()`. A round that changes no
    behaviour (docs or tests only) names none.
  - How: at most 3 per round, where a run is cheap, one at a time. Each is applied with Bash (the job's tools don't
    change: no Edit or Write, R16); only the tests that cover it run, the repo's test command narrowed to those files
    (for runtime `uv run pytest <files>`); the file is restored with `git checkout -- <file>`, since step 1's reset
    leaves the index at the branch's head; and `git diff --stat` (unstaged) is empty before the next mutation and
    before the job returns.
  - What it reports: a mutation that survives (the tests pass) is a `test` finding at the mutated line, its summary
    naming the change and the tests run, its failure scenario what a later change could break unnoticed. A mutation
    the tests catch is no finding. A gap not run (no cheap run: its tests need a service, or are too slow) is a
    finding only when no test reaches the changed line, as a search of the tests shows, and its summary says it was
    not run. A mutation is caught when a test that covers the change fails, whatever was skipped beside it; a failing
    test that doesn't cover the change catches nothing. A run in which no test that covers the change failed while
    some of them were skipped proves nothing: it stays out of `mutations` and counts as a gap not run, since a test
    that needs a service skips without it and pytest still exits 0 (found in !106's review: the store suite without
    `FACTORY_TEST_DATABASE_URL` skips and exits 0). pytest's `-rs` summary folds the skips a shared fixture raises
    into one line at the fixture, naming no test, so the prompt names the verbose output, for runtime `-vv`, since
    its pytest options hold `-q`.
  - The record (D6): the review's result gains a required `mutations`, each mutation run with `file`, `line`,
    `change`, `command` and `caught` (a boolean), empty when none ran. It is not a `router_field`, and report's note
    doesn't list it.
  - The intro's "you change no file" becomes: no file but the mutations of step 4, each undone before the next.
  - When `extraction` is `lost`, the step is skipped and the review returns no findings, as before.
  - Its findings go through the same sort as the skill's, so "Not findings" suppresses a gap left in an earlier round.
  - fix sorts a surviving mutation as `fix` when the behaviour it leaves untested is one that the task's spec, a
    requirement or acceptance item of the repo's specs, or this MR's own change states: it adds the test that kills
    the mutation, and its evidence is the mutation run before and after. Otherwise it sorts it `leave` (D22's "a test
    that could be stronger"). The sentence stands in fix's `fix` bullet.
  - The review's tools, deny list, limits, model and effort stay as R16 has them. Its deny list refuses a Bash command
    whose text holds one of its patterns (`*gh *` and `*git*commit*` among them), so a mutation whose command does is
    refused, and the round runs fewer. The restore, `git checkout -- <file>`, holds `git`, so for a file whose path
    holds `commit` or `push` the rules `*git*commit*` and `*git*push*` refuse it while the mutation's own command
    passes, and the file would stay mutated: step 4 mutates no such file (found in !106's review).
- **D38** plan, implement and fix point to the workspace file's rule *Build the least that meets the spec*
  ([worker](worker.md) D27) (the rule's home Christian's, Nov 11 2026; the pointers proposed with GAM-253's spec;
  Christian, Nov 11 2026). Found in task 968b6cf0 (M5's manifests, $42.64): implement built more than [k8s](k8s.md) R9
  asked, and four fix rounds patched that one module until review's limit, each round's mutations asking for more
  tests and more code; the follow-up task dd22a45e deleted the mechanism.
  - Each names the rule by its title, "(the workspace file's rule *Build the least that meets the spec*)", and none
    restates it: plan's step 2 asks for the simplest design that meets the spec; implement's step 2 says to keep to
    the spec and build the least that meets it; fix's step 1 says the same of the task's spec, with a review and
    without one. shape's, review's and report's prompts don't name it.
  - A job whose spec carries no `workspace` doesn't read the rule ([worker](worker.md) D27): accepted, and no prompt
    carries a copy.
  - The lighter playbook's templates, when they come, take D38 to D41 too (Christian, Nov 11 2026).
- **D39** The plan names its design, so that Christian sees it where changing it costs least (Christian, Nov 11 2026;
  the form proposed with GAM-253's spec; Christian, Nov 11 2026). plan's step 3 says that `summary` opens with the
  design: the simplest design that meets the spec; the more elaborate alternatives it rejects, each with a reason;
  and a rough size (the files touched, the lines added and removed, roughly). The steps, what it doesn't do and the
  risks follow, and the questions close it (D44). The step stands in "The steps", which the new and resumed prompts
  share, so a revised plan returns its design again. No new schema field: D39 adds none to `plan.schema.json`, and
  implement's prompt without the plan's session, which renders `summary`, receives the design.
- **D40** A fix doesn't patch again what the previous round patched for the same concern (Christian, Nov 11 2026: the
  trigger is the same concern in two consecutive rounds; the mechanics proposed with GAM-253's spec; Christian, Nov 11
  2026). Found in task 968b6cf0, whose fix rounds hid kubectl's values in its errors, then their encodings, then built
  an allowlist.
  - The previous round is the newest finished `fix` whose `review` isn't empty. When this fix has a review and that
    round sorted a finding `fix`, the prompt shows "## The previous round" after the sorts: those findings (file, kind,
    finding), none sorted `reject`, `leave` or `ask`, and the rule. Without a review, without a previous round, or
    after a round that sorted nothing `fix`, nothing renders (the last case decided in the plan Christian approved,
    Nov 11 2026).
  - The rule: a `code` or `test` finding on code the previous round added or changed for the same concern isn't
    patched again. fix simplifies it (sorts it `fix`, removes or narrows the mechanism while the spec stays met, and
    says in `evidence` what it removed and which earlier finding it concerns), or sorts it `ask`, naming the simpler
    alternative in `evidence` and in `questions`. `docs`, `precision` and `wording` findings are outside the rule: D36
    ends a prose round, and a contradiction is still fixed.
  - No new disposition or outcome: `ask` already makes the router ask Christian (R18), before review's limit.
- **D41** review looks for over-building, and fix removes it (Christian, Nov 11 2026: review checks for over-building
  and stops asking for hardening the spec doesn't require, and a test gap in code the spec doesn't require becomes
  "remove the code"; the placement, the item's limit and fix's sort proposed with GAM-253's spec; Christian, Nov 11
  2026).
  - Step 4 (D37): a surviving mutation in code that the task's spec, the repo's specs and its CLAUDE.md don't require
    is a `code` finding, its summary "remove the code: …", not a `test` finding.
  - Step 5, new, in every round (`high` and `medium`), skipped when `extraction` is `lost` as step 4 is: the job reads
    the round's staged diff against the task's spec and reports as `code` findings a materially simpler design that
    meets the spec, the summary naming it, and code that guards against a case, or does something, that the task's
    spec, the repo's specs and its CLAUDE.md don't require, the summary saying "remove" or "narrow"; a round that
    changes no behaviour reports none. It is a step of the review job, not part of the skill's arguments: the skill
    runs as a subagent without the task's spec, and the rendered step can be tested. Its findings go through the same
    sort and "Not findings".
  - The sort becomes step 6 and the return step 7, and the intro ends the turn at step 7. Step 4 keeps its number, so
    "the mutations of step 4" and D37 stay true.
  - "Not findings" gains one static item, right after the spec's decisions, in every round: hardening beyond what the
    spec requires, a guard, a check or a fallback against a case that the task's spec, the repo's specs and its
    CLAUDE.md don't ask to handle. It never covers a defect that makes the change itself leak a secret, lose data or
    break existing behaviour, and its text says so.
  - fix: D22's `fix` list gains the workspace file's rule (code that does something the spec doesn't ask for). An
    over-building finding that holds is `fix`: the code is removed or narrowed, and nothing is added. It is `ask` when
    the removal would leave the spec unmet, or when the simpler design departs from the design of the plan Christian
    approved; `evidence` and `questions` say what he must decide.
  - D37's sort of a surviving mutation stays; its `leave` now covers only behaviour the change needs but no spec
    states, since step 4 reports code no spec requires as `code`.
  - The review's tools, deny list, model, effort and limits stay as R16 has them.
- **D42** A playbook's limits count per stint ([orchestrator](orchestrator.md) D32, R41; Christian, Nov 13 2026). The
  first stint starts with the task; Christian's reply to a task that ended, or to a question the router asked at a
  limit, starts a new one with fresh limits. "Stint", not "round": a round stays the review loop's, a review and its
  fix (Christian, Nov 13 2026).
  - R2's `limits` count per stint; software-change keeps 40 jobs, $100 and D13's `per_template`, each per stint (D8);
    the other playbooks' limits stay.
  - Rule 7 (R18's caps) names the stint's limits, says that the limits count per stint and that such a reply starts a
    new stint, and every `ask_user` of the rule sets `at_limit: true` ([orchestrator](orchestrator.md) R24, R34); the
    paragraph about a reply that only asks a question (D26) names the stint's limits, with `at_limit` as rule 7 says.
  - The task's cost stays the total across its stints. Rule 8's `complete` summary names it, `task.cost_usd`, across
    all its stints, so Linear's closing post shows it ([linear](linear.md) R29); the report's cost line already sums
    every job of the task, the earlier stints' included, and stays as it is (R17).
  - Prose only beyond the orchestrator's R41: rule 5, shape and the other playbooks' prose don't change.
- **D43** Every job of a repo gets the repo's MCP servers ([worker](worker.md) D31, R34) (Christian, Nov 13 2026,
  GAM-270). The choice is the repo's, not the playbooks': the data repos need Shibui Finance's data in every kind of
  job, and a template's tools say what a kind of work may do, not which repo it runs in. The render merges the servers
  into the job spec's `tools` after both of its sources, a template's front matter (R8) and the task's job template
  (R4):
  - `mcp_servers` is the template's own servers followed by the repo's that aren't there yet;
  - `allowed_tools` is the template's own rules followed by `mcp__<name>` for each of the repo's servers that isn't
    there yet, the rule without which a headless job is refused every tool of the server ([worker](worker.md) D31's
    check).

  The order is kept and nothing stands twice: a template that already names the server, or already allows its rule,
  has it once. `disallowed_tools` and the rest of `tools` stay as the template has them, and a repo without servers
  renders as before. The job message carries the servers, and the store keeps it (`jobs.spec`); a retry copies that
  spec ([orchestrator](orchestrator.md) R29), so it keeps them. `srt show`, the API's `GET /tasks/{id}` ([api](api.md)
  R8) and `srt replay` show no job's `tools`, so only the store shows the merge (seen on x500, Nov 14 2026). The
  templates and the API's check of a task's job template ([api](api.md) R5) don't change.
- **D44** A plan's `summary` ends with its questions written out in full, each as it stands in `questions`, or says
  that there are none, and never points to them elsewhere ("listed below", "see `questions`") (Christian, Nov 14
  2026, GAM-277). The question Christian sees is the router's, then plan's `summary` word for word (its `user_field`),
  then the approval line when the router asks for one ([orchestrator](orchestrator.md) D23, R34). "Your questions
  last" was read two ways: task d6e96551's plan job 1d496e3b wrote its question out, the model; task 99c815ef's plan
  job 71aaeaa7 wrote "There is one, listed below." and nothing followed, since the question stood at the top.
  - The order stays (Christian, Nov 14 2026): the router's question first, then the summary, then the approval line.
    The task tables of `srt tasks` and the TUI ([clients](clients.md) R2, R5) keep showing the router's sentence, and
    someone reading the chat finds the question again at the end. Showing the question twice is accepted.
  - Rejected: the job's text first in the orchestrator's `_question`, which would put "## Design" where the task tables
    show a question; and dropping the questions from the summary, which loses the copy at the end.
  - Prose only (Christian, Nov 14 2026): plan's step 3, in "The steps" that the new and resumed prompts share, and the
    `summary` description in `plan.schema.json` say it; step 4 (`questions`) stays. The orchestrator, the router's
    prose, the Linear adapter, the clients and implement's prompt, which renders `summary`, don't change, and no code
    checks the summary's text.

## Requirements

### The format

- **R1** A playbook is the folder `playbooks/<name>/` (`<name>` as contracts' pool names: lower case, digits, `-`)
  with a `playbook.md` and, per template, `<template>.md` and `<template>.schema.json`. The image holds them at
  `/home/richter/factory/playbooks/` ([worker](worker.md) R23); the orchestrator and the API read the directory
  `FACTORY_PLAYBOOKS_DIR` (default that path), and `srt replay` the one its `--playbooks` names (default the checkout's
  `playbooks/`). The playbook a task gets when it names none is the API's setting `FACTORY_DEFAULT_PLAYBOOK`, default
  `question` ([api](api.md) R4).
- **R2** `playbook.md`: YAML front matter between `---` lines, then the prose the router reads. The front matter:
  - `description`: one line, shown by `srt` and the TUI;
  - `first`: the template a new task starts with;
  - `templates`: the templates the router may start;
  - `limits`, each per stint ([orchestrator](orchestrator.md) R41, D42): `max_jobs` (a stint's jobs in all, retries
    not counted), `max_cost_usd` (a stint's cost, the router's calls included), `per_template` (a template's jobs per
    stint; a template not named has no limit of its own);
  - `approvals`: a list of `{before: <template>, after: <template>}`: a job of `before` needs Christian's approval of
    the task's newest job of `after`, which must have finished ([orchestrator](orchestrator.md) R9, R33);
  - `task_template`: `true` when a task of this playbook carries a job template (R4), default `false`;
  - `router_model`: the router's model, default `claude-haiku-5-5`.
- **R3** `<template>.md`: YAML front matter, then the prompt (Jinja2). In both files the front matter's booleans are
  YAML 1.2's, `true` and `false`; `on`, `off`, `yes` and `no` are strings (D18). The front matter:
  - `description`: one line, for the router;
  - `phase`: the task's phase while this template's job is its newest (D5);
  - `session`: `new`, `{resume: [<template>, …]}` with an optional `on: [<trigger>, …]`, or `{fork: chosen}` (D3, R9).
    The triggers are `reply`, `approval`, `rejection`, `result` and `lost` (R9's mapping); a resume with `on` resumes
    only on the triggers it names, and one without `on` on every trigger (D18);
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
  - a `session` `on` that isn't a list, is empty, names a value that isn't one of R3's five triggers or a trigger
    twice, or stands outside `resume` (D18);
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
  - `task`: `id`, `short` (8 hex digits), `repo`, `ref`, `playbook`, `spec`, `phase`, `forge` (`github` or `gitlab`,
    from the host of the repo's URL in the worker's `REPO_URLS`, D32), `linear_issue` (the task's Linear issue, none
    without one, D34, [linear](linear.md) R41);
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
  undefined variable, an exception, a sandbox refusal, a repo or a host without a forge, D32) is the decision's verdict,
  and it goes back to the router
  ([orchestrator](orchestrator.md) R33).
- **R8** The job spec: `repo` the task's; `ref` the rendered `ref`; `session` per R9; `prompt` the rendered prompt and,
  when the decision has `notes`, a last section `## Notes from the router` with them; `result_schema` the template's
  schema; `tools`, `model`, `effort` and `limits` from the front matter, with the repo's MCP servers merged into `tools`
  (D43; the same for a task's job template, R4) and `limits.max_budget_usd` the smaller of the template's and what is
  left of the stint's `max_cost_usd` ([orchestrator](orchestrator.md) R37, R41); `workspace` the task's pin
  ([orchestrator](orchestrator.md) R39); `pool` `default`. It must validate as a `ClaudeJob`, and its JSON is at most 1
  MiB ([api](api.md) D5).
- **R9** The session: for `new`, a new session ID. For `{resume: [...]}`, the session the newest job of those templates
  reported (orchestrator R8's "reported", passing over a session a later job found missing), resumed; with none, a
  new session. A `resume` with `on` resumes only for a decision whose trigger it names, and otherwise starts a new
  session (D18). A resume restores the session's newest upload in S3, whichever template's job wrote it last
  (implement resumes "the plan's session", which holds every implement and fix since). For `{fork: chosen}`, the
  decision's `source_job`, an ended job of the task (`finished` or `failed`) that reported a session, forked into a
  new session ID. The new job records the job it resumes or forks.

  The trigger is the kind of the decision's trigger as the orchestrator stored it in `tasks.decision_trigger`
  ([orchestrator](orchestrator.md) R30, R33's `render`):

  | `decision_trigger` | Trigger |
  |---|---|
  | `{'kind': 'message', …}` ([orchestrator](orchestrator.md) R8) | `reply` |
  | `{'kind': 'approval', …}` ([orchestrator](orchestrator.md) R9) | `approval` or `rejection`, by the `approved` of the message its `message_id` names |
  | `{'kind': 'result', …}` ([orchestrator](orchestrator.md) R15, R16) | `result` |
  | `{'kind': 'lost', …}` ([orchestrator](orchestrator.md) R19) | `lost` |
  | the task's first job ([orchestrator](orchestrator.md) R7) | none |

  A `kind` that isn't one of these four, and an `approval` whose message isn't among the task's messages or has
  `approved` None, map to none too, and a template with `on` then gets a new session.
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
  ask, report; `limits`: 40 jobs, $100, and `per_template` as D13, each per stint (D42); `approvals`: `{before: plan,
  after: shape}`, `{before: implement, after: plan}` and `{before: fix, after: plan}` (D9).
- **R16** The templates (D8, D13):

  | Template | Phase | Session | Retry | Model, effort | Tools | Limits | Result (required fields) |
  |---|---|---|---|---|---|---|---|
  | `shape` | shape | resume shape | resume | Opus 5.5, high | read-only plus | 1 h, 100 turns | `reply`, `spec`, `open_questions`, `ready` |
  | `plan` | plan | resume plan on a reply, else new | fresh | Opus 5.5, xhigh | read-only plus | 1 h, 150 turns | `summary`, `steps` (each `files`, `tests`, `proof`), `questions` |
  | `implement` | implement | resume plan | resume | Opus 5.5, xhigh | full | 3 h, 400 turns | `branch`, `head`, `mr_url`, `mr_title`, `mr_description`, `checks` (each `command`, `exit_code`), `handoff`, `proposals`, `questions` |
  | `review` | review | new | fresh | Opus 5.5, high | review | 1 h, 100 turns | `base`, `head`, `reviewed`, `extraction` (`text`, `transcript`, `clean` or `lost`), `mutations` (each `file`, `line`, `change`, `command`, `caught`), `findings` (each `file`, `line`, `kind`, `summary`, `failure_scenario`), `counts`, `suppressed` (each `file`, `summary`, `matches`) |
  | `fix` | review | resume implement, fix | resume | Opus 5.5, xhigh | full | 3 h, 400 turns | `review` (a job ID or empty), `dispositions` (each `finding`, `file`, `kind`, `disposition`, `evidence`), `commit`, `head`, `branch`, `mr_title`, `mr_description`, `checks`, `outcome`, `questions` |
  | `research` | research | new | fresh | Sonnet 5.5, medium | read-only, web | 30 min, 100 turns | `answer`, `sources` |
  | `ask` | ask | fork chosen | none | Sonnet 5.5, medium | none | 15 min, 20 turns | `answer` |
  | `report` | report | new | fresh | Haiku 5.5, low | report | 10 min, 20 turns | `posted`, `note`, `pipeline` |

  - Opus 5.5 is `claude-opus-5-5`, Sonnet 5.5 `claude-sonnet-5-5`, Haiku 5.5 `claude-haiku-5-5`.
  - **read-only:** `permission_mode` `default`, `disallowed_tools` Edit, Write, NotebookEdit, and `allowed_tools`
    `Bash(git log *)`, `Bash(git show *)`, `Bash(git diff *)` and `Bash(ls *)` (Read is offered without being named,
    Grep and Glob only when `allowed_tools` names them, D28; any other command is refused, since nobody answers a
    prompt); **web:** WebSearch and WebFetch allowed too; **none:** every tool disallowed (Bash, Edit, Write,
    NotebookEdit, Read, Grep, Glob, WebSearch, WebFetch, Task, Agent, Skill).
  - **read-only plus** (shape and plan, D24, D27, D28): read-only's permission mode and deny list, and `allowed_tools`
    `Read`, `Grep`, `Glob`, `Bash(git log *)`, `Bash(git show *)`, `Bash(git diff *)`, `Bash(git grep *)`, `Bash(ls
    *)`, `Bash(grep *)`, `Bash(head *)`, `Bash(tail *)` and `Bash(wc *)`, in this order, with `credentials: false`
    ([worker](worker.md) R32: no GitLab or GitHub token). A Bash call is one of these commands or a pipe of them; a
    compound call (a `;`, `&&`, a loop, a `cd`, a variable assignment) is refused as a whole. An allowed `git grep`
    can still run any program, through `-O<cmd>` (`--open-files-in-pager`), and no deny entry refuses it (D28).
    research keeps read-only (with web) and its credentials: Read, and neither Grep nor Glob.
  - **full:** `permission_mode` `acceptEdits`, Bash allowed; disallowed `Bash(*glab mr merge*)`, `Bash(*glab mr
    approve*)`, `Bash(*glab api*merge*)`, `Bash(*glab api*approv*)`, `Bash(*gh pr merge*)`, `Bash(*gh pr review*)`,
    `Bash(*gh api*)`, `Bash(*git push*--force*)`, `Bash(*git push*-f *)`, `Bash(*git push*+*)`, `Bash(*git
    push*master*)` and `Bash(*git push*main*)` (DESIGN.md "Guards": never a merge or an approval; a push to the default
    branch is a merge without review).
  - **review:** `credentials: false` ([worker](worker.md) R32: no GitLab or GitHub token); Bash, Read, Grep, Glob,
    Skill, Task and Agent allowed; disallowed Edit, Write, NotebookEdit, `Bash(*git*push*)`, `Bash(*git*commit*)`,
    `Bash(*glab mr note*)`, `Bash(*glab mr update*)`, `Bash(*glab mr approve*)`, `Bash(*glab mr merge*)`, `Bash(*glab
    api*)`, `Bash(*gh *)`, `Bash(*curl*)` and `Bash(*wget*)` (D33): a reviewer reads untrusted diffs, so it gets no API
    at all.
  - A deny list holds against the commands it names, not against a job that has Bash and the tokens: a script in
    another language, or a command these patterns don't foresee, can still reach GitLab's API. What a job may do is
    bounded by its credentials ([worker](worker.md) D18, D22): review runs without them (D16 of
    [orchestrator](orchestrator.md)), and so do shape and plan, which neither push nor open an MR (D27); implement,
    fix and report need them to push and post, and their deny lists are best effort.
  - **report:** Read, `Edit(local_state/**)`, `Bash(glab mr note *)`, `Bash(glab ci get *)`, `Bash(gh pr comment *)`
    and `Bash(gh pr view *)` allowed, in this order (D19, D30; both forges' commands, D32); disallowed NotebookEdit.
    Edit and Write left the deny list, since a deny rule wins over an allow rule, and a write outside `local_state/`
    matches no allow rule and is refused (D30).
  - `kind` of a finding is `code`, `test`, `docs`, `precision` or `wording` (D35), in review's `findings` and fix's
    `dispositions`, where it is the review's, raised to `docs` only; `counts` the findings per kind, all five;
    `mutations` the mutations review's step 4 ran (D37); `disposition` is `fix` (it holds and breaks something written
    down, D22, D36, D37), `reject`, `leave` (it holds and breaks nothing written down) or `ask`; `outcome`, the first
    that fits: `ask` (any finding sorted `ask`), `nothing_to_fix` (no finding sorted `fix`), `prose_only` (every
    finding sorted `fix` is `wording` or `precision`, D36), `fixed`. A fix's review is decided
    when its prompt is rendered, from the jobs before it: the newest finished review that came after the newest finished
    implement or fix job (or, when none has finished, any of the task's reviews), whose `extraction` isn't `lost` and
    that has a finding outside `suppressed`; the fix's result names it as `review` (the template renders the ID into the
    prompt, and the result repeats it). A fix without one (the MR guard's remedy, a fix after an `ask` round, after a
    `lost` review or one whose `counts` are all 0, or one Christian asked for) has an empty `review`, is `fixed` when
    it pushed a commit, else `nothing_to_fix`, and either way a review follows it (R18). A `clean` review whose own
    step found a test gap has a finding, so its fix takes it (D36).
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
  - `shape` and `plan`, in the part their new and resumed prompts share: files read with Read, Grep and Glob, which
    need no permission, and Bash only for `git log`, `git show`, `git diff`, `git grep`, `ls`, `grep`, `head`, `tail`
    and `wc`, in the checkout (no `git -C`): one command per Bash call, or a pipe of these commands; a `;`, a `&&`, a
    loop, a `cd` or a variable assignment makes the whole call refused, and so does any other command; to search for
    many patterns, the Grep tool once per pattern (R16's read-only plus, D20, D24, D28). The line doesn't name `git
    grep -O`, which runs a program all the same (D28).
  - `shape` and `plan`, in the part their new and resumed prompts share, before their steps: the MR's branch is
    `factory/{{ task.short }}`, fixed by the factory, and implement creates it; a spec or a plan names no other
    branch, and a plan's steps create none (D14, D29).
  - `shape` and `plan`, in their new prompts' intro sentence: the checkout is a fresh clone in a container, without
    GitLab or GitHub credentials, as review's says (D27); the resumed prompts don't repeat it, since their session saw
    the intro.
  - `plan`: new, the spec, and the earlier plan with Christian's newest answer when one finished; resumed after a reply
    (D18), Christian's newest `reply`, the whole plan revised to it and returned again (`steps`, `summary`,
    `questions`, not a diff), re-reading only what the answer touches, and, when the job whose session it resumes
    failed, its `failure_reason` and to finish the plan; then, both, read the repo; the steps, each with its files,
    its tests and its proof, for the simplest design that meets the spec, with the pointer to the workspace file's
    rule (D38); `summary` is the plan for Christian to approve, in prose, opening with the design, the alternatives it
    rejects and a rough size (D39), and ending with the questions written out in full, or saying that there are none
    (D44). A resumed prompt ends with a reference section, its heading saying it is for a session that doesn't already
    hold them (a retry in a new session): the spec, and the newest finished plan's `summary` and steps (`what`,
    `files`, `tests`, `proof`), or the spec alone when no plan finished.
  - `implement`: the spec and the plan (resumed); a branch `factory/{{ task.short }}` from the task's ref, or, when
    `origin/factory/{{ task.short }}` exists (an earlier implement pushed), that branch continued; the code and the
    tests, kept to the spec and the least that meets it, with the pointer to the workspace file's rule (D38), and the
    checks the repo's CLAUDE.md names, recorded in `checks` as D21 says; push; an MR with the forge's command
    (`glab mr create`, on GitHub `gh pr create`, D32), its title a plain imperative and its title, description and
    branch naming no Linear issue (the MR guard), or, for a task with one (D34), its title and description none but the
    task's own, its branch and commits none, and its description ending with the line `Closes <the issue>`, on both
    forges; stop and ask in `questions` at a decision outside the spec, a check it can't fix, or the budget, but with a
    commit, push it and open the MR first as a draft, or mark the branch's existing MR a draft, so a pushed branch
    always has its MR; an existing MR marked ready when the work is done (the final checks pass and `questions` is
    empty); `proposals` instead of memory writes (DESIGN.md "Job kinds").
  - `implement` and `fix`, in the part their new and resumed prompts share: scratch files go under `local_state/` in
    the clone, which the worker creates ([worker](worker.md) R9) and every target repo's `.gitignore` ignores, so they
    are never committed, and never under `/tmp`, which the job's Read and Write can't reach (`acceptEdits` covers only
    the clone; Bash can write there, but Read and Write then can't); implement's list of the host's rules that don't
    apply names worktrees, the submit skill and memory, not `local_state/` (D25).
  - `implement` and `fix`: after the push, no wait for the branch's pipeline and no poll of it, whatever the repo's
    CLAUDE.md says about a green pipeline before a merge (D19; implement's step 4, fix's step 3); the MR read with
    `glab mr view` and changed with `glab mr update`, never `glab api` (D20; on GitHub `gh pr view` and `gh pr edit`,
    never `gh api`, D32; implement's step 5, fix's step 4); every background command the job started stopped before
    the result, with `TaskStop` or `kill` (D20; implement's step 7, fix's step 6); the checks run while working
    (implement's step 3, fix's step 2) are the job's own, and `checks` lists only the checks the repo's CLAUDE.md
    names (for runtime `make check`), run once more on the final head (the final commit; for a fix round without one,
    the branch's head), after the commit and before any push, so it shows the state of the branch's head after the
    job, and not earlier runs nor other commands (probes such as `glab ci get`, on GitHub `gh pr checks`, single test
    files); a final run that fails means the work isn't done: fix it and run them again, still before the push
    (implement with a commit; fix in the round's commit, `git commit --amend` on its own, unpushed
    commit, or a new commit when the round had none, never an amend of a pushed commit), or stop and ask in
    `questions`, naming the failing check, the MR a draft: the one push first, then the draft (implement in its MR
    step, 5, which steps 4 and 6 point to: it opens the MR as one, or marks an existing MR one with `glab mr update
    --draft`; fix, `glab mr update --draft`, at once when the round has no commit to push, and never a failing final
    check with empty `questions`, which the router reads after a fix, R18); when the work is done, the final checks
    passing and `questions` empty, an existing MR marked ready (`--ready` in the `glab mr update` that keeps it
    current; implement's step 5, fix's step 4), and a fix that asks for another reason with passing checks leaves the
    MR as it was (implement makes it a draft whenever it stops) (D21; implement's steps 4 to 6, fix's steps 3 and 4;
    both result schemas' `checks` state which runs they hold, and that a failing one is named in `questions`).
  - `implement` and `fix` on a GitHub repo (`task.forge` `github`, D32): in the part their new and resumed prompts
    share, one sentence saying that "the MR" is the pull request of the branch; the commands of D32's table in place of
    GitLab's, in the same steps, the PR's description written with the Write tool to `local_state/factory-pr.md` first
    and passed with `--body-file`; the draft with `gh pr create --draft` or `gh pr ready --undo`, and when GitHub
    refuses it a title starting with `Draft: `, which of the two happened named in implement's `handoff` or fix's
    `questions`; until the MR is marked ready, the title's prefix kept (implement's step 5, with the title its `gh pr
    list` shows; fix's step 4, with the title read first with `gh pr view --json title,isDraft`); marked ready with
    that prefix removed in the `gh pr edit` that keeps the MR current, then `gh pr ready` only when `gh pr view --json
    isDraft` says it is a draft; `mr_title` as the PR holds it; D21's placement of the draft and ready commands as on
    GitLab. On a GitLab repo the prompts are those of the bullets above, unchanged.
  - `review`: its intro says the job changes no file but the mutations of step 4, each undone before the next, and
    commits and pushes nothing (D37); then, in order: (1) `git rev-parse HEAD` recorded as `head`, before anything
    moves it; then `git reset --soft
    <base>`, where `<base>` is the `head` of the newest review that a finished `fix` names as its `review` (the commit
    the last sorted round reviewed), and `git merge-base origin/{{ task.ref }} HEAD` when there is none, recorded as
    `base` (so the commits of every fix since are reviewed, and a review after a `lost` or a `clean` one, or after a fix
    that failed, reviews the same changes again, not an empty diff); then `git diff --cached --stat`, recorded in
    `reviewed`; (2) the Skill tool with the skill named exactly `code-review`, and the arguments, which start with the
    level, `high` when the round's base is the merge-base and `medium` when it is an earlier review's head (D31):
    `<level> -- Review only this round's changes: the staged diff (git diff --cached). The commits up to HEAD were
    reviewed in earlier rounds: read them for context only, and report nothing outside the staged diff. Report every
    finding in your final reply as plain text, one per line: file:line, summary, failure scenario.` (D10's scope on
    Opus); (3) the findings from the skill's result (`extraction` `text`), or, when the result lists none and says only
    that it completed, from the Grep tool, not Bash, with the pattern
    `"type":"tool_use","id":"[^"]+","name":"(StructuredOutput|ReportFindings)"` in
    `~/.claude/projects/{{job.project_dir}}`, files `*/subagents/*.jsonl` (a new session's container holds no other
    session), the last such call's input (`transcript`); `clean` when the skill's result says it found nothing or either
    source gives an empty list, `lost` when neither source yields findings and the result doesn't say so; (4) the
    test gaps (D37), skipped when `extraction` is `lost`: for each behaviour the staged diff changes, a change to the
    code the tests wouldn't catch, none for a round without one, and none in a file whose path holds `commit` or
    `push` (its restore would be refused); at most 3 run, where a run is cheap, one at a time, each applied with Bash,
    the covering tests run alone (for runtime `uv run pytest <files>`), the file restored with `git checkout --
    <file>`, and `git diff --stat` empty before the next and before returning; each run recorded in `mutations`; a
    survivor a `test` finding at the mutated line, or a `code` finding "remove the code: …" in code no spec requires
    (D41), a caught one (a covering test failed) none, whatever was skipped beside it, a run in which no covering test
    failed while some were skipped left out of `mutations` and taken as not run, and a gap not run a finding only when
    a search of the tests shows that none reaches the changed line, its summary saying it was not run; (5)
    over-building (D41), skipped when `extraction` is `lost`: the staged diff read against the task's spec, a
    materially simpler design that meets it and code that guards against a case, or does something, no spec requires
    each a `code` finding, none for a round that changes no behaviour; (6) each finding, the skill's, step 4's and
    step 5's, that matches an item of "Not findings" into `suppressed`, with the item, and every other into
    `findings` with its kind, the five kinds defined there one line each (D35); `counts` per kind; (7) the result, the
    intro ending the turn there. "Not findings", rendered: the spec's decisions, the hardening item with its limit
    (D41), every finding an earlier finished `fix` sorted `reject` (with its evidence) or `leave`, and every finding
    an earlier finished review put in `suppressed`; failed jobs, whose `result` is empty, are passed over.
  - `fix` (resumed): its review's findings (R16), or, without one, only the router's notes; each finding reproduced
    first, then sorted as D22 says: `fix` with its reproduction and what changed as the evidence (a `precision` finding
    that holds, the text made exact and nothing else, D36; a surviving mutation of a behaviour the spec, the repo's
    specs or the MR's own change states, with the test that kills it and the mutation's run before and after, D37;
    over-building, the workspace file's rule in D22's list, removed or narrowed with nothing added, or `ask` when the
    removal would leave the spec unmet or the simpler design departs from the approved plan's, D41), `reject` with its
    evidence (a test, a command and its output), `leave` (a follow-up, which doesn't keep the loop going; a surviving
    mutation of any other behaviour), or `ask`; each disposition's `kind` the review's, raised to `docs` with a word in
    `evidence` when the reproduction shows a `precision` or `wording` finding is a contradiction, never lowered (D35);
    after the sorts, when the previous round sorted findings `fix`, those findings and the rule of D40; the changes
    kept to the task's spec and the least that meets it, with the pointer to the workspace file's rule (D38); one
    commit for the round, pushed to `factory/{{ task.short }}`; the checks again, recorded as D21 says; the MR's title
    and description as they stand afterwards, naming no Linear issue, or, for a task with one (D34), none but the task's
    own, the description still ending with the line `Closes <the issue>` after the update keeps it current, on both
    forges; the MR marked ready when the round's final checks pass and `questions` is empty; the round's `outcome`,
    chosen as R16 orders it (the prompt states the order: `ask` if any finding is sorted `ask`, else `nothing_to_fix` if
    none is sorted `fix`, else `prose_only` if every finding sorted `fix` is `wording` or `precision`, else `fixed`; a
    fix without a review: `fixed` with a commit, else `nothing_to_fix`).
  - `report`: one note on the MR with the forge's command (`glab mr note create`, on GitHub `gh pr comment`, D32),
    rendered from `jobs`: per review round the findings fixed, rejected,
    left and open, the commits (from finished jobs only; a failed job is listed with its reason), and each job's cost
    and session ID; `posted` whether the note went out. First (D19), for the head (the `head` of the newest finished
    implement or fix, rendered from `jobs`), one `glab ci get --branch factory/{{ task.short }} --output json`, no
    second call and no wait; `pipeline` is the pipeline's `status` when its `sha` is the head, `none` when no pipeline
    exists or the newest is for another commit, and the command's error otherwise. The note's line `Pipeline:
    FACTORY_PIPELINE`, after its "Task …, branch …" line, the job replaces with `<status>, pipeline <id>, commit <12
    hex>`, `none for commit <12 hex of the head>` or `not read: <the error's first line>`, and it posts the note
    unchanged but for that one token. Without a finished implement or fix: no `glab ci get`, `pipeline` `none`, and the
    note's line says no implement or fix reported a head. Either way the note is written with the Write tool to
    `local_state/factory-note.md` in the clone (with a head, the token replaced first), then posted with exactly `glab
    mr note create factory/{{ task.short }} < local_state/factory-note.md`, nothing added (D30). `router_fields` stay
    `posted`. On a GitHub repo (D32) the head's checks are read instead, once, with
    `gh pr view factory/{{ task.short }} --json headRefOid,statusCheckRollup`, `pipeline` and the note's text set by
    D32's cases and its lists of what passed and what failed, and without a head no command runs; the note, the same
    for both forges, is posted with exactly `gh pr comment factory/{{ task.short }} --body-file
    local_state/factory-note.md`, in a flush-left block, nothing added, and the sentences naming the posting command
    name `gh pr comment`.
- **R18** The prose (`playbook.md`'s body), for the router, follows DESIGN.md's six steps and gamble's review loop:
  - **After the MR guard, a reply, or a rejection's text, asking to end the task:** `complete` once an implement has
    reported an `mr_url`; before that, no job starts: ask the user, saying that a cancel ends the task. An approval or a
    rejection always names a job: the factory refuses one to a question that names none ([orchestrator](orchestrator.md)
    D15).
  - **After those, a reply that only asks a question** and asks for no change (D26): `ask_user` with the answer, taken
    only from the input and saying where it comes from; when the input doesn't hold it, `start_job ask` forking the job
    the question is about (`params.question`, `source_job`; without such a job, or at a limit, ask the user saying so),
    and after it `ask_user` with its `answer` and no second `ask` for the same question. Every such question names the
    job the task's newest question names as `approve_job` (none when it names none), so the gate stays. A rejection's
    or an approval's text, a reply that asks for a change or mixes one in, and an answer to a job's questions that also
    asks something follow the rules below; rules 2, 3 and 5 point back.
  - **Shape:** after a `shape` job, ask the user with its reply; a `ready` shape with no `open_questions` gets the
    spec's approval question (`approve_job` the shape job) when an approval rule of the front matter names `shape` as
    its `after`, and otherwise `start_job plan` (D23); a shape that isn't ready still asks what it asks; once the user
    has approved the newest shape (asked when it is `ready`, or at shape's limit), `start_job plan` with the approval's
    text as notes, also after a later reply while no `plan` job exists (the start the approval led to didn't happen),
    then with the reply's too, unless the reply asks to change the spec; after a rejection of the spec, or any other
    reply while no `plan` job exists (a failed job's question included), `start_job shape`, with a rejection's text as
    notes.
  - **Plan:** with `questions`, ask the user; without, when an approval rule of the front matter names `plan` as its
    `after`, ask for the approval of the plan, naming the plan job as the question's `approve_job`
    ([orchestrator](orchestrator.md) R24), and otherwise `start_job implement` (D23); after an approval, `start_job
    implement` with the approval's text as notes, also after a later reply while no `implement` job exists, then with
    the reply's too, unless the reply asks to change the plan; after a rejection, or any other reply while no
    `implement` job exists (a failed job's question included), `start_job plan` with its text as notes. The shape's
    approval is asked the same way, under the same condition, naming the newest shape job.
  - **The MR guard first:** when the trigger's MR-guard verdict is a violation, `start_job fix` with notes naming what
    to change in the title or the description, before any rule below.
  - **Implement:** with `questions` or a failing check, ask the user; with an `mr_url`, `start_job review`.
  - **After a reply** once an `implement` job exists (to an implement's, a fix's or a review's question, or to a failed
    job's): when no implement has reported an `mr_url` (`fix` has none; the branch or its MR doesn't exist yet),
    `start_job implement` with the reply and the plan approval's text as notes (it resumes the plan's session, which
    never saw that text); otherwise `complete` when the newest job is a `report` that posted its note and the reply asks
    for no more work; otherwise `start_job fix` with the reply as notes, unless the reply asks for a review
    (`start_job review`) or for the report (then `start_job review` first when the newest fix pushed a commit after the
    newest review that wasn't `lost` and review's limit isn't reached, and `start_job report` otherwise); a fix without
    a review still gets one after it (R16).
  - **The review loop:** a review whose `extraction` is `lost`: ask the user, naming it. Otherwise, a review whose
    `counts` are all 0 (the skill found nothing and the review no test gap, or every finding suppressed):
    `start_job report`. Otherwise `start_job fix`, also when the skill was `clean` and the review's own
    step found a test gap (D36, D37). After a fix: with
    `questions`, ask the user; with an empty `review` (R16), or a `commit` with the outcome `nothing_to_fix` (a fix that
    sorted nothing `fix` commits only what D21 asks after a failing final check, unreviewed work), `start_job review`;
    otherwise by its `outcome`: `ask`: ask the user; `nothing_to_fix` or `prose_only`: `start_job report` (the round's
    commit is the last; no review follows it); `fixed`: `start_job review`.
  - **The caps:** every `start_job` of these rules: unless the stint's `max_jobs` or `max_cost_usd`, or the template's
    per-stint limit, has been reached (D8, D13, D42); then ask the user what remains, and at shape's or plan's limit,
    when its newest job finished and isn't approved and an approval rule names that template as its `after`, for that
    job's approval (`approve_job`), since no new one can start; without such a rule, what remains, as for the other
    templates (D23). The limits count per stint, a reply to a task that ended or to such a question starts a new one,
    and every such question sets `at_limit: true` (D42).
  - **Done:** after a `report` that `posted` its note, `complete` with a summary for the MR, which names the task's
    total cost, `task.cost_usd`, across all its stints (D42); one that didn't: ask the user.
  - **Failures:** a failed or lost job: ask the user, naming its reason.
  - **Research and ask:** before any rule's `start_job`, when carrying it out needs information nobody in the history
    has, `start_job research`, or, for a question about an earlier job's work, `start_job ask` forking that job; after
    either finished, the rules again for the trigger that led to it, with its `answer` in the notes or the question.

## Not in scope

- `.factory/` (D11; M6), command jobs (contracts D5; M6), the Linear adapter and asking in Linear (M4).
- Other playbooks (a backfill, a QA run): each is a new folder later, with no code change (DESIGN.md "Goal").
- Relaxing the plan approval per repo (DESIGN.md "Guards": once the factory has earned it).

## Open checks

- **O1** Whether D10's conditions hold on Opus 5.5 with the skill at `medium`. **Answered** in I1: the name and the
  findings held, the scope only with D10's fourth condition (R17's review step 2); D11's `medium` stays (by round since
  D31).
- **O2** Whether `Skill(shibui-workflow:code-review)` in `disallowed_tools` keeps the plugin's command from a review
  job. **Answered**: it does (the call is blocked by permission rules), so R16's review tools kept it until D33 (Nov 6
  2026), when the plugin left the image ([worker](worker.md) D26).

## Acceptance

Offline, in CI:

- **A1** Every playbook in `playbooks/` loads; each check of R5 refuses a playbook built in a temporary directory,
  naming its file, `on`'s among them: an unknown trigger, an empty `on`, a trigger twice, and `on` outside `resume`
  (`{fork: chosen, on: [reply]}`); a front matter's `no` is a string, its `true` a boolean (D18).
- **A2** Rendering (R7, R8): the context's fields; an undefined variable and a sandbox refusal are errors; the notes
  section; `max_budget_usd`; a spec above 1 MiB refused; the `job` playbook's fields from the task's template (R4).
- **A3** Sessions (R9): a first shape `new`, a later one resuming the newest shape's session; implement resuming
  plan's; fix resuming implement's, then the newest fix's; a passed-over missing session; ask forking `source_job`, a
  finished or a failed one. plan (D18): after a reply, resuming the newest plan's session (`resumes_job_id` that plan,
  `session_id` the session it reported); a new session after the shape's approval, a rejection, a result and a loss,
  and as a task's first job (no trigger); a reply while no plan job reported a session, a new one; a reply after a
  rejected plan resuming the newer plan's session; a reply to a failed plan's question resuming its session when it
  reported one; after a second reply, plan 3 resuming plan 2's session; shape (after a rejection too), implement and
  fix resuming as before on every trigger.
- **A4** software-change: each template's schema accepts a sample result and refuses one without a required field; R16's
  tools and approvals exactly; the review prompt renders `merge-base` in round 1 and, later, the `head` of the newest
  review a finished fix names as its `review`: R1, F1, R2 gives R2 R1's `head`; R1, F1, R2 `lost`, F2, R3 gives R3 R1's
  `head`; a review after a `lost` one or a failed fix gets the same base again; its "Not findings" from earlier
  `reject`, `leave` and `suppressed` entries; a fix's `review` is empty after implement, after an `ask` round, after a
  `lost` review, after a `clean` one without findings and after one whose findings were all suppressed (`counts` all
  0), and names the review otherwise, also after a failed fix and after a `clean` review whose own step found a test
  gap (D36); review, fix and report render
  their `ref` as the MR's branch, and render with a failed fix and a failed review among `jobs`; the fix prompt names
  the branch; `finished` passes over a failed job; a fix after a
  failed implement takes the task's review; a sample fix result with a finding sorted `ask` and none `fix`, and one
  with `ask` and a `wording` fix, both have the outcome `ask`; the rendered fix prompt states R16's order of the
  outcomes; the rendered implement prompt continues an existing `factory/<8 hex>` branch. D18 to D20: report's schema
  takes a sample with `pipeline` and refuses one without; R16's report tools exactly; the rendered report names the
  head (the newest finished implement or fix's `head`) and the one `glab ci get`, and holds the note's
  `FACTORY_PIPELINE` line, and without a finished implement or fix runs no command; the rendered implement and fix
  prompts say not to wait for the pipeline and hold the background-command and `glab mr` lines, each in its step;
  shape's and plan's rendered prompts hold the tools line, new and resumed; the resumed plan prompt holds Christian's
  newest reply and asks for the whole plan, names a failed predecessor's reason, and holds the spec and the newest
  finished plan's `summary` and steps under the reference heading, or the spec alone when no plan finished. D21: the
  rendered implement and fix prompts say that `checks` lists only the repo's checks, run once on the final head, and
  what a failing final run means, in the step that commits, after the commit and before any push (implement's 4,
  fix's 3), while the earlier step's runs record nothing; each sentence stands once in the whole prompt, in that step
  and in the order the job carries it out (the commit, the final run with what it records and what a failing one
  means, a failing run fixed before the push, the one push, then the draft: implement's pointer to its MR step, fix's
  draft after the push, or at once for a fix without a commit); both name a failing final check in `questions`, and
  fix's says it amends only its own, unpushed commit. implement's MR step (5) holds every draft and ready command,
  each sentence once in the whole prompt and in order: the draft when the job stops, the MR created as one or an
  existing MR marked one, then an existing MR marked ready when the work is done; steps 4 and 6 point to it, and
  `--draft` and `--ready` stand nowhere else. fix's step 4 marks the MR ready when the round's final checks pass and
  `questions` is empty, and leaves it as it is when the round asks with passing checks; its `--ready` stands only
  there, its `--draft` only in step 3. The result schemas' `checks` are exactly: implement's, the runs on the final
  commit, after it and before the push; fix's, the runs on the round's final head before any push; and both, a
  failing one named in `questions` too. The rendered report's step 2 holds all it asks (the note's file, no other
  change of the MR, `posted`, `note`, `pipeline`) before its command, `glab mr note create factory/<8 hex> <
  local_state/factory-note.md`, in a flush-left block (D30). D22: the rendered fix prompt asks to reproduce every
  finding first, and states the four sorts: `fix` only for what breaks something written down (with the list of what
  counts), `wording`
  fixed only where the text is false or contradicts the spec, and `leave` for what holds but breaks nothing written
  down, which doesn't keep the loop going. D23: the prose states in rules 2, 3 and 7 that the router asks for a shape's
  or a plan's approval only when an approval rule names that template as its `after`; on a copy of software-change
  without `{before: implement, after: plan}`, guard 4 lets `start_job implement` pass after a finished plan without an
  approval, and software-change's own approvals refuse it. D24: shape's and plan's tools exactly (read-only plus),
  research's as before; the rendered shape and plan prompts, new and resumed, hold the new tools line once and D20's
  no more. D25: the rendered implement and fix prompts, new and resumed, hold the scratch line once, saying that the
  worker creates `local_state/`, and its earlier wording no more, and implement's no longer lists `local_state/` among
  the host's rules. D26: the prose's paragraph on a reply that only asks a
  question stands once, after the end-task paragraph and before rule 2, and names `ask_user` with the answer from the
  input, the same `approve_job` again, `start_job ask` with `params.question` and `source_job`, the case where the
  input doesn't hold the answer, and no second `ask` for the same question; it says that a reply mixing a question
  with a change follows the rules; rules 2, 3 and 5 point back to it, and rule 3 still starts a plan after any other
  reply. In the orchestrator's tests, with the stub router: while the task waits on the plan's approval, a reply
  leads to `ask_user` naming the plan, which passes the guards and is the question message's `approves_job_id`, and
  `/approve` then starts implement; the same with an `ask` job forking the plan in between. D27: R16's tools give
  shape, plan and review `credentials` false and implement, fix, report, research and ask true; the rendered new
  shape and plan prompts hold the no-credentials sentence once and the resumed ones don't; their job specs carry
  `tools.credentials` false, implement's true. D28: shape's and plan's tools exactly (read-only plus, `Read`, `Grep`,
  `Glob` and `Bash(git grep *)` among them, and no deny entry for `git grep -O`); their rendered prompts, new and
  resumed, hold the tools line naming `git grep` once, and D24's line no more; with real git in a temporary repo,
  `git grep -O<cmd>`, a bundled `-nO<cmd>` and an abbreviated `--open=<cmd>` each run their command, the risk D28
  states. D29: the four renders (shape and plan, new and resumed) each hold the branch
  paragraph once, with `factory/<the task's 8 hex>`, before "Work through these steps"; the resumed plan prompt has it
  right under "## The steps". D30: R16's report tools exactly (`Edit(local_state/**)` allowed, NotebookEdit alone
  disallowed); the rendered report, with a head and without one, names `local_state/factory-note.md` and the Write
  tool, holds exactly `glab mr note create factory/<8 hex> < local_state/factory-note.md` once, in a flush-left block,
  and names neither `--message` nor the old heredoc's delimiter; with a head, step 2 writes the file before the command.
  D32: `forge` of every repo in `repos.toml` follows its URL's host; an unknown repo or host is an error, and a render
  for it a `RenderError` naming the repo; `task.forge` is in the context. implement, fix and report
  rendered on every path (implement new and resumed; fix with a review and without one, resumed and not; report with a
  head and without one) hold no `glab` for shibuihq and no `gh pr` for runtime. For shibuihq: implement, new and
  resumed, holds the pull-request sentence once, every `gh pr` command of D32's table in its step 5 (create, list,
  edit, ready, ready `--undo`, view) with the description from `local_state/factory-pr.md`, and `gh pr checks` as step
  4's probe example; fix, with a review and without, resumed and not, holds the sentence once, `gh pr view` in the
  not-resumed context line only, `gh pr checks` in step 3, and `gh pr edit` and `gh pr view` in step 4; on each of
  these six paths, the draft fallback (`Draft: `, both refusals, `gh pr ready --undo`, the prefix kept until ready in
  implement's step 5, with the title from its `gh pr list` rather than a read of its own first (its prompt holds no
  `--json title`; decision 6's "Read the MR with `gh pr view B`", with `--json url,title,body,isDraft`, stays), and in
  fix's step 4, with the title read first with `gh pr view --json title,isDraft`, the prefix removed on ready,
  `isDraft`, `gh pr ready`, the note in implement's `handoff` or fix's `questions`) each sentence once, in D21's steps
  and in order. report with a head reads `gh pr view factory/<8 hex> --json headRefOid,statusCheckRollup` once, holds
  the three cases and the lists of what passed and what failed in step 1, in order, writes the note's file before the
  command, and holds `gh pr comment factory/<8 hex> --body-file local_state/factory-note.md` once, in a flush-left
  block; without a head, no `gh pr view`, `pipeline` `none`, and the same block once. R16's report tools exactly;
  report's schema's `posted` and `pipeline` descriptions name neither `glab` nor `gh`, and its fields, types and
  `required` are as before. D34: the context's `linear_issue`, none without one, which a template tests under
  `StrictUndefined`; with an example issue, the six implement and fix cases of `tests/factory_prompts.py` on both
  forges (runtime and shibuihq) hold the `Closes` line's instruction once, in their MR step, every match of
  orchestrator R36's pattern (any case) and of a Linear ID of any key is the task's, and nothing else of the prompt
  changes; the other cases render as without one; rule 1's words; no playbook file names an issue ID. D35 to D37:
  review's `kind` enum and fix's dispositions' are `code`, `test`, `docs`, `precision`, `wording`, in this order;
  `counts` requires the five; review requires `mutations`, each item `file`, `line`, `change`, `command` and `caught`
  (a boolean), and refuses a sample without it; fix's `outcome` enum is `ask`, `nothing_to_fix`, `prose_only`,
  `fixed`; the Linear adapter's counts name the five. The outcome order: `wording` and `precision` fixes, alone or
  together, and beside a finding sorted `reject` or `leave`, give `prose_only`; a `docs` or `test` fix beside them
  gives `fixed`; `ask` still wins; the rendered fix prompt states the order once and names no `wording_only`. The
  rendered review prompt, round 1 (`high`) and a later round (`medium`): the test-gap step once, as step 4, between
  taking the skill's findings and the sort, its sentences in order (the skip on `lost`, no file whose path holds
  `commit` or `push`, the cap of 3, the narrowed test run, `git checkout -- <file>`, `git diff --stat` empty,
  `mutations`, a survivor a `test` finding, a caught one (a covering test failed) none, whatever was skipped beside
  it, a run with skipped covering tests and none failed taken as not run, the condition for a gap not run); the five
  kinds' definitions once, in the sort (step 6 since D41), in order; the intro allowing only those mutations and
  ending the turn at step 7 (D41); R16's tools, model, effort and limits. The rendered fix prompt holds the `precision`
  sort and the
  surviving-mutation sort in its `fix` bullet, after D22's `wording` sentence, and the kind rule after the four
  sorts, each once. Rule 6: `lost` first, then `counts` all 0 to `start_job report` whatever the `extraction`, then
  `start_job fix`; after a fix, `nothing_to_fix` or `prose_only` to `start_job report`; no `wording_only` in the
  prose. report renders a round with a `precision` finding, and an older result without `counts.precision` or
  `mutations` with 0 precision, its counts line naming the five kinds. D38 to D41 and D44: the workspace file holds
  the rule's title and its three sentences once each ([worker](worker.md) R23's test); plan's rendered prompt, new
  and resumed, holds the pointer once, in step 2, and its whole step 3 once (D39, D44); implement's, new and resumed,
  the pointer once, in step 2, and its old sentence no more; fix's, on its four paths, the pointer once, in step 1.
  `tests/factory_prompts.py`'s second fix round (implement, review, a fix that sorts a `code` and a `test` finding
  `fix` and others `reject` and `leave`, review, then fix) renders, after the sorts, the previous round's fixed
  findings (file, kind, finding) and not the others, and the rule once, its sentences in order (`code` and `test`,
  simplify with `evidence`, or `ask` naming the alternative, the kinds outside it); a first round, a fix without a
  review, and a fix after a round that sorted nothing `fix` render neither; a third round lists only the second's
  fixes. fix's `fix` bullet holds the workspace file's rule in D22's list and the sort of over-building once each.
  The rendered review prompt, round 1 and a later round: step 4's rule for code no spec requires once, after the
  survivor sentence; the over-building step once, as step 5, with its skip on `lost`; the sort as step 6 and the
  return as step 7; the hardening item once, right after the spec's decisions, with its limit.
- **A5** The version (R6) changes when a file changes and not otherwise.
- **A6** `task_template` (R4, R5): the `job` playbook loads without a schema file; a second template, a schema file or a
  `router_fields` in such a playbook is refused; a later job's prompt is the newest reply's text, unrendered (a reply
  holding `{{` stays as it is).
- **A7** (D42) software-change's prose: rule 7's stint's limits with the front matter's values and "per stint", its
  sentence on the stints and `at_limit`, the reply paragraph's stint's limits, and rule 8's total cost; the router's
  prompt in a task's second stint (`tests/factory_prompts.py`'s `router_prompt`) holds the frame's `at_limit`
  sentence, rule 7's and rule 8's, and the task's stint start and cost beside its total; a report rendered after a new
  stint's start sums every job of the task; a job's budget (R8) is what is left of the stint's.
- **A8** (D43, R8) A gamble2sql job gets `shibui-finance` in `tools.mcp_servers` and `mcp__shibui-finance` in
  `tools.allowed_tools`, after its template's own entries, of software-change's implement and of the `job`
  playbook's task template; a job of runtime, gamble-infra, shibui-workflow and caddy-jsonrpc-matcher gets its
  template's `tools` as they are, of both; a template that already names the server, with its rule (a playbook built
  in a temporary directory) or without it (a task template), has each exactly once.

Integration runs, in Compose, on the image, recorded at the time with their evidence; I1's and I2's
records are in !73's description and `local_state/factory-design/runs/m3/RUNS.md`:

- **I1** (O1, O2) The review template through the factory, on a test branch of runtime with two planted bugs in two
  commits (as [worker](worker.md) I6): two tasks of the `job` playbook whose job templates are software-change's
  `review` job as R7 and R8 render it, round 1 (no earlier review: the merge-base) and round 2 (an earlier review whose
  `head` is the first commit, and a finished fix whose `review` names it), rendered by a helper of the run (R17's Grep
  path needs no session ID, so the rendered prompt holds for the job's own session). Round 1 reports both bugs, round 2
  only the second commit's; the findings come from the skill's text or the transcript, as `extraction` says; no
  `shibui-workflow:code-review` in the stream. On Opus 5.5.
- **I2** GAM-214's acceptance (D15): `#runtime/software-change` in the TUI with the task "`srt session pull` ends with a
  clear error and its own exit code, not a traceback, when the session isn't in S3 or AWS fails" (M2's follow-up C-3);
  shape with at least one reply, `/go`, the plan approved by `/approve`, implement opens an MR, the review loop runs to
  its stop rule, the report is on the MR. Shown: each decision (action, reason, verdict, cost), each job's template,
  session and cost, the MR naming no Linear issue, no merge or approval by the factory.

## Stops

- A playbook or template that would need orchestrator code of its own (principle 7).
- A finding of I1 that breaks D10's mechanism (for example, the findings reaching neither the result text nor the
  transcript): that is a decision for Christian.
- A table or a contract field for one workflow.
