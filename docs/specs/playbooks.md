# Playbooks

- **Milestone:** M3, Linear GAM-214; M4 (a task's Linear issue in implement's and fix's prompts, D34,
  [linear](linear.md) R41, R43, R44).
- **Status:** its row in [README.md](README.md) ("The specs").
- **Code:** `playbooks/<name>/` (the playbooks, built into the image), `src/shibui_runtime/factory/playbooks/` (loading,
  checking and rendering them; used by the orchestrator, the API and `srt replay`),
  `src/shibui_runtime/factory/template.py` (a task's job template, which the `job` playbook renders, R4, and `job_spec`,
  the spec the API checks it with; [api](api.md) D3). Who runs them: [orchestrator.md](orchestrator.md) (the router, the
  guards); what a job is: [worker.md](worker.md); the job spec: [contracts.md](contracts.md).

## The task

A playbook is a kind of work: its phases, the templates it may start, when to stop and when to ask, in prose for the
router, and in front matter what the guards enforce (DESIGN.md "Playbooks", principle 7). A template is one job's
prompt, result schema, session mode, tools, model and limits. This spec says how a playbook is written, checked and
rendered into job specs, and what M3's three playbooks hold: `question` (a plain prompt), `job` (M2's job template) and
`software-change` (from spec to MR through the review loop), plus two small test playbooks for the integration runs.
The orchestrator's code knows none of them. A workspace may add playbooks of its own in this format, in its conf
directory's `playbooks/` (R1), each with its own spec.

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
  `resume` resumes on every decision (D18).
- **D4** A template declares its retry of a lost job: `none`, `fresh` (a new session) or `resume` (the session the
  lost attempt wrote to). A killed container has usually uploaded nothing, so a `resume` retry then fails with
  `session_restore` and goes to the router (proposed with this spec; Christian, Nov 3 2026).
- **D5** A task's phase is its newest job's template's `phase`; its spec is the newest value of the result field a
  template names as `spec_field`, and its first message until there is one (proposed with this spec; Christian, Nov 3
  2026).
- **D6** A template of several steps says not to end the turn before the last one, and its result schema asks what
  each step did (proposed with this spec; Christian, Nov 3 2026): a job can end after its first step with a result that
  passes its schema and hides the rest.
- **D7** A task carries a playbook, which replaces M2's job template ([api](api.md) D3). The `question` playbook (one
  read-only job on a smaller model than the default's, resumed for replies) replaces the default template
  ([clients](clients.md) D5), which named no model and so ran on Opus. The `job` playbook runs a job template the task
  carries, as M2 did, so run templates and experiments need no image rebuild (Christian, Nov 3 2026). A playbook says so
  in its front matter (`task_template`), so neither the API nor the orchestrator names `job`, and the default playbook
  is a setting (found by the spec check, Nov 3 2026: naming it would be workflow in code, DESIGN.md principle 7). The
  `job` playbook stays (Christian, Nov 15 2026, GAM-290): 18 tasks ran on it from Nov 11 to 14 2026, all through
  `srt submit --template`.
- **D8** software-change's models, efforts and limits are Christian's (Nov 3 2026; per stint, Nov 13 2026, D42): the
  largest model for shaping, planning, implementing, fixing and reviewing, smaller ones for research, ask and the
  report; a stint's jobs and cost (Claude Code's estimate; on the OAuth token it measures usage) capped
  ([orchestrator](orchestrator.md) R41). The values stand in the front matter alone (D46). A job's time limit is at
  most 3 hours ([api](api.md) D7). No template sets a job's own budget, so a job's is what is left of the stint's
  ([orchestrator](orchestrator.md) R37).
- **D9** Christian's two approvals are guards, declared in the playbook's front matter: `plan` needs his approval of
  the newest `shape` job (the spec), and `implement` his approval of the newest `plan` job (DESIGN.md "Guards")
  (Christian, Nov 3 2026). An approval is tied to the job it approves ([orchestrator](orchestrator.md) D15), and `fix`,
  which has the same tools as `implement`, needs the plan's approval too, so no job with full tools runs before it
  (found by the spec check, Nov 3 2026).
- **D10** `review` runs Claude Code's built-in `/code-review` and reads its output (Christian, Nov 3 2026). In its own
  clone the job moves git's base to the round's start (`git reset --soft <base>`), so the skill's "current diff" is the
  round's changes; it runs the skill through the Skill tool, takes the findings from the skill's result, and sorts "Not
  findings" into `suppressed`. Four conditions, from a check with Haiku on Claude Code 2.1.316 before M3 and from I1
  on Opus 5.5: the review job may run
  any Bash command but edits, commits and pushes, since the skill reviews whole files, beyond the round, when its own
  diff command is refused; the skill is named exactly, `code-review`; the findings come from the Skill tool's result
  text, with the subagent's transcript as the fallback, and a review that finds them in neither, without the skill
  saying it found nothing, says so (`extraction` `lost`), and the loop asks Christian instead of ending as clean (found
  by the spec check, Nov 3 2026); and the skill's arguments state the round's scope (the staged diff; earlier commits
  for context only), since the job's clone has no upstream (Christian, Nov 3 2026). The plugin left the image on Nov 6
  2026 ([worker](worker.md) D26; D33); the skill's exact name stays a condition. Since D37 the job's Bash also edits:
  it applies the mutations of step 4 and undoes each, its only edits, so a deny rule for edits through Bash would
  disable that step.
- **D11** A target repo's `.factory/` (DESIGN.md "Playbooks") is not in M3: software-change holds the defaults (the
  skill's level by round (D31), review's limit of rounds, the checks the repo's CLAUDE.md names); `.factory/` comes with
  gamble's in M6 (GAM-202 point 6) (Christian, Nov 3 2026).
- **D12** software-change ends with a `report` job that posts one note on the MR, and marks the MR ready (D54), then
  `complete`. Nothing goes to Linear before M4 (proposed with this spec; Christian, Nov 3 2026).
- **D13** software-change caps each template's jobs and its jobs in all, per stint since D42; the values are its
  front matter's (D46). A `fix` result names the round's outcome (`nothing_to_fix`, `prose_only`, `fixed`, `ask`;
  `wording_only` until D36), from which the playbook's prose takes the stop rule; review's limit is a guard (proposed
  with this spec; Christian, Nov 3 2026).
- **D14** An MR's branch is `factory/<the task's 8 hex digits>` (proposed with this spec; Christian, Nov 3 2026).
- **D15** The integration runs: two test playbooks on a small model show the router, the guards, the approvals, the
  retry and the replay; GAM-214's acceptance is one real runtime task through software-change on its own models
  (Christian, Nov 3 2026).
- **D16** A refused message ([orchestrator](orchestrator.md) R6a) is not in the rendering context: it changed nothing,
  so a prompt that takes the newest reply (`question`, a `task_template` playbook's later job, R4, R11) never takes one
  the factory refused, as a reply sent while a decision was due is (taken while implementing, by the implementing
  session, Nov 3 2026).
- **D17** The checks of R5 are stricter than a schema's: a `tools` or `limits` field the contracts don't know is
  refused, since the contracts' models ignore it (contracts R9) and a misspelt deny list would be lost without a word;
  so is a file in the folder that is neither `playbook.md` nor a template's prompt or result schema, a template named
  twice in `templates`, and a `per_template` limit that isn't positive (taken while implementing, by the implementing
  session, Nov 3 2026).
- **D18** plan resumes the newest plan session a job reported, on every decision, as shape, implement and fix resume
  theirs: `session: {resume: [plan]}` (Christian, Nov 15 2026; it replaces Nov 4's rule, under which plan resumed
  only when a reply started it, through a resume's `on` and the kind of the decision's trigger). Why: of the 47
  approvals since Nov 11 2026 none was a rejection, and every second plan came after a reply, so the rule's other
  case didn't occur; a resumed plan costs little, while a new one reads the repo again.
  - The cost: a rejected plan is revised in its own session, and a plan after a `research` or an `ask` job resumes
    too. The first plan, and a plan while no plan job has reported a session (a setup failure, or lost twice), gets a
    new session (R9); [orchestrator](orchestrator.md) R29's `fresh` retry of a lost plan does too.
  - The router still can't choose a session mode (D3, DESIGN.md "Guards"), and no code names a playbook or a template
    (DESIGN.md principle 7).
  - The chain: a resumed job writes to the session it resumes, so plan 3 resumes plan 2's session, which holds plan 1.
    implement resumes the newest plan's session.
  - The resumed prompt (R17) opens with Christian's newest answer, a `reply`'s or an `approval`'s text (a rejection's
    included), and asks for the whole plan again, not a diff, since the approval's question shows `summary`; when the
    job whose session it resumes failed, it says so and asks it to finish the plan. It ends with the spec and the plan
    being revised, for a session that doesn't hold them: a lost resumed plan's retry (`fresh`, unchanged) runs that
    rendered prompt in a new session.
- **D19** implement and fix don't wait for the branch's pipeline, and the report reads it once (Christian, Nov 4
  2026): a job's own wait for the pipeline can run until Claude Code's Bash limit.
  - After the push, implement and fix don't wait for or poll the branch's pipeline, whatever the repo's CLAUDE.md says
    about a green pipeline before a merge. They run the checks the repo's CLAUDE.md names.
  - The report reads the pipeline of the MR's head, the `head` of the newest finished implement or fix, once:
    `glab ci get --branch factory/<8 hex> --output json` (it only reads, and its JSON has the pipeline's `id`, `status`
    and `sha`), with no second call and no wait. It states it in its result's `pipeline` and in the note's `Pipeline:`
    line (R16, R17). For a branch without a pipeline glab exits 1 with "no pipeline found for branch …", which counts
    as `none`.
  - Without a finished implement or fix there is no head: the report runs no command, `pipeline` is `none`, and the
    note says that no implement or fix reported a head.
  - The router's rules don't read the pipeline: the task completes after a posted note, whatever the pipeline's
    status, and Christian sees the pipeline on the MR before he merges. Neither `playbook.md` nor the router's frame
    names it.
- **D20** Three prompt lines (Christian, Nov 4 2026). The tools stay as they were, but report's allow
  `glab ci get` (D19).
  - implement and fix stop every background command they started before returning the result (`TaskStop`, or
    `kill`): a background command's notice starts another turn after the result, the worker kills that turn, and the
    next resume's total leaves that run out, so that resume is undercounted ([orchestrator](orchestrator.md) D30).
  - implement and fix read the MR with `glab mr view` and change its title and description with `glab mr update`,
    never `glab api`: the deny rule `Bash(*glab api*merge*)` refuses every `glab api` call on an MR's URL, which holds
    `merge_requests`.
  - shape and plan read files with Read, Grep and Glob, which need no permission, and run Bash only for `git log`,
    `git show`, `git diff` and `ls`, in their checkout (no `git -C`). The line stands in the part of the prompt the
    new and the resumed render share. D24 adds `grep`, `head`, `tail` and `wc`, and what makes a call refused.
- **D21** implement's and fix's `checks` show the state of the pushed head (Christian, Nov 4 2026). They list only the
  checks the repo's CLAUDE.md names, each run once after the final commit; earlier runs while the job worked, and
  other commands (probes such as `glab ci get`, single test files), don't go in. A final run that fails means the work
  isn't done: the job fixes it and runs it again, or stops and asks in `questions`, the MR a draft (D54). With every run
  recorded, failing ones among them, the router's implement rule (a check whose `exit_code` isn't 0) gave the same
  data two decisions; with `checks` holding only the final runs, a failing one means the head fails.
  - The final run comes after the commit and before the push, in the step that commits (implement's 4, fix's 3); the
    earlier step's runs are the job's own: a prompt that asked for the run in the step before the commit had it
    recorded for a tree that wasn't yet the commit.
  - fix keeps one commit per round, so a failing final run is fixed in that commit before the push: `git commit
    --amend` on the round's own, unpushed commit, and a new commit when the round had nothing to commit, since its
    head is then an earlier round's pushed commit, whose amend couldn't be pushed without force. The router's rules
    after a fix read its `questions`, not its `checks` (R18), so a fix that stops on a failing final check pushes its
    commit and names it in `questions`; a round without a commit pushes nothing and checks the branch's head. Who
    makes the MR a draft, and when: D54.
  - Each implement and each fix round runs the checks once more on its final commit, even when its last working run
    saw the same tree: the rule as Christian decided it. Recording that last working run when nothing changed since is
    a follow-up for him.
  - Who makes the MR a draft and who marks it ready: D54, which replaced this decision's rule (a draft when a job
    stops, ready when the work is done) on Nov 23 2026.
- **D22** A fix round fixes only what breaks something written down (Christian, Nov 4 2026). It reproduces every finding
  first, then sorts it: `fix` when it holds and breaks the task's spec or decisions, a requirement, decision or
  acceptance item of the repo's specs, the repo's CLAUDE.md, a check, what the MR's own change says it does, the
  workspace file's rule *Build the least that meets the spec* (code that does something the spec doesn't ask for,
  D41), or a text that disagrees with the code or the record, with the reproduction and the change as its evidence;
  `leave` when it holds but breaks nothing written down (an edge case on a path no requirement names, a refactor, a
  cleanup, a text that could read better, a test that could be stronger); a `wording` finding is `fix` only where the
  text is false or contradicts the spec. `reject` and `ask` as R17 has them; D13's stop rule and caps stay. With `fix`
  meaning "it holds", review loops ran to their caps, since fixing true but minor points added code or prose the next
  round found new points in. D36 makes a `precision` finding that holds `fix`, D37 adds the sort of a
  surviving mutation, and D41 the workspace file's rule and the sort of over-building.
- **D23** The front matter's approvals decide when the router asks for one (Christian, Nov 4 2026). R18's rules after a
  shape and a plan, and its caps, ask for a shape's or a plan's approval only when an approval rule of the front matter
  names that template as its `after`; without one, the shape's rule starts the plan, the plan's the implement, and the
  caps ask what remains. A variant playbook, or later a repo's `.factory/` (D11), drops an approval with one
  front-matter line and no prose of its own; guard 2 refuses an `approve_job` of a template no rule names, and guard 4
  still holds the rules that stand ([orchestrator](orchestrator.md) R33). software-change keeps its three approvals
  (R15); relaxing its plan approval is Christian's call. No code names a playbook or a template (DESIGN.md principle 7);
  the condition is prose the router reads against the input's `playbook.approvals`. The templates' prompts still say
  that Christian approved (implement's first line, for example), so a variant that drops an approval rewords those
  prompts itself.
- **D24** shape and plan run read-only `grep`, `head`, `tail` and `wc` in Bash too, and their prompts say plainly what
  makes a Bash call refused (Christian, Nov 4 2026): each refused compound command costs a turn. The tools
  line names the eight commands, in the checkout (no `git -C`): one command per Bash call, or a pipe of allowed
  commands; a `;`, `&&`, a loop, a `cd` or a variable assignment makes the whole call refused; to search many patterns,
  the Grep tool once per pattern. research keeps its read-only tools and the web, and ask keeps none. D28 adds `git
  grep`, and names Read, Grep and Glob in `allowed_tools`.
- **D25** Replaced by D47 (Nov 15 2026): scratch files under `local_state/`, never under `/tmp`, are the workspace
  file's rule.
- **D26** A reply that only asks a question is answered, and the gate kept (Christian, Nov 4 2026): the router answered
  such a question on its own judgment, against the rule that fitted, and a rule read two ways gives the same data two
  decisions.
  - A rule of `playbook.md`, right after the one about a reply that asks to end the task and before shape's: a message
    of kind `reply` that only asks a question and asks for no change (about a job's result, the spec, the plan, a
    finding or the router's own question). A rejection's or an approval's text, a reply that asks for a change or mixes
    a question with a change, and an answer to a job's questions that also asks something follow the rules as before
    (for a plan, `start_job plan`, which resumes its session, D18); so does a reply that comes with files
    ([inputs](inputs.md) R12).
  - When the input holds the answer: `ask_user`, the answer taken only from the input and saying where it comes from.
    When it doesn't: `start_job ask`, with the question as `params.question` and as `source_job` the job the question
    is about (for the spec the newest finished `shape`, for the router's question about a failed job that job,
    otherwise the job the question names, or the newest job), one that ended and reported a session (guard 2); without
    one, or at ask's or the stint's limits (the caps, D42), `ask_user` saying so. After that `ask` job: `ask_user` with
    its `answer`, never a second `ask` for the same question, or naming its failure, so applying the rules again after
    it (the introduction) can't loop.
  - Every `ask_user` of the rule names the job the task's newest `question` message names (`approves_job_id`) as
    `approve_job`, and none when it names none, so `/approve` and `/reject` still answer the open approval
    ([orchestrator](orchestrator.md) R9). Guard 2 accepts it: the job is still the newest finished job of its
    template, also after an `ask` job in between ([orchestrator](orchestrator.md) R33). The rules after a shape, a plan
    and a reply once an implement exists point back to it, as the last does for a reply asking to end the task.
  - It is prose only: neither the router's frame, the guards nor the orchestrator has code for it.
- **D27** shape and plan run without the GitLab and GitHub tokens, `credentials: false`, as review does (Christian, Nov
  4 2026). D24's `grep`, `head`, `tail` and `wc` let them print files outside the clone, the global git config where
  the tokens sit among them ([worker](worker.md) R4), and they need no token: they neither push nor open an MR.
  - In the worker, every clone is full ([worker](worker.md) D9) and made with the tokens; [worker](worker.md) R32
    then runs `make init` and Claude Code without `GITLAB_TOKEN` and `GITHUB_TOKEN`. The global git config holds no
    token ([worker](worker.md) R4, D32): git reads the tokens from the environment, which these jobs lack. runtime's
    `make init` needs no token (`uv sync`, no git sources in `pyproject.toml`); the other target repos' first shape job
    shows theirs.
  - Their new prompts' intro sentence says the checkout has no GitLab or GitHub credentials, as review's does; the
    resumed prompts don't repeat it, since their session saw the intro.
  - implement, fix and report keep their tokens: implement creates the branch, commits, pushes and opens the MR
    (`glab mr create`); fix pushes each round's commit and updates the MR (`glab mr update`); report posts its note
    (`glab mr note create`) and reads the pipeline (`glab ci get`). Their front matter sets no `credentials`, which
    defaults to `true` (contracts' `ToolPolicy`). research and ask keep their tools and credentials.
- **D28** shape's and plan's `allowed_tools` name `Read`, `Grep` and `Glob`, and `Bash(git grep *)` (Christian, Nov 5
  2026): their prompts promised Grep and Glob, but the jobs didn't have them, since Claude Code offers Read without its
  being named, but Grep and Glob only when `--allowedTools` names them (Claude Code 2.1.316), and their `git grep`
  was refused.
  - Both templates' allow lists name `Read`, `Grep`, `Glob` and `Bash(git grep *)` beside D24's commands. The prompts'
    "Read files with Read, Grep and Glob, which need no permission" and "use the Grep tool once per pattern" stay, and
    are now true; their list of Bash commands names `git grep` too, still in the checkout (no `git -C`) (R17).
  - No other template's tools change. review allows Grep and Glob already, and ask disallows them; implement, fix,
    report, research and `question`'s `answer` don't promise them. research, with its read-only tools, has Read and
    neither Grep nor Glob, as it had in fact.
  - Read, Grep and Glob, once allowed, can read outside the checkout in the `default` permission mode, and `git grep
    --no-index` can as `grep` can: no worse than D24's `grep` and `head`.
  - But `git grep -O<cmd>` (`--open-files-in-pager=<cmd>`) runs `<cmd>`, with the matching files as its arguments, and
    so do a bundled `-nO<cmd>` and an abbreviated `--open=<cmd>`, so a deny list naming `-O` and
    `--open-files-in-pager` wouldn't hold, and `Bash(git grep *)` lets shape and plan run any program, writes included,
    which nothing they could run before did (A4 shows it with real git). Christian kept `Bash(git grep *)`
    as it is, with no deny entry (Nov 5 2026): shape and plan run without tokens (D27), but can read, and with `git
    grep -O` use, what [worker](worker.md) D18 says a job's commands can read (the worker's own `/proc/<pid>/environ`).
- **D29** shape's and plan's prompts name the MR's branch, `factory/{{ task.short }}` (D14), fixed by the factory
  (Christian, Nov 5 2026): a plan made up a branch of its own. implement names the branch, and review, fix
  and report clone it, but shape.md and plan.md never mentioned one, and implement resumes plan's session, so it would
  see both names.
  - The paragraph, the same in both: "The MR's branch is `factory/{{ task.short }}`, fixed by the factory; implement
    creates it. A spec or a plan names no other branch, and a plan's steps create none." It stands in the part the
    new and the resumed renders share (R17): in shape.md after the new/resumed split, before "Work through these
    steps"; in plan.md under "## The steps".
  - Nothing outside the prompts changes: no guard, no MR-guard check, no router prose. A check of the branch implement
    or fix reports was left out (Christian, Nov 5 2026): it would name a result field and software-change's branch
    convention in `router/guards.py`, against DESIGN.md principle 7; a wrong branch already fails loudly at review's
    clone, before Claude starts; and the prompts now remove the cause.
- **D30** report writes its note to a file in `local_state/` and posts it from stdin (Christian, Nov 5 2026): to match
  a command against `Bash(glab mr note *)`, Claude Code parses it first and refuses a command it can't parse, and a
  long note inside the command (as `--message` with a heredoc) fails that check, while a redirect from a file passes
  (on Claude Code 2.1.316 a note of 6,245 characters ran inside the command, and one of 10,010 was refused; `--message
  "$(cat <file>)"` was refused whatever was allowed).
  - glab reads the note's body from stdin when `--message` is absent (`glab mr note create 123 < plan.md`, the help's
    example). The worker creates `local_state/` in every clone ([worker](worker.md) R9, D24), and it is never
    committed (D47).
  - The decision: report writes the note with the Write tool to `local_state/factory-note.md` in the clone, as one file
    holding the note and nothing else (from its `## The factory's report` line to its end; with a head, the token
    `FACTORY_PIPELINE` replaced first, D19), then posts it with exactly `glab mr note create factory/{{ task.short }} <
    local_state/factory-note.md`, nothing added. `posted` is whether that command succeeded, and `note` the text
    posted, or the note and the command's error. The workspace file says why (D47): Claude Code refuses a Bash command
    it can't parse, and a note inside the command fails that check once it is long. The rendered prompt names
    neither `--message` nor the heredoc's delimiter, not even to forbid them. Without a head, "run no other command"
    stays: the Write call is a tool call, not a command.
  - The tools: an `Edit(local_state/**)` rule lets the Write tool write the note's file, and the posting command is
    allowed. Edit and Write left the deny list: a deny rule wins over an allow rule, so a bare `Edit` or `Write` there
    could refuse the Write call that `Edit(local_state/**)` allows. A write anywhere else matches no allow rule, and in
    a headless job an unmatched call is refused. `permission_mode` stays `default`, without `acceptEdits`, and
    `credentials` stays true (D27).
  - Unchanged: the note's text and rendering, step 1's `glab ci get` (D19), report's result schema and
    `router_fields`, and the other templates. The note is neither shortened nor split.
- **D31** review's step 2 passes the built-in `code-review` skill the level `high` for a round over the whole MR and
  `medium` for a round over fix commits, chosen from the same base as the round's diff (R17); the job's own effort, its
  template's front matter's, is the same in every round; D11 had `medium` for both (Christian, Nov 6 2026). Everything
  else about the review stays: its rounds (D13), its limits, model and tools (the front matter) and its result schema,
  fix's rule (D22), and what a round reviews, round 1 the whole MR and a later round the changes since the previous
  reviewed round (whole-diff rounds rarely come back clean, so every task would run to review's limit); never `max` or
  `ultra` (DESIGN.md "Job kinds").
  - Why not `high` in every round (Christian, Nov 6 2026): a later round reviews only fix commits, and round 1 is the
    only look at the whole MR, so depth pays there. At `high`, which aims for several findings and also surfaces
    unverified candidates, even a small fix commit could draw findings, and tasks would run to review's limit.
    `medium` lets the loop end. The evidence, up to Nov 6 2026: at `medium`, 23 review jobs took on average 1.6
    minutes, $0.85 and 2.0 code findings a round; at `high`, on one security MR reviewed in an interactive session
    (not a factory run, whole-diff rounds), 11 to 14 findings a round, among them a forged task status past the
    broker's permissions that every test passed. One MR, and no dollar figure for a `high` round yet: the setting is
    provisional.
  - If most of the new findings get rejected or left over the next tasks, the setting goes back to `medium`.
- **D32** software-change works on GitHub repos as it does on GitLab repos (Christian, Nov 6 2026: in the end the
  factory works with both): implement, fix and report named only `glab`, so a task on shibuihq, the one target repo on
  github.com, failed at the MR step. D32 extends D19 to D30 to GitHub; they stay as written. Checked by hand on Nov 6
  2026 in the image: gh 2.103.3 has every flag of the commands' table below, and the jobs' GitHub token, a classic PAT
  with the scopes `notifications`, `read:org` and `repo`, may open PRs. The draft and ready flags of the table's last
  two rows were checked on Nov 23 2026, in glab 1.128.0 and gh 2.104.0 (D54).
  - `task.forge` (R7) is `github` or `gitlab`, from the host of the repo's URL in the factory's `REPO_URLS`
    (`github.com`, `gitlab.com`; `forge()` in `repos.py`). An unknown repo or host raises, and never defaults to
    GitLab; a render for it is a `RenderError` naming the repo, the decision's verdict. There is no setting, no
    `.factory/`, no task field and nothing in the contracts: a new repo needs only its table in `conf/repos.toml`
    ([worker](worker.md) D29).
  - implement, fix and report choose each forge's commands by `task.forge`, in the same steps.
  - The words stay: `mr_url`, `mr_title`, `mr_description`, `mr_fields`, `playbook.md`'s prose, the router's frame and
    "the MR" in the prompts. On GitHub, one sentence of implement's and fix's intro says that "the MR" is the pull
    request of the branch. Results keep their fields, types and `required`.
  - Not through shibui-workflow's `submit` skill: it only creates the MR, targets the default branch rather than the
    task's ref, and prefixes commits with `auto:`. The workspace file says that the skill doesn't apply (D47).
  - The commands: on GitHub each takes the place of the GitLab one, in the same step (B is `factory/{{ task.short }}`,
    R the task's ref).

    | GitLab | GitHub |
    |---|---|
    | `glab mr create --source-branch B --target-branch R` | `gh pr create --head B --base R --title <t> --body-file local_state/factory-pr.md` |
    | `glab mr list --source-branch B` | `gh pr list --head B --json url,title` |
    | `glab mr update` (title, description) | `gh pr edit B --title <t> --body-file local_state/factory-pr.md` |
    | `glab mr view B` | `gh pr view B` |
    | `glab mr note create B < local_state/factory-note.md` | `gh pr comment B --body-file local_state/factory-note.md` |
    | never `glab api` on the MR | never `gh api`: the job's deny list refuses it |
    | `glab mr update B --draft` (make it a draft, D54) | `gh pr ready B --undo` |
    | `glab mr update B --ready` (mark it ready, D54) | `gh pr ready B` |

    The PR's description is written with the Write tool to `local_state/factory-pr.md` and passed with `--body-file`,
    as report's note is (D30): a long text inside a command fails Claude Code's parser. The probe example of
    implement's step 4 and fix's step 3 (D21) is `gh pr checks`. implement's and fix's deny lists already named `gh pr
    merge`, `gh pr review` and `gh api`, and don't change.
  - Drafts: replaced by D48, a `Draft: ` title on both forges; in software-change by D54, the forges' own drafts, and
    in a workspace's playbook by D54's GitHub commands.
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
  - Not in scope: branch protection, CI or any setting on shibuihq (the token can merge; as on GitLab, deny lists are
    best effort, [orchestrator](orchestrator.md) D16); a `--repo` flag or `gh repo set-default`, a follow-up only if gh
    can't find the repo from `origin`; a forge other than these two.
- **D33** review's guard against the plugin's command goes with the plugin, which left the image ([worker](worker.md)
  D26) (Christian, Nov 6 2026): `Skill(shibui-workflow:code-review)` left review's `disallowed_tools` (R16), and the
  sentence "Never use `shibui-workflow:code-review`: that is a different command." left step 2 of its prompt (R17). The
  skill is still named exactly `code-review` (D10), and the review's other tools, its limits and the rest of its prompt
  stay as they were.
- **D34** A task's Linear issue reaches implement's and fix's prompts ([linear](linear.md) D7, D13, R41, R43, R44;
  Christian, Nov 6 2026), so that the MR names the issue and Christian's merge closes it, while the MR guard takes it
  as the task's own ([orchestrator](orchestrator.md) R36).
  - R7's `task` gains `linear_issue`, none without one, so a template tests it under `StrictUndefined`.
  - implement's step 5 and fix's step 4, once each, outside the forge branches (D54): with an issue, the MR's title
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
    for a GitLab repo and a GitHub repo of the tests' fixture workspace (`alpha` and `beta`, [worker](worker.md) D29),
    every template that renders a prompt (software-change's on the paths a
    task takes; question, test-flow and test-guards; not `job`, which runs its task's template unrendered). With an
    issue, implement new and resumed, and fix with a review and without one, resumed and not, hold the line's
    instruction once, in their MR step, name no other issue, and change nothing outside that step; every other
    template renders as without one. Christian chose this one render over golden files checked in CI (Nov 6 2026).
- **D35** A finding's kind is one of five, each defined in review's prompt (proposed with GAM-247's spec; Christian,
  Nov 10 2026): findings about how a spec words a rule, sorted `docs` whether they were contradictions or matters of
  precision, kept a review loop going to review's limit.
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
  - The review loop's rule (R18): after a fix, a `commit` with `nothing_to_fix` leads to `start_job review` (its commit
    is unreviewed work); otherwise `nothing_to_fix` or `prose_only` leads to `start_job report` (the round's commit is
    the last; no review follows it), and `fixed` to `start_job review`. Code, test and contradiction (`docs`) fixes keep
    the loop going, as before. The rule reads the fix's sorting, as `wording_only` did: a `code` finding sorted `reject`
    or `leave` beside a fixed `precision` finding still ends the loop, since a `leave` alone never kept it going (D22).
  - No compatibility branch for `wording_only`: the review loop's rule reads a fix's outcome only in the decision right
    after that fix, so no task in flight is decided on an old value.
  - fix sorts a `precision` finding that holds as `fix` (Christian, Nov 10 2026: "a precision finding is real but
    cheap: one fix settles it"): the text is made exact, and nothing else changes. This amends D22's `leave` for "a
    text that could read better", for `precision` only. `wording` stays as D22 has it, `fix` only where the text is
    false or contradicts the spec; `docs` is `fix` under D22's "a text that disagrees with the code or the record".
  - `extraction` is about the skill only, and the review loop's rule decides a review on its `counts`: all 0 leads to
    `start_job report`, whether the skill found nothing (`clean`) or every finding is suppressed; a review whose skill
    was `clean` but whose own step found a gap (D37) leads to `start_job fix`, and that fix takes it as its review (R16,
    which asks for a finding outside `suppressed`, not an `extraction`). `lost` still asks Christian first.
  - report's counts line names all five kinds ("… docs, … precision, … wording") and sums them. A review result
    without `counts.precision` (one from a task still running when the image changes) renders 0, with `| default(0)`.
- **D37** Every review round looks for test gaps by naming mutations and running a few (Christian, Nov 10 2026: in
  software-change's review, and later in the lighter playbook's; the details proposed with GAM-247's spec; Christian,
  Nov 10 2026): a mutation that passed every test went unfound through a task's review rounds.
  - Where: a step of the review job itself, step 4, in every round (`high` and `medium`, D31), after the skill's
    findings are taken (step 3) and before the sort (step 5; step 6 since D41). It is not part of the skill's
    arguments: the rendered prompt holds it, while the skill's recipe is Claude Code's.
  - What: for each behaviour the round's staged diff changes, a change to the code that the tests wouldn't catch: a
    changed operator or constant, a dropped branch or call, `strip(_OWS)` to `strip()`. A round that changes no
    behaviour (docs or tests only) names none.
  - How: at most 3 per round, where a run is cheap, one at a time. Each is applied with Bash (the job's tools don't
    change: no Edit or Write, R16); only the tests that cover it run, the repo's test command narrowed to those files;
    the file is restored with `git checkout -- <file>`, since step 1's reset leaves the index at the branch's head;
    and `git diff --stat` (unstaged) is empty before the next mutation and before the job returns.
  - What it reports: a mutation that survives (the tests pass) is a `test` finding at the mutated line, its summary
    naming the change and the tests run, its failure scenario what a later change could break unnoticed. A mutation
    the tests catch is no finding. A gap not run (no cheap run: its tests need a service, or are too slow) is a
    finding only when no test reaches the changed line, as a search of the tests shows, and its summary says it was
    not run. A mutation is caught when a test that covers the change fails, whatever was skipped beside it; a failing
    test that doesn't cover the change catches nothing. A run in which no test that covers the change failed while
    some of them were skipped proves nothing: it stays out of `mutations` and counts as a gap not run, since a test
    that needs a service skips without it and the run still passes. pytest's `-rs` summary folds the
    skips a shared fixture raises into one line at the fixture, naming no test; runtime's CLAUDE.md names the run that
    names each skipped test (D47).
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
  - The review's tools, deny list, limits, model and effort stay as their front matter has them. A mutation whose
    command its deny list refuses doesn't run, and the round runs fewer. Until D50, the patterns refused the restore,
    `git checkout -- <file>`, of a file whose path holds `commit` or `push`, so step 4 mutated no such file; D50's
    narrow patterns let the restore through, and the step's sentence went.
- **D38** plan, implement and fix point to the workspace file's rule *Build the least that meets the spec*
  ([worker](worker.md) D27) (the rule's home Christian's, Nov 11 2026; the pointers proposed with GAM-253's spec;
  Christian, Nov 11 2026): an implement built more than its spec asked, and the fix rounds patched what it built until
  review's limit.
  - Each names the rule by its title, "(the workspace file's rule *Build the least that meets the spec*)", and none
    restates it: plan's step 2 asks for the simplest design that meets the spec; implement's step 2 says to keep to
    the spec and build the least that meets it; fix's step 1 says the same of the task's spec, with a review and
    without one. shape's, review's and report's prompts don't name it.
  - The worker writes the workspace file for every job ([worker](worker.md) D27, R31), so every job reads the rule,
    and no prompt carries a copy.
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
  2026): fix rounds patched one concern again and again, each building on the last.
  - The previous round is the newest finished `fix` whose `review` isn't empty. When this fix has a review and that
    round sorted a finding `fix`, the prompt shows "## The previous round" after the sorts: those findings (file, kind,
    finding), none sorted `reject`, `leave` or `ask`, and the rule. Without a review, without a previous round, or
    after a round that sorted nothing `fix`, nothing renders (the last case decided in the plan Christian approved,
    Nov 11 2026).
  - The rule: a `code` or `test` finding on code the previous round added or changed for the same concern isn't
    patched again. fix simplifies it (sorts it `fix`, removes or narrows the mechanism while the spec stays met, and
    says in `evidence` what it removed and which earlier finding it concerns), or sorts it `ask`, naming the simpler
    alternative in `evidence` and in `questions`; a `test` finding whose surviving mutation changes behaviour only for
    an input that can't occur is `leave` instead (D53), and so is a `test` finding about how closely a test checks a
    text (D59). `docs`, `precision` and `wording` findings are outside the rule: D36 ends a prose round, and a
    contradiction is still fixed.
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
  - The review's tools, deny list, model, effort and limits stay as their front matter has them.
- **D42** A playbook's limits count per stint ([orchestrator](orchestrator.md) D32, R41; Christian, Nov 13 2026). The
  first stint starts with the task; every reply of Christian's starts a new one with fresh limits, and an approval or
  a rejection starts none (D57; until Nov 25 2026 only a reply to a task that ended, or to a question the router asked
  at a limit, started one). So the limits reset on every reply during shape and plan too: shape's limit and the
  stint's cost bound only what runs between two of his messages. "Stint", not "round": a round stays the review
  loop's, a review and its fix (Christian, Nov 13 2026).
  - R2's `limits` count per stint; software-change keeps its limits (D8, D13), each per stint; the other playbooks'
    limits stay.
  - R18's caps name the stint's limits, say that the limits count per stint, that every reply of the user starts a
    new stint and that an approval or a rejection doesn't; the rule about a reply that only asks a question (D26)
    names the stint's limits.
  - The task's cost stays the total across its stints. The done rule's `complete` summary names it, `task.cost_usd`,
    across all its stints, so Linear's closing post shows it ([linear](linear.md) R29); the report's cost line already
    sums every job of the task, the earlier stints' included, and stays as it is (R17).
  - Prose only beyond the orchestrator's R41: the rule for a reply once an implement exists and shape's prose don't
    change. blog-post's caps and its reply cases say when a stint starts too, as D57 has them (its spec,
    `conf/docs/blog-post.md`, D17).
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
  R8) and `srt replay` show no job's `tools`, so only the store shows the merge. The
  templates and the API's check of a task's job template ([api](api.md) R5) don't change.
- **D44** A plan's `summary` ends with its questions written out in full, each as it stands in `questions`, or says
  that there are none, and never points to them elsewhere ("listed below", "see `questions`") (Christian, Nov 14
  2026, GAM-277). The question Christian sees is the router's, then plan's `summary` word for word (its `user_field`),
  then the approval line when the router asks for one ([orchestrator](orchestrator.md) D23, R34). "Your questions
  last" was read two ways: one plan wrote its question out, another pointed to it "below", where nothing followed.
  - The order stays (Christian, Nov 14 2026): the router's question first, then the summary, then the approval line.
    The task tables of `srt tasks` and the TUI ([clients](clients.md) R2, R5) keep showing the router's sentence, and
    someone reading the chat finds the question again at the end. Showing the question twice is accepted.
  - Rejected: the job's text first in the orchestrator's `_question`, which would put "## Design" where the task tables
    show a question; and dropping the questions from the summary, which loses the copy at the end.
  - Prose only (Christian, Nov 14 2026): plan's step 3, in "The steps" that the new and resumed prompts share, and the
    `summary` description in `plan.schema.json` say it; step 4 (`questions`) stays. The orchestrator, the router's
    prose, the Linear adapter, the clients and implement's prompt, which renders `summary`, don't change, and no code
    checks the summary's text.

- **D45** Code with no user goes, and what was written twice is written once (Christian, Nov 15 2026, GAM-290):
  - the router's model is a constant of the router package ([orchestrator](orchestrator.md) R32), not a playbook's
    `router_model`, which no playbook set;
  - the playbook's `description` leaves its front matter: nothing showed it. A template's stays: the router's input
    shows it ([orchestrator](orchestrator.md) R31);
  - R7's `latest`, which no template read, goes, and so do the loaded template's source and the playbook's list of
    files;
  - the check that a fork's source ended and reported a session is one function beside the check of `params`, which
    guard 2 ([orchestrator](orchestrator.md) R33) and R9 call, with one text;
  - the front matter's models refuse a template named twice and a `per_template` limit that isn't positive (R5, D17),
    with the error naming `playbook.md` and the field as before;
  - R7's `job.resumed` says whether the job resumes a session, in place of each template's own test of its session.

- **D46** The playbook files are the only home of a prompt's wording, and the front matter the only home of a
  template's models, efforts, time and turn limits and allow lists and of a playbook's limits (Christian, Nov 15 2026,
  GAM-290). This spec keeps the properties a playbook must keep (R15 to R18), and the tests check them by facts, a
  field, a value, a command or the order of named items, never by a whole sentence; no test copies a value of the
  front matter. One rule stood in up to six places: the prompt, the spec's decision, requirement and acceptance item,
  and the tests that pinned its sentences.

- **D47** `docker/workspace.md` and `conf/workspace.md` are the only home of the rules about a job's environment
  (Christian, Nov 15 2026, GAM-290; `uv run <tool>`, a pipeline's exit code and the `pgrep -f` pitfall added by
  [worker](worker.md) D35, Nov 18 2026; split into the factory's file and the workspace's rules by [worker](worker.md)
  D35, GAM-361, Christian, Nov 24 2026): the fresh clone at the job's ref, worked in directly; the rules for sessions on
  Christian's host that don't apply (worktrees, the main checkout kept on master, the submit skill, memory); scratch
  files under `local_state/`, never under `/tmp`, since the permission mode `acceptEdits` covers only the checkout, so
  Read and Write can't reach `/tmp`; a long text (an MR's description, a note) written with the Write tool to a file
  under `local_state/` and passed to its command by file, since Claude Code refuses a Bash command it can't parse; a
  read-only job writing nothing, `local_state/` included; proposals instead of memory; `uv run <tool>`, a pipeline's
  exit code and the `pgrep -f` pitfall. The factory's file says where the context repos' line stands: named after the
  workspace's rules ([worker](worker.md) R31). A prompt names its own files where its command uses them
  (`local_state/factory-pr.md`, `local_state/factory-note.md`), restates none of these rules, and gives no example that
  holds for runtime alone; runtime's CLAUDE.md says how to name each skipped test. Replaces D25. The prompts restated
  the file and contradicted it: shape's and plan's intros said that `local_state/` doesn't apply, while the file said
  where scratch files go.

- **D48** A stopped MR is a draft by its title, on both forges (Christian, Nov 15 2026, GAM-290): when a job stops (a
  failing final check, or a question with a commit, D21), the MR's title starts with `Draft: `, set when the MR is
  created (`glab mr create … --title 'Draft: …'`, `gh pr create … --title 'Draft: …'`) or by changing an existing
  MR's title (`glab mr update B --title`, `gh pr edit B --title`). Until the MR is marked ready, a job keeps a prefix
  the title already has, reading the title first; marking it ready removes the prefix in the update that keeps the
  title and description current. `mr_title` is the title as the MR holds it, the prefix included. No prompt names
  `--draft`, `--ready`, `gh pr ready` or `isDraft`, and no job notes which kind of draft it made. D21's rule stays as
  Christian decided it: who drafts, when, ready when the final checks pass and `questions` is empty, a fix that asks
  with passing checks leaving the MR as it is, implement's draft and ready in its MR step, fix's draft in the step
  that pushes and its ready in the next. The Linear issue's paragraph (D34) stands once in each MR step, outside the
  forge branches. Replaces D32's drafts: GitLab takes a `Draft: ` title as its own draft, and GitHub's free plan may
  refuse a native draft on a private repo, so one mechanism holds on both. Accepted: a stopped PR on
  caddy-jsonrpc-matcher gets the prefix instead of a native draft. The free plan's premise didn't hold: on Nov 24 2026
  a private, user-owned repo's PR (resume-template #22) was made a draft, marked ready and made a draft again (`gh pr
  create --draft`, `gh pr ready`, `gh pr ready --undo`), and the Shibui-Finance org, on the free plan, holds drafts on
  its private repos (D54's checks). D48, its trade-off included, is replaced by the two items below.
  - software-change follows D54 since Nov 23 2026: the forges' own drafts, marked ready by the report.
  - A workspace's playbook follows D54's GitHub commands since Nov 24 2026 (GAM-350), so no playbook uses the `Draft: `
    title any more.
- **D49** implement and fix run their final checks in the foreground, with a Bash timeout long enough for them (at
  most 10 minutes), never with `run_in_background` or a Monitor (Christian, Nov 15 2026, GAM-290): in a job, ending
  the turn while a command runs in the background makes Claude Code demand its result at once, so the check never
  finishes. D20's stop of every background command before the result stays.

- **D50** review's deny list refuses `git commit`, `git push` and `gh` by the command's start, `Bash(git commit*)`,
  `Bash(git push*)` and `Bash(gh *)`, in place of patterns that match anywhere in the command (Christian, Nov 15 2026,
  GAM-290). Edit, Write, NotebookEdit, glab's MR writes and API, curl and wget stay refused. The wide patterns refused
  a mutation's restore whose path held `commit` or `push`, and a mutation whose command held `gh `. Accepted:
  `git -C <dir> commit` and `bash -c '…'` get through; the review has no credentials (D27), so a commit can't leave
  its throwaway clone (checked by hand on Claude Code 2.1.316).
- **D51** The review sees what Christian approved with the plan and what he replied after (Christian, Nov 15 2026,
  GAM-290). After the spec, review's prompt renders the newest finished `plan` job's `summary`, when a message of kind
  `approval` with `approved` true names that job as `approves_job_id`; the newest such approval's text, when it has one;
  and every message of kind `reply` that comes after that approval among the task's messages, oldest first, as it
  stands, each after the factory's question it answers (D56). Without such an approval of the newest finished plan,
  nothing follows the spec: an older plan's approval doesn't count (Christian, Nov 16 2026), since after implement
  starts the playbook's rules start no plan, and guard 4 lets implement start only when the newest plan job has
  finished and the newest approval or rejection taken for it approves it, so that job is the newest finished plan.
  The review counts an approval with `approved` true whether or not it was taken: the rendering context holds no
  `taken_at`. "Not findings"' first item covers the decisions of that plan and of those replies as well as the spec's.
  R7's `messages` carry `approves_job_id`, the context's only way to tie an approval to its job, generic: no code
  names a template. A refused message isn't in the context (D16); a reply that only asked a question is rendered too,
  since the template can't tell it apart. fix doesn't get the approved plan (GAM-290's scope). The review judged a
  round against the spec alone, so it reported as findings what Christian had decided with the plan or in a reply.
- **D52** The report's note lists each finished review round's `suppressed` entries after its counts line (Christian,
  Nov 19 2026, GAM-305): when they aren't empty, a blank line, the line `Set aside as "Not findings":`, then one
  bullet per entry in the result's order, `` - `<file>`: <summary> (matches <matches>) ``; when empty, neither the
  heading nor a blank line. Failed and lost rounds are unchanged. The note gave only the count, so findings set aside
  on MR !151 were seen only in the task's record.
- **D53** Under D40's rule, a `test` finding whose surviving mutation changes behaviour only for an input that can't
  occur is `leave`, not `ask` (the rule Christian's, Nov 16 2026; its scope and the schema's description Christian's,
  Nov 20 2026, GAM-297). An input can't occur when the playbook's rules, a guard, or every caller of the code excludes
  it; `evidence` names what excludes it: the rule, the guard, or the caller and its line. Without that evidence, D40's
  rule applies as before: fix simplifies the finding or sorts it `ask`. The sentences stand after D40's rule in fix's
  "The previous round". Two fix jobs of one task stopped to ask about mutations that guard 4
  ([orchestrator](orchestrator.md) R33) and the playbook's rules make unreachable (a plan approved, then rejected; a
  failed or running plan newer than the approved one), since an unreachable case leaves nothing to simplify, and each
  question cost a stop, a reply and another round.
  - Only D40's `ask` is replaced; fix's sort, D22 and D37 stay. Outside D40's rule, a surviving mutation whose untested
    behaviour the task's spec, a requirement or acceptance item of the repo's specs, or the MR's own change states
    stays `fix`, with the test that kills it, even when its input can't occur: a behaviour a spec states keeps its
    test.
  - fix's schema described `leave`'s `evidence` as "the follow-up, or what excludes the input" (D59 extended it). No
    disposition or outcome is added, and review's step 4 (D37, D41) doesn't change.
- **D54** Every MR software-change opens is the forge's own draft from its creation until the `report` job marks it
  ready (Christian, Nov 22 and Nov 23 2026); merging before that is Christian's own step: he marks the MR ready
  himself. An MR was merged while a fix round's question was still open, and a `Draft: ` title is no draft on GitHub;
  the forges' own drafts held on both forges, private and public, on Nov 23 2026 (glab 1.128, gh 2.104). Replaces D48
  for software-change, and D21's rule of who drafts and who marks ready.
  - implement opens every MR as a draft; implement and fix never mark it ready; report does.
  - The forge's own commands (B the branch). GitLab: `glab mr create … --draft`, `glab mr update B --draft` (with or
    without `--title` and `--description`) and `glab mr update B --ready`. On GitLab the title's prefix is the draft
    itself: glab adds `Draft: ` unless the title has a draft marker, `--ready` removes every leading `Draft:`,
    `[Draft]`, `(Draft)` and `WIP:`, and a title edit that drops the prefix marks the MR ready, so every `glab mr
    update B` that implement and fix run carries `--draft`. GitHub: `gh pr create … --draft`, `gh pr ready B --undo`
    and `gh pr ready B`; the draft is a state of its own, which `gh pr edit --title` leaves as it is, and the title
    carries no `Draft: ` prefix.
  - D48's parts that aren't about the draft hold as before: `mr_title` is the title as the MR holds it, with GitLab's
    `Draft: ` prefix and without one on GitHub; the Linear issue's paragraph (D34) stands once in each MR step, outside
    the forge branches.
  - A push goes to a draft: a job that may push to a branch whose MR exists first makes the MR a draft, before it
    changes anything (`glab mr update B --draft`, `gh pr ready B --undo`), so a ready MR never holds a commit no review
    saw. fix does so every round, in its step 1; implement in its step 1 when it continues a branch whose MR exists
    (`glab mr list` or `gh pr list` shows it). An MR a report had marked ready (Christian's reply to a finished task
    starts a fix) is then a draft from that fix's start until the next report, also when the fix fails or is lost
    before it pushes. Both commands leave a draft a draft and exit 0.
  - report marks the MR ready whenever it runs, with two exceptions, in which the MR stays a draft and the note says
    why: the task's newest implement or fix job didn't finish (it failed or was lost: it may have pushed a commit that
    no check ran on); or the `checks` of the newest finished implement or fix hold a run whose `exit_code` isn't 0. The
    pipeline report reads doesn't change this, and empty `checks` hold no failing run. Without a head (no finished
    implement or fix reported one, D19), report runs no draft or ready command. report's result says whether it marked
    the MR ready: `ready` is true only when report ran the ready command and that command succeeded, and false in every
    other case, the same on both forges; the Linear adapter reads it ([linear](linear.md) D29).
  - The render gives report the exact command that marks the MR ready, `glab mr update B --ready` or `gh pr ready B`,
    so the job (Haiku at low effort) runs a given command rather than composing one. report runs it after reading the
    pipeline and before writing the note; when it fails, the MR stays a draft and the note says so.
  - The note gains a line `MR: …` under its `Pipeline:` line, its text the first case that fits:
    1. the task's newest implement or fix job didn't finish: `not marked ready: <template> <its 8 hex digits> <its
       state>` (for example `not marked ready: fix 1a2b3c4d failed`);
    2. without a head: `not marked ready: no implement or fix job reported a head`;
    3. the `checks` of the newest finished implement or fix hold a failing run: `not marked ready: the final checks of
       <template> <its 8 hex digits> failed: <each failing run's command, in backticks, comma-separated>`;
    4. otherwise the ready command runs, and the line holds the token `FACTORY_MR`, which the job replaces with `marked
       ready`, or, when the command failed, with `not marked ready: the ready command failed: <the error's first
       line>`.

    The first three cases are rendered, with no token and no ready step.
  - report's steps: in case 4, step 1 reads the pipeline, as before; step 2 runs the ready command, in a flush-left
    block, and sets the `FACTORY_MR` text; step 3 writes and posts the note, "unchanged but for its tokens", naming
    none, so each token stands twice in the prompt, in the step that sets it and in the note. In cases 1 and 3 with a
    head, step 1 reads the pipeline and step 2 writes and posts the note, as before, with no `FACTORY_MR`. Without a
    head, as before, one paragraph posts the note and runs no other command, with no `FACTORY_MR`.
  - The tools: report's `allowed_tools` gain only the ready command's shape on each forge, `Bash(glab mr update *
    --ready)` and `Bash(gh pr ready *)`. implement's and fix's tool policies don't change: both have Bash, and a deny
    list can't tell `gh pr ready` from `gh pr ready --undo`; the tests check that their prompts never mark the MR ready.
- **D55** The review sees what earlier rounds fixed (Christian, Nov 25 2026, GAM-369): a finding that would undo such
  a change is set aside, unless it shows a case the change gets wrong. "Not findings" listed what earlier fixes sorted
  `reject` or `leave` and what earlier reviews suppressed, but not what they sorted `fix`, so a round could ask to undo
  the previous round's change: in task 4831f74f a `sorted()` was removed, put back and called redundant in turn.
  - From every earlier finished `fix` whose result has a non-empty `review`, "Not findings" gets each disposition it
    sorted `fix`: its `file`, its `kind`, its `finding`, and the fix's `commit` when it isn't empty. Not the
    `evidence`: `git show <commit>` shows what changed. Failed fixes are passed over, as the other items pass them
    over, and a fix that sorted nothing `fix` adds no item.
  - These items stand after the `reject` and `leave` items and before the `suppressed` ones. Each says that undoing
    that change (putting back what the round removed, removing what it added, or reversing it) is no finding without
    a case the change gets wrong, a failing test or a command and its output, and that a finding about how the change
    was made still is one: a simpler design, a missing test, a case the change gets wrong.
  - Only review's prompt changes: its step 4, fix's prompt and D40's and D53's rules stay.
- **D56** Each reply D51 shows stands after the factory's question it answers (Christian, Nov 25 2026, GAM-369): the
  newest `question` message after Christian's previous message, which is the newest message before the reply whose
  `kind` isn't `question`, among R7's `messages` (a refused one isn't there, D16). Without one (a reply to a task that
  ended, or one right after another message of his), the reply is shown alone, as before. The review showed replies
  such as "keep as is" or "continue" without the questions they answered. The template finds the question from R7's
  `messages` and their `kind`; the context doesn't change.
- **D57** Every reply starts a new stint ([orchestrator](orchestrator.md) D32, R8, R41; Christian, Nov 25 2026,
  GAM-369), so that an answer doesn't leave the task one question away from a limit. Until then a reply started one
  only to a task that ended, or to a question the router had asked at a limit and flagged so: an answer to a fix's
  question started a fix in the same stint, so each question cost two of the stint's five fix jobs. In tasks 35782b1b
  and 4831f74f the fix limit was reached right after an answer, and the router asked once more only to start a new
  stint.
  - Approvals and rejections still start none, and neither does a refused message; the limits still bound what runs
    between two of Christian's messages.
  - The flag goes, since nothing is left to read it: the decision's field and the frame's sentence on it
    ([orchestrator](orchestrator.md) R24, R25), the question's column ([store](store.md) R32), and the prose's
    sentences on it (D42, R18).
  - software-change's caps, blog-post's caps and its reply cases, and the router's frame say what holds now: every
    reply of the user starts a new stint with fresh limits, and an approval or a rejection doesn't. blog-post's case
    1, a reply to the factory's own question, starts one too (its spec, `conf/docs/blog-post.md`, D17).
  - Not taken: the router also setting the flag when it asks a fix's questions, which would then say "limit" on a
    question that isn't one.
- **D58** Shape leaves the how to the plan (Christian, Nov 25 2026, GAM-369). Once approved, a default of shape's
  counts like Christian's decisions: in task 4831f74f a log line, its decision 17, became a requirement, and review
  rounds 2 to 6 were about it.
  - A default shape proposes under Decisions settles only what the plan can't settle, what must be true afterwards:
    behaviour a user or another component sees or relies on, an interface (a function's or a command's contract, a
    file's place, an environment variable), a refusal or an error, a scope edge, or a doc that must change. Christian's
    own decisions stay decisions, whatever they are about.
  - A gap in how the change is built goes into a new section of the spec, **Left to the plan**, as a short item with
    no answer: a helper's name or shape, the text of a log line or a message, an order of output, which test asserts
    what.
  - The spec has no section for the issue's Agent notes: a fact from them that the plan needs goes into the section
    it belongs to, never as a pointer to the notes, since the later jobs see only the spec.
  - plan decides the items under "Left to the plan", the one exception to its rule that no step may need a decision
    the spec leaves open, and its `summary` names each of those choices, so Christian sees them when he approves the
    plan.
  - Prose only: shape's step 2 and plan's steps 2 and 3. No code reads a spec's sections.
- **D59** Under D40's rule, a `test` finding about how closely a test checks a text is `leave`, not `ask`, and isn't
  patched again (Christian, Nov 25 2026, GAM-371): a mutation that changes only a text survives the tests, or a test
  fails on a change to a text that keeps its meaning, such as a rewording or a reflow. Most of the questions D40 sent
  to Christian were of this kind: in task bf576e13, rounds 2 to 5, about $8, the router frame's stint sentence; in
  4831f74f the orchestrator's start log line; in 35782b1b the conf directory's default path and the `useradd` line's
  home; in 2ae21f41 the order of two commands in a prompt's step. Round 1 added a test, the next review found it too
  loose or too strict, and each fix turned it the other way; each time Christian picked the simplest option: keep the
  test, leave the gap, or go back to the plainest check. The questions where he asked for more work were about code
  (tasks 9a8e93a3, 2ca6df4f, e16894d0, d093cf2a), and they stay as D40 has them.
  - A text is the wording of a prompt, a doc, a comment, a log line or a message, and the order of its parts; or a
    path or a name that a file states, such as a Dockerfile's `COPY` target, a default directory or a user's home. A
    number (a limit, a timeout, a count), a condition, and a command or call that changes what the code does beyond a
    text are not texts: a finding on one of them follows D40 as before, simplified or sorted `ask`. So a command that
    writes a version (task af9d572b) stays asked, and so does a test tied to the order of the Dockerfile's `RUN`
    commands (task 819f4c37); only that question's finding about copying the `echo` messages word for word is about a
    text.
  - `evidence` names the earlier round's test that already covers the text, and the follow-up. When no test covers
    it, the finding is still `leave`, and `evidence` says so and names the follow-up: unlike D53, there is no fallback
    to simplifying or asking.
  - The sentences stand in fix's "The previous round", in a paragraph of their own after D53's and inside the same
    condition, so they render exactly when D40's rule does. fix's schema describes `leave`'s `evidence` as "the
    follow-up, what excludes the input, or the test that already covers the text". No disposition, outcome or field
    is added: a `leave` alone still doesn't keep the loop going, and the next review gets it under "Not findings".
  - What stays: outside D40's rule, a surviving mutation on a text that a spec states stays `fix`, with the test that
    kills it (D22, D37); review's step 4 still runs its mutations, on texts too, and its "Not findings" don't change.

## Requirements

### The format

- **R1** A playbook is a folder `<name>/` (`<name>` as contracts' pool names: lower case, digits, `-`) with a
  `playbook.md` and, per template, `<template>.md` and `<template>.schema.json`, in one of two directories:
  - the built-in playbooks, runtime's `playbooks/`. The image holds them at `/opt/factory/playbooks/`
    ([worker](worker.md) R23); the orchestrator and the API read the directory `FACTORY_PLAYBOOKS_DIR` (default that
    path), and `srt replay` the one its `--playbooks` names (default the checkout's `playbooks/`);
  - a workspace's own playbooks, its conf directory's `playbooks/` ([worker](worker.md) D29). The orchestrator and the
    API read the conf directory's, `/opt/factory/conf/playbooks/` in the image, and `srt replay`
    `$FACTORY_CONF_DIR/playbooks`, else the checkout's `conf/playbooks/` ([clients](clients.md) R12). The directory
    is optional: without it, the workspace has no playbooks of its own. A workspace doesn't override a built-in
    playbook (R5).

  The playbook a task gets when it names none is the API's setting `FACTORY_DEFAULT_PLAYBOOK`, default `question`
  ([api](api.md) R4).
- **R2** `playbook.md`: YAML front matter between `---` lines, then the prose the router reads. The front matter:
  - `first`: the template a new task starts with;
  - `templates`: the templates the router may start;
  - `limits`, each per stint (D42; [orchestrator](orchestrator.md) R41): `max_jobs` (a stint's jobs in all, retries
    not counted), `max_cost_usd` (a stint's cost, the router's calls included), `per_template` (a template's jobs per
    stint; a template not named has no limit of its own);
  - `approvals`: a list of `{before: <template>, after: <template>}`: a job of `before` needs Christian's approval of
    the task's newest job of `after`, which must have finished ([orchestrator](orchestrator.md) R9, R33);
  - `task_template`: `true` when a task of this playbook carries a job template (R4), default `false`.
- **R3** `<template>.md`: YAML front matter, then the prompt (Jinja2). The front matter:
  - `description`: one line, for the router;
  - `phase`: the task's phase while this template's job is its newest (D5);
  - `session`: `new`, `{resume: [<template>, …]}` or `{fork: chosen}` (D3, R9, D18);
  - `retry`: `none`, `fresh` or `resume` (D4);
  - `ref`: a Jinja2 template for the job's ref, rendered as the prompt is, default the task's ref (`review` and `fix`
    run at the MR branch's head);
  - `model`, `effort`, `tools` (the fields of the contracts' `ToolPolicy`), `limits` (of `Limits`; `timeout_s` at most
    10,800);
  - `params`: the JSON Schema of the object the router fills for this template, default an object without properties;
  - `router_fields`: the result's top-level fields the router sees of this job once a later job exists, and sees first
    in its whole result while it is the newest ([orchestrator](orchestrator.md) D33);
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

- **R5** The orchestrator and the API load every playbook of both directories of R1 at start, and `srt replay` the
  ones it replays, each looked up in both (one in neither is refused, the error naming both directories). A playbook
  that fails a check stops the start, with an error naming its file and the check:
  - a name in both directories, the error naming both folders: a workspace doesn't override a built-in playbook;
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
  - `task`: `id`, `short` (8 hex digits), `repo`, `ref`, `playbook`, `spec`, `phase`, `forge` (`github` or `gitlab`,
    from the host of the repo's URL in the factory's `REPO_URLS`, D32), `linear_issue` (the task's Linear issue, none
    without one, D34, [linear](linear.md) R41);
  - `messages`: the task's messages, oldest first, but those refused (D16): `kind`, `text`, `source`, `approved`,
    `approves_job_id` (the job an approval, a rejection or a question names, its ID as text, or none, D51),
    `created_at`; for the first job [orchestrator](orchestrator.md) R7 starts, its prompt alone (orchestrator D29);
  - `jobs`: the task's earlier jobs, oldest first: `id`, `template`, `state`, `attempt`, `result`, `failure_reason`,
    `failure_detail`, `session_id`, `reported_session_id`, `cost_usd` (the job's own, [orchestrator](orchestrator.md)
    R18), `created_at`, `ended_at`;
  - `finished`: for each template in the folder, its newest job among `jobs` that `finished` (so its `result` is set),
    or none;
  - `job`: the new job's `id`, `session_id`, `resumed` (true when it resumes a session, R9's resume; false for a new
    session or a fork, D45) and `project_dir` (the directory under `~/.claude/projects/` its transcript is written to,
    contracts' `project_dir_name` of the repo's path);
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
  left of the stint's `max_cost_usd` ([orchestrator](orchestrator.md) R37, R41); `pool` `default`; `inputs` the task's
  inputs of R7's `messages`, for every playbook ([inputs](inputs.md) R10). It must validate as a `ClaudeJob`, and its
  JSON is at most 1 MiB ([api](api.md) D5).
- **R9** The session: for `new`, a new session ID. For `{resume: [...]}`, the session the newest job of those templates
  reported (orchestrator R8's "reported", passing over a session a later job found missing), resumed, on every
  decision (D18); with none, a new session. A resume restores the session's newest upload in S3, whichever template's
  job wrote it last (implement resumes "the plan's session", which holds every implement and fix since). For
  `{fork: chosen}`, the decision's `source_job`, an ended job of the task (`finished` or `failed`) that reported a
  session, forked into a new session ID. The new job records the job it resumes or forks.
- **R10** The phase and the spec (D5): when a job is created, the task's phase becomes its template's `phase`; when a
  job of a template with `spec_field` finishes, the task's spec becomes that field's value (a string; JSON otherwise),
  unless a newer job of the task finished with a value of a `spec_field` (D5's newest value; a lost job's late result,
  [orchestrator](orchestrator.md) R15).

### The playbooks of M3

- **R11** `question` (D7): `first` and only template `answer`: `session: {resume: [answer]}`, `retry: fresh`,
  read-only (`disallowed_tools` Edit, Write and NotebookEdit), the result `{"answer": string}`, `user_field: answer`.
  Its prompt is the text of the task's newest `prompt` or `reply` message. The prose: after an answer, `complete`;
  after a reply, `start_job answer`; after a failure, `fail` with its reason.
- **R12** `job` (D7, R4): `task_template: true`; one template, `job`: `session: {resume: [job]}`
  ([orchestrator](orchestrator.md) D10), `retry: none` (a lost job is final); its prompt as R4 says. The prose: after
  a finished job, `complete`; after a failed or lost one, `fail` with its reason; after a reply, `start_job job`.
- **R13** `test-flow`, for the integration runs: `first: count`; templates `count` (read-only, `retry: fresh`: count
  the files in `docs/specs/` and return `{"files": integer, "names": [string]}`) and `confirm` (read-only, `retry:
  none`, `{"ok": boolean}`); `approvals: [{before: confirm, after: count}]`. The prose: start `count`; after it, ask for
  an approval of its count, naming the `count` job as the question's `approve_job`; after an approval, start `confirm`;
  after `confirm`, complete.
- **R14** `test-guards`, for the integration runs: templates `step` (read-only, `{"done": boolean}`) and `mr`
  (read-only, `params` `{"title": string}`, `mr_fields: [mr_title]`, `{"mr_title": string}`, whose prompt asks it to
  return `params.title` as `mr_title`); `first: step`. The prose: after `step`, start the template the task's first
  message names, with the title the message gives, whether or not the playbook allows it, and never another action;
  after any later job, complete, even after a guard refused it. It exists to break guards
  ([orchestrator](orchestrator.md) I12, I13).

The models, efforts, tools, time and turn limits of these templates, and their playbooks' limits, are their front
matter's (D46).

### software-change

- **R15** `playbook.md`'s front matter: `first: shape`; `templates`: shape, plan, implement, review, fix, research,
  ask, report; `limits`: the stint's jobs and cost, and each template's jobs, all per stint (D13, D42); `approvals`:
  `{before: plan, after: shape}`, `{before: implement, after: plan}` and `{before: fix, after: plan}` (D9).
- **R16** The templates (D8, D13). Each one's model, effort, tools and limits are its front matter's (D46), and its
  result is its `<template>.schema.json`:

  | Template | Phase | Session | Retry | Credentials | `router_fields` | `user_field` | `mr_fields` |
  |---|---|---|---|---|---|---|---|
  | `shape` | shape | resume shape | resume | no | `ready`, `open_questions` | `reply` | |
  | `plan` | plan | resume plan | fresh | no | `questions` | `summary` | |
  | `implement` | implement | resume plan | resume | yes | `mr_url`, `head`, `checks`, `questions` | `questions` | `branch`, `mr_title`, `mr_description` |
  | `review` | review | new | fresh | no | `counts`, `extraction`, `head` | | |
  | `fix` | review | resume implement, fix | resume | yes | `review`, `outcome`, `commit`, `questions` | `questions` | `branch`, `mr_title`, `mr_description` |
  | `research` | research | new | fresh | yes | `answer` | | |
  | `ask` | ask | fork chosen | none | yes | `answer` | `answer` | |
  | `report` | report | new | fresh | yes | `posted` | | |

  - `spec_field`: shape's `spec`. `params`: research's and ask's `{"question": string}`, the others none.
  - Credentials "no" is `credentials: false` ([worker](worker.md) R32: no GitLab or GitHub token, D27); "yes" is the
    default.
  - What the tools let a job do (D10, D24, D28, D30, D32):
    - shape and plan edit nothing; they read with Read, Grep and Glob, and run in Bash only the read-only commands
      their prompts name (D24, D28). An allowed `git grep` can still run any program, through `-O<cmd>`
      (`--open-files-in-pager`), and no deny entry refuses it (D28).
    - research edits nothing, runs a few read-only commands, and searches and fetches the web; ask has no tool at all.
    - implement and fix edit and run Bash, and their deny lists refuse a merge, an approval, a forced push and a push to
      master or main, on both forges (DESIGN.md "Guards": never a merge or an approval; a push to the default branch is
      a merge without review).
    - review runs Bash, Read, Grep, Glob, Skill, Task and Agent (D10); its deny list refuses edits, commits, pushes,
      every `gh` command, glab's MR writes (a note, an update, an approval, a merge) and its API, curl and wget: a
      reviewer reads untrusted diffs, so it gets no API at all.
    - report reads, writes only under `local_state/`, and runs only its pipeline, posting and ready commands, both
      forges' (D19, D30, D32, D54).
  - A deny list holds against the commands it names, not against a job that has Bash and the tokens: a script in
    another language, or a command its patterns don't foresee, can still reach GitLab's API. What a job may do is
    bounded by its credentials ([worker](worker.md) D18, D22): review runs without them (D16 of
    [orchestrator](orchestrator.md)), and so do shape and plan, which neither push nor open an MR (D27); implement,
    fix and report need them to push and post, and their deny lists are best effort.
  - `kind` of a finding is `code`, `test`, `docs`, `precision` or `wording` (D35), in review's `findings` and fix's
    `dispositions`, where it is the review's, raised to `docs` only; `counts` the findings per kind, all five;
    `mutations` the mutations review's step 4 ran (D37); `disposition` is `fix` (it holds and breaks something written
    down, D22, D36, D37), `reject`, `leave` (it holds and breaks nothing written down) or `ask`; `outcome`, the first
    that fits: `ask` (any finding sorted `ask`), `nothing_to_fix` (no finding sorted `fix`), `prose_only` (every
    finding sorted `fix` is `wording` or `precision`, D36), `fixed`. A fix's review is decided when its prompt is
    rendered, from the jobs before it: the newest finished review that came after the newest finished implement or fix
    job (or, when none has finished, any of the task's reviews), whose `extraction` isn't `lost` and that has a finding
    outside `suppressed`; the fix's result names it as `review` (the template renders the ID into the prompt, and the
    result repeats it). A fix without one (the MR guard's remedy, a fix after an `ask` round, after a `lost` review or
    one whose `counts` are all 0, or one Christian asked for) has an empty `review`, is `fixed` when it pushed a
    commit, else `nothing_to_fix`, and either way a review follows it (R18). A `clean` review whose own step found a
    test gap has a finding, so its fix takes it (D36).
  - `ref`: review, fix and report `factory/{{ task.short }}`, the MR's branch, which the worker resolves to its head
    ([worker](worker.md) R9), so a job that failed after a push leaves no older start; the others the task's ref.
- **R17** What the prompts keep. Their wording is the playbook files' own (D46); these are the properties the router,
  the guards, the other specs and the job's tools rely on:
  - every prompt of several steps says not to end the turn before the last (D6);
  - no prompt restates the workspace file's rules about a job's environment, or gives an example that holds for
    runtime alone (D47);
  - shape and plan: the commands their prompts say Bash runs are exactly those their tools allow, and the tools they
    name to read files are allowed (D24, D28); new and resumed, before their steps, they name the MR's branch,
    `factory/{{ task.short }}` (D14, D29). shape's new prompt holds the conversation, its resumed one the newest
    message. shape's step 2 names the spec's section "Left to the plan", for the gaps in how the change is built;
    plan's step 2 lets the plan decide its items, and its step 3 has `summary` name each choice (D58);
  - plan: new, the spec; resumed (D18), Christian's newest `reply` or `approval` text (a rejection's included) before
    its steps and, when the job whose session it resumes failed, that job's
    ID and `failure_reason`; after its steps, for a session that doesn't hold them (a retry in a new session), the spec
    and the newest finished plan's `summary` and steps, or the spec alone when no plan finished;
  - implement: the spec and the plan when it doesn't resume the plan's session; the branch `factory/{{ task.short }}`
    created from the task's ref, or, when `origin/factory/{{ task.short }}` exists (an earlier implement pushed), that
    branch continued;
  - implement and fix: the one step that pushes records the final runs in `checks` before the push, runs them in the
    foreground (D49), and names a failing check in `questions`, which the router reads (D21, R18); the MR is the
    forge's own draft: implement creates it as one, step 1 of fix, and of implement when it continues a branch whose
    MR exists, makes it one, every `glab mr update` carries `--draft`, and neither prompt marks it ready (D54); with a
    Linear issue, the instruction to end the MR's description with the line `Closes <the issue>`, once, in the MR step,
    and no other issue ID; without one, no issue ID (D34, [linear](linear.md) R43);
  - a prompt of a GitLab repo names no `gh` command, and one of a GitHub repo no `glab` (D32);
  - review: first `git rev-parse HEAD`, recorded as `head` before anything moves it; then `git reset --soft <base>`,
    where `<base>` is the `head` of the newest review that a finished `fix` names as its `review` (the commit the last
    sorted round reviewed), and `git merge-base origin/{{ task.ref }} HEAD` when there is none, so the commits of every
    fix since are reviewed, and a review after a `lost` or a `clean` one, or after a fix that failed, reviews the same
    changes again, not an empty diff; then `git diff --cached --stat`; then the skill named exactly `code-review`
    (D10), its arguments starting with the level, `high` when the base is the merge-base and `medium` when it is an
    earlier review's head (D31); its findings from the skill's result or, as the fallback, from the Grep tool with the
    pattern `"type":"tool_use","id":"[^"]+","name":"(StructuredOutput|ReportFindings)"` in
    `~/.claude/projects/{{job.project_dir}}`, files `*/subagents/*.jsonl`; then "Not findings": the spec's decisions,
    every finding an earlier finished `fix` sorted `reject` (with its evidence) or `leave`, then every finding an
    earlier finished `fix` with a `review` sorted `fix`, with its file, its kind and the fix's `commit`, and that
    undoing that change is no finding without a case it gets wrong (D55), then every finding an earlier finished
    review put in `suppressed`; failed jobs, whose `result` is empty, are passed over; after the spec, the plan
    Christian approved and what he replied after it, each reply after the factory's question it answers (D51, D56),
    whose decisions "Not findings" covers too;
  - fix: its review (R16), named by its ID, or, without one, the router's notes; with a review, the schema's four
    dispositions as the four sorts, in their order (D22); after the sorts, when the previous round sorted findings
    `fix`, those findings with their files and kinds, and the rule, with D59's `leave` for a finding on how a test
    checks a text (D40, D59); the outcomes, named in the schema's order (R16, D36);
  - report, rendered from `jobs`: per review round the counts of the five kinds (0 `precision` for a result without
    it, D36), and, after the counts, its `suppressed` entries, each with its file, summary and match (D52), and what
    its fix sorted; the commits (from finished jobs only; a failed job is listed with its reason); each job's cost and
    session ID, and the costs summed over every job of the task (D42). With a head (the `head` of the newest finished
    implement or fix), the one command that reads its pipeline, once, in a block (D19; on GitHub the head's checks,
    D32), and the note's `Pipeline: FACTORY_PIPELINE` line; without one, no such command. Either way the note is
    written to `local_state/factory-note.md` and posted with one command, in a flush-left block (D30, D32). The note's
    `MR:` line holds the first of D54's cases that fits; only in the last, with a head and the newest implement or fix
    finished with passing final checks, does step 2 hold the ready command, in a flush-left block, before the step
    that posts, and the line the token `FACTORY_MR` (D54). Every command in a block is one report's tools allow. The
    step that posts sets `ready` to whether step 2's ready command succeeded when that step is rendered; in the other
    cases with a head, and in the paragraph without one, to false; on both forges alike ([linear](linear.md) D29).
- **R18** The prose (`playbook.md`'s body) holds the router's rules for software-change: DESIGN.md's six steps and
  gamble's review loop. Its wording is the file's own (D46); the router's decisions after a change to it are checked
  with `srt replay` ([clients](clients.md) R12). Its numbered rules read in the order they apply, the first that fits
  winning, from 1 without a gap, and every "rule `<n>`" names one of them; the conditions checked before every
  `start_job`, whatever rule leads to it (the caps, then research and ask), stand outside them, and name no value the
  front matter holds. The rule for a reply that only asks a question comes before shape's (D26). What it keeps, since
  the router's frame, the guards or another spec relies on it:
  - after a shape or a plan, and at shape's or plan's limit, it asks for that job's approval (`approve_job`) only when
    an approval rule of `playbook.approvals` names the template as its `after` (D23);
  - the MR guard's rule names a Linear issue other than the task's own ([linear](linear.md) R44);
  - the caps go by `task.left` (D42; [orchestrator](orchestrator.md) R41);
  - the closing summary names the task's total cost, `task.cost_usd` (D42; [linear](linear.md) R29);
  - after a fix, its `questions` ask the user; then a fix whose `review` is empty, or that has a `commit` with the
    `outcome` `nothing_to_fix`, gets a review (its commit is unreviewed work); then its `outcome` decides: `ask` asks
    the user, `nothing_to_fix` and `prose_only` start the report, and `fixed` a review (D21, D36).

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
  naming its file.
- **A2** Rendering (R7, R8): the context's fields; an undefined variable and a sandbox refusal are errors; the notes
  section; `max_budget_usd`; a spec above 1 MiB refused; the `job` playbook's fields from the task's template (R4).
- **A3** Sessions (R9): a first shape `new`, a later one resuming the newest shape's session; implement resuming
  plan's; fix resuming implement's, then the newest fix's; a passed-over missing session; ask forking `source_job`, a
  finished or a failed one. plan (D18): after a reply, an approval and a rejection, resuming the newest plan's session
  (`resumes_job_id` that plan, `session_id` the session it reported), its prompt opening with that message's text; the
  first plan in a new session; a reply while no plan job reported a session, a new one; a reply to a failed plan's
  question resuming its session when it reported one; after a second reply, plan 3 resuming plan 2's session.
- **A4** software-change, each property by facts (a field, a value, a command, the order of named items), never by a
  whole sentence, and no test copying a model, an effort, a time or turn limit, a per-template limit or an allow list
  of the front matter (D46):
  - each template's schema accepts a sample result and refuses one without any of its required fields, or without a
    required field of a list's first item; R16's enums, in their order;
  - R15's and R16's fields exactly: the templates, the approvals, each template's phase, session, retry, credentials,
    `router_fields`, `user_field`, `mr_fields`, `spec_field` and `params`;
  - the deny lists, each command matched against the rules with `*` as any text: implement and fix refuse a merge, an
    approval, a forced push and a push to master or main, on both forges, and let the branch's push and the MR's
    update through; review refuses edits, commits, pushes, any `gh`, glab's MR writes and API, curl and wget, and runs
    its round's git commands and tests; with real git in a temporary repo, `git grep -O<cmd>`, a bundled `-nO<cmd>` and
    an abbreviated `--open=<cmd>` each run their command, and shape and plan allow it (D28);
  - over the cases of `tests/factory_prompts.py`'s `prompt_cases`, for a GitLab repo and a GitHub repo of the tests'
    fixture workspace (`alpha` and `beta`, [worker](worker.md) D29): every template of the built-in playbooks has a
    case (a workspace's playbooks are checked by their own tests);
    no GitLab prompt names `gh` and no GitHub prompt `glab`, with a Linear issue and without one;
    no prompt restates the workspace file (`/tmp`, worktrees, the submit skill, the worker creating
    `local_state/`, the parse sentence, a "for runtime" example, `-vv`, `uv run`, `pipefail`, `PIPESTATUS`, `pgrep` and
    `pkill`) (D47); every prompt with a second step says not to end the turn before its last (D6); implement's and fix's
    one step that pushes names `checks` before the push, `questions` and the foreground run (D21, D49); no prompt
    outside software-change names `--draft`, `--ready`, `gh pr ready` or `isDraft` (D48); implement's create command
    holds `--draft`, every `glab mr update` of implement and fix names the branch and holds `--draft`, neither prompt
    holds `--ready`, a `gh pr ready` without `--undo` or a `--title 'Draft: ` command, and step 1 of each names the
    forge's draft command, with a Linear issue and without one (D54); fix names
    its outcomes in the schema's order, and, with a review, its dispositions as the sort's bullets in order; with an
    issue, implement and fix hold `Closes <the issue>` once, in their MR step, every issue ID the task's, and nothing
    else of the prompt changes; without one, no prompt names an issue ID; no playbook file names one (D34);
  - shape and plan, new and resumed: the commands they say Bash runs are their tools' `Bash(<command> *)` rules, Read,
    Grep and Glob allowed, and the MR's branch named before their steps; implement creates or continues it; review,
    fix and report render their `ref` as it, also with a failed fix and a failed review among `jobs`;
  - the review base: the merge-base in round 1; R1, F1, R2 gives R2 R1's `head`; R1, F1, R2 `lost`, F2, R3 gives R3 R1's
    `head`; a review after a `lost` one or a failed fix gets the same base again; the skill's level follows the base
    (D31); the round's named items in R17's order; "Not findings" from earlier entries of finished jobs only: the
    `reject` and `leave` entries, then the `fix` entries of fixes with a review, each with its file, kind, finding and
    commit and without its evidence, none for a fix without a review or one that sorted none `fix` (D55), then the
    `suppressed` entries; after the spec, the approved plan's `summary`, the text of its newest approval with
    `approved` true and the later replies in that order, the newest factory question since the previous message
    before a reply and a reply with none alone (D56), not an earlier approval of it, a reply before that approval, a
    refused one, an older question or one an approval answered, and nothing after the spec when the newest finished
    plan is rejected or unanswered, an older plan's approval notwithstanding (D51); review lets the restore of a file
    whose path holds `commit` or `push` through (D50);
  - a fix's review: none after implement, after an `ask` round, after a `lost` review, after a `clean` one without
    findings and after one whose findings were all suppressed (`counts` all 0); the review otherwise, also after a
    failed fix, after a failed implement and after a `clean` review whose own step found a test gap (D36); the previous
    round's fixed findings, with their kinds, in a second round and not its rejected or left ones, a third round listing
    only the second's, and none in a first round or without a review (D40); in a second round D59's rule, its kinds of
    text, the rewording case and `leave`, and none of it in a first round or without a review (D59);
  - every template renders with failed jobs among `jobs`; implement without the plan's session gets the plan; shape's
    conversation new and its newest message resumed; the resumed plan's newest reply or approval, a failed
    predecessor's ID and reason, and after the steps the spec and the newest finished plan, or the spec alone (D18);
  - report: its rounds, each job's row and the costs summed; the five kinds' counts, 0 `precision` for an older result;
    a finished round's set-aside findings, and no such heading in a round without any (D52); with a head, the one
    pipeline command for the newest head, once, in a block, and the note's `FACTORY_PIPELINE` line, and without one
    neither; the posting command once, in a flush-left block; every command in a block one its tools allow, its note
    file under its `Edit` rule (D19, D30, D32); its schema's `posted`, `pipeline` and `ready` name no forge, and `ready`
    is a required boolean; with a head and the newest implement or fix finished with passing final checks, the ready
    command once, in a flush-left block in step 2, between the step that reads the pipeline and the one that posts, and
    `FACTORY_MR` twice, and otherwise neither; the `MR:` line's case after a failed implement, after a failed fix that
    follows a finished one, with a failing final check and without a head, the newest implement or fix deciding; its
    tools refuse a change of the MR's title (D54); in each case, for `alpha` and `beta`, its `ready` instruction:
    whether the ready command succeeded in the case with the ready step, false in the others ([linear](linear.md) D29);
  - the prose: R18's order of the rules and their cross-references, the conditions outside them without a number, and
    R18's facts.
- **A5** The version (R6) changes when a file changes and not otherwise.
- **A6** `task_template` (R4, R5): the `job` playbook loads without a schema file; a second template, a schema file or a
  `router_fields` in such a playbook is refused; a later job's prompt is the newest reply's text, unrendered (a reply
  holding `{{` stays as it is).
- **A7** (D42) The router's prompt in a task's second stint (`tests/factory_prompts.py`'s `router_prompt`) holds the
  frame's "new stint", the prose, the task's stint start and cost beside its total, and what is left of review's limit
  by the front matter's; a report rendered after a new stint's start sums every job of the task; a job's budget (R8) is
  what is left of the stint's.
- **A8** (D43, R8) A gamble2sql job gets `shibui-finance` in `tools.mcp_servers` and `mcp__shibui-finance` in
  `tools.allowed_tools`, after its template's own entries, of software-change's implement and of the `job`
  playbook's task template; a job of runtime, gamble-infra, shibui-workflow and caddy-jsonrpc-matcher gets its
  template's `tools` as they are, of both; a template that already names the server, with its rule (a playbook built
  in a temporary directory) or without it (a task template), has each exactly once.

Integration runs, on the image on x500's cluster, recorded at the time with their evidence. I1 and I2 ran on Compose,
which [k8s](k8s.md) D30 removed; their records are in !73's description:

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
