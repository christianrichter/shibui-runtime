"""Worker A25: the result sidecar (R40, D49), with the Kubernetes API faked by httpx's MockTransport and the time by a
fake clock, offline; SIGTERM in a child process (tests/factory_sidecar_child.py)."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import signal
import ssl
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import certifi
import httpx
import pytest

from shibui_runtime.factory.sidecar import main as sidecar
from shibui_runtime.factory.worker import handover

ROOT = Path(__file__).resolve().parents[1]
TOKEN = 'eyJhbGciOiJSUzI1NiJ9.sidecar-token-1'  # noqa: S105 (a fake)
NAME = 'factory-job-1'  # the JobResult's, FACTORY_RESULT_NAME
URL = f'https://kubernetes.default.svc/apis/shibui-runtime.crichter.io/v1alpha1/namespaces/factory/jobresults/{NAME}'
TEXT = '{\n  "type": "result",\n  "structured_output": {"code_word": "héron \\"quoted\\""}\n}\n'


class Clock:
    """The fake time: each pause and each call's duration move it on."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


Answer = Callable[[httpx.Request, Clock], httpx.Response]


class Api:
    """The Kubernetes API: each call recorded with the time it starts at; the answers in order, the last repeated."""

    def __init__(self, clock: Clock, *answers: Answer) -> None:
        self.clock = clock
        self.answers = answers
        self.requests: list[httpx.Request] = []
        self.starts: list[float] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        self.starts.append(self.clock.now)
        return self.answers[min(len(self.requests), len(self.answers)) - 1](request, self.clock)


def status(code: int, body: str = '') -> Answer:
    return lambda request, clock: httpx.Response(code, text=body)


def no_answer(seconds: float, error: type[httpx.TransportError], message: str) -> Answer:
    def answer(request: httpx.Request, clock: Clock) -> httpx.Response:
        clock.now += seconds
        raise error(message, request=request)

    return answer


@pytest.fixture
def account(tmp_path: Path) -> Path:
    """The projected volume `token` (k8s R4): the token, a CA bundle and the namespace."""
    path = tmp_path / 'serviceaccount'
    path.mkdir()
    (path / 'token').write_text(TOKEN)
    shutil.copyfile(certifi.where(), path / 'ca.crt')
    (path / 'namespace').write_text('factory')
    return path


@pytest.fixture
def directory(tmp_path: Path) -> Path:
    """The directory shared with the worker (R39)."""
    path = tmp_path / 'result'
    path.mkdir()
    return path


def env(directory: Path) -> dict[str, str]:
    return {'FACTORY_RESULT_DIR': str(directory), 'FACTORY_RESULT_NAME': NAME}


def run(directory: Path, account: Path, api: Api, environ: dict[str, str] | None = None) -> int:
    return sidecar.run(
        env(directory) if environ is None else environ,
        account_dir=account,
        transport=httpx.MockTransport(api),
        clock=api.clock,
        sleep=api.clock.sleep,
    )


def answered(directory: Path) -> dict[str, Any]:
    """The one answer in the directory, besides result.json: {name: its JSON}."""
    found = {path.name: json.loads(path.read_text()) for path in directory.iterdir() if path.name != 'result.json'}
    assert len(found) == 1, found
    return found


def sha256(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


@pytest.mark.parametrize('value', [None, ''], ids=['missing', 'empty'])
@pytest.mark.parametrize('name', ['FACTORY_RESULT_DIR', 'FACTORY_RESULT_NAME'])
def test_a_missing_or_empty_variable_exits_non_zero(
    directory: Path, account: Path, name: str, value: str | None, caplog: pytest.LogCaptureFixture
) -> None:
    """A25, R40."""
    (directory / 'result.json').write_text(TEXT)
    api = Api(Clock(), status(200))
    environ = {k: v for k, v in env(directory).items() if k != name} | ({} if value is None else {name: value})
    assert run(directory, account, api, environ) != 0
    assert api.requests == []
    assert [path.name for path in directory.iterdir()] == ['result.json']
    assert f'missing environment variables: {name}' in caplog.text


def test_the_module_without_its_variables_exits_non_zero() -> None:
    """A25, R40: `python3 -m shibui_runtime.factory.sidecar`, as the template runs it."""
    done = subprocess.run(  # noqa: S603 (the test's command)
        [sys.executable, '-m', 'shibui_runtime.factory.sidecar'],
        env={'PATH': os.environ['PATH']},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode != 0
    assert 'missing environment variables: FACTORY_RESULT_DIR, FACTORY_RESULT_NAME' in done.stderr


def link_to_the_token(path: Path, account: Path) -> None:
    path.symlink_to(account / 'token')


def fifo(path: Path, account: Path) -> None:
    os.mkfifo(path)


def too_long(path: Path, account: Path) -> None:
    path.write_bytes(b'x' * 524_289)


def not_utf8(path: Path, account: Path) -> None:
    path.write_bytes(b'{"result": "\xff\xfe"}')


@pytest.mark.parametrize(
    ('make', 'why'),
    [
        (link_to_the_token, 'Too many levels of symbolic links'),
        (fifo, 'not a regular file'),
        (too_long, 'more than 524288 bytes'),
        (not_utf8, "'utf-8' codec can't decode"),
    ],
    ids=['symlink', 'fifo', '524289-bytes', 'not-utf8'],
)
def test_a_file_it_does_not_take_gives_error_and_no_call(
    directory: Path, account: Path, make: Callable[[Path, Path], None], why: str
) -> None:
    """A25, R40: a symbolic link (here to the token), a FIFO, a file above 524,288 bytes, a file that isn't UTF-8."""
    make(directory / 'result.json', account)
    api = Api(Clock(), status(200))
    assert run(directory, account, api) == 0
    assert api.requests == []
    [(name, value)] = answered(directory).items()
    assert name == 'error'
    assert set(value) == {'error'}
    assert value['error'].startswith('refusing result.json: ')
    assert why in value['error']
    assert TOKEN not in value['error']


def test_a_file_of_524288_bytes_is_sent(directory: Path, account: Path) -> None:
    """A25, R40: the limit itself."""
    body = b'x' * 524_288
    (directory / 'result.json').write_bytes(body)
    api = Api(Clock(), status(200))
    assert run(directory, account, api) == 0
    [request] = api.requests
    assert json.loads(request.content) == {'spec': {'result': body.decode()}}
    assert answered(directory) == {'ack': {'sha256': sha256(body)}}


def test_the_limit_is_the_workers() -> None:
    """R39, R40, D48: 512 KiB on both sides."""
    assert sidecar.MAX_BYTES == handover.RESULT_MAX_BYTES == 524_288


def test_the_workers_wait_covers_the_tries() -> None:
    """R39, R40, D48: the worker waits for the last try that starts within the window, and its call's timeout."""
    assert (sidecar.RETRY_WINDOW_S, handover.WAIT_S) == (600, 630)
    assert handover.WAIT_S >= sidecar.RETRY_WINDOW_S + sidecar.CALL_TIMEOUT_S


def test_the_call(directory: Path, account: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A25, R40: the method, the URL with the account's namespace and FACTORY_RESULT_NAME, the headers, the body, the
    10 seconds, and the client's verification against the mounted CA."""
    (directory / 'result.json').write_text(TEXT)
    cafiles: list[Any] = []
    create = ssl.create_default_context

    def creating(*args: Any, **kwargs: Any) -> ssl.SSLContext:
        cafiles.append(kwargs.get('cafile'))
        return create(*args, **kwargs)

    monkeypatch.setattr(sidecar.ssl, 'create_default_context', creating)
    api = Api(Clock(), status(200))
    assert run(directory, account, api) == 0
    assert cafiles == [account / 'ca.crt']
    [request] = api.requests
    assert request.method == 'PATCH'
    assert str(request.url) == URL
    assert request.headers['content-type'] == 'application/merge-patch+json'
    assert request.headers['authorization'] == f'Bearer {TOKEN}'
    assert json.loads(request.content) == {'spec': {'result': TEXT}}
    assert request.extensions['timeout'] == dict.fromkeys(('connect', 'read', 'write', 'pool'), 10.0)


def test_the_token_is_read_at_each_try(directory: Path, account: Path) -> None:
    """A25, R40: a token the kubelet rotated between two tries."""
    (directory / 'result.json').write_text(TEXT)

    def rotated(request: httpx.Request, clock: Clock) -> httpx.Response:
        (account / 'token').write_text('rotated-token')
        return httpx.Response(503)

    api = Api(Clock(), rotated, status(200))
    assert run(directory, account, api) == 0
    assert [request.headers['authorization'] for request in api.requests] == [f'Bearer {TOKEN}', 'Bearer rotated-token']
    assert answered(directory) == {'ack': {'sha256': sha256(TEXT.encode())}}


INSTANT = [0, 1, 3, 7, *range(15, 592, 16)]  # the tries' starts when each fails at once; the next would start at 607
PAUSES = [1, 2, 4, 8] + [16] * 36


@pytest.mark.parametrize(
    ('failing', 'starts', 'pauses', 'last'),
    [
        (  # each try ends at its 10 seconds; the next after the one at 575 would start at 601
            no_answer(10, httpx.ReadTimeout, 'timed out'),
            [0, 11, 23, 37, *range(55, 576, 26)],
            [1, 2, 4, 8] + [16] * 20,
            {'error': 'ReadTimeout: timed out'},
        ),
        (
            no_answer(0, httpx.ConnectError, '[Errno 111] Connection refused'),
            INSTANT,
            PAUSES,
            {'error': 'ConnectError: [Errno 111] Connection refused'},
        ),
        (status(429, 'slow down'), INSTANT, PAUSES, {'status': 429, 'body': 'slow down'}),
        (status(503, 'u' * 3000), INSTANT, PAUSES, {'status': 503, 'body': 'u' * 2000}),
    ],
    ids=['no-answer', 'connection', '429', '503'],
)
def test_tries_again_until_600_seconds_then_error(
    directory: Path,
    account: Path,
    failing: Answer,
    starts: list[float],
    pauses: list[float],
    last: dict[str, Any],
) -> None:
    """A25, R40, D48: at growing intervals; no try starts more than 600 seconds after the first; then `error` with the
    last try's answer."""
    (directory / 'result.json').write_text(TEXT)
    clock = Clock()
    api = Api(clock, failing)
    assert run(directory, account, api) == 0
    assert [start - api.starts[0] for start in api.starts] == starts
    assert clock.slept == pauses
    assert answered(directory) == {'error': last}


def test_a_pause_that_overruns_starts_no_try_after_600_seconds(directory: Path, account: Path) -> None:
    """A25, R40: each pause 5 seconds longer than asked; the try after the one at 581 would start at 602."""
    (directory / 'result.json').write_text(TEXT)

    class Late(Clock):
        def sleep(self, seconds: float) -> None:
            super().sleep(seconds + 5)

    api = Api(Late(), status(503))
    assert run(directory, account, api) == 0
    assert [start - api.starts[0] for start in api.starts] == [0, 6, 13, 22, *range(35, 582, 21)]
    assert answered(directory) == {'error': {'status': 503, 'body': ''}}


def no_namespace(account: Path) -> None:
    (account / 'namespace').unlink()


def not_a_ca(account: Path) -> None:
    (account / 'ca.crt').write_text('not a certificate')


def no_token(account: Path) -> None:
    (account / 'token').unlink()


@pytest.mark.parametrize(
    ('spoil', 'error'),
    [
        (no_namespace, 'reading the account: [Errno 2] No such file or directory'),
        (not_a_ca, 'reading the account: '),
        (no_token, 'reading the token: [Errno 2] No such file or directory'),
    ],
    ids=['namespace', 'ca', 'token'],
)
def test_an_account_it_cannot_read_gives_error_and_no_call(
    directory: Path, account: Path, spoil: Callable[[Path], None], error: str
) -> None:
    """A25, R40: the answer names the cause at once, rather than the worker's 630 seconds without one (R39)."""
    (directory / 'result.json').write_text(TEXT)
    spoil(account)
    api = Api(Clock(), status(200))
    assert run(directory, account, api) == 0
    assert api.requests == []
    [(name, value)] = answered(directory).items()
    assert (name, set(value)) == ('error', {'error'})
    assert value['error'].startswith(error)


@pytest.mark.parametrize('code', [301, 400, 401, 403, 404, 409, 422])
def test_any_other_answer_gives_error_at_once(directory: Path, account: Path, code: int) -> None:
    """A25, R40: its status and its body, cut at 2,000 characters."""
    (directory / 'result.json').write_text(TEXT)
    clock = Clock()
    api = Api(clock, status(code, 'b' * 2500))
    assert run(directory, account, api) == 0
    assert len(api.requests) == 1
    assert clock.slept == []
    assert answered(directory) == {'error': {'status': code, 'body': 'b' * 2000}}


@pytest.mark.parametrize(
    'answers',
    [[status(200)], [status(201)], [status(500), status(200)]],
    ids=['200', '201', '500-then-200'],
)
def test_a_2xx_gives_ack_with_the_sha256_of_the_bytes_read(
    directory: Path, account: Path, answers: list[Answer]
) -> None:
    """A25, R40."""
    body = TEXT.encode()
    (directory / 'result.json').write_bytes(body)
    api = Api(Clock(), *answers)
    assert run(directory, account, api) == 0
    assert len(api.requests) == len(answers)
    assert answered(directory) == {'ack': {'sha256': sha256(body)}}


@pytest.mark.parametrize(('answer', 'name'), [(status(200), 'ack'), (status(403), 'error')])
def test_the_answers_are_written_through_a_rename(
    directory: Path, account: Path, answer: Answer, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A25, R40: from a file of another name in the same directory, readable by the worker under any umask; nothing
    else is left in the directory."""
    (directory / 'result.json').write_text(TEXT)
    seen: list[tuple[Path, Path, bool]] = []
    replace = os.replace

    def replacing(src: Any, dst: Any) -> None:
        seen.append((Path(src), Path(dst), Path(dst).exists()))
        replace(src, dst)

    monkeypatch.setattr(sidecar.os, 'replace', replacing)
    umask = os.umask(0o077)
    try:
        assert run(directory, account, Api(Clock(), answer)) == 0
    finally:
        os.umask(umask)
    assert seen == [(directory / f'{name}.tmp', directory / name, False)]
    assert sorted(path.name for path in directory.iterdir()) == sorted(['result.json', name])
    assert (directory / name).stat().st_mode & 0o777 == 0o644


def test_no_log_line_holds_the_token(directory: Path, account: Path, caplog: pytest.LogCaptureFixture) -> None:
    """A25, R40: each try's status and duration logged, never the token or the Authorization header."""
    caplog.set_level(logging.DEBUG)
    (directory / 'result.json').write_text(TEXT)
    api = Api(Clock(), no_answer(10, httpx.ReadTimeout, 'timed out'), status(503), status(200))
    assert run(directory, account, api) == 0
    tries = [r.getMessage() for r in caplog.records if r.getMessage().startswith('try ')]
    assert tries == ['try 1: no answer after 10.0 s: ReadTimeout', 'try 2: 503 after 0.0 s', 'try 3: 200 after 0.0 s']
    assert TOKEN not in caplog.text
    assert 'Bearer' not in caplog.text


def child(tmp_path: Path, scenario: str) -> tuple[subprocess.Popen[bytes], Path]:
    """The sidecar's `main` in a child process (tests/factory_sidecar_child.py), its log in `<tmp_path>/log`."""
    account = tmp_path / 'serviceaccount'
    account.mkdir()
    (account / 'token').write_text(TOKEN)
    shutil.copyfile(certifi.where(), account / 'ca.crt')
    (account / 'namespace').write_text('factory')
    (tmp_path / 'result').mkdir()
    if scenario != 'wait':
        (tmp_path / 'result' / 'result.json').write_text(TEXT)
    log = tmp_path / 'log'
    with log.open('wb') as out:
        process = subprocess.Popen(  # noqa: S603 (the test's command)
            [sys.executable, '-m', 'tests.factory_sidecar_child', scenario, str(tmp_path)],
            cwd=ROOT,
            stdout=out,
            stderr=subprocess.STDOUT,
        )
    return process, log


def within(check: Callable[[], bool], seconds: float = 30) -> None:
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, 'timed out waiting'
        time.sleep(0.05)


@pytest.mark.parametrize('scenario', ['wait', 'try', 'answered'])
def test_sigterm_exits_0(tmp_path: Path, scenario: str) -> None:
    """A25, R40: while it waits for result.json, during a try, and after its answer."""
    process, log = child(tmp_path, scenario)
    try:
        ready: dict[str, Callable[[], bool]] = {
            'wait': lambda: b'waiting for ' in log.read_bytes(),
            'try': (tmp_path / 'trying').exists,
            'answered': lambda: b'wrote ' in log.read_bytes(),
        }
        within(ready[scenario])
        assert process.poll() is None
        process.send_signal(signal.SIGTERM)
        assert process.wait(timeout=30) == 0, log.read_text()
    finally:
        if process.poll() is None:
            process.kill()
    assert TOKEN not in log.read_text()
    if scenario == 'answered':
        assert json.loads((tmp_path / 'result' / 'ack').read_text()) == {'sha256': sha256(TEXT.encode())}
