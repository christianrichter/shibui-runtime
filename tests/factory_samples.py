"""Results of software-change's and blog-post's templates (blog-post: conf/docs/blog-post.md, a playbook of conf/),
valid against their schemas, for the tests of the playbooks and the orchestrator: one home, so no suite imports
another's test module. The two playbooks share template names (research, review, fix, report), so `sample` takes the
playbook's name."""

from __future__ import annotations

import json
from typing import Any


def finding(file: str = 'src/a.py', kind: str = 'code', summary: str = 'an off-by-one') -> dict[str, Any]:
    return {'file': file, 'line': 3, 'kind': kind, 'summary': summary, 'failure_scenario': 'the last item is lost'}


KINDS = ('code', 'test', 'docs', 'precision', 'wording')  # playbooks D35, in the schemas' order


def mutation(**fields: Any) -> dict[str, Any]:
    """One mutation the review's step 4 ran (playbooks D37)."""
    values: dict[str, Any] = {
        'file': 'src/a.py',
        'line': 3,
        'change': '`<` made `<=`',
        'command': 'uv run pytest tests/test_a.py',
        'caught': True,
    }
    values.update(fields)
    return values


def review_result(head: str, findings: list[dict[str, Any]] | None = None, **fields: Any) -> dict[str, Any]:
    findings = [finding()] if findings is None else findings
    counts = {k: sum(1 for f in findings if f['kind'] == k) for k in KINDS}
    result = {
        'base': 'b' * 40,
        'head': head,
        'reviewed': ' src/a.py | 2 +-',
        'extraction': 'text' if findings else 'clean',
        'mutations': [],
        'findings': findings,
        'counts': counts,
        'suppressed': [],
    }
    result.update(fields)
    return result


def fix_result(review: str = '', dispositions: list[dict[str, Any]] | None = None, **fields: Any) -> dict[str, Any]:
    result: dict[str, Any] = {
        'review': review,
        'dispositions': dispositions or [],
        'commit': 'd' * 40,
        'head': 'd' * 40,
        'branch': 'factory/abcd1234',
        'mr_title': 'Make srt session pull fail cleanly',
        'mr_description': 'What and why.',
        'checks': [{'command': 'make check', 'exit_code': 0}],
        'outcome': 'fixed',
        'questions': [],
    }
    result.update(fields)
    return result


def disposition(disposition: str, kind: str = 'code', **fields: Any) -> dict[str, Any]:
    values = {'finding': 'an off-by-one', 'file': 'src/a.py', 'kind': kind, 'disposition': disposition}
    values['evidence'] = 'pytest tests/test_a.py::test_last passes on master: the index is valid by contract'
    values.update(fields)
    return values


SAMPLES: dict[str, dict[str, Any]] = {
    'shape': {'reply': 'Two questions.', 'spec': '## The task\n…', 'open_questions': [], 'ready': True},
    'plan': {
        'summary': 'The plan.',
        'steps': [
            {'what': 'A clean error', 'files': ['src/cli.py'], 'tests': ['tests/test_cli.py'], 'proof': 'make check'}
        ],
        'questions': [],
    },
    'implement': {
        'branch': 'factory/abcd1234',
        'head': 'c' * 40,
        'mr_url': 'https://gitlab.com/stock2market/runtime/-/merge_requests/99',
        'mr_title': 'Make srt session pull fail cleanly',
        'mr_description': 'What and why.',
        'checks': [{'command': 'make check', 'exit_code': 0}],
        'handoff': 'Done; the review is next.',
        'proposals': [{'proposal': 'Name the exit codes in CLAUDE.md', 'reason': 'srt has eight'}],
        'questions': [],
    },
    'review': review_result('c' * 40, mutations=[mutation()]),
    'fix': fix_result(),
    'research': {'answer': 'It does.', 'sources': ['src/a.py:3']},
    'ask': {'answer': 'Because the spec says so.'},
    'report': {'posted': True, 'note': '## The factory report', 'pipeline': 'success', 'ready': True},
}


# --- blog-post's (conf/docs/blog-post.md R3) ---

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


def sample(template: str, playbook: str = 'software-change') -> dict[str, Any]:
    samples = POST_SAMPLES if playbook == 'blog-post' else SAMPLES
    return json.loads(json.dumps(samples.get(template, {'answer': 'heron'})))
