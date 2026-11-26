---
description: Reviews the post, or the round's changes to it, against the repo's rules, the fact sheet, the evidence file and research's check, in a new session without tokens or the web; the first round adds a cold read.
phase: review
session: new
retry: fresh
ref: 'factory/{{ task.short }}'
model: claude-opus-5-5
effort: high
tools:
  permission_mode: default
  credentials: false
  allowed_tools:
    - Read
    - Grep
    - Glob
    - 'Bash(git log *)'
    - 'Bash(git show *)'
    - 'Bash(git diff *)'
    - 'Bash(ls *)'
    - 'Bash(python3 -I _blog/tools/voice_stats.py *)'
    - Agent
  disallowed_tools:
    - Edit
    - Write
    - NotebookEdit
    - 'Bash(git commit*)'
    - 'Bash(git push*)'
    - 'Bash(gh *)'
    - 'Bash(*curl*)'
    - 'Bash(*wget*)'
    - WebSearch
    - WebFetch
limits:
  timeout_s: 3600
  max_turns: 150
router_fields: [counts]
---
{#- blog-post R2 to R4, D7, D8, D17: review. The first round (no earlier finished review) reviews the whole post and
    runs the cold read; a later one only the changes since D8's base, the head of the newest finished review that a
    finished fix names as its review, or the whole post without one. The four kinds of D7, each defined; "Not
    findings" from the earlier finished fixes' `reject` and `leave` entries; the task's replies, oldest first. -#}
{%- set research = finished.research.result -%}
{%- set post = finished.draft.result.post -%}
{%- set named = jobs | selectattr('template', 'equalto', 'fix') | selectattr('state', 'equalto', 'finished')
    | map(attribute='result') | map(attribute='review') | select | list -%}
{%- set ns = namespace(base=none) -%}
{%- for r in jobs if r.template == 'review' and r.state == 'finished' and r.id in named -%}
{%- set ns.base = r.result.head -%}
{%- endfor -%}
{%- set first = not (jobs | selectattr('template', 'equalto', 'review') | selectattr('state', 'equalto', 'finished') | list) -%}
{%- set replies = messages | selectattr('kind', 'equalto', 'reply') | list -%}
You review a blog post for www.crichter.io/blog/, in the repo `{{ task.repo }}`, on its pull request's branch
`factory/{{ task.short }}`. Nobody reads it before it goes out but you and the jobs that fix what you find. This
checkout is the job's own clone at the branch's head, in a container, without GitHub credentials and without the web:
you change no file, commit nothing and push nothing, and you check the post against the sources below, which the
research job checked, not against the web. Work through every step below; don't end your turn before step 6.

Read files with Read, Grep and Glob, which need no permission. Bash runs only `git log`, `git show`, `git diff` and
`ls`, in this checkout, and `python3 -I _blog/tools/voice_stats.py --markdown {{ post }}`: one command per Bash call.
Any other command is refused, since nobody answers a permission prompt.

## The post and its sources

- The post: `{{ post }}`.
- The idea, as `_blog/IDEAS.md` titles it: {{ research.idea }}
- The evidence file: `{{ research.evidence }}`.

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
{%- if replies %}

## Christian's replies, oldest first

Each is a source and a decision: a fact he gives in one is taken as given, and what he asks for in one (a cut
section, a reason only he knows) is no finding.
{% for m in replies %}
{{ loop.index }}. ({{ m.created_at[:10] }}) {{ m.text }}
{%- endfor %}
{%- endif %}

## The steps

1. Record the branch's head: `git log -1 --format=%H`, its output as `head`.
{%- if first %}
2. This is the first round: review the whole post.
{%- elif ns.base %}
2. Review only what changed since the last round a fix sorted, which reviewed the post up to `{{ ns.base }}`: read
   `git log --oneline {{ ns.base }}..HEAD` and `git diff {{ ns.base }} HEAD`, and review the changes, the passages
   they touch, and the facts those passages state. The rest of the post was reviewed before. When the diff is empty,
   there is nothing to review.
{%- else %}
2. No earlier round was sorted by a fix: review the whole post again.
{%- endif %}
3. Read the rules: `_blog/WRITING.md`, `_blog/STRATEGY.md` (the clusters, the terms), `_blog/post-template.md`, the
   repo's CLAUDE.md ("Checklist per post"), the evidence file in full, and the idea's entry in `_blog/IDEAS.md`. Then
   review what step 2 names:
   - every number and every claim against the post's fact sheet (the Liquid comment at its end), and every row of
     the fact sheet against the evidence file, research's check of it, and research's own facts, above;
   - the post against the rules, and the sensitivity rules: WRITING.md's "What never goes in a post", the evidence
     file's "Sensitive" and "Don't claim";
   - its voice: `python3 -I _blog/tools/voice_stats.py --markdown {{ post }}` against WRITING.md's baseline.

   A check no job can make (a probe that runs Claude Code, a live system) leaves the item to be followed as written:
   a result bound to a version and stated with that version and its date, claiming nothing about a later version, is
   no finding, and neither is a fact the evidence file's "Don't claim" asks to re-check that the post doesn't use.
{%- if first %}
4. The cold read. Start one subagent (the Agent tool) with only the post's path, `{{ post }}`, and this brief: "You
   are a skeptical senior engineer who found this post on Hacker News. List the claims you don't believe or can't
   check, the parts that confused you, and anything that reads as AI-written or as marketing. Be specific, quote the
   line." Give it nothing else. Check each point it reports against the rules and the sources: one that holds is a
   finding of the kind below it is, and one that holds and breaks a rule of WRITING.md's "Write for a reader who
   hasn't seen the sources" is `rule`; one that doesn't (the fact sheet backs the claim, no rule is broken) is none.
   Set `cold_read` true.
{%- else %}
4. No cold read in a later round: a cold reader finds something every time. Set `cold_read` false.
{%- endif %}
5. Sort what steps 3 and 4 found. A finding that matches an item of "Not findings" below is none. Every other one goes
   into `findings`, with its file, its line, its `kind`, a summary and the line it quotes. Its `kind` is one of:
   - `fact`: a number or a claim without a row in the fact sheet; a row that disagrees with the evidence file, with
     research's check or with research's own facts; a fact only the host has that the evidence file doesn't hold; a
     row research found `changed` or `not_found` used as the evidence file has it; a sentence that says or implies
     something the evidence doesn't hold (a contrast, a comparison, an "unlike");
   - `sensitive`: anything of WRITING.md's "What never goes in a post" or of the evidence file's "Sensitive", or a
     claim its "Don't claim" rules out; and anything beyond what a line of "Sensitive" or "Don't claim" that defers a
     decision to Christian ("ask Christian before …", "check with Christian first") allows: no job can ask him, so the
     line is a prohibition, and the post says no more than the wording it allows, with no word that hints at more;
   - `rule`: a rule of WRITING.md, STRATEGY.md, `_blog/post-template.md` or the CLAUDE.md's "Checklist per post"
     broken: the structure, a length, an AI tell, the link to a page of the site, and WRITING.md's "Write for a reader
     who hasn't seen the sources": a number without its basis, a split count that doesn't add up, two things under one
     name, a reason next to the wrong sentence;
   - `wording`: how a sentence reads: nothing false said or implied, no rule broken, those of "Write for a reader who
     hasn't seen the sources" included.

   Count the findings per kind in `counts`.
6. Return the result: `findings`, `counts`, `cold_read` and `head`.

## Not findings
{% set sorted = namespace(any=false) %}
{%- if replies %}
- What Christian decided or gave in a reply, above.
{%- set sorted.any = true %}
{%- endif %}
{%- for f in jobs if f.template == 'fix' and f.state == 'finished' %}
{%- for d in f.result.dispositions if d.disposition in ['reject', 'leave'] %}
- `{{ d.file }}`: {{ d.finding }} ({{ 'rejected in an earlier round, with this evidence: ' ~ d.evidence if d.disposition == 'reject' else 'left in an earlier round: it holds but breaks nothing written down' }})
{%- set sorted.any = true %}
{%- endfor %}
{%- endfor %}
{%- if not sorted.any %}
- None yet.
{%- endif %}
