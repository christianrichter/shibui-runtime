# blog-post

- **Milestone:** none; Linear GAM-251.
- **Status:** implemented; Linear GAM-251.
- **Code:** `conf/playbooks/blog-post/`; its tests in `tests/test_factory_blog_post.py`, its prompts' cases in
  `tests/blog_post_support.py`. It has no code of its own: it is a playbook in the format of [playbooks.md](../../docs/specs/playbooks.md),
  loaded, checked and rendered as playbooks R1 to R10 say, run by the orchestrator ([orchestrator.md](../../docs/specs/orchestrator.md)).
  Its repo is resume-template, Christian's site, a target repo with five context repos ([worker](../../docs/specs/worker.md) D30, D39).

## The task

blog-post writes one post for www.crichter.io/blog/ per task, unattended, as resume-template's `_blog/STRATEGY.md` plans
it ("The factory writes posts"). A task picks an idea of `_blog/IDEAS.md` that has an evidence file in
`_blog/evidence/`, checks again what a job can reach, drafts the post and its fact sheet, runs a review loop against
`_blog/WRITING.md`, and ends in a pull request from a `factory/` branch: Christian merges the first ones, and
resume-template's CI merges the later ones. When the idea doesn't clear the bar, the task parks it instead. The
`blog-post` skill in resume-template is the procedure by hand; a job's clone drops the skill ([worker](../../docs/specs/worker.md) D36 to
D38), so its procedure moves into the prompts, while the rules stay in resume-template's files. The CronJob that submits
a task every 3 days is a later step.

## resume-template as found

Read on Nov 22 and 23 2026, by hand and by a `job` task on the factory's image (its record in this spec's MR):

- Its CI (`.github/workflows/build.yml`) builds the site and runs `_blog/tools/check_posts.rb` on every pull request to
  `master`, on the events `opened`, `synchronize`, `reopened`, `labeled`, `edited` and `ready_for_review`. Its `publish`
  job, after the build passed, squash-merges a pull request from a `factory/` branch that carries the label
  `auto-publish`, isn't a GitHub draft and whose title doesn't start with `Draft:`; it fails without merging when the
  pull request changes a file outside `_posts/`, `_blog/` and `images/blog/`. Amplify builds and deploys `master`;
  whether it deploys a merge the CI's own token made is still to be shown (STRATEGY.md, O3).
- The repo has no label `auto-publish`; `gh` refuses to add a label that doesn't exist.
- The factory's GitHub token has `ADMIN` on the repo (`gh repo view`'s `viewerPermission`): it can push, open and merge
  pull requests.
- In a job: Ruby 3.4.13 and Bundler 2.6.9; `make init` installs the gems into `_vendor/bundle`; `bundle exec jekyll
  build` and `ruby _blog/tools/check_posts.rb` pass on `master`; WebSearch and WebFetch work.
- The site's timezone is `Europe/Berlin` (`_config.yml`); a build leaves out `_drafts/` and posts dated in the future.

## Decisions

- **D1** blog-post's templates are its own, and it borrows software-change's mechanisms by citing them (Christian, Nov
  22 2026): a playbook's templates are in its own folder ([playbooks](../../docs/specs/playbooks.md) R1, R5), and software-change's
  review, fix and report are built around `/code-review`, mutations, a pipeline and findings in code. What it borrows: a
  long text passed by file ([playbooks](../../docs/specs/playbooks.md) D30, D32), GitHub's own draft ([playbooks](../../docs/specs/playbooks.md) D54), a
  reviewer without tokens ([playbooks](../../docs/specs/playbooks.md) R16), the jobs that push not waiting for the pipeline
  ([playbooks](../../docs/specs/playbooks.md) D19), and the rules every playbook follows ([playbooks](../../docs/specs/playbooks.md) D2, D6, D46, D47).
  - draft and fix don't wait for the pull request's CI and don't poll it, whatever resume-template's CLAUDE.md says
    ("wait for it with `gh pr checks <number> --watch`"): its `publish` merges only after its build passed, and a job
    that waited would push past the `checks` and `head` it had recorded. report doesn't read the CI either.
  - resume-template's files stay the homes of its rules: `_blog/WRITING.md` (the bar a post meets), `_blog/STRATEGY.md`
    (the clusters, the terms, the intent check), `_blog/evidence/README.md` (the evidence), `_blog/post-template.md`
    (the front matter) and its CLAUDE.md ("Checklist per post", "Factory jobs"). The prompts name these files and
    restate none of their rules. The skill's procedure, which a job can't read, stands in the prompts.
  - GitHub only, resume-template's forge: the prompts name `gh` and never `glab`, with no branch on `task.forge`
    ([playbooks](../../docs/specs/playbooks.md) D32). A task on another repo finds no `_blog/IDEAS.md`, and research ends it (D4). So its
    prompts' cases are rendered for resume-template alone, a repo of `conf/repos.toml` ([worker](../../docs/specs/worker.md) D29), beside
    the cases of the tests' fixture workspace that the tests over every playbook render ([playbooks](../../docs/specs/playbooks.md) A4),
    whose test of the forge a `gh` in a GitLab prompt would fail.
- **D2** The jobs are `research`, `draft`, `review`, `fix`, `report` and `park` (Christian, Nov 22 2026). The jobs
  GAM-251 proposed on Nov 10 2026 fold into them: verify into research (before the draft) and review (after it); the
  voice pass into draft, as a subagent with the skill's brief, so that draft compares the versions before and after it;
  the cold read into review's first round (D8).
  - research: the pick (D3), the intent check and the re-check (D5), the verdict (D4); read-only, with the web.
  - draft: the post and its fact sheet (D6, D13), the idea's status (D12), the voice pass, the checks, the branch and
    its pull request.
  - review: a fresh reviewer without tokens: the post against WRITING.md, each number and claim against the fact sheet,
    the fact sheet against the evidence file and research's re-check, the sensitivity rules.
  - fix: sorts the round's findings (D7), makes one commit and runs the checks again; it resumes draft's session.
  - report: one comment on the pull request, and the pull request marked ready when the run is done (D9).
  - park: the idea's status `parked`, with the reason, in a pull request (D11).
- **D3** research picks the idea, by a rule its prompt spells out (Christian, Nov 22 2026): the render has only the
  task's record ([playbooks](../../docs/specs/playbooks.md) R7) and the router only its history, so a pick there would be orchestrator
  code that reads one repo ([playbooks](../../docs/specs/playbooks.md) Stops).
  - When the task's prompt names an idea: that idea, if its `Status:` line starts with `ready`, it has an evidence file
    and no open pull request. Evidence files stay after a post is published (their README), so the status keeps a named
    idea from being written twice or a published one from being parked. A prompt names an idea with a line `idea:
    <slug>`, the slug of its evidence file, and in no other way: titles share their starts ("Claude Code" begins six of
    them), so a looser match would leave research to guess. A slug without an evidence file is D4's `none`. A scheduled
    task's prompt has no such line. The rest of a prompt by hand ("stress the false positives") reaches draft too, which
    renders the task's prompt.
  - Otherwise the candidates are the entries of IDEAS.md whose `Status:` line starts with `ready`, whose title is an
    evidence file's `idea:`, and whose cluster is a key of `_data/clusters.yml`, but none with an open pull request, so
    that no idea is written twice while an earlier pull request waits. An open pull request is an idea's when it adds a
    file `_posts/<day>-<slug>.md` with the idea's slug, or names the idea's title in its title (park's, D11) or its
    description (draft's, which names it); research reads them with `gh pr list --state open --json
    headRefName,title,body,files,createdAt` and counts only those from a `factory/` branch (the scout's own pull
    requests aren't one).
  - Their order is the one in which "Recommended order" names them, its numbered items first, then its paragraph after
    them; "Recommended order" names an idea by its title or the start of it, and the paragraph by a description, which
    research matches to an entry; a candidate it doesn't name comes last, in IDEAS.md's order.
  - The newest post is the one an open `factory/` pull request adds, the pull request opened last (`createdAt`), since
    it goes live after `master`'s; without one, `master`'s post with the latest `<day>` in its file name. When the
    newest post isn't of the cluster `agent-ready-data`, research takes the first `agent-ready-data` candidate, when
    there is one; otherwise the first candidate (STRATEGY.md: an agent-ready data post at least every other time).
  - A note in "Recommended order" that asks to space an idea from a post ("space it from the deny-rules post") passes
    the idea over while that post is the newest; a note that asks for a check research makes anyway ("run the intent
    check for its main query first", D5) is research's work, not a reason to pass over. `candidates` in research's
    result names each idea it considered and why it took or passed over it.
  - An idea of the cluster `other` (standalone, IDEAS.md's entry format) is passed over, and a named one is D4's `none`:
    `check_posts.rb` requires a post's `cluster` to be a key of `_data/clusters.yml`, which has none for it, so its post
    would fail draft's checks. Standalone posts stay with the skill until resume-template gives them a cluster key or
    the check another rule.
  - One idea per task. Two tasks started close together can pick the same idea, since its pull request opens only at the
    end of draft: accepted, with one scheduled task every 3 days; tasks by hand are started one at a time.
- **D4** research's verdict is `go`, `park` or `none` (proposed with this spec; Christian, Nov 23 2026):
  - `none`: there is no idea to pick: no candidate; a named idea that isn't an entry of IDEAS.md, isn't `ready`, has no
    evidence file or has an open pull request (no fallback to the pick of D3: a task that names an idea writes that one
    or none); or no `_blog/IDEAS.md`. The task completes with the reason and opens no pull request; the reason shows in
    the task's record, in research's result and the router's reasons (`srt show`, the TUI), not in `srt tasks`' table.
  - `park`: the idea doesn't clear the bar: its evidence file isn't complete by its README (a writer can't write the
    post "without guessing"), the fresh intent check finds the gap filled, a post on the site already answers its
    question (a variant, which STRATEGY.md's "Choosing the next post" rules out), or a fact its story rests on no longer
    holds at its source. park follows (D11).
  - `go`: otherwise; draft follows.
- **D5** research checks again what a job can reach, since the scout's look may be weeks old (Christian, Nov 22 2026):
  - the intent check of STRATEGY.md's "Search intent", with WebSearch: what ranks for the main query and a variant now,
    and so the post type; what the top results and AI answers say and what they lack; the follow-up questions; the terms
    people use. One page under different query strings counts once. When the evidence file leaves the main query open
    (the semantic layer's does), research searches its candidates and picks one by STRATEGY.md's rules, the reason in
    `intent`, and draft titles the post for it. The slug stays the evidence file's (its README: "the post's planned
    slug"), whatever main query research picks, since D3 and D12 find the post by it;
  - every `repo` row of the evidence file at its source, in the clone or a context repo, and every `web` row at its URL:
    each `holds`, `changed` (with the value and the source found), `not_found`, or `unchecked` (research couldn't reach
    the source, with why). `host` rows are taken as given and not checked, and research adds no fact only the host has.
    A row whose Where names `repo` and `host` both is checked in the repo, its state the repo part's, and the rest of it
    is taken as given.
  - research reads a context repo's history with `git -C <the repo's path> log` and `git -C <the repo's path> show`,
    each of the five context repos named in its tools by its path: the evidence files cite commits of context repos (a
    commit's body in shibui-workflow, for one). Each rule names the path in full, since a `*` before `log` or `show`
    would also let git's own options through, and `-c diff.external=<program>` there, with `--ext-diff` after the
    subcommand, runs that program (git's docs: `git-config`'s `diff.external`, `git-show`'s `--ext-diff`). This is the
    follow-up [worker](../../docs/specs/worker.md) D30 left to the playbooks, for research alone.
  - A dated number of a `repo` row (or of the repo part of a row whose Where names `repo` and `host`), measured at a
    named commit or on a date (a file's size in characters or lines, a count of files or rows), is counted at its
    cited source, as every row is, and also at the head: the clone as cloned at the task's ref, or the context repo's
    checkout, master as the worker cloned it (Christian, Nov 28 2026). research counts with a pipe of its commands
    (`git show <commit>:<path> | wc -m`, `git -C <the repo's path> show <commit>:<path> | wc -m`). When the head gives
    another value, research records it in `found`: the number as `fact`; the path, the head's short commit
    (`git log -1 --format=%h`, `git -C <the repo's path> log -1 --format=%h`) and the command as `source`; the day it
    counted as `day`. The row's
    own state stays its cited source's (`holds` when the cited commit gives the row's value), and the same value at the
    head adds nothing. A number research can't count at the head (a `host` row's, a live system's) follows the
    row as written. Task a45383c9's post (Nov 28 2026): the evidence file's row 7 gave gamble's CLAUDE.md sizes
    measured at commit 4ea243c; research checked the row at that same commit, so it held; it saw newer commits but had
    no command to count characters, and the post said the root file "may be larger by now"; at gamble 206d33e,
    `gambledbt/CLAUDE.md` had 61,453 characters, not the post's 50,232.
  - research's tools allow `wc` as `Bash(wc *)`, a rule that may end in `*` while the `git -C` rules name their paths
    (Christian, Nov 28 2026): `wc` reads any path, as Read, Grep, Glob and `ls` already do, and none of its options
    writes a file or runs a program (`wc --help`: the counts, `--files0-from`, which reads a list of file names, and
    `--total`), so research still edits nothing (R2); git's options, which a `*` before `log` or `show` would let
    through, can run a program (above). draft and fix get nothing new: they allow Bash and run with deny rules only.

  - The evidence file's "Don't claim" and "Excerpts", and the idea's `[PIT]` marks and `Re-verify:` line in IDEAS.md,
    may ask for a check before a fact is used. One a job can make (reading a file in a context repo before quoting it)
    research makes. One it can't is no reason to park, and the post follows the item as written: what it says not to
    claim isn't claimed; a number it says not to use without a re-check isn't used (the evidence README); a result bound
    to a version (the probes on Claude Code 2.1.328) is stated with that version and its date, as WRITING.md's dated
    observations ("doesn't need re-testing before publishing"), and nothing is claimed about a later version. A probe
    that runs Claude Code (`claude -p`) is a check no job makes: its cost would sit outside the task's budget, and
    draft's and fix's deny lists refuse `claude -p`.
  - research's deny list refuses any command holding `GIT_`, `--ext-diff` or `--output`: an environment variable before
    `git` (`GIT_EXTERNAL_DIFF`, `GIT_CONFIG_PARAMETERS`) could run a program too, and whether Claude Code matches an
    allow rule after such a prefix wasn't checked; `--output` writes a file.

  draft states a fact only from the evidence file, as research's re-check left it, or from a row of research's `found`:
  a fact research found itself (what ranks now, a page it fetched, a file attached to a task by hand in
  `local_state/inputs/`, taken as given like a `host` row), each with its source and the day it was read, so that review
  can check the post against it. Where research's `found` gives a dated row's value at the head, the post states that
  value with its commit and day ("on November 28, 2026, at gamble 206d33e"), its fact-sheet row citing research's
  found fact; the evidence file's dated value is stated only where the story needs it (a before and after, a growth),
  and then with its own commit and date (Christian, Nov 28 2026). A row research left `unchecked` is used as the
  evidence file has it, and its fact-sheet row says it wasn't checked again. No job edits `_blog/evidence/`: a row
  research found `changed` goes into the post's fact sheet with the value and source found, and refreshing the file
  (its README: "Refresh a file when a source it cites changes") is the scout's, on the host. draft's and fix's tools
  deny edits there.
- **D6** The post goes straight to `_posts/<day>-<slug>.md`, its `date:` the same day: the day draft runs, in UTC
  (Christian, Nov 22 2026). The pull request is the draft, so `_drafts/` would only add a move, and a UTC day is never
  in the future in the site's `Europe/Berlin`, so a build never leaves the post out. No job changes the date later: with
  `auto-publish` the CI merges right after the report, and Christian renames a calibration post's file when he merges it
  days later, if the gap matters to him. A pull request continued days after a stop (D17) keeps the draft's day too:
  accepted, since it takes a stop and a reply, and the post then sits a few days lower on `/blog/`.
- **D7** review's findings are of four kinds; a review without a `fact`, `sensitive` or `rule` finding ends the loop,
  and a round that adds a number or a claim to the page, or changes what one says other than by cutting or hedging
  it, gets another review (Christian, Nov 22 2026; Nov 24 2026):
  - `fact`: a number or a claim without a row in the fact sheet; a row that disagrees with the evidence file, with
    research's re-check or with research's `found`; a fact only the host has that the evidence file doesn't hold; a
    `changed` or `not_found` row used as the evidence file has it; a sentence that says or implies something the
    evidence doesn't hold (a contrast, a comparison, an "unlike");
  - `sensitive`: anything of WRITING.md's "What never goes in a post" or the evidence file's "Sensitive", or a claim its
    "Don't claim" rules out (a fact stated as D5 says is none); and anything beyond the wording that a line of
    "Sensitive" or "Don't claim" deferring a decision to Christian allows ("ask Christian before …", "check with
    Christian first"), or a word that hints at more (Christian, Nov 26 2026): no job can ask him, so such a line is a
    prohibition. resume-template's evidence README forbids such lines; this rule is the backstop for older files and a
    scout's slip;
  - `rule`: a rule of WRITING.md, STRATEGY.md, `post-template.md` or CLAUDE.md's "Checklist per post" broken (the
    structure, a length, an AI tell, the link to a page of the site), WRITING.md's "Write for a reader who hasn't seen
    the sources" included: a number without its basis, a split count that doesn't add up, two things under one name, a
    reason next to the wrong sentence, also in a point of the cold read (D8) that holds (Christian, Nov 26 2026: filed
    as `wording`, which fix leaves, such sentences stayed in a post);
  - `wording`: how a sentence reads: nothing false said or implied, no rule broken, those of "Write for a reader who
    hasn't seen the sources" included.

  After a review whose `fact`, `sensitive` and `rule` counts are all 0 (a clean one, or one whose findings are all
  `wording`), the report, with `ready` true: its `wording` findings stay open, and the report shows them as a round no
  fix sorted. After any other review, a fix, which sorts each finding: `fix` when it holds and breaks something written
  down (the evidence file, research's re-check, a rule above); `reject` when it doesn't hold, with the evidence; `leave`
  when it holds and breaks nothing written down, and every `wording` finding, never `fix`, its sentence left as it is
  ("The scope", below). That a sentence uses the words of an evidence row, a fact-sheet row or a source note is no
  evidence to `reject` or `leave` a `rule` finding of "Write for a reader who hasn't seen the sources", and a
  `sensitive` finding beyond a line that defers to Christian is fixed by cutting, in every round (Christian, Nov 26
  2026). There is no `ask`, since nobody answers (D15), and a claim only Christian could confirm is cut or hedged
  (WRITING.md).
  - **The scope.** fix changes the sentences a finding quotes and what that change forces (the fact-sheet row, a
    sentence that refers to the changed one), and nothing else: no renamed heading, moved paragraph or rewritten
    passage, unless a `rule` finding is about the structure itself. A sentence a `leave` finding quotes stays as it is,
    unless a `fix` finding's change forces a change to it (the same sentence, or one that refers to the changed one),
    and then the `leave` disposition's `evidence` names that `fix` finding (Christian, Nov 28 2026): in task
    a45383c9, both rounds' fixes changed sentences of `wording` findings they had sorted `leave` ("trivially fixed in
    the same commit"), round 1 all six and round 2 one of two, which writes new text for the next review to pick at.
  - **A later round.** When its review reviewed a diff (D8), which fix's render tells as review's does (a finished fix
    names a finished review), fix fixes a `fact` or `sensitive` finding by cutting the claim, hedging it, or restating
    the evidence file's row in that row's terms, and a `rule` finding of "Write for a reader who hasn't seen the
    sources" by saying what the source's words mean or by cutting the sentence (Christian, Nov 26 2026): the fixes for
    its findings add no new claim and no new number. What a reply asks for is still done (D17), and the review after a
    reply's fix checks it.
  - **The self-check.** Before the round's commit, fix reads its own `git diff` and checks every added or changed
    sentence that states a number or a claim by review's `fact` and `sensitive` tests (the fact sheet, the evidence
    file, research's re-check and `found`, a reply, the evidence file's "Don't claim"); it cuts or corrects what fails
    in the same round. In a fix with a review, the same read also checks that no sentence a `leave` finding quotes
    changed other than as "The scope" allows, and undoes what does before the commit (Christian, Nov 28 2026); a fix
    without a review has no `leave` finding, and its render has no such check.
  - **The outcomes.** `fixed` when the round adds a number or a claim to what the page shows, or changes what one says
    other than by cutting or hedging it, the page being the body and the front matter's title, description, summary
    and FAQ; `prose_only` when a finding is sorted `fix`, the round's changes to the page only cut or hedge claims or
    change wording, and its changes to the fact sheet only drop rows, narrow them to what the post now says, or add or
    correct the row of a claim the page already shows, unchanged (the fact sheet is a Liquid comment that never
    reaches the page); `nothing_to_fix` when no finding is sorted `fix`. After `fixed`, another review; after
    `prose_only` or `nothing_to_fix`, the report: prose reviewed again draws more prose findings, software-change's
    rule for prose ([playbooks](../../docs/specs/playbooks.md) D36), for posts. A fix without a review (D16, D17) is `fixed` when it
    pushed a commit and `nothing_to_fix` otherwise, as software-change's ([playbooks](../../docs/specs/playbooks.md) R16), and a review
    follows it either way.

  Replaces, on Nov 24 2026, the loop's end on all four counts 0, a `wording` finding sorted `fix` where its sentence
  says something false, a round being `fixed` whenever it sorted a `fact` or `sensitive` finding `fix` (a claim cut or
  hedged included), and a round that added or changed a fact-sheet row being `fixed` whatever the finding's kind:
  of the first five stints, three stopped at fix's limit with findings open and none of their 13 reviews had all
  counts 0, since each fix wrote new text, which the next review, seeing only that diff (D8), found its findings in.
- **D8** The cold read runs in review's first round only (Christian, Nov 22 2026): a subagent started with the post's
  path and the skill's brief and nothing else, so that it reads as a reader, not against the rules. review sorts what it
  reports into the four kinds. A cold reader finds something every time, so a cold read in every round would keep the
  loop going.
  - For the same reason, a later round reviews only what changed since the last round a fix sorted: its base is the
    `head` of the newest finished review that a finished fix names as its `review`, and the round reviews the changes
    from that base to the branch's head, the passages they touch and the facts those passages state; without such a
    review, the whole post. review records `head`, the branch's commit it reviewed. This is software-change's base
    ([playbooks](../../docs/specs/playbooks.md) R17, D31): a review left unsorted (at fix's limit, after a failed fix) doesn't move the
    base, so the next round sees its passages again. Rounds over the whole change rarely come back clean.
- **D9** The pull request is GitHub's own draft from its creation until the report marks it ready, and its title
  carries no `Draft: ` prefix (Christian, Nov 22 2026; GitHub's own draft, Nov 24 2026, GAM-350): software-change's
  rule ([playbooks](../../docs/specs/playbooks.md) D54), with D54's GitHub commands, B being `factory/{{ task.short }}`. draft opens it
  with `gh pr create … --draft` (park too, D11), and only report marks it ready, with `gh pr ready B`: when the router
  starts it with `ready` true and the final checks of the newest finished fix, or without one of the draft, passed (at
  least one run, every run exiting 0); a park's pull request has no checks to pass. The router sets `ready` true after
  the review loop's stop (D7) and after park, and false otherwise (D15). resume-template's CI merges no GitHub draft.
  Replaces the `Draft: ` title ([playbooks](../../docs/specs/playbooks.md) D48), which blog-post used until Nov 24 2026: GitHub's free
  plan holds drafts on private repos (D48).
  - A push goes to a draft ([playbooks](../../docs/specs/playbooks.md) D54): fix makes the pull request a draft first, every round,
    before it changes anything, with `gh pr ready B --undo`, and draft does so right after `gh pr list --head B` finds
    the pull request of a branch it continues (D15). Otherwise a push after an earlier report marked it ready (a reply
    started a new stint, D17) would make the CI build and, with the label there, merge a commit no review saw.
  - draft and fix keep the title and description current with `gh pr edit B --title '<the title>' --body-file
    local_state/factory-pr.md`, which leaves the draft as it is; `mr_title` is the title as the pull request holds it.
  - A draft or a fix whose final checks fail still commits, pushes and keeps (or opens) its pull request, a draft, so
    that report can comment on it ([playbooks](../../docs/specs/playbooks.md) D21's rule, for posts).
- **D10** Publishing is one switch, a constant in `report.md`, off; the runtime MR that adds the CronJob turns it on
  (Christian, Nov 22 2026; its place in `report.md` proposed with this spec; Christian, Nov 23 2026). STRATEGY.md ties the label
  and the CronJob to the end of the calibration (the first two or three posts, merged by Christian), so one MR does
  both. With the switch on, report adds the label `auto-publish` before it marks the pull request ready, in a command of
  its own, so that the CI's `publish` merges on one event only: the label's `labeled` event comes while the pull
  request is still a draft, so `publish` skips it, and only the `ready_for_review` event finds both the label and a
  ready pull request. When the label's command fails, report doesn't run `gh pr ready`: the pull request stays a draft,
  `ready` is false, and the task fails (D15), since a ready pull request without the label would never be merged.
  - Not a task field: a task carries no field for it, only its prompt's text ([api](../../docs/specs/api.md) R4), and a free text that
    decides publishing fails on a typo. Not a file in resume-template: a job's own pull request could change it, and the
    CI lets `_blog/` through.
  - The factory still merges nothing: a job adds a label, and resume-template's CI merges (DESIGN.md "Goal" and "Guards"
    name this one exception, Christian's).
  - The label is created in resume-template by hand before the switch goes on, and resume-template's CLAUDE.md ("Factory
    jobs": "Christian merges") says then that the CI merges blog-post's pull requests.
  - A job of another playbook on resume-template (software-change's implement or fix, which hold the token and Bash)
    could add the label too, and the CI would merge its pull request when it changes only the blog's files. Accepted:
    nothing tells such a job to, deny lists are best effort ([playbooks](../../docs/specs/playbooks.md) R16), and the CI's file filter
    bounds what it can merge.
- **D11** An idea that doesn't clear the bar is parked in a pull request of its own (Christian, Nov 22 2026): park sets
  its status in IDEAS.md to `parked (<reason>; factory, <day>)` (D12's rule for the line), commits, pushes `factory/<8
  hex>` and opens a pull request, a GitHub draft, with the reason in its description; report marks it ready (D9),
  so the CI merges it once the switch is on, since it changes only `_blog/`. Without that record, the next task would
  pick the same idea again. The reason shows on GitHub. When the token belongs to Christian's own account, GitHub sends
  him no notification of the pull requests it opens: the open pull requests are the signal either way.
- **D12** The post's pull request marks its idea published (Christian, Nov 22 2026): draft sets the idea's status in
  IDEAS.md to `published (https://www.crichter.io/blog/<slug>/)` in the post's commit, as STRATEGY.md says: the status
  word after `Status:` (`ready`) and the parentheses right after it, when it has them, are replaced, and the rest of the
  line (the evidence file's path, the notes) stays, since the scout reads it. A pull request closed unmerged leaves
  `master`'s `ready`; one that conflicts with a scout's change to the same lines isn't merged and stays open.
- **D13** A factory post carries `factory_task: <8 hex>`, the task's short ID, in its front matter, for the experiment
  (STRATEGY.md, "Measuring the experiment"; Christian, Nov 22 2026): a post without the key was written interactively.
  The layout doesn't render it, and `check_posts.rb` ignores keys it doesn't check. A post's cost: report's comment sums
  its jobs' costs (the router's calls not included, as in software-change's report), and the router's closing summary
  names the task's total, `task.cost_usd`.
- **D14** The models, efforts and limits are Christian's (Nov 22 2026), and their values stand in the front matter alone
  ([playbooks](../../docs/specs/playbooks.md) D46): the largest model for draft, review and fix, a smaller one for research, the smallest
  for report and park; a task's jobs and cost capped, and each template's jobs. The cost cap was set without a post's
  cost measured (O1).
- **D15** The router never asks (Christian, Nov 22 2026: no approvals, and no pass by Christian on a factory post): the
  prose has no `ask_user`, and the front matter no `approvals`. Without Linear a question shows only in `srt` and the
  TUI, where nobody watches a scheduled task, so a task that waited would leave its pull request a draft until Christian
  happened to look.
  - A pull request exists when a finished draft reported an `mr_url`; the router sees no result of a failed job
    ([orchestrator](../../docs/specs/orchestrator.md) R31).
  - These end the task at once, with `fail` and the reason: a failed or lost research, draft, park or report (its retry
    included; park's retry is `none`, since a second attempt at the task's ref would find its own branch pushed); a
    draft or a park that finished without an `mr_url` (but a draft that gave `park` as its reason, below); the task's
    jobs or cost at their limits, which no job can pass, naming the limit. A pull request a failed draft opened stays as
    it is, a draft. These stops leave no comment on a pull request: their reason is in the task's record only, and a
    scheduled task that stops before its pull request leaves no signal outside `srt` and the TUI (accepted: research and
    draft rarely fail outright). STRATEGY.md's "a draft pull request with the report's comment" holds for the stops
    below, not for these.
  - A job of the pull request's branch fails at its clone once GitHub has deleted the branch after a merge; that is one
    of the failures below, whose report then fails the same way and ends the task.
  - A draft that finds, before it pushes anything (and not one that continues a branch an earlier attempt pushed, whose
    park would collide with it), that the post can't stand on what research left (the facts its story rests on cut as
    `not_found` or `changed`) writes nothing and returns `park` with the reason; park follows, as after research's
    `park` (D11), so that the next task doesn't pick the idea again. A draft that continues a pushed branch and finds
    the same ends without an `mr_url`, so the task fails (above): rare, since draft's `resume` retry usually fails with
    `session_restore` ([playbooks](../../docs/specs/playbooks.md) D4).
  - After a failed or lost review or fix, after a draft or a fix whose final checks fail, or when the loop would go on
    and review or fix is at its limit: report with `ready` false, which runs `gh pr ready B --undo` (D9; an earlier
    stint's report may have marked it ready, and a fix that failed or was lost before its first step didn't make it a
    draft), so that the pull request is a draft with report's comment saying why, and then `fail`, so that the task's
    record shows a stopped task. The router gives the reason as report's `params.reason` (a failed job, a failing
    check, a limit), since a render sees no limits ([playbooks](../../docs/specs/playbooks.md) R7), and the comment states it.
  - report's retry is `fresh`: a lost report's second attempt may post a second comment, accepted.
  - The rules for a failed or lost job come before the MR guard's (D16): a stopped task's pull request stays a draft,
    which the CI doesn't merge, so a violation left in it closes no issue. One exception, accepted: a report that fails
    after its ready command, its last, leaves the pull request ready, and the CI may merge it while the task's record
    says failed.
- **D16** The MR guard ([orchestrator](../../docs/specs/orchestrator.md) R36) holds for blog-post's pull requests (proposed with this
  spec; Christian, Nov 23 2026): draft, fix and park name `branch`, `mr_title` and `mr_description` as `mr_fields`, and the prompts
  say that a pull request names no Linear issue, since a merge closes every issue its MR names. When the router's input
  holds a violation (the verdict on the newest finished result with `mr_fields`, [orchestrator](../../docs/specs/orchestrator.md) R36): a
  fix without a review, its notes naming each field and the ID, or, at fix's limit, report with `ready` false and then
  `fail` (D15); when the result is park's, `fail` at once, naming the violation.
  - Guard 6 refuses only a `complete` ([orchestrator](../../docs/specs/orchestrator.md) R33), and with the switch on the CI merges at
    report, before it. Before the merge, the prose's rule for the MR guard holds, from the verdict in the router's input
    ([orchestrator](../../docs/specs/orchestrator.md) R31), and the prompts' rule. Accepted: no code stops a merge before `complete`,
    since that would be orchestrator code for one playbook.
- **D17** Christian's reply continues a task whose pull request may still be open, and ends any other (Christian, Nov 23
  2026): during the calibration, and after a task that stopped, the pull request waits, and a reply is how Christian
  steers its post (`srt reply <8 hex> "…"` or the TUI; `srt` takes a unique prefix of the task's ID,
  [clients](../../docs/specs/clients.md) R3, and report's comment names it). The router reads what the reply asks for, the first case
  that fits:
  1. A reply while the task waits on the factory's own question (an error of the factory's,
     [orchestrator](../../docs/specs/orchestrator.md) R7, R13, R21a, R30, R35; blog-post's router asks none, so every `question` message
     of the task is the factory's): the rules again, for the newest job as if it had just ended, the reply as the notes
     of the job they start; with no job yet, research. It starts a new stint too, since Nov 25 2026
     ([orchestrator](../../docs/specs/orchestrator.md) R8; [playbooks](../../docs/specs/playbooks.md) D57).
  2. A reply to a task that ended (its newest decision `complete` or `fail`) that asks for a change to the post, when a
     finished draft reported an `mr_url`: a fix, the reply as its notes, with the open review below when there is one;
     then the rules as after any fix (its review, the loop, the report).
  3. A reply to a task that ended that asks it to go on ("run the review again", "go on"), by what stopped it:
     - a failed or lost research, draft, review or fix: that template again, the reply as its notes (a draft continues a
       branch an earlier attempt pushed, D15);
     - a draft or a fix whose final checks failed: a fix, the reply as its notes, which makes them pass;
     - a limit, or a report that failed or didn't mark the pull request ready: the rules again for the newest job that
       isn't a report, as if it had just ended, so that report's `ready` follows from the job before it;
     - anything else (a failed or lost park, a draft or a park that finished without an `mr_url`): case 4.
  4. Any other reply to a task that ended (one that asks for no change, such as "fine, I'll merge it", or to drop the
     post; any reply after `none` or after park; a change asked for when no draft reported an `mr_url`) ends it as it
     was: `complete` after a task that was done, `fail` with its reason after one that failed, saying that a new task
     writes another idea (`srt submit resume-template "idea: <slug>" --playbook blog-post`). No job closes a pull
     request, so Christian closes one he drops.

  Every reply starts a new stint, with fresh limits, case 1's included
  ([orchestrator](../../docs/specs/orchestrator.md) R8, [playbooks](../../docs/specs/playbooks.md) D42, D57).
  - A reply is a source and a decision for the jobs after it ([playbooks](../../docs/specs/playbooks.md) D51's reason: a review that
    doesn't see Christian's replies reports as findings what he decided): a fact only he gives in it is taken as given,
    like a `host` row, its fact-sheet row citing the reply and its day; a file attached to it (`local_state/inputs/`) is
    a source the same way; and what it asks for (a cut section, a reason only he knows) is no finding. draft, review and
    fix render the task's replies, oldest first.
  - fix's review is software-change's ([playbooks](../../docs/specs/playbooks.md) R16): the newest finished review after the newest
    finished draft or fix that has a finding, none otherwise. A fix started by a reply takes that review too, when the
    task stopped with one open (at fix's limit, after a failed fix, or after a review whose findings were all
    `wording`, D7), and sorts its findings beside doing what the reply asks: fix's prompt holds its review's findings
    and the router's notes, either or both; after a clean review it has none. A reply that only asks the task to go on
    (case 3) asks for no change: fix sorts the open review's findings by D7 alone (Christian, Nov 24 2026).
  - A fix the router started for a reply always gets a review after it, whatever its `outcome`: the reply's change is
    reviewed before the report, and that review's base (D8) is the last round a fix sorted, so it sees the reply's
    commit.
  - fix's limit is one above review's (Christian, Nov 24 2026), so that a stint a reply starts with a fix (cases 2 and
    3) keeps a fix for its last review: that first fix spends one, and with equal limits its last review had no fix
    left, so one finding there stopped the stint at fix's limit. A stint that starts with draft, each of its fixes
    after a review, never reaches the extra fix. Not taken: leaving the reply's fix out of fix's count, which would need
    the guard ([orchestrator](../../docs/specs/orchestrator.md) R33).
  - A reply after the merge fails at the fix's clone, and the report after it too (D15); a change to a published post is
    Christian's own edit, or a software-change task on resume-template. A path that edits a published post, from
    `master`, by WRITING.md's rule for updates, was left out (Christian, Nov 23 2026): the calibration is the window to
    steer, and later edits are rare by that rule.
  - A comment on the pull request on GitHub reaches no job: only `srt` and the TUI reach the factory.

## Requirements

- **R1** `playbook.md`'s front matter: `first: research`; `templates`: research, draft, review, fix, report, park;
  `limits`: the jobs, the cost and each template's jobs (D14); no `approvals` and no `task_template` (D15).
- **R2** The templates (D2). Each one's model, effort, tools and limits are its front matter's (D14), and its result is
  its `<template>.schema.json`:

  | Template | Phase | Session | Retry | Credentials | `ref` | `router_fields` | `mr_fields` | `params` |
  |---|---|---|---|---|---|---|---|---|
  | `research` | research | new | fresh | yes | the task's | `verdict`, `reason` | | |
  | `draft` | draft | new | resume | yes | the task's | `mr_url`, `checks` | `branch`, `mr_title`, `mr_description` | |
  | `review` | review | new | fresh | no | `factory/{{ task.short }}` | `counts` | | |
  | `fix` | review | resume draft, fix | resume | yes | `factory/{{ task.short }}` | `review`, `outcome`, `checks` | `branch`, `mr_title`, `mr_description` | |
  | `report` | report | new | fresh | yes | `factory/{{ task.short }}` | `posted`, `ready` | | `{"ready": boolean, "reason": string}`, `ready` required, `reason` given with `ready` false |
  | `park` | park | new | none | yes | the task's | `mr_url` | `branch`, `mr_title`, `mr_description` | |

  - No template has a `user_field` (no question is asked, D15) or a `spec_field`, so the task's spec stays its prompt
    ([playbooks](../../docs/specs/playbooks.md) D5).
  - What the tools let a job do:
    - research reads (Read, Grep, Glob, `git log`, `git show`, `ls`, `wc`, and `git -C <path> log` and `show` for each
      context repo, named by its path, D5), lists pull requests (`gh pr list`), and searches and fetches the web; it
      edits nothing;
    - draft and fix run Bash and edit in the checkout (`acceptEdits`), and draft starts a subagent (Agent); their deny
      lists refuse a merge, a review, `gh api`, a forced push and a push to `master` or `main`, as software-change's
      implement and fix ([playbooks](../../docs/specs/playbooks.md) R16), the label (any command holding `--label`, `--add-label`,
      `auto-publish` or `gh label`; D10: only report adds it), edits under `_blog/evidence/` and `claude -p` (D5);
    - review reads (Read, Grep, Glob, `git log`, `git show`, `git diff`, `ls`), runs `_blog/tools/voice_stats.py` and
      starts a subagent (Agent); its deny list refuses edits, commits, pushes, any `gh`, curl and wget, and it has no
      web: it checks the post against the evidence file and research's result, which hold the sources;
    - report reads, writes only under `local_state/`, and runs only `gh pr comment`, `gh pr edit` (the label, D10),
      `gh pr ready` (D9) and `gh pr view`;
    - park reads, edits only `_blog/IDEAS.md` and files under `local_state/`, and runs only `git checkout -b`, `git
      commit`, `git push origin factory/…` and `gh pr create`; its deny list is draft's (a merge, a review, `gh api`, a
      forced push, a push to `master` or `main`, the label): an allow rule can't name the branch (front matter isn't
      rendered), and `factory/x:master` would match `git push origin factory/*`.
- **R3** The results, the fields that the router and the later templates read:
  - research: `verdict` (`go`, `park`, `none`), `reason`, `idea` (its title in IDEAS.md), `slug`, `cluster`, `evidence`
    (the file's path), `intent` (D5's check), `facts` (each row checked: its number in the evidence file, its state,
    `holds`, `changed`, `not_found` or `unchecked`, and the value and source found, or why unchecked), `found` (each
    fact research found itself, D5: the fact, its source and the day), `candidates` (each idea it considered, and why
    taken or passed over, and what it took as named, D3);
  - draft: `park` (the reason it wrote nothing, D15, empty when it wrote the post), `branch`, `head`, `post` (the post's
    path), `mr_url`, `mr_title`, `mr_description`, `checks` (the final runs, each command with its exit code), `words`,
    `voice` (what the voice pass changed, and voice_stats' numbers), `linkedin` (two or three sentences to share the
    post with, a draft for Christian to rewrite, the skill's step 7);
  - review: `findings` (each with its file, line, `kind`, `fact`, `sensitive`, `rule` or `wording`, D7, its summary and
    the line it quotes), `counts` (per kind, all four), `cold_read` (whether it ran), `head` (the commit it reviewed,
    D8);
  - fix: `review` (its review's ID, empty without one), `dispositions` (each finding with its kind, its sort, `fix`,
    `reject` or `leave`, and the evidence), `outcome` (`fixed`, `prose_only`, `nothing_to_fix`), `commit`, `head`,
    `checks`, `branch`, `mr_title`, `mr_description`;
  - report: `posted`, `ready` (true when it marked the pull request ready with `gh pr ready` and that command
    succeeded; false otherwise), `labeled`, `note`;
  - park: `branch`, `mr_url`, `mr_title`, `mr_description`.
- **R4** What the prompts keep. Their wording is the playbook files' own ([playbooks](../../docs/specs/playbooks.md) D46); these are the
  properties the router, the tests and resume-template's CI rely on:
  - every prompt of several steps says not to end the turn before the last ([playbooks](../../docs/specs/playbooks.md) D6); no prompt
    restates the workspace file's rules ([playbooks](../../docs/specs/playbooks.md) D47); no prompt names `glab` (D1); the draft (D9):
    draft's and park's `gh pr create` commands hold `--draft`, draft's step 1 and fix's step 1 name `gh pr ready
    factory/{{ task.short }} --undo`, draft, fix and park hold no `gh pr ready` without `--undo`, report's `gh pr ready
    factory/{{ task.short }}` without `--undo` stands only in its ready case, and no prompt holds `--ready`, `isDraft`,
    a `--title 'Draft: ` or any `Draft: ` text; no playbook file names a Linear issue's ID;
  - research: the task's prompt; the pick's rule in D3's order, with `gh pr list --state open --json
    headRefName,title,body,files,createdAt` for the open pull requests; the three verdicts (D4); the re-check of `repo`
    and `web` rows, and not of `host` rows, and of a "Don't claim" item a job can check, and D5's rule for one it can't;
    `wc` in its tools sentence (D5); in step 5, a dated `repo` number counted at its cited source and at the head with
    `wc` in a pipe, the head's value, short commit, command and day in `found` when they differ and nothing when they
    agree, a number it can't count at the head followed as written, and the row's state its cited source's (D5);
  - draft: the task's prompt; research's `idea`, `slug`, `evidence`, `intent`, `facts` and `found`; in step 3, a dated
    number research's `found` gives at the head stated with its commit and day, and the evidence file's dated value
    only where the story needs it, with its own commit and date (D5); D5's rule for a check a job can't make (the fact
    dated, nothing claimed about a later version); when the post can't stand on them,
    `park` with the reason and nothing written, but never when it continues a pushed branch (D15); the branch
    `factory/{{ task.short }}` from the task's ref, or, when `origin/factory/{{ task.short }}` exists (an earlier
    attempt pushed), that branch continued, and its pull request kept when `gh pr list --head` finds one, and made a
    draft right after with `gh pr ready … --undo` (D9); the file
    `_posts/<day>-<slug>.md` with the UTC day, and `factory_task: {{ task.short }}`; the fact sheet in a Liquid comment
    whose first line starts with `Fact sheet, checked` (the text `check_posts.rb` looks for in the HTML, so that a leak
    fails the CI), each row with its source; the idea's status `published (…)`; step 5's content check naming the
    three rules of WRITING.md's "Write for a reader who hasn't seen the sources" (a number's basis, a split count that
    adds up, two things two names) and D7's rule for a line that defers to Christian; the voice pass as a subagent with
    the skill's brief, then the comparison, `voice_stats.py` and the searches for AI tells; then the fact check, every
    number and claim, the title, description, summary and FAQ included, against its fact-sheet row and that row's
    source, and nothing the evidence file's "Don't claim" rules out, what fails cut or corrected (D5; Christian, Nov 24
    2026); the checks (`bundle exec jekyll build`, `ruby _blog/tools/check_posts.rb`) in the foreground, once more
    after the commit and before the push, recorded in `checks`; no wait for the pull request's CI (D1); the pull
    request opened with `gh pr create … --draft`, or kept current with `gh pr edit … --title` when step 1 found it, its
    title without a prefix and its description from `local_state/factory-pr.md`, which names the idea's title (D3),
    and no label; a final check that fails still leaves the branch pushed and the pull request open, a draft (D9);
  - review: the post's path from draft's result; the evidence file's path, research's `facts`, each row with its state,
    and research's `found` (D7's `fact` kind reads them); D5's rule for a check a job can't make, so that a fact stated
    with the file's version and date, claiming nothing later, is no finding; in the first round (no earlier finished
    review) the whole post and the cold read's subagent with the post's path and the brief alone, a point it reports
    that holds and breaks a rule of "Write for a reader who hasn't seen the sources" being `rule`; in a later round no
    cold read, and the changes since D8's base, the `head` of the newest finished review that a finished fix names, or
    the whole post without one; the four kinds, each defined, `fact` with a sentence that says or implies what the
    evidence doesn't hold (a contrast, a comparison, an "unlike"), `sensitive` with anything beyond a line that defers
    to Christian, `rule` with WRITING.md's "Write for a reader who hasn't seen the sources" and its rules, and
    `wording` with nothing false said or implied and none of those rules broken (D7); the task's replies, oldest
    first, whose decisions and facts are no finding (D17); "Not findings": every finding an earlier finished fix sorted
    `reject` (with its evidence) or `leave`;
  - fix: its review's findings and the router's notes (a reply's, the MR guard's), either or both, and the changes each
    asks for; the task's replies, oldest first (D17); the three sorts in the schema's order, every `wording` finding
    `leave` and none `fix`, and a `leave` finding's sentence left as it is unless a `fix` finding's change forces it,
    that `fix` finding then named in `evidence` (D7); after them, that the words of an evidence row, a fact-sheet row
    or a source note are no evidence to `reject` or `leave` a `rule` finding of "Write for a reader who hasn't seen
    the sources", and that a `sensitive` finding beyond a line that defers to Christian is cut, in every round with a
    review (D7); and after
    that, that a reply that only asks to go on asks for no change (D17); in step 1, the scope, the sentences a finding
    quotes and what that forces, no renamed heading, moved paragraph or rewritten passage unless a `rule` finding is
    about the structure; in a later round alone (a finished fix names a finished review, D8), the rule that the fixes
    for its findings cut, hedge or restate the evidence file's row in that row's terms, a `rule` finding of that section
    fixed by saying what the source's words mean or by cutting the sentence, and add no new claim and no new number; at
    the start of step 3, before the round's commit, the self-check of its own `git diff` against the fact sheet, the
    evidence file and "Don't claim", and, in a fix with a review alone, that no sentence a `leave` finding quotes
    changed other than as D7's scope allows, what does undone (D7); the outcomes, `fixed` only when the
    round adds a number or a claim to the page or changes what one says other than by cutting or hedging it,
    `prose_only` also for a fact-sheet row added or corrected for a claim the page already shows, and a fix without a
    review's (D7); the checks as draft's, run on the round's commit, or on the branch's head when the round has none,
    so that `checks` is never empty, and no wait for the CI (D1); first, every round, before any change, the pull
    request made a draft with `gh pr ready … --undo`, and before the push its title and description kept current with
    `gh pr edit … --title`, the title without a prefix (D9);
  - report, rendered from `jobs`: the task's 8 hex digits, which `srt reply` takes (D17); with `ready` false,
    `params.reason` (D15); the post's path, or the parked idea and the reason to park it (draft's `park` when it gave
    one, research's `reason` otherwise), research's verdict, each review round's counts and its fix's sorts, each job's
    cost and their sum, and draft's `linkedin`; the comment written to `local_state/factory-note.md` and posted with `gh
    pr comment … --body-file`; when the comment posted, `params.ready` is true and D9's final checks passed (the newest
    finished fix's, or without one the draft's; none for park's pull request): with the switch on, `gh pr edit …
    --add-label auto-publish`, then, only when it succeeded, `gh pr ready factory/{{ task.short }}`, each once and in
    that order; otherwise neither, and instead `gh pr ready factory/{{ task.short }} --undo` (D15). With the switch
    off, no command names `auto-publish`;
  - park: research's `idea`, and as the reason draft's `park` when draft gave one, research's `reason` otherwise (D15);
    the status line it writes; its branch `factory/{{ task.short }}`; its commands, its `gh pr create` with `--draft`
    (D9); its pull request's title, without a prefix, which names the idea's title (D3).
- **R5** The prose (`playbook.md`'s body) holds the router's rules. Its numbered rules read in the order they apply, the
  first that fits winning, from 1 without a gap, and every "rule `<n>`" names one of them; the caps, checked before
  every `start_job`, stand outside them and name no value of the front matter. What it keeps:
  - a reply first (D17), then a failed or lost job or a finished one without its `mr_url` but a draft that returned
    `park` (D15), the cases that end the task at once before the others, then the rule after a report (below), so that a
    stopped task stays stopped, then the MR guard's rule (D16);
  - after research, each verdict's next step (D4);
  - after a draft, park when it returned `park`, a review when it reported an `mr_url` and its final checks passed (at
    least one run, every run exiting 0) (D15 otherwise);
  - after a review, the report with `ready` true when its `counts` of `fact`, `sensitive` and `rule` are all 0, a fix
    otherwise (D7);
  - after a fix, its final checks first (D15), then a fix without a review (the MR guard's, D16, or a reply's, D17) or
    one the router started for a reply (D17) gets a review, then its `outcome` (D7);
  - after park with an `mr_url`, the report with `ready` true; after a report that marked the pull request ready,
    `complete`, the summary naming `task.cost_usd` (D13), and after any other report, `fail`, naming why the task
    stopped (D15);
  - no `ask_user` anywhere (D15).

## Not in scope

- The CronJob, and turning the switch on (D10): a later runtime MR.
- The scout and the evidence files, resume-template's rules and files, the label's creation: resume-template's, by hand.
- Linear: blog-post's tasks have no Linear issue. Screenshots and post-specific preview cards: posts use the generic
  card (resume-template's CLAUDE.md, "Factory jobs"). Sharing posts.
- software-change, GAM-329's change to it, and moving software-change out of [playbooks.md](../../docs/specs/playbooks.md).

## Open checks

- **O1** What a post costs: the first task by hand (I1) shows it, and D14's cap follows.
- **O2** Whether the CI's `publish` runs once when report adds the label and then marks the pull request ready (D10):
  the first task with the switch on shows it. The answer can change D10's order of the two commands and R4's report.
- **O3** Whether Amplify deploys a merge that the CI's `publish` made with its own token (STRATEGY.md, "The publishing
  gate"): the first task with the switch on shows it. The answer can change D10 (whether the switch can stay on) and the
  CronJob's MR.

## Acceptance

Offline, in CI:

- **A1** The playbook loads with the others ([playbooks](../../docs/specs/playbooks.md) A1, whose list of the folder's playbooks gains
  it); R1's and R2's fields exactly: the templates, each template's phase, session, retry, credentials, `ref`,
  `router_fields`, `mr_fields`, `params`, and no `user_field`, `spec_field` or `approvals`.
- **A2** Each template's schema accepts a sample result and refuses one without any of its required fields; R3's enums
  in their order (research's verdicts and states, review's kinds, fix's sorts and outcomes).
- **A3** The deny lists, each command matched against the rules with `*` as any text: draft, fix and park refuse a
  merge, a review, `gh api`, a forced push, a push to `master` or `main` and the label (`--label`, `--add-label`,
  `auto-publish`, `gh label`), and draft and fix refuse `claude -p` and an edit under `_blog/evidence/`; draft and fix
  let the branch's push, `gh pr create`, `gh pr edit` and `gh pr ready factory/<8 hex> --undo` through (D9), and park
  its push and `gh pr create`; review refuses edits, `git commit`, `git push`, any `gh`, curl and wget, and allows
  neither WebSearch nor WebFetch; research allows `git -C <path> log` and `show` for each of resume-template's context
  repos and refuses them with an option before `log` or `show` (`git -C <path> -c diff.external=x show`), for another
  path, and with `GIT_`, `--ext-diff` or `--output` anywhere in the command, and allows `wc` in the checkout and on a
  context repo's path (D5); every command report's and park's prompts give is one their tools allow, and so is every
  command research's step 5 gives for counting, each command of a pipe on its own.
- **A4** Over blog-post's cases in `tests/blog_post_support.py`, rendered for resume-template on `conf/repos.toml`
  ([worker](../../docs/specs/worker.md) D29) and kept apart from the cases of the tests' fixture workspace ([playbooks](../../docs/specs/playbooks.md) A4,
  whose "every template has a case" leaves blog-post to this check): every template has a case; no case names `glab` or
  a Linear issue's ID; R4's property of the draft holds (D9); no case restates the workspace file
  ([playbooks](../../docs/specs/playbooks.md) A4's list); every case with a second step says not to end the turn before its last; every
  case renders the same with inputs as without ([inputs](../../docs/specs/inputs.md) A3).
- **A5** research's render holds the task's prompt, `idea: <slug>`, IDEAS.md's "Recommended order", `_blog/evidence/`,
  `gh pr list` with `headRefName`, `factory/`, `ready`, the three verdicts and the four states of a row; `wc` in its
  tools sentence, a command its tools allow; step 5's dated `repo` number counted at its cited source and at the head
  (`HEAD`), the head's value, short commit, command and day in `found` when they differ and nothing when they agree, a
  number it can't count at the head followed as written, and the row's state its cited source's (`holds`).
- **A6** draft's render holds research's slug, evidence path and checked rows, `park`, the branch `factory/<8 hex>` and
  `origin/factory/<8 hex>`, `gh pr list --head`, `_posts/`, `factory_task: <8 hex>`, the two checks, a `gh pr create`
  with `--draft` and `--body-file local_state/factory-pr.md`, D9's `gh pr edit factory/<8 hex> --title '<the title>'
  --body-file local_state/factory-pr.md`, and no `--label`; its step 1 names `gh pr ready factory/<8 hex> --undo`
  after `gh pr list --head`; its step 5's fact check after the comparison, naming the fact sheet, "Don't claim" and
  the FAQ; its step 5's content check naming the three rules of "Write for a reader who hasn't seen the sources" and
  the rule for a line that defers to Christian; its step 3 stating a dated number at the head with its commit and day,
  and the evidence file's dated value only where the story needs it, with its own commit and date.
- **A7** review's render: the evidence file's path and each of research's `facts` with its state; the cold read only
  without an earlier finished review; the base (D8): none in a first round, after a sorted round that review's `head`,
  after a review no fix sorted (a fix at its limit, a failed fix) still the last sorted round's `head`; "Not findings"
  from the earlier finished fixes' `reject` and `leave` entries only; the `fact` kind with a sentence that implies
  what the evidence doesn't hold (a contrast, a comparison, an "unlike"), and `wording` with nothing false implied;
  in both rounds, the `rule` kind naming "Write for a reader who hasn't seen the sources" and its rules, `wording`
  without them and still with nothing false implied, and `sensitive` holding a line that defers to Christian; the cold
  read's line that a point breaking one of those rules is `rule` in a first round only.
- **A8** fix's render: with a review, its findings and the three sorts in order; without one, no findings and the
  outcome of a fix without a review; the outcomes in the schema's order; its review is the newest finished review with a
  finding after the newest finished draft or fix: none after a clean review, and the open one after a review left at
  fix's limit, also when a reply started the fix (D17); `gh pr ready factory/<8 hex> --undo` in its step 1, and D9's
  `gh pr edit factory/<8 hex> --title '<the title>' --body-file local_state/factory-pr.md`, both before the push.
  Step 1's scope (the sentences a finding quotes; no heading, paragraph or passage changed unless a `rule` finding is
  about the structure); the later-round rule (no new number, the row restated in that row's terms, a reader-rule
  finding fixed by saying what the source's words mean or by cutting) in a later round's fix and not in a first round's
  or one without a review; the source-wording line and the cut of a `sensitive` finding beyond a line that defers to
  Christian in a fix with a review, in either round; step 3's `git diff HEAD` before the round's commit, against
  the fact sheet and "Don't claim"; `fixed` naming the page, its title, description, summary and FAQ, no kind of
  finding, and a claim changed other than by cutting or hedging it, and `prose_only` taking a fact-sheet row for a
  claim the page already shows; every `wording` finding under `leave` and none under `fix`; in a fix with a review, in
  either round, the `leave` bullet leaving its sentence as it is unless a `fix` finding's change forces it (the same
  sentence, or one that refers to the changed one), that finding named in `evidence`, and step 3's check of this in
  `git diff HEAD` before "One commit for the round", which a fix without a review lacks; the line on a reply that only
  asks to go on after the sorts' bullets, in none of them.
- **A9** report's render: the task's 8 hex digits, with `ready` false `params.reason`, the rounds, each job's cost and
  the sum; with `ready` true and passing checks, `gh pr ready factory/<8 hex>` once; with the switch on (the playbook
  copied to a temporary directory with the constant changed), the label command once, before it; with `ready` false,
  or with a failing final check or none, neither, and instead `gh pr ready factory/<8 hex> --undo`; with the switch
  off, no `auto-publish`; after park, the parked idea and no rounds, and `gh pr ready factory/<8 hex>` with `ready`
  true; after a draft that parked, draft's reason.
- **A10** park's render holds research's idea and reason, or draft's reason after a draft that parked, its branch and
  one `gh pr create` with `--draft` and no `Draft: ` title; each of its commands is one its tools allow, and its deny
  list refuses `git push origin factory/x:master` and a forced push.
- **A11** The prose: R5's order of the rules and their cross-references, the caps outside them without a number, no
  `ask_user`, each verdict of research and each outcome of fix named, and rule 7's report on the counts of `fact`,
  `sensitive` and `rule`.

By hand, on the factory on x500:

- **I1** A task by hand with `idea: claude-code-deny-rules`, the switch off. Shown: each decision and the rule it
  applied, each job's template and cost, the task's total (O1); each decision's rule is one of R5's, and each job the
  one R5 names after the job before it. A post's path: draft opens a pull request, a GitHub draft; the review loop
  ends by D7 or at a limit (D15); report's comment; the pull request marked ready only after D7's stop; the CI's
  build passes and its `publish` is skipped (no label); the pull request names no Linear issue; Christian merges it or
  closes it. A `park` or `none` is a result too, and then a task on the next idea follows, until one post has reached
  its report.

## Stops

- A rule of resume-template's files that this spec contradicts and doesn't decide: stop, and say which. Decided, so not
  a stop: D1's no wait for the CI (CLAUDE.md, "Factory jobs"), D6's `_posts/` without `_drafts/` (CLAUDE.md, "Blog";
  `post-template.md`'s first comment, both about posts written by hand), D11's park and its signal, and D15's stops
  without a comment (STRATEGY.md, "The factory writes posts"), D5's checks a job can't make (IDEAS.md's `[PIT]` and
  `Re-verify:`).
- Something blog-post would need orchestrator code for ([playbooks](../../docs/specs/playbooks.md) Stops).
- resume-template, its CI or GitHub behaving otherwise than "resume-template as found" says.
