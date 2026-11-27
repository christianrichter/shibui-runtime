"""blog-post's helpers (conf/docs/blog-post.md, a playbook of runtime's conf/): its sample results, valid against its
schemas, and its cases, rendered for resume-template alone, a repo of conf/ (`conf_repos`), and kept apart from the
built-in playbooks' (`blog_post_cases`, blog-post A4): its prompts name `gh` whatever the forge (blog-post D1). It
imports only the package and the standard library, so that blog-post's tests need nothing of runtime's other test
helpers."""

from __future__ import annotations

import contextlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest import mock

from shibui_runtime.factory import repos
from shibui_runtime.factory.playbooks import Playbook
from shibui_runtime.factory.testing import Story

# --- blog-post's sample results (conf/docs/blog-post.md R3), valid against its schemas ---

POST_KINDS = ('fact', 'sensitive', 'rule', 'wording')  # blog-post D7, in the schemas' order
POST_CHECKS = [
    {'command': 'bundle exec jekyll build', 'exit_code': 0},
    {'command': 'ruby _blog/tools/check_posts.rb', 'exit_code': 0},
]
POST = '_posts/2026-11-23-claude-code-deny-rules.md'


def post_finding(kind: str = 'fact', summary: str = 'the probe count has no row', **fields: Any) -> dict[str, Any]:
    values: dict[str, Any] = {'file': POST, 'line': 12, 'kind': kind, 'summary': summary, 'quote': 'We probed 406.'}
    values.update(fields)
    return values


def post_review(head: str, findings: list[dict[str, Any]] | None = None, **fields: Any) -> dict[str, Any]:
    findings = [post_finding()] if findings is None else findings
    result: dict[str, Any] = {
        'findings': findings,
        'counts': {k: sum(1 for f in findings if f['kind'] == k) for k in POST_KINDS},
        'cold_read': True,
        'head': head,
    }
    result.update(fields)
    return result


def post_disposition(disposition: str, kind: str = 'fact', **fields: Any) -> dict[str, Any]:
    values = {'finding': 'the probe count has no row', 'file': POST, 'kind': kind, 'disposition': disposition}
    values['evidence'] = 'row 1 of the evidence file holds 406; the fact sheet now cites it'
    values.update(fields)
    return values


def post_fix(review: str = '', dispositions: list[dict[str, Any]] | None = None, **fields: Any) -> dict[str, Any]:
    result: dict[str, Any] = {
        'review': review,
        'dispositions': dispositions or [],
        'outcome': 'fixed',
        'commit': 'd' * 40,
        'head': 'd' * 40,
        'checks': POST_CHECKS,
        'branch': 'factory/abcd1234',
        'mr_title': 'Add the post on Claude Code deny rules',
        'mr_description': 'The idea, the post, the checks.',
    }
    result.update(fields)
    return result


POST_SAMPLES: dict[str, dict[str, Any]] = {
    'research': {
        'verdict': 'go',
        'reason': 'The evidence file is complete, and no page shows measured match shapes.',
        'idea': 'Claude Code deny rules: what a Bash pattern refuses, and what gets past it',
        'slug': 'claude-code-deny-rules',
        'cluster': 'coding-agents',
        'evidence': '_blog/evidence/claude-code-deny-rules.md',
        'intent': 'Docs and issues rank; a troubleshooting how-to.',
        'facts': [
            {'row': 1, 'state': 'holds', 'detail': 'lessons.md C2 says so'},
            {'row': 17, 'state': 'changed', 'detail': 'the docs now say "is not a boundary" (code.claude.com)'},
            {'row': 20, 'state': 'unchecked', 'detail': 'the page timed out'},
        ],
        'found': [{'fact': 'The permissions page ranks first.', 'source': 'WebSearch', 'day': '2026-11-23'}],
        'candidates': [{'idea': 'Claude Code deny rules', 'named_as': 'item 1', 'taken': True, 'why': 'first'}],
    },
    'draft': {
        'park': '',
        'branch': 'factory/abcd1234',
        'head': 'c' * 40,
        'post': POST,
        'mr_url': 'https://github.com/o/resume-template/pull/19',
        'mr_title': 'Add the post on Claude Code deny rules',
        'mr_description': 'The idea, the post, the checks.',
        'checks': POST_CHECKS,
        'words': 1500,
        'voice': 'Shorter sentences; median 16 words.',
        'linkedin': 'Deny rules are a guardrail, not a boundary.',
    },
    'review': post_review('c' * 40),
    'fix': post_fix('0000000a-0000-4000-8000-00000000000a', [post_disposition('fix')]),
    'report': {'posted': True, 'ready': True, 'labeled': False, 'note': "## The factory's report"},
    'park': {
        'branch': 'factory/abcd1234',
        'mr_url': 'https://github.com/o/resume-template/pull/20',
        'mr_title': 'Park the blog idea: Claude Code deny rules',
        'mr_description': 'Why it is parked.',
    },
}


def post_sample(template: str) -> dict[str, Any]:
    """A copy of blog-post's sample result of `template`, for `Story`'s `results`."""
    return json.loads(json.dumps(POST_SAMPLES[template]))


NAMED = 'idea: claude-code-deny-rules'  # blog-post D3: a task by hand names its idea with this line
CONF_REPOS_TOML = Path(__file__).resolve().parents[1] / 'conf' / 'repos.toml'


@contextlib.contextmanager
def conf_repos() -> Iterator[None]:
    """The repo maps of runtime's conf/repos.toml in place of the fixture workspace's (worker D29), for blog-post's
    renders, which are resume-template's (conf/docs/blog-post.md A4): every reader of the maps, the render's forge and
    servers included, gets them while it lasts."""
    maps = repos.load_repos(CONF_REPOS_TOML.read_text())
    with mock.patch.object(repos, 'repo_maps', return_value=maps):
        yield


def blog_post_cases(books: dict[str, Playbook], *, attached: bool = False, **task_fields: Any) -> dict[str, str]:
    """blog-post's cases (conf/docs/blog-post.md A4), keyed `blog-post/<case>`, for a task of resume-template on the
    paths a task takes, from `books` as the caller loads them from conf/playbooks/; `task_fields` change the task; with
    `attached`, every message comes with a file (inputs R10)."""
    book = books['blog-post']
    cases: dict[str, str] = {}

    def story(prompt: str = NAMED) -> Story:
        return Story(book, 'resume-template', attached=attached, prompt=prompt, results=post_sample, **task_fields)

    def research(**fields: Any) -> dict[str, Any]:
        return post_sample('research') | fields

    def drafted(prompt: str = NAMED) -> Story:
        s = story(prompt)
        s.add('research', cost_usd=0.8)
        s.add('draft', cost_usd=4.0)
        return s

    s = story()
    cases['research-named'] = s.render('research')
    cases['research-scheduled'] = story('Write the next post.').render('research')
    s.add('research', cost_usd=0.8)
    cases['draft'] = s.render('draft')
    s.add('draft', cost_usd=4.0)
    cases['review-round-1'] = s.render('review')
    r1 = s.add('review', result=post_review('1' * 40), cost_usd=1.5)
    cases['fix-review'] = s.render('fix')
    sorts = [
        post_disposition('fix'),
        post_disposition('reject', kind='rule', finding='a sentence of 40 words', evidence='WRITING.md sets no cap'),
        post_disposition('leave', kind='wording', finding='a plain verb', evidence='no rule names it'),
    ]
    s.add('fix', result=post_fix(str(r1.id), sorts), cost_usd=2.0)
    cases['review-after-a-fix'] = s.render('review')
    s.add('review', result=post_review('d' * 40, [], cold_read=False), cost_usd=0.9)
    cases['report-ready'] = s.render('report', params={'ready': True})

    cases['fix-no-review'] = drafted().render('fix')  # the MR guard's fix (blog-post D16)

    s = drafted()  # a failed fix stopped the task with the review open; a reply asks to go on (blog-post D17)
    r1 = s.add('review', result=post_review('1' * 40))
    s.add('fix', result=post_fix(str(r1.id), [post_disposition('fix')]))
    s.add('review', result=post_review('d' * 40, [post_finding('rule', 'no link to a page of the site', line=30)]))
    s.add('fix', 'failed', failure_reason='max_turns', reported=False)
    s.add('report', result={'posted': True, 'ready': False, 'labeled': False, 'note': 'Stopped.'})
    s.say('reply', 'Go on, and cut the second FAQ.')
    cases['fix-after-a-reply'] = s.render('fix')

    s = drafted()
    s.add('review', 'failed', failure_reason='timeout', reported=False)
    stopped = 'the review job failed (timeout)'
    cases['report-not-ready'] = s.render('report', params={'ready': False, 'reason': stopped})

    s = story()
    s.add('research', result=research(verdict='park', reason='A post on the site answers its question.'))
    cases['park'] = s.render('park')
    s.add('park')
    cases['report-after-park'] = s.render('report', params={'ready': True})

    s = story()
    s.add('research')
    s.add('draft', result=post_sample('draft') | {'park': 'Row 1 is not_found.', 'post': '', 'checks': []})
    cases['park-after-a-draft'] = s.render('park')
    s.add('park')
    cases['report-after-a-draft-that-parked'] = s.render('report', params={'ready': True})

    s = story()  # a failed draft; a reply asks to go on (blog-post D17)
    s.add('research')
    s.add('draft', 'failed', failure_reason='timeout', reported=False)
    s.say('reply', 'Go on.')
    cases['draft-after-a-reply'] = s.render('draft')
    return {f'blog-post/{k}': v for k, v in cases.items()}
