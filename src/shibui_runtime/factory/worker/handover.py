"""From M8b the result's handover to the pod's sidecar (worker R39, D48): `result.json`'s bytes written into the
directory the worker shares with its sidecar, through a rename, and the sidecar's answer awaited."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
from pathlib import Path

RESULT_MAX_BYTES = 524_288  # R39, D48: 512 KiB, the sidecar's limit too (R40)
WAIT_S = 630.0  # R39: the sidecar's answer, at most (D48: its 600 seconds of tries, its last try's 10, and slack)
POLL_S = 0.1  # R39: how often the worker looks for it
RESULT = 'result.json'
TEMP = 'result.json.tmp'  # R39: the file of another name in the same directory, then renamed
ACK = 'ack'
ERROR = 'error'


async def hand_over(directory: Path, body: bytes) -> str | None:
    """R39: None when the sidecar acknowledged the SHA-256 of `body`; otherwise the `detail` of the `failed` with
    `upload`, naming the cause. The directory is neither cleared nor checked first: an answer already there is the
    answer (the `emptyDir` is new with each pod)."""
    if len(body) > RESULT_MAX_BYTES:
        return f'result.json is {len(body)} bytes, above {RESULT_MAX_BYTES}'
    try:
        write(directory, body)
    except OSError as e:
        return f'handing result.json to the sidecar: {e}'
    sha256 = hashlib.sha256(body).hexdigest()
    deadline = time.monotonic() + WAIT_S
    while True:
        try:
            name = next((name for name in (ACK, ERROR) if (directory / name).exists()), None)
            if name is not None:
                text = (directory / name).read_bytes().decode(errors='replace')
        except OSError as e:
            return f'handing result.json to the sidecar: {e}'
        if name == ACK:
            if acknowledges(text, sha256):
                return None
            return f"the result sidecar's ack does not hold result.json's SHA-256: {text}"
        if name == ERROR:
            return f'the result sidecar answered with an error: {text}'
        if time.monotonic() >= deadline:
            return f'the result sidecar did not answer within {WAIT_S:g} seconds'
        await asyncio.sleep(POLL_S)


def write(directory: Path, body: bytes) -> None:
    """R39: through a file of another name in the same directory and a rename, so that the sidecar never reads a part
    of it; readable by the sidecar, which runs as another user (k8s R4), whatever the umask."""
    temp = directory / TEMP
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644)
    with open(fd, 'wb') as file:
        os.fchmod(fd, 0o644)
        file.write(body)
    os.replace(temp, directory / RESULT)


def acknowledges(text: str, sha256: str) -> bool:
    """R39: an `ack` is a JSON object whose `sha256` is the SHA-256 of the bytes written."""
    try:
        ack = json.loads(text)
    except ValueError:
        return False
    return isinstance(ack, dict) and ack.get('sha256') == sha256
