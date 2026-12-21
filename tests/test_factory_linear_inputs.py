"""The files uploaded to Linear in a prompt's texts (docs/specs/inputs.md A6: R18 to R22): the uploads found, their
names and the texts rewritten (`linear/uploads.py`, pure); the download (`LinearClient.download`), over the fake
Linear; and a start's and a reply's handling, over the fake Linear, the fake API and the in-memory record, through a
worker's round.

After every test, the fixture `the_token_goes_only_to_linear` checks the hosts of the Linear client's requests (inputs
Stops, linear R24)."""

from __future__ import annotations

import base64
import hashlib
import json
import time
from collections.abc import AsyncIterator
from collections.abc import Callable
from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import httpx
import pytest

from shibui_runtime.factory.api_models import MAX_REQUEST_FILE_BYTES
from shibui_runtime.factory.contracts import INPUT_NAME_PATTERN
from shibui_runtime.factory.contracts import MAX_INPUT_BYTES
from shibui_runtime.factory.contracts import check_input_name
from shibui_runtime.factory.linear.client import LinearIssue
from shibui_runtime.factory.linear.client import LinearUnavailableError
from shibui_runtime.factory.linear.client import UploadRefusedError
from shibui_runtime.factory.linear.posts import end_key
from shibui_runtime.factory.linear.posts import prompt_key
from shibui_runtime.factory.linear.posts import question_key
from shibui_runtime.factory.linear.prompts import JOB_RUNNING
from shibui_runtime.factory.linear.prompts import NOTE_POST
from shibui_runtime.factory.linear.prompts import REFUSED_POST
from shibui_runtime.factory.linear.start import first_prompt
from shibui_runtime.factory.linear.uploads import ABOVE_FILE
from shibui_runtime.factory.linear.uploads import ANSWERED
from shibui_runtime.factory.linear.uploads import UPLOADS
from shibui_runtime.factory.linear.uploads import Upload
from shibui_runtime.factory.linear.uploads import detail
from shibui_runtime.factory.linear.uploads import disposition_name
from shibui_runtime.factory.linear.uploads import find
from shibui_runtime.factory.linear.uploads import input_name
from shibui_runtime.factory.linear.uploads import rewrite
from tests.factory_linear import ISSUE
from tests.factory_linear import SESSION
from tests.factory_linear import START
from tests.factory_linear import Failure
from tests.factory_linear import Served
from tests.factory_linear import World
from tests.factory_linear import api_answer
from tests.factory_linear import api_lost
from tests.factory_linear import connect
from tests.factory_linear import issue_node
from tests.factory_linear import job_view
from tests.factory_linear import message_view
from tests.factory_linear import read_timeout
from tests.factory_linear import server_error
from tests.factory_linear import too_many

MIB = 1024 * 1024
ORG = '9f3c1e2a-0b4d-4e5f-8a6b-7c8d9e0f1a2b'
RECEIVED = 'thought: Received, looking at ENG-1.'
FIVE_SECONDS = {'connect': 5.0, 'read': 5.0, 'write': 5.0, 'pool': 5.0}  # linear R7
TEN_MINUTES = {'connect': 600.0, 'read': 600.0, 'write': 600.0, 'pool': 600.0}  # inputs R21
LINEAR_HOSTS = ('api.linear.app', 'uploads.linear.app')


def upload(n: int) -> str:
    """An upload's URL as Linear writes it (inputs "Linear's uploads as found"): 137 characters."""
    url = f'https://uploads.linear.app/{ORG}/{UUID(int=n)}/{UUID(int=1000 + n)}'
    assert len(url) == 137
    return url


A, B, C, D, E, F = (upload(n) for n in range(1, 7))
JWT = 'eyJhbGciOiJIUzI1NiJ9.eyJwYXRoIjoiL3VwbG9hZHMifQ.bWFkZS11cA-_x'  # a made-up signature


def chat_image(src: str, title: str = 'i3-screenshot.png') -> str:
    """An image uploaded in the chat, as a prompt's body holds it (inputs "Linear's uploads as found", Nov 22 2026)."""
    attrs = {'type': 'image', 'attrs': {'src': src, 'title': title}}
    return f'<linear-image>{json.dumps(attrs, separators=(",", ":"))}</linear-image>'


def prefix(url: str) -> str:
    """inputs R20, D14: an input's `<8 hex>` for the URL."""
    return hashlib.sha256(url.encode()).hexdigest()[:8]


def path(name: str) -> str:
    return f'local_state/inputs/{name}'


def disposition(kind: str, name: str) -> dict[str, str]:
    return {'Content-Disposition': f'{kind}; filename="{name}"'}


def files_of(body: dict[str, Any]) -> list[tuple[str, bytes]]:
    """The files a write to the API carried, each its name and its bytes."""
    return [(file['name'], base64.b64decode(file['content'])) for file in body.get('files', [])]


def timeouts(w: World, operation: str) -> list[dict[str, Any]]:
    return [timeout for op, timeout in w.api.timeouts if op == operation]


def linear_issue(description: str) -> LinearIssue:
    """The fake Linear's issue (`issue_node`'s defaults) as the adapter reads it."""
    return LinearIssue(
        ISSUE,
        'ENG-1',
        'Fix the thing',
        description,
        'https://linear.app/acme/issue/ENG-1/fix-the-thing',
        ('repo:alpha',),
    )


def input_view(name: str) -> dict[str, Any]:
    """inputs R7: a message's input as `GET /tasks/{id}` gives it."""
    return {'name': name, 'bytes': 3, 'sha256': '0' * 64}


def waiting(w: World, messages: list[dict[str, Any]] | None = None) -> UUID:
    """A task of the session waiting on a question that names a `shape` job, the question posted (linear R18a), after
    `messages`."""
    shape = job_view('shape')
    question = message_view('question', START - timedelta(hours=2), approves_job_id=shape['id'])
    task_id = w.task('waiting', jobs=[shape], messages=[*(messages or []), question])
    w.post(question_key(UUID(question['id'])), START)
    return task_id


def done(w: World) -> UUID:
    """A `done` task of the session, its end posted; the issue stays open, so that a reply goes to it (linear D24)."""
    task_id = w.task('done')
    w.post(end_key(task_id, w.ended_at(task_id)), w.ended_at(task_id) + timedelta(hours=1))
    return task_id


@pytest.fixture(autouse=True)
def the_token_goes_only_to_linear(world: World) -> Iterator[None]:
    """inputs Stops, linear R24: the hosts of the requests that carried the Linear client's token."""
    yield
    for request in world.linear.requests:
        if request.headers.get('authorization', '').startswith('Bearer '):
            assert request.url.host in LINEAR_HOSTS, request.url


# --- R18: the uploads found ---


def test_r18_finds_every_upload_url_wherever_it_stands() -> None:
    """inputs A6, R18, D17: an image, links with and without angle brackets, one URL twice, one in a code span, bare
    ones before `,`, ending a sentence and ending the text, a chat tag's signed URL, one in upper-case hex, and one
    upload under two signatures, in one text and across texts; beside a web link and another host's URL."""
    upper = f'{UPLOADS}{ORG.upper()}/{UUID(int=8)}/{UUID(int=1008)}'
    sentence = upload(7)
    description = (
        f'See ![shot.png]({A}) and [report.pdf](<{B}>), then [again]({A}).\n'
        f'In code: `{C}`\n'
        '[https://theuselessweb.com/](<https://theuselessweb.com/>) [site](https://example.com/x.png) '
        f'[x](https://uploads.example.com/{ORG}/{UUID(int=9)}/{UUID(int=1009)}) a bare {D}, one ending a sentence: '
        f'{sentence}. And the end: {E}.'
    )
    request = f'{chat_image(f"{F}?signature={JWT}")} and {B}?signature=other, then {upper}'
    assert find(description, request) == [Upload(url) for url in (A, B, C, D, sentence, E, F, upper)]
    assert find(request, description)[:3] == [Upload(F), Upload(B), Upload(upper)]
    assert find(f'{A}?signature=one and {A}?signature=two') == [Upload(A)]
    assert find('nothing here', '') == []


@pytest.mark.parametrize(
    'text',
    [
        chat_image('%E2%80%A6', 'pasted.png'),
        'https://uploads.linear.app/<org>/<uuid>/<uuid>',
        '[a](<https://uploads.linear.app/%3Corg%3E/%3Cuuid%3E/%3Cuuid%3E>)',
        f'{A}/x',
        f'{A}.png',
        f'{A}.x',
        f'{A}._x',
        f'{A}.-x',
        f'{A}_x',
        f'{A}-x',
        f'https://uploads.example.com/{ORG}/{UUID(int=1)}/{UUID(int=1001)}',
    ],
    ids=[
        'pasted-tag',
        'placeholder',
        'percent-encoded',
        'slash',
        'dot-png',
        'dot-x',
        'dot-underscore',
        'dot-hyphen',
        'underscore',
        'hyphen',
        'host',
    ],
)
def test_r18_what_stays_text(text: str) -> None:
    """inputs A6, R18, D17: the tag of an image pasted as text ("Linear's uploads as found", Nov 22 2026), a
    placeholder URL, a percent-encoded one, longer paths and another host. The longer paths pin R18's characters that
    may not follow the third UUID, its rule for a `.` included: `/x`, `.png`, `.x`, `._x`, `.-x`, `_x` and `-x`."""
    assert find(text) == []
    assert rewrite(text, {A: 'aaaa-a.png'}) == text


KIB_128 = 128 * 1024
NEAR_MATCH = f'{UPLOADS}{ORG}/{UUID(int=1)}/'


@pytest.mark.parametrize(
    ('text', 'found'),
    [(NEAR_MATCH * (KIB_128 // len(NEAR_MATCH) + 1), []), (f'{A}?' + 'x' * KIB_128, [Upload(A)])],
    ids=['near-matches', 'a-long-query'],
)
def test_r18_the_scan_is_linear(text: str, found: list[Upload]) -> None:
    """inputs R18, D16, D17 (uploads.py's docstring): at least 128 KiB of a near-match repeated, the host and two
    UUIDs and `/`, and of one match followed by a long query."""
    assert len(text) >= KIB_128
    started = time.monotonic()
    uploads = find(text)
    rewritten = rewrite(text, {A: 'aaaa-a.txt'})
    assert time.monotonic() - started < 2
    assert uploads == found
    assert rewritten == (path('aaaa-a.txt') if found else text)


# --- R20: the name ---


@pytest.mark.parametrize(
    ('header', 'name'),
    [
        ('inline; filename="ii1OTtwJ_400x400.jpg"', 'ii1OTtwJ_400x400.jpg'),
        ('inline; filename="export-run.pdf"', 'export-run.pdf'),
        ('attachment; filename="serve.py"', 'serve.py'),
        ('attachment; filename="insider_activists_detected.csv"', 'insider_activists_detected.csv'),
        ('attachment; filename=plain.txt', 'plain.txt'),
        ('inline; FileName="Upper.txt"', 'Upper.txt'),
        ('attachment; filename="a \\"quoted\\" name;x=y.txt"', 'a "quoted" name;x=y.txt'),
        ('attachment; filename="fallback.pdf"; filename*=UTF-8\'\'r%C3%A9sum%C3%A9.pdf', 'résumé.pdf'),
        ('attachment; filename*=UTF-8\'\'r%C3%A9sum%C3%A9.pdf; filename="fallback.pdf"', 'résumé.pdf'),
        ("attachment; filename*=iso-8859-1'en'%E9t%E9.txt", 'été.txt'),
        ('attachment; filename*=x-unknown\'\'a.txt; filename="b.txt"', 'b.txt'),
        ('attachment; filename*=UTF-8\'\'%FF.txt; filename="b.txt"', 'b.txt'),
        ('attachment; filename*=no-quotes.txt; filename="b.txt"', 'b.txt'),
        ('attachment; filename=""', None),
        ('inline', None),
        (None, None),
    ],
)
def test_r20_the_disposition_name(header: str | None, name: str | None) -> None:
    """inputs A6, R20: the headers of "Linear's uploads as found", and others."""
    assert disposition_name(header) == name


def test_r20_the_name() -> None:
    """inputs A6, R20, D14; each name checked against inputs R4 and D10."""
    p = prefix(A)
    long = 'x' * 200 + '.pdf'
    cases = [
        ('shot 1.png', f'{p}-shot_1.png'),
        (None, f'{p}-file'),
        ('résumé (final).pdf', f'{p}-r_sum___final_.pdf'),
        ('../.claude/x', f'{p}-.._.claude_x'),
        ('CLAUDE.md', f'{p}-CLAUDE.md'),
        (long, f'{p}-{long[-91:]}'),
    ]
    for filename, expected in cases:
        name = input_name(Upload(A), filename)
        assert name == expected
        assert INPUT_NAME_PATTERN.fullmatch(name)
        assert check_input_name(name) == name
    assert len(input_name(Upload(A), long)) == 100
    assert input_name(Upload(B), None) != input_name(Upload(A), None)
    [signed] = find(f'{A}?signature={JWT}')
    assert input_name(signed, None) == f'{p}-file'


# --- R21: the rewrite; R22: the detail ---


def test_r21_the_rewrite() -> None:
    """inputs A6, R18, R21, D15, D17: an image, a link in angle brackets, a signed link, one in a code span, a bare URL
    before `,`, a chat tag's signed `src`, a web link and a bare URL ending the text with `.`; signed URLs before a
    backslash and in a code span, each query ending there; the longest path; a text without uploads."""
    names = {A: 'aaaa-shot.png', B: 'bbbb-report.pdf', C: 'cccc-i3-screenshot.png'}
    text = (
        f'![shot]({A}) [report](<{B}>) [signed]({A}?signature={JWT}) `{B}` a bare {A}, '
        f'{chat_image(f"{C}?signature={JWT}")} [web](https://theuselessweb.com/) the end {B}.'
    )
    rewritten = rewrite(text, names)
    assert rewritten == (
        f'![shot]({path("aaaa-shot.png")}) [report](<{path("bbbb-report.pdf")}>) [signed]({path("aaaa-shot.png")}) '
        f'`{path("bbbb-report.pdf")}` a bare {path("aaaa-shot.png")}, {chat_image(path("cccc-i3-screenshot.png"))} '
        f'[web](https://theuselessweb.com/) the end {path("bbbb-report.pdf")}.'
    )
    assert 'signature=' not in rewritten
    escaped = f'\\"src\\":\\"{A}?signature={JWT}\\", `{B}?signature={JWT}`'
    assert rewrite(escaped, names) == f'\\"src\\":\\"{path("aaaa-shot.png")}\\", `{path("bbbb-report.pdf")}`'
    assert len(rewrite(A, {A: input_name(Upload(A), 'x' * 200)})) == 119 < len(A)
    plain = 'no uploads [here](<https://theuselessweb.com/>)\n'
    assert rewrite(plain, names) == plain
    assert rewrite(text, {}) == text


def test_r22_the_detail() -> None:
    """inputs A6, R22: the URL without its query."""
    [signed] = find(f'{A}?signature={JWT}')
    assert detail(signed, ABOVE_FILE) == f'{A}: above 20 MiB'
    assert detail(Upload(A), ANSWERED.format(status=404)) == f'{A}: the download was answered 404'


# --- R20, R22: the download ---


async def test_r20_a_download_sends_the_token_with_5_seconds_and_returns_the_bytes_and_the_name(world: World) -> None:
    """inputs A6, R20, linear R7, R24: answers with `inline`, with `attachment` and without `Content-Disposition`."""
    world.linear.uploads[A] = Served(b'%PDF-1.7', headers=disposition('inline', 'report.pdf'))
    world.linear.uploads[B] = Served(b'a,b\n', headers=disposition('attachment', 'data.csv'))
    world.linear.uploads[C] = Served(b'no header')
    client = world.linear_client()
    assert await client.download(A, 100) == (b'%PDF-1.7', 'report.pdf')
    assert await client.download(B, 100) == (b'a,b\n', 'data.csv')
    assert await client.download(C, 100) == (b'no header', None)
    _, *gets = world.linear.requests
    assert [(r.method, str(r.url), r.headers['authorization']) for r in gets] == [
        ('GET', url, 'Bearer token-1') for url in (A, B, C)
    ]
    for request in gets:
        assert request.extensions['timeout'] == FIVE_SECONDS


async def test_r20_a_401_fetches_a_new_token_once_and_a_second_fails_for_now(world: World) -> None:
    """inputs A6, R20, linear R24, R8: an expired token, then two 401s in a row, then a download after them."""
    world.linear.uploads[A] = Served(b'shot')
    client = world.linear_client()
    await client.download(A, 100)
    world.linear.expire_token()
    assert await client.download(A, 100) == (b'shot', None)
    assert world.linear.tokens == ['token-1', 'token-2']
    world.linear.fail(A, Failure(status=401), times=2)
    with pytest.raises(LinearUnavailableError, match='401 after a new token'):
        await client.download(A, 100)
    assert await client.download(A, 100) == (b'shot', None)
    auths = [r.headers['authorization'].removeprefix('Bearer ') for r in world.linear.requests if str(r.url) == A]
    assert auths == ['token-1', 'token-1', 'token-2', 'token-2', 'token-3', 'token-4']


async def cut_off() -> AsyncIterator[bytes]:
    """A body whose connection drops after its first chunk."""
    yield b'x' * 10
    raise httpx.ReadError('the connection dropped')


@pytest.mark.parametrize(
    ('failure', 'reason'),
    [
        (connect(), r'no answer from Linear \(ConnectError\)'),
        (read_timeout(), r'no answer from Linear \(ReadTimeout\)'),
        (server_error(500), 'answered 500'),
        (server_error(503), 'answered 503'),
        (too_many(), 'answered 429'),
        (None, r'no answer from Linear \(ReadError\)'),
    ],
    ids=['connect', 'read-timeout', '500', '503', '429', 'cut-off'],
)
async def test_r22_what_fails_for_now(world: World, failure: Failure | None, reason: str) -> None:
    """inputs A6, R22, linear R8: no answer, a body cut off, a 5xx and a 429."""
    if failure is None:
        world.linear.uploads[A] = Served(cut_off)
    else:
        world.linear.fail(A, failure)
    client = world.linear_client()
    with pytest.raises(LinearUnavailableError, match=reason):
        await client.download(A, 100)
    assert world.linear.tokens == ['token-1']


@pytest.mark.parametrize('status', [302, 403, 404, 410])
async def test_r22_any_other_status_refuses(world: World, status: int) -> None:
    """inputs A6, R22: each answer with a `Location`."""
    world.linear.uploads[A] = Served(b'', status=status, headers={'Location': 'https://storage.example.com/f.pdf'})
    client = world.linear_client()
    with pytest.raises(UploadRefusedError) as raised:
        await client.download(A, 100)
    assert raised.value.status == status
    assert [str(r.url) for r in world.linear.requests[1:]] == [A]


async def test_r20_the_body_is_read_to_the_cap_and_no_further(world: World) -> None:
    """inputs A6, R20: a streamed body of 40 MiB, read with the cap the handling uses."""
    pulled: list[int] = []

    async def chunks() -> AsyncIterator[bytes]:
        for n in range(40):
            pulled.append(n)
            yield b'x' * MIB

    world.linear.uploads[A] = Served(chunks)
    client = world.linear_client()
    body, _ = await client.download(A, 20 * MIB + 1)
    assert len(body) == 20 * MIB + 1
    assert len(pulled) <= 22


async def test_a_url_off_the_upload_host_is_refused_before_any_request(world: World) -> None:
    """inputs Stops, linear R24: URLs on other hosts, and one over `http`."""
    client = world.linear_client()
    for url in (
        'https://example.com/f.pdf',
        'https://uploads.linear.app.example.com/f.pdf',
        'http://uploads.linear.app/f',
    ):
        with pytest.raises(ValueError, match=r'uploads\.linear\.app'):
            await client.download(url, 100)
    assert world.linear.requests == []


# --- R18 to R22: a start ---

PDF, CSV, IMAGE, SCRIPT, NOTES, TRACE = A, B, C, D, E, F
DESCRIPTION = (
    'The export misses rows; the evidence:\n\n'
    f'[export-run.pdf]({PDF})\n\n'
    f'[insider\\_activists\\_detected.csv](<{CSV}>)\n\n'
    f'![ii1OTtwJ\\_400x400.jpg]({IMAGE})\n\n'
    f'[serve.py](<{SCRIPT}>)\n\n'
    f'[notes\\_v2.txt](<{NOTES}>)\n\n'
    'For fun: [https://theuselessweb.com/](<https://theuselessweb.com/>)'
)


def serve_the_description(w: World) -> list[tuple[str, bytes]]:
    """The description's uploads as Linear answers them (inputs "Linear's uploads as found"): a PDF and a JPEG
    `inline`, a script and a CSV `attachment`, each with `filename`; one more without `Content-Disposition`. The names
    and bytes the test expects, in the description's order."""
    served = [
        (PDF, b'%PDF-1.7 the run', disposition('inline', 'export-run.pdf'), 'export-run.pdf'),
        (
            CSV,
            b'name,score\n',
            disposition('attachment', 'insider_activists_detected.csv'),
            'insider_activists_detected.csv',
        ),
        (IMAGE, b'\xff\xd8\xff jpeg', disposition('inline', 'ii1OTtwJ_400x400.jpg'), 'ii1OTtwJ_400x400.jpg'),
        (SCRIPT, b'print(1)\n', {'Content-Type': 'text/x-python'} | disposition('attachment', 'serve.py'), 'serve.py'),
        (NOTES, b'v2', {}, 'file'),  # no header: `file`
    ]
    files = []
    for url, body, headers, name in served:
        w.linear.uploads[url] = Served(body, headers=headers)
        files.append((f'{prefix(url)}-{name}', body))
    return files


def replaced(text: str, files: list[tuple[str, bytes]], urls: list[str]) -> str:
    for url, (name, _) in zip(urls, files, strict=True):
        text = text.replace(url, path(name))
    return text


async def test_a_start_with_a_description_as_found(world: World) -> None:
    """inputs A6, R18 to R21, linear R15, R23: the description as "Linear's uploads as found" has it, and a request
    with a new upload and the description's PDF again."""
    world.issues[ISSUE] = issue_node(description=DESCRIPTION)
    files = serve_the_description(world)
    world.linear.uploads[TRACE] = Served(b'trace')
    files.append((f'{prefix(TRACE)}-file', b'trace'))
    worker = await world.started()
    request = f'@factory fix it; see [the trace]({TRACE}) and [export-run.pdf](<{PDF}>) again'
    prompt = world.prompt(request)
    await worker.round()
    assert world.outcome(prompt.id) == 'started'
    assert world.linear.upload_requests() == [PDF, CSV, IMAGE, SCRIPT, NOTES, TRACE]
    [body] = world.api.bodies('submit')
    assert files_of(body) == files
    urls = [PDF, CSV, IMAGE, SCRIPT, NOTES, TRACE]
    expected = first_prompt(linear_issue(replaced(DESCRIPTION, files, urls)), replaced(request, files, urls))
    assert body['prompt'] == expected
    assert 'uploads.linear.app' not in body['prompt']
    assert f'[export-run.pdf]({path(files[0][0])})' in body['prompt']
    assert f'[export-run.pdf](<{path(files[0][0])}>) again' in body['prompt']
    assert f'![ii1OTtwJ\\_400x400.jpg]({path(files[2][0])})' in body['prompt']
    assert '[https://theuselessweb.com/](<https://theuselessweb.com/>)' in body['prompt']
    assert timeouts(world, 'submit') == [TEN_MINUTES]
    assert world.posts()[0] == RECEIVED  # linear R15: before the downloads


async def test_a_request_stored_while_waiting_for_a_repo(world: World) -> None:
    """inputs A6, R19, linear R22: uploads in the description and in a request the session stores while it waits for
    a repo, then the click on a repo."""
    world.issues[ISSUE] = issue_node(labels=(), description=f'[app.log]({A})')
    world.linear.uploads[A] = Served(b'log')
    world.linear.uploads[B] = Served(b'trace')
    worker = await world.started()
    first = world.prompt(f'@factory fix it, see [trace.txt]({B})')
    await worker.round()
    assert world.outcome(first.id) == 'noted'
    assert world.linear.upload_requests() == []
    click = world.prompt('alpha')
    await worker.round()
    assert world.outcome(click.id) == 'started'
    assert world.linear.upload_requests() == [A, B]
    [body] = world.api.bodies('submit')
    names = [f'{prefix(A)}-file', f'{prefix(B)}-file']
    assert files_of(body) == [(names[0], b'log'), (names[1], b'trace')]
    assert f'[app.log]({path(names[0])})' in body['prompt']
    assert f'\nfix it, see [trace.txt]({path(names[1])})\n' in body['prompt']


@pytest.mark.parametrize('write', ['start', 'reply'])
async def test_without_uploads_nothing_changes(world: World, write: str) -> None:
    """inputs A6, R18, R21, linear R7: a text with a web link and another host's image in a code span."""
    text = 'Go on, [the docs](https://example.com/docs) and `![x](https://uploads.example.com/y)`.'
    worker = await world.started()
    if write == 'start':
        world.issues[ISSUE] = issue_node(description=text)
        prompt = world.prompt('@factory fix it')
    else:
        waiting(world)
        prompt = world.prompt(text)
    await worker.round()
    assert world.outcome(prompt.id) == ('started' if write == 'start' else 'forwarded')
    if write == 'start':
        [body] = world.api.bodies('submit')
        assert body['prompt'] == first_prompt(linear_issue(text), '@factory fix it')
    else:
        [body] = world.api.bodies('reply')
        assert body['text'] == text
    assert 'files' not in body
    assert timeouts(world, 'submit' if write == 'start' else 'reply') == [FIVE_SECONDS]
    assert world.linear.upload_requests() == []


def refused_404(w: World) -> tuple[str, str, list[str]]:
    return f'[gone.pdf]({A})', f'{A}: the download was answered 404', [A]


def refused_404_signed(w: World) -> tuple[str, str, list[str]]:
    return chat_image(f'{A}?signature={JWT}'), f'{A}: the download was answered 404', [A]


def refused_above_20_mib(w: World) -> tuple[str, str, list[str]]:
    w.linear.uploads[A] = Served(b'x' * 1)
    w.linear.uploads[B] = Served(b'x' * (20 * MIB + 1))
    return f'[small.txt]({A}) ![big.png]({B})', f'{B}: above 20 MiB', [A, B]


def refused_21_files(w: World) -> tuple[str, str, list[str]]:
    urls = [upload(n) for n in range(11, 32)]
    for url in urls:
        w.linear.uploads[url] = Served(b'x')
    return ' '.join(f'[f{n}.txt]({url})' for n, url in enumerate(urls, 1)), f'{urls[20]}: more than 20 files', urls[:20]


def refused_above_20_mib_in_all(w: World) -> tuple[str, str, list[str]]:
    w.linear.uploads[A] = Served(b'x' * (12 * MIB))
    w.linear.uploads[B] = Served(b'x' * (9 * MIB))
    w.linear.uploads[C] = Served(b'x')
    return f'[a.bin]({A}) [b.bin]({B}) [c.bin]({C})', f'{B}: above 20 MiB in all', [A, B]


REFUSALS = [refused_404, refused_404_signed, refused_above_20_mib, refused_21_files, refused_above_20_mib_in_all]


@pytest.mark.parametrize('refusal', REFUSALS, ids=lambda r: r.__name__)
async def test_refusals_of_a_start(world: World, refusal: Callable[[World], tuple[str, str, list[str]]]) -> None:
    """inputs A6, R20, R22, linear R21, R25: a 404, behind a link and behind a chat tag's signed URL, an upload past
    20 MiB, 21 uploads, and uploads past 20 MiB in all."""
    description, expected, requested = refusal(world)
    world.issues[ISSUE] = issue_node(description=description)
    worker = await world.started()
    prompt = world.prompt('@factory fix it')
    await worker.round()
    assert world.outcome(prompt.id) == 'refused'
    assert world.posts() == [RECEIVED, f'error: The factory refused the task: {expected}']
    assert prompt_key(REFUSED_POST, prompt.id) in world.record.tables.posts
    assert world.linear.upload_requests() == requested
    assert world.api.ops() == ['repos']  # linear R49's read before the uploads, and no POST /tasks


@pytest.mark.parametrize(
    ('sizes', 'refusal'),
    [
        ([MAX_INPUT_BYTES], None),
        ([12 * MIB, MAX_REQUEST_FILE_BYTES - 12 * MIB], None),
        ([12 * MIB, MAX_REQUEST_FILE_BYTES - 12 * MIB + 1], f'{upload(41)}: above 20 MiB in all'),
    ],
    ids=['one-of-20-mib', '20-mib-in-all', 'a-byte-past-20-mib-in-all'],
)
async def test_the_limits_at_20_mib(world: World, sizes: list[int], refusal: str | None) -> None:
    """inputs A6, R20, D7: uploads of 20 MiB, alone and in all, and of a byte more in all."""
    urls = [upload(40 + n) for n in range(len(sizes))]
    for url, size in zip(urls, sizes, strict=True):
        world.linear.uploads[url] = Served(b'x' * size)
    world.issues[ISSUE] = issue_node(description=' '.join(f'[f{n}.bin]({url})' for n, url in enumerate(urls, 1)))
    worker = await world.started()
    prompt = world.prompt('@factory fix it')
    await worker.round()
    if refusal is None:
        assert world.outcome(prompt.id) == 'started'
        [body] = world.api.bodies('submit')
        assert [len(content) for _, content in files_of(body)] == sizes
    else:
        assert world.outcome(prompt.id) == 'refused'
        assert world.posts()[-1] == f'error: The factory refused the task: {refusal}'
        assert world.api.ops() == ['repos']  # linear R49's read before the uploads, and no POST /tasks


async def test_a_refused_start_while_waiting_for_a_repo_drops_the_request(world: World) -> None:
    """inputs A6, R22, linear R21, R22: a stored request whose upload is answered 404, then the click on a repo."""
    world.issues[ISSUE] = issue_node(labels=())
    worker = await world.started()
    first = world.prompt(f'Fix it, see [gone.log]({A})')
    await worker.round()
    assert world.outcome(first.id) == 'noted'
    click = world.prompt('alpha')
    await worker.round()
    assert world.outcome(click.id) == 'refused'
    assert world.posts()[-1] == (
        f'error: The factory refused the task: {A}: the download was answered 404 The request is dropped; send a new '
        'one.'
    )
    session = world.record.tables.sessions[SESSION]
    assert (session.waits_for_repo, session.request) == (False, None)
    assert world.api.ops() == ['repos', 'repos']  # linear R49's reads, R22's and R17's, and no POST /tasks


# --- R18 to R22: a reply ---


async def test_a_reply_with_uploads(world: World) -> None:
    """inputs A6, R18, R20, R21: a reply with an image twice, a link in angle brackets and another host's URLs, to a
    task whose messages hold two of the names, one of them in a refused message."""
    held, old, new = f'{prefix(A)}-shot.png', f'{prefix(B)}-old.log', f'{prefix(C)}-file'
    earlier = message_view('reply', START - timedelta(hours=3), inputs=[input_view(held)])
    refused = message_view('reply', START - timedelta(hours=3), refused=True, inputs=[input_view(old)])
    worker = await world.started()
    waiting(world, [earlier, refused])
    world.linear.uploads[A] = Served(b'png', headers=disposition('inline', 'shot.png'))
    world.linear.uploads[B] = Served(b'log', headers=disposition('attachment', 'old.log'))
    world.linear.uploads[C] = Served(b'new')
    text = (
        f'Look: ![shot]({A}), [old.log]({B}) and [new\\_one.txt](<{C}>); the same ![shot]({A}) again. '
        'Not this: [web](https://example.com/a.png) or https://uploads.example.com/b.png'
    )
    prompt = world.prompt(text)
    await worker.round()
    assert world.outcome(prompt.id) == 'forwarded'
    assert world.linear.upload_requests() == [A, B, C]
    [body] = world.api.bodies('reply')
    assert files_of(body) == [(old, b'log'), (new, b'new')]
    assert body['text'] == text.replace(A, path(held)).replace(B, path(old)).replace(C, path(new))
    assert timeouts(world, 'reply') == [TEN_MINUTES]


@pytest.mark.parametrize(
    ('headers', 'name'),
    [(disposition('inline', 'i3-screenshot.png'), 'i3-screenshot.png'), ({}, 'file')],
    ids=['named', 'unnamed'],
)
async def test_a_reply_with_an_image_uploaded_in_the_chat(world: World, headers: dict[str, str], name: str) -> None:
    """inputs A6, R18 to R21, D17 ("Linear's uploads as found", Nov 22 2026): a reply whose body holds an image
    uploaded in the chat, its URL signed, answered with and without `Content-Disposition`."""
    worker = await world.started()
    waiting(world)
    world.linear.uploads[A] = Served(b'\x89PNG shot', headers=headers)
    text = f'The button is gone:\n\n{chat_image(f"{A}?signature={JWT}")}\n\nSee the screenshot.'
    prompt = world.prompt(text)
    await worker.round()
    assert world.outcome(prompt.id) == 'forwarded'
    assert world.linear.upload_requests() == [A]
    assert not any(request.url.query for request in world.linear.requests)
    [body] = world.api.bodies('reply')
    sent = f'{prefix(A)}-{name}'
    assert files_of(body) == [(sent, b'\x89PNG shot')]
    assert body['text'] == f'The button is gone:\n\n{chat_image(path(sent))}\n\nSee the screenshot.'
    assert 'signature=' not in body['text']


async def test_one_upload_under_two_signatures_in_a_start(world: World) -> None:
    """inputs A6, R18, R20, R21, D17: the description's upload in the request again, in a chat tag and bare, under two
    signatures."""
    world.issues[ISSUE] = issue_node(description=f'![shot.png]({A})')
    world.linear.uploads[A] = Served(b'png', headers=disposition('inline', 'shot.png'))
    worker = await world.started()
    request = f'@factory fix it, see {chat_image(f"{A}?signature={JWT}")} and {A}?signature=other again'
    prompt = world.prompt(request)
    await worker.round()
    assert world.outcome(prompt.id) == 'started'
    assert world.linear.upload_requests() == [A]
    assert not any(request.url.query for request in world.linear.requests)
    [body] = world.api.bodies('submit')
    name = f'{prefix(A)}-shot.png'
    assert files_of(body) == [(name, b'png')]
    expected = f'@factory fix it, see {chat_image(path(name))} and {path(name)} again'
    assert body['prompt'] == first_prompt(linear_issue(f'![shot.png]({path(name)})'), expected)
    assert 'signature=' not in body['prompt']


async def test_one_upload_under_two_signatures_in_a_reply(world: World) -> None:
    """inputs A6, R18, R20, R21, D17: a reply holding, under two signatures, the upload whose input the task's first
    message holds from the description."""
    held = f'{prefix(A)}-shot.png'
    first = message_view('prompt', START - timedelta(hours=3), inputs=[input_view(held)])
    worker = await world.started()
    waiting(world, [first])
    world.linear.uploads[A] = Served(b'png', headers=disposition('inline', 'shot.png'))
    prompt = world.prompt(f'{chat_image(f"{A}?signature={JWT}")} is {A}?signature=other again')
    await worker.round()
    assert world.outcome(prompt.id) == 'forwarded'
    assert world.linear.upload_requests() == [A]
    assert not any(request.url.query for request in world.linear.requests)
    [body] = world.api.bodies('reply')
    assert files_of(body) == []
    assert body['text'] == f'{chat_image(path(held))} is {path(held)} again'


@pytest.mark.parametrize('state', ['waiting', 'done'])
@pytest.mark.parametrize('refusal', REFUSALS, ids=lambda r: r.__name__)
async def test_refusals_of_a_reply(
    world: World, refusal: Callable[[World], tuple[str, str, list[str]]], state: str
) -> None:
    """inputs A6, R22, linear R19, R25, "Words" (a note's type): `test_refusals_of_a_start`'s refusals, in a reply to
    a waiting and to a done task."""
    worker = await world.started()
    if state == 'waiting':
        waiting(world)
    else:
        done(world)
    text, expected, requested = refusal(world)
    prompt = world.prompt(text)
    await worker.round()
    kind = 'elicitation' if state == 'waiting' else 'response'
    assert world.outcome(prompt.id) == 'refused'
    assert world.posts() == [f'{kind}: The factory refused it: {expected}']
    assert prompt_key(NOTE_POST, prompt.id) in world.record.tables.posts
    assert world.linear.upload_requests() == requested
    assert [op for op, _, _ in world.api.requests if op != 'read'] == []


@pytest.mark.parametrize('write', ['start', 'reply'])
async def test_the_apis_422_for_the_files_is_refused_the_same_way(world: World, write: str) -> None:
    """inputs A6, R22 (inputs R4, R5): the API's 422 for the files of a start and of a reply."""
    world.linear.uploads[A] = Served(b'log')
    refusal = 'file 1234abcd-run.log: the task holds a file of that name'
    worker = await world.started()
    if write == 'start':
        world.issues[ISSUE] = issue_node(description=f'[run.log]({A})')
        world.api.fail('submit', api_answer(422, refusal))
        prompt = world.prompt('@factory fix it')
        posts = [RECEIVED, f'error: The factory refused the task: {refusal}']
    else:
        waiting(world)
        world.api.fail('reply', api_answer(422, refusal))
        prompt = world.prompt(f'and [run.log]({A})')
        posts = [f'elicitation: The factory refused it: {refusal}']
    await worker.round()
    assert world.outcome(prompt.id) == 'refused'
    assert world.posts() == posts
    [body] = world.api.bodies('submit' if write == 'start' else 'reply')
    assert files_of(body) == [(f'{prefix(A)}-file', b'log')]


async def test_a_refusal_stops_the_downloads(world: World) -> None:
    """inputs A6, R20, R22: a 404 ahead of an upload past 20 MiB."""
    world.linear.uploads[B] = Served(b'x' * (20 * MIB + 1))
    world.issues[ISSUE] = issue_node(description=f'[gone.pdf]({A}) [big.bin]({B})')
    worker = await world.started()
    prompt = world.prompt('@factory fix it')
    await worker.round()
    assert world.outcome(prompt.id) == 'refused'
    assert world.posts()[-1] == f'error: The factory refused the task: {A}: the download was answered 404'
    assert world.linear.upload_requests() == [A]


async def test_a_failure_for_now_stops_the_downloads(world: World) -> None:
    """inputs A6, R20, R22, linear R8: a 5xx ahead of a 404."""
    world.linear.fail(A, server_error())
    world.issues[ISSUE] = issue_node(description=f'[run.log]({A}) [gone.pdf]({B})')
    worker = await world.started()
    prompt = world.prompt('@factory fix it')
    await worker.round()
    assert world.outcome(prompt.id) is None
    assert world.posts() == [RECEIVED]
    assert world.linear.upload_requests() == [A]
    assert world.api.ops() == ['repos']  # linear R49's read before the uploads, and no POST /tasks


@pytest.mark.parametrize(
    'failure', [server_error(), too_many(), connect(), read_timeout()], ids=['5xx', '429', 'connect', 'read-timeout']
)
async def test_a_5xx_a_429_and_no_answer_are_left_for_r8(world: World, failure: Failure) -> None:
    """inputs A6, R22, linear R8: a failure of the upload's first download, then the next tick."""
    world.linear.uploads[A] = Served(b'log', headers=disposition('attachment', 'run.log'))
    world.linear.fail(A, failure)
    worker = await world.started()
    prompt = world.prompt(f'@factory fix it, see [the log]({A})')
    await worker.round()
    assert world.outcome(prompt.id) is None
    assert world.api.ops() == ['repos']  # linear R49's read before the uploads, and no POST /tasks
    await worker.tick()
    assert world.outcome(prompt.id) == 'started'
    assert world.linear.upload_requests() == [A, A]
    [body] = world.api.bodies('submit')
    assert files_of(body) == [(f'{prefix(A)}-run.log', b'log')]


async def test_a_401_fetches_a_new_token_once_in_a_start(world: World) -> None:
    """inputs A6, R20, linear R24: an upload answered 401 once."""
    world.linear.uploads[A] = Served(b'log')
    world.linear.fail(A, Failure(status=401))
    worker = await world.started()
    prompt = world.prompt(f'@factory fix it, see [run.log]({A})')
    await worker.round()
    assert world.outcome(prompt.id) == 'started'
    auths = [r.headers['authorization'] for r in world.linear.requests if str(r.url) == A]
    assert auths == ['Bearer token-1', 'Bearer token-2']
    assert files_of(world.api.bodies('submit')[0]) == [(f'{prefix(A)}-file', b'log')]


async def test_a_302_is_refused_and_its_location_not_requested(world: World) -> None:
    """inputs A6, R22: an upload answered 302 with a `Location`."""
    world.linear.uploads[A] = Served(b'', status=302, headers={'Location': 'https://storage.example.com/f.pdf'})
    world.issues[ISSUE] = issue_node(description=f'[f.pdf](<{A}>)')
    worker = await world.started()
    prompt = world.prompt('@factory fix it')
    await worker.round()
    assert world.outcome(prompt.id) == 'refused'
    assert world.posts()[-1] == f'error: The factory refused the task: {A}: the download was answered 302'
    assert all(r.url.host in LINEAR_HOSTS for r in world.linear.requests)


async def test_a_repeat_downloads_again_and_sends_the_same_names(world: World) -> None:
    """inputs A6, R21, linear R10: a start whose answer was lost after the API acted, then the next tick."""
    world.linear.uploads[A] = Served(b'log', headers=disposition('attachment', 'run.log'))
    world.api.fail('submit', api_lost())
    worker = await world.started()
    prompt = world.prompt(f'@factory fix it: [run.log]({A})')
    await worker.round()
    assert world.outcome(prompt.id) is None
    await worker.tick()
    assert world.outcome(prompt.id) == 'started'
    first, second = world.api.bodies('submit')
    assert first == second
    assert files_of(first) == [(f'{prefix(A)}-run.log', b'log')]
    assert world.linear.upload_requests() == [A, A]
    assert len(world.api.tasks) == 1


async def test_a_reply_that_landed_downloads_nothing_again(world: World) -> None:
    """inputs R19, linear R10: a reply whose answer was lost after the API acted, then the next tick."""
    worker = await world.started()
    waiting(world)
    world.linear.uploads[A] = Served(b'png')
    world.api.fail('reply', api_lost())
    prompt = world.prompt(f'here: ![shot]({A})')
    await worker.round()
    assert world.outcome(prompt.id) is None
    await worker.tick()
    assert world.outcome(prompt.id) == 'forwarded'
    assert world.linear.upload_requests() == [A]
    assert [op for op, _, _ in world.api.requests].count('reply') == 1


async def test_a_reply_while_a_job_runs_downloads_nothing(world: World) -> None:
    """inputs R19, linear R19, D5: a reply with an upload while the task runs."""
    worker = await world.started()
    world.task('running')
    prompt = world.prompt(f'here: ![shot]({A})')
    await worker.round()
    assert world.outcome(prompt.id) == 'noted'
    assert world.posts() == [f'thought: {JOB_RUNNING}']
    assert world.linear.upload_requests() == []
