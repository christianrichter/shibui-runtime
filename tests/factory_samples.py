"""Results of software-change's templates, valid against their schemas, for the tests of the playbooks and the
orchestrator: one home, so no suite imports another's test module. blog-post's are `tests/blog_post_support.py`'s."""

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


def sample(template: str) -> dict[str, Any]:
    return json.loads(json.dumps(SAMPLES.get(template, {'answer': 'heron'})))
