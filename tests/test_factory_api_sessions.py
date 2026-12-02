"""A session's files through the API (docs/specs/api.md A11: R26, D21), with the API's harness
(`tests/test_factory_api.py`): the in-memory store, a fake broker and a stubbed S3 client (`FakeS3`). The token on
both routes is A9's (`ROUTES`)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from shibui_runtime.factory import contracts as c
from tests.test_factory_api import Api

SESSION = UUID('5e551011-0000-4000-8000-000000000003')
OTHER = UUID('5e551011-0000-4000-8000-000000000004')
TRANSCRIPT = c.session_key(SESSION)
DIRECTORY = c.session_dir_prefix(SESSION)
AGENT = f'{DIRECTORY}subagents/agent-1.jsonl'
RESULT = f'{DIRECTORY}tool-results/r1.txt'
ESCAPE = f'{DIRECTORY}../../escape'


@pytest.fixture
async def api() -> Api:
    api = Api()
    api.s3.objects.update(
        {
            TRANSCRIPT: b'{"type":"user"}\n',
            AGENT: b'{}\n',
            RESULT: b'out',
            ESCAPE: b'x',  # resolves outside the session's directory: never listed nor served
            f'{DIRECTORY}.': b'x',  # resolves to the session's directory itself
            f'{DIRECTORY}../{SESSION}.jsonl.bak': b'x',  # resolves beside it, to a name that starts with its ID
            DIRECTORY: b'',  # a directory's key
            f'{DIRECTORY}sub/': b'',
            f'{TRANSCRIPT}.bak': b'not the transcript',
            c.session_key(OTHER): b'another session',
        }
    )
    return api


async def test_the_listing(api: Api) -> None:
    """api R26: a session with a transcript, two files under its directory and keys under its prefix that the
    listing skips; another session's transcript, outside the prefix."""
    response = await api.client.get(f'/sessions/{SESSION}')
    assert response.status_code == 200, response.text
    assert response.json() == [
        {'path': f'{SESSION}.jsonl', 'bytes': 16},
        {'path': f'{SESSION}/subagents/agent-1.jsonl', 'bytes': 3},
        {'path': f'{SESSION}/tool-results/r1.txt', 'bytes': 3},
    ]
    assert api.s3.calls == [('list_objects_v2', f'sessions/{SESSION}')]


@pytest.mark.parametrize(
    ('path', 'data'),
    [(f'{SESSION}.jsonl', b'{"type":"user"}\n'), (f'{SESSION}/subagents/agent-1.jsonl', b'{}\n')],
    ids=['transcript', 'a path with a slash'],
)
async def test_one_file(api: Api, path: str, data: bytes) -> None:
    """api R26: the transcript, and a file under the session's directory."""
    response = await api.client.get(f'/sessions/{SESSION}/files/{path}')
    assert response.status_code == 200, response.text
    assert response.content == data
    assert response.headers['content-type'] == 'application/octet-stream'


async def test_a_session_without_a_transcript_is_a_404(api: Api) -> None:
    """api R26: no transcript in the bucket; the listing, and a file whose object exists."""
    del api.s3.objects[TRANSCRIPT]
    for path in ('', f'/files/{SESSION}/subagents/agent-1.jsonl'):
        response = await api.client.get(f'/sessions/{SESSION}{path}')
        assert response.status_code == 404
        assert response.json() == {'detail': f's3://factory-test/{TRANSCRIPT} does not exist'}


@pytest.mark.parametrize(
    ('path', 'read'),
    [
        (f'{SESSION}/nope.txt', f'{SESSION}/nope.txt'),
        (f'{SESSION}/%2E%2E/%2E%2E/escape', f'{SESSION}/../../escape'),  # httpx keeps it; the key is ESCAPE's
        (f'{SESSION}/', f'{SESSION}/'),
        (f'{SESSION}.jsonl.bak', f'{SESSION}.jsonl.bak'),
        (f'{OTHER}.jsonl', f'{OTHER}.jsonl'),
    ],
    ids=['not listed', 'outside', 'a directory', 'beside the transcript', 'another session'],
)
async def test_a_path_the_listing_does_not_hold_is_a_404(api: Api, path: str, read: str) -> None:
    """api R26: paths the listing doesn't hold, one outside the session's keys among them; `read` is the path as the
    API reads it."""
    response = await api.client.get(f'/sessions/{SESSION}/files/{path}')
    assert response.status_code == 404
    assert response.json() == {'detail': f'session {SESSION} has no file {read}'}
    assert [call[0] for call in api.s3.calls] == ['list_objects_v2']


async def test_an_object_gone_since_the_listing_is_a_404(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    """api R26: the object goes between the listing and the read (NoSuchKey)."""
    listing = api.s3.list_objects_v2

    def listed_then_gone(**kwargs: Any) -> dict:
        page = listing(**kwargs)
        del api.s3.objects[RESULT]
        return page

    monkeypatch.setattr(api.s3, 'list_objects_v2', listed_then_gone)
    response = await api.client.get(f'/sessions/{SESSION}/files/{SESSION}/tool-results/r1.txt')
    assert response.status_code == 404
    assert response.json() == {'detail': f's3://factory-test/{RESULT} does not exist'}


@pytest.mark.parametrize('path', ['', f'/files/{SESSION}.jsonl'], ids=['listing', 'file'])
async def test_a_failing_listing_is_a_503(api: Api, path: str) -> None:
    """api R26: the listing fails, on both routes."""
    api.s3.list_fails = True
    response = await api.client.get(f'/sessions/{SESSION}{path}')
    assert response.status_code == 503
    assert response.json() == {'detail': f'listing s3://factory-test/sessions/{SESSION}: An error occurred (500)'}


async def test_a_failing_read_is_a_503(api: Api) -> None:
    """api R26: the read of a listed object fails."""
    api.s3.failing_gets[AGENT] = 1
    response = await api.client.get(f'/sessions/{SESSION}/files/{SESSION}/subagents/agent-1.jsonl')
    assert response.status_code == 503
    assert response.json() == {'detail': f'reading s3://factory-test/{AGENT}: An error occurred (500)'}


async def test_a_bug_is_not_a_503(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    """api R26: the listing raises an error outside `_s3_errors`."""

    def broken(**kwargs: Any) -> dict:
        raise ValueError('a bug')

    monkeypatch.setattr(api.s3, 'list_objects_v2', broken)
    with pytest.raises(ValueError, match='a bug'):
        await api.client.get(f'/sessions/{SESSION}')


@pytest.mark.parametrize('path', ['/sessions/not-a-uuid', '/sessions/not-a-uuid/files/x.jsonl'])
async def test_a_session_id_that_is_not_a_uuid_is_a_422(api: Api, path: str) -> None:
    """api R26: on both routes."""
    response = await api.client.get(path)
    assert response.status_code == 422
    assert api.s3.calls == []
