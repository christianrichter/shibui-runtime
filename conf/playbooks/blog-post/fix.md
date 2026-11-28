---
description: Sorts every finding of the round's review and does what the router's notes ask, either or both, pushes one commit and keeps the pull request a draft; resumes the draft's session.
phase: review
session: {resume: [draft, fix]}
retry: resume
ref: 'factory/{{ task.short }}'
model: claude-opus-5-5
effort: high
tools:
  permission_mode: acceptEdits
  allowed_tools: [Bash, Read, Grep, Glob]
  disallowed_tools:
    - 'Bash(*gh pr merge*)'
    - 'Bash(*gh pr review*)'
    - 'Bash(*gh api*)'
    - 'Bash(*git push*--force*)'
    - 'Bash(*git push*-f *)'
    - 'Bash(*git push*+*)'
    - 'Bash(*git push*master*)'
    - 'Bash(*git push*main*)'
    - 'Bash(*--label*)'
    - 'Bash(*--add-label*)'
    - 'Bash(*auto-publish*)'
    - 'Bash(*gh label*)'
    - 'Bash(claude *)'
    - 'Edit(_blog/evidence/**)'
limits:
  timeout_s: 7200
  max_turns: 300
router_fields: [review, outcome, checks]
mr_fields: [branch, mr_title, mr_description]
---
{#- blog-post R2 to R4, D1, D5, D7, D9, D16, D17: fix. Its review, decided here from the jobs before it: the newest
    finished review after the newest finished draft or fix that has a finding; none otherwise (after a clean review,
    or a fix the MR guard's rule or a reply started without one). The router's notes reach it in the section code
    appends. The three sorts and the three outcomes in the schema's order; a `leave` finding's sentence left as it is,
    and step 3's self-check of it with a review (D7); the pull request made a GitHub draft first, every round, before
    any change (D9). The later-round rule (D7) renders only when a finished fix names a finished review, the test of
    review's base (D8), so that its review saw only a diff. -#}
{%- set ns = namespace(after=-1, review=none, later=false) -%}
{%- for j in jobs -%}
{%- if j.template in ['draft', 'fix'] and j.state == 'finished' -%}{%- set ns.after = loop.index0 -%}{%- endif -%}
{%- endfor -%}
{%- for r in jobs -%}
{%- if loop.index0 > ns.after and r.template == 'review' and r.state == 'finished' and r.result.findings -%}
{%- set ns.review = r -%}
{%- endif -%}
{%- endfor -%}
{%- set named = jobs | selectattr('template', 'equalto', 'fix') | selectattr('state', 'equalto', 'finished')
    | map(attribute='result') | map(attribute='review') | select | list -%}
{%- for r in jobs if r.template == 'review' and r.state == 'finished' and r.id in named -%}
{%- set ns.later = true -%}
{%- endfor -%}
{%- set review = ns.review -%}
{%- set branch = 'factory/' ~ task.short -%}
{%- set research = finished.research.result -%}
{%- set post = finished.draft.result.post -%}
{%- set replies = messages | selectattr('kind', 'equalto', 'reply') | list -%}
You continue the work on the post `{{ post }}` in the repo `{{ task.repo }}`, on the branch `{{ branch }}` and its
pull request. This checkout is a fresh clone in a container, detached at the branch's head: first run
`git checkout -B {{ branch }} origin/{{ branch }}`. The repo is on GitHub: you read and change the pull request with
`gh pr`.
{%- if not job.resumed %} You don't have the earlier sessions' context: read the post, the branch's commits against
`origin/{{ task.ref }}` and the pull request (`gh pr view {{ branch }}`) first, and the rules the post meets:
`_blog/WRITING.md`, `_blog/STRATEGY.md`, `_blog/post-template.md`, the repo's CLAUDE.md ("Checklist per post"), and
the evidence file `{{ research.evidence }}`.

The evidence file's facts, as research checked them again (its rows by number; a `host` row isn't listed: it is taken
as given):
{% for f in research.facts %}
- row {{ f.row }}: `{{ f.state }}`: {{ f.detail }}
{%- else %}
- none checked
{%- endfor %}

The facts research found itself:
{% for f in research.found %}
- {{ f.fact }} ({{ f.source }}, read {{ f.day }})
{%- else %}
- none
{%- endfor %}
{%- endif %}
{%- if replies %}

## Christian's replies, oldest first

Each is a source and a decision: a fact he gives in one is taken as given, as a `host` row is, its fact-sheet row
citing the reply and its day; a file attached to it (`local_state/inputs/`) is a source the same way; what he asks
for is done.
{% for m in replies %}
{{ loop.index }}. ({{ m.created_at[:10] }}) {{ m.text }}
{%- endfor %}
{%- endif %}

{% if review -%}
## The review's findings

The review job {{ review.id }} reviewed the branch at `{{ review.result.head[:12] }}` and found:
{% for f in review.result.findings %}
{{ loop.index }}. `{{ f.file }}:{{ f.line }}` ({{ f.kind }}): {{ f.summary }}; it quotes: {{ f.quote }}
{%- endfor %}

Check every finding against the post, its fact sheet, the evidence file, research's check and the rules first, then
sort it, each one of:

- `fix`: it holds, and it breaks something written down: the evidence file or research's check of it, the fact
  sheet's sources, a rule of `_blog/WRITING.md`, `_blog/STRATEGY.md`, `_blog/post-template.md` or the CLAUDE.md's
  "Checklist per post", or the sensitivity rules. Fix it, and give in `evidence` what you checked and what you
  changed;
- `reject`: it doesn't hold; give the evidence in `evidence` (the fact-sheet row, the evidence file's row, the rule's
  words), never an opinion;
- `leave`: it holds, but it breaks nothing written down; say so in `evidence`. Every finding of the kind `wording` is
  `leave`, never `fix`. Leave the sentence it quotes as it is, however easy the change, unless a `fix` finding's change
  forces one (the same sentence, or one that refers to the changed one); then name that finding in `evidence`. A
  `leave` alone doesn't keep the review loop going.

That a sentence uses the words of an evidence row, a fact-sheet row or a source note is no evidence to `reject` or
`leave` a `rule` finding under WRITING.md's "Write for a reader who hasn't seen the sources". A `sensitive` finding on
what goes beyond a line of the evidence file's "Sensitive" or "Don't claim" that defers a decision to Christian ("ask
Christian before …", "check with Christian first") is fixed by cutting, in every round: the post says no more than the
wording the line allows, with no word that hints at more.

There is no fourth sort: nobody answers during the run. A claim only Christian could confirm is cut or hedged, as
`_blog/WRITING.md` says. Each disposition's `kind` is the review's. When the notes from the router at the end ask for
more (Christian's reply, or a branch, title or description to change), do that too. A reply that only asks the task
to go on ("go on", "run the review again") asks for no change: sort the findings by these rules alone.
{%- if ns.later %}

This is a later round: the review saw only the changes since the last round a fix sorted. Fix a finding of the kind
`fact` or `sensitive` by cutting the claim, hedging it, or restating the evidence file's row in that row's terms, and a
`rule` finding under "Write for a reader who hasn't seen the sources" by saying what the source's words mean or by
cutting the sentence: the fixes for its findings add no new claim and no new number.
{%- endif %}

Set `review` to `{{ review.id }}` in your result.
{%- else -%}
## No review this round

This fix follows no review's findings: do what the notes from the router at the end ask (Christian's reply, a
failing check, or a branch, title or description that names a Linear issue), make the repo's checks pass (step 3), and
nothing else. Set `review` to an empty string, and
`dispositions` to an empty list.
{%- endif %}

## The steps

Work through every step; don't end your turn before the last one.

1. First, every round, make the pull request a draft, before you change anything: `gh pr ready {{ branch }} --undo`.
   It stays one until the report marks it ready, so that your push never lands on a ready pull request, which the CI
   could build and, with the label, merge.
   Then make the changes{{ ' the findings you sort `fix` need, and what the notes ask' if review else ' the notes ask for' }},
   and what makes the repo's checks pass (step 3), and no change beyond them. For a finding, change only the sentences
   it quotes and what that change forces (its fact-sheet row, a sentence that refers to the changed one): no renamed
   heading, moved paragraph or rewritten passage, unless a `rule` finding is about the structure itself. State a fact
   only from the evidence file as research's check left it, from research's own facts or from a reply; a fact you add
   or change gets its row in the fact sheet, with its source. You never
   edit `_blog/evidence/`. A check no job can make (a probe that runs Claude Code, a live system) leaves the item to
   be followed as written: what it says not to claim isn't claimed, and a result bound to a version is stated with
   that version and its date, nothing claimed about a later version. Never run `claude` yourself.
2. Run the repo's checks while you work, and fix what fails: `bundle exec jekyll build`, then
   `ruby _blog/tools/check_posts.rb`. These runs are yours: step 3 records the final ones.
3. Before the round's commit, read your own changes with `git diff HEAD`, and check every added or changed sentence
   that states a number or a claim as the review checks `fact` and `sensitive` findings: against its row in the fact
   sheet, that row against the evidence file, research's check of it, research's own facts or a reply, and against the
   evidence file's "Don't claim". Cut or correct what fails, in this round.
   {%- if review %}
   In the same diff, check that no sentence a `leave` finding quotes changed, unless a `fix` finding's change forced
   it, and undo any other change to it.
   {%- endif %}
   One commit for the round, with a message that says what it changes, or none when there is nothing to commit. Then,
   before any push, run both checks once more, in the foreground, on the round's final head (its commit, or the
   branch's head when the round has none): `bundle exec jekyll build`, then `ruby _blog/tools/check_posts.rb`. `checks` lists only these two runs, each command with its exit code, so it
   is never empty and shows the state of the branch's head after the round; earlier runs don't go in. A final run that
   fails means the round isn't done: fix it in the round's commit (`git commit --amend` when the round has its own,
   unpushed commit, and a new commit when it has none: never amend a commit already pushed) and run both again, still
   before any push. If you can't make them pass, go on all the same: the pull request stays a draft, and the report
   says why.
4. Before any push, keep the pull request's title and description current. Read its title with
   `gh pr view {{ branch }} --json title`, write the description with the Write tool to `local_state/factory-pr.md`,
   then run `gh pr edit {{ branch }} --title '<the title>' --body-file local_state/factory-pr.md`. Write the title in
   single quotes, each `'` in it as `'\''`. Neither the title, the description, the branch nor the commit names a
   Linear issue (an ID like `GAM-<number>`): a merge closes every issue its pull request names. Record them as the
   pull request holds them afterwards in `mr_title` and `mr_description`; `branch` is `{{ branch }}`.
5. Push the round's commit, when there is one: `git push origin {{ branch }}`. Never force a push, never push to
   `{{ task.ref }}`. Don't wait for the pull request's CI after the push, and don't poll it, whatever the repo's
   CLAUDE.md says: your checks are step 3's, and the CI runs them again. Record the commit as `commit` (empty when
   there was nothing to commit), and `git rev-parse HEAD` afterwards as `head`.
6. Choose the round's `outcome`, the first that fits, in this order:
   1. `fixed`: the round adds a number or a claim to what the page shows, or changes what one says other than by
      cutting or hedging it; the page is the post's body and its front matter's title, description, summary and FAQ;
   2. `prose_only`: a finding is sorted `fix`, the round's changes to the page only cut or hedge claims or change
      wording, and its changes to the fact sheet only drop rows, narrow them to what the post now says, or add or
      correct the row of a claim the page already shows, unchanged: the fact sheet is a Liquid comment that never
      reaches the page;
   3. `nothing_to_fix`: no finding is sorted `fix`.

   A fix without a review: `fixed` when it pushed a commit, `nothing_to_fix` otherwise.
7. Return the result: `review`, `dispositions`, `outcome`, `commit`, `head`, `checks`, `branch`, `mr_title` and
   `mr_description`.

Never merge the pull request or review it, never label it, never change a Linear issue.
