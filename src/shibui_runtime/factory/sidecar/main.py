"""The result sidecar (worker R40, D49): it waits for the worker's `result.json` in the directory they share (R39),
writes its text into the job's `JobResult` with one merge patch (operator D24), and answers the worker with `ack` or
`error`; then it waits, and exits 0 on SIGTERM at any point. The token, read from its file at each try, is never written
or logged."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import signal
import ssl
import stat
import time
from collections.abc import Callable
from collections.abc import Mapping
from pathlib import Path
from types import FrameType
from typing import Any
from typing import NoReturn

import httpx

log = logging.getLogger(__name__)

ACCOUNT_DIR = Path('/var/run/secrets/kubernetes.io/serviceaccount')  # k8s R4: the projected volume `token`
API = 'https://kubernetes.default.svc'
PATH = '/apis/shibui-runtime.crichter.io/v1alpha1/namespaces/{namespace}/jobresults/{name}'
MERGE_PATCH = 'application/merge-patch+json'
MAX_BYTES = 524_288  # R40, D48: the worker's limit too (R39)
POLL_S = 0.1  # R40: how often it looks for result.json
CALL_TIMEOUT_S = 10.0  # R40: a call without an answer within it is tried again
RETRY_WINDOW_S = 600.0  # R40: no try starts later after the first (D48: inside the worker's 630 seconds)
FIRST_PAUSE_S = 1.0  # the pauses between tries: 1, 2, 4, 8, 16, 16, ... seconds
MAX_PAUSE_S = 16.0
CUT = 2000  # R40: `error`'s body or error, in characters
RESULT = 'result.json'
ACK = 'ack'
ERROR = 'error'


class RefusedError(Exception):
    """A `result.json` the sidecar doesn't take (R40): no call, and `error`."""


def run(
    env: Mapping[str, str] | None = None,
    *,
    account_dir: Path = ACCOUNT_DIR,
    transport: httpx.BaseTransport | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """R40, up to the answer: 0 once `ack` or `error` is written; non-zero without `FACTORY_RESULT_DIR` or
    `FACTORY_RESULT_NAME` (or with one empty), which the kubelet answers by starting it again."""
    env = os.environ if env is None else env
    missing = [name for name in ('FACTORY_RESULT_DIR', 'FACTORY_RESULT_NAME') if not env.get(name)]
    if missing:
        log.error('missing environment variables: %s', ', '.join(missing))
        return 1
    directory = Path(env['FACTORY_RESULT_DIR'])
    result = directory / RESULT
    log.info('waiting for %s', result)
    while not os.path.lexists(result):
        sleep(POLL_S)
    try:
        body = take(result)
        text = body.decode()
    except (OSError, RefusedError, UnicodeDecodeError) as e:
        log.error('refusing %s: %s', result, e)
        answer(directory, ERROR, {'error': cut(f'refusing {RESULT}: {e}')})
        return 0
    name, value = patch(env['FACTORY_RESULT_NAME'], body, text, account_dir, transport, clock, sleep)
    answer(directory, name, value)
    return 0


def take(path: Path) -> bytes:
    """R40: read once, opened without following a symbolic link and without blocking, so that job code can't point it
    at the token or stall it; only a regular file, and at most MAX_BYTES of it."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with open(fd, 'rb') as file:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise RefusedError('not a regular file')
        body = file.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise RefusedError(f'more than {MAX_BYTES} bytes')
    return body


def patch(
    name: str,
    body: bytes,
    text: str,
    account_dir: Path,
    transport: httpx.BaseTransport | None,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
) -> tuple[str, dict[str, Any]]:
    """R40: the merge patch of the `JobResult` `name`, verified against the mounted CA, tried again after no answer, a
    429 or a 5xx, at growing intervals, while the next try would start within RETRY_WINDOW_S of the first. Returns the
    answer for the worker: `ack` with the SHA-256 of `body`, or `error`."""
    try:
        namespace = (account_dir / 'namespace').read_text().strip()
        context = ssl.create_default_context(cafile=account_dir / 'ca.crt')
    except OSError as e:  # ssl.SSLError among them
        log.error('reading the account: %s', e)
        return ERROR, {'error': cut(f'reading the account: {e}')}
    url = API + PATH.format(namespace=namespace, name=name)
    content = json.dumps({'spec': {'result': text}}).encode()
    with httpx.Client(verify=context, timeout=CALL_TIMEOUT_S, trust_env=False, transport=transport) as client:
        first = clock()
        pause = FIRST_PAUSE_S
        attempt = 0
        while True:
            attempt += 1
            try:
                token = (account_dir / 'token').read_text().strip()
            except OSError as e:
                log.error('reading the token: %s', e)
                return ERROR, {'error': cut(f'reading the token: {e}')}
            started = clock()
            last: dict[str, Any]
            try:
                response = client.patch(
                    url,
                    content=content,
                    headers={'Authorization': f'Bearer {token}', 'Content-Type': MERGE_PATCH},
                )
            except httpx.TransportError as e:
                log.warning('try %d: no answer after %.1f s: %s', attempt, clock() - started, type(e).__name__)
                last = {'error': cut(f'{type(e).__name__}: {e}')}
            else:
                log.info('try %d: %d after %.1f s', attempt, response.status_code, clock() - started)
                if response.is_success:
                    return ACK, {'sha256': hashlib.sha256(body).hexdigest()}
                last = {'status': response.status_code, 'body': cut(response.text)}
                if response.status_code != 429 and response.status_code < 500:
                    return ERROR, last
            if clock() + pause - first > RETRY_WINDOW_S:
                return ERROR, last
            sleep(pause)
            if clock() - first > RETRY_WINDOW_S:
                return ERROR, last
            pause = min(pause * 2, MAX_PAUSE_S)


def answer(directory: Path, name: str, value: dict[str, Any]) -> None:
    """R40: `ack` or `error` through a file of another name and a rename; readable by the worker, which runs as another
    user (k8s R4), whatever the umask."""
    temp = directory / f'{name}.tmp'
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644)
    with open(fd, 'w') as file:
        os.fchmod(fd, 0o644)
        json.dump(value, file)
    os.replace(temp, directory / name)
    log.info('wrote %s', directory / name)


def cut(text: str) -> str:
    return text[:CUT]


def stop(signum: int, frame: FrameType | None) -> NoReturn:
    """R40: SIGTERM, while it waits for the file, during a try or after the answer, exits 0 (k8s D42: the kubelet
    stops the sidecar once the worker has exited)."""
    raise SystemExit(0)


def main(**kwargs: Any) -> int:
    signal.signal(signal.SIGTERM, stop)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    logging.getLogger('httpx').setLevel(logging.WARNING)
    code = run(**kwargs)
    while code == 0:  # R40: then it waits, until SIGTERM
        signal.pause()
    return code
