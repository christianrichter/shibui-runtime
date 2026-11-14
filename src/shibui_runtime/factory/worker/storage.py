"""S3: the bucket check (worker R2), the prompt (R11), the session restore (R12) and the uploads (R20), with the
session's files redacted before they go (D33).

boto3 is synchronous; every call runs in a thread, so the heartbeats and the stream go on meanwhile.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any
from uuid import UUID

from shibui_runtime.factory.contracts import session_dir_prefix
from shibui_runtime.factory.contracts import session_key
from shibui_runtime.factory.worker.config import redact

log = logging.getLogger(__name__)

UPLOAD_ATTEMPTS = 3


class StorageError(Exception):
    pass


class MissingObjectError(StorageError):
    pass


class RestoreError(StorageError):
    """R12, clients D11: the restore failed on S3 or on the disk; `written` are the files it wrote before, left in
    place."""

    def __init__(self, message: str, written: list[Path]) -> None:
        super().__init__(message)
        self.written = written


def _s3_errors() -> tuple[type[Exception], ...]:
    """clients D11: what a download or a listing raises for S3, AWS, the network or the disk, and nothing else, so a bug
    is not taken for a failing S3. Imported here: a slow import, only where S3 is used."""
    from boto3.exceptions import Boto3Error
    from botocore.exceptions import BotoCoreError
    from botocore.exceptions import ClientError
    from s3transfer.exceptions import S3DownloadFailedError

    return BotoCoreError, ClientError, Boto3Error, S3DownloadFailedError, OSError


def s3_client(region: str, profile: str | None = None) -> Any:
    import boto3  # a slow import, only where S3 is used
    from botocore.config import Config

    session = boto3.Session(profile_name=profile, region_name=region)
    return session.client('s3', config=Config(retries={'mode': 'standard'}))


def redact_file(path: Path, secrets: tuple[str, ...]) -> None:
    """D33: each secret in the file replaced by `***` (R19), in place. A UTF-8 round trip with `surrogateescape` is
    byte-exact for any file, so every byte but the secrets' stays; the file is written only when it changed. An
    OSError of the read or the write propagates."""
    raw = path.read_bytes()
    redacted = redact(raw.decode('utf-8', errors='surrogateescape'), secrets).encode('utf-8', errors='surrogateescape')
    if redacted != raw:
        path.write_bytes(redacted)


def _is_missing(error: Exception) -> bool:
    response = getattr(error, 'response', None)
    code = str((response or {}).get('Error', {}).get('Code', ''))
    return code in ('404', 'NoSuchKey', 'NotFound')


class Storage:
    """The worker's view of the bucket, over a boto3 S3 client (a stub in the tests)."""

    def __init__(self, client: Any, bucket: str, *, retry_pause_s: float = 1.0) -> None:
        self.client = client
        self.bucket = bucket
        self.retry_pause_s = retry_pause_s

    async def check(self) -> None:
        """R2: HeadBucket proves the bucket answers and the credentials hold, however they are provided."""
        try:
            await asyncio.to_thread(self.client.head_bucket, Bucket=self.bucket)
        except Exception as e:
            raise StorageError(f'bucket {self.bucket} does not answer: {e}') from e

    async def read_text(self, key: str) -> str:
        """R11: the prompt at `prompt_key`."""
        try:
            response = await asyncio.to_thread(self.client.get_object, Bucket=self.bucket, Key=key)
            body = await asyncio.to_thread(response['Body'].read)
        except Exception as e:
            if _is_missing(e):
                raise MissingObjectError(f's3://{self.bucket}/{key} does not exist') from e
            raise StorageError(f'reading s3://{self.bucket}/{key}: {e}') from e
        return bytes(body).decode()

    async def _list(self, prefix: str) -> list[str]:
        keys: list[str] = []
        token: str | None = None
        while True:
            kwargs: dict[str, Any] = {'Bucket': self.bucket, 'Prefix': prefix}
            if token:
                kwargs['ContinuationToken'] = token
            page = await asyncio.to_thread(self.client.list_objects_v2, **kwargs)
            keys += [obj['Key'] for obj in page.get('Contents', [])]
            if not page.get('IsTruncated'):
                return keys
            token = page['NextContinuationToken']

    async def _download(self, key: str, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(self.client.download_file, self.bucket, key, str(path))

    async def restore_session(self, session_id: UUID, project_dir: Path) -> list[Path]:
        """R12: the transcript and every object under the session's directory, into `project_dir`.

        A missing transcript raises MissingObjectError (`session_restore`). Any other failure of S3, AWS or the disk
        raises RestoreError with the files written before it (clients D11); anything else, a bug, is not wrapped.
        Returns the files written.
        """
        errors = _s3_errors()
        transcript = project_dir / f'{session_id}.jsonl'
        try:
            await self._download(session_key(session_id), transcript)
        except errors as e:
            if _is_missing(e):
                raise MissingObjectError(f's3://{self.bucket}/{session_key(session_id)} does not exist') from e
            raise RestoreError(f'downloading s3://{self.bucket}/{session_key(session_id)}: {e}', []) from e
        written = [transcript]
        prefix = session_dir_prefix(session_id)
        session_dir = (project_dir / str(session_id)).resolve()
        try:
            keys = await self._list(prefix)
        except errors as e:
            raise RestoreError(f'listing s3://{self.bucket}/{prefix}: {e}', list(written)) from e
        for key in keys:
            relative = key[len(prefix) :]
            path = (session_dir / relative).resolve()
            if not relative or key.endswith('/') or not path.is_relative_to(session_dir):
                log.warning('skipping s3://%s/%s: not a file under the session directory', self.bucket, key)
                continue
            try:
                await self._download(key, path)
            except errors as e:
                raise RestoreError(f'downloading s3://{self.bucket}/{key}: {e}', list(written)) from e
            written.append(path)
        return written

    async def upload(self, path: Path, key: str) -> str | None:
        """R20: one file, tried three times. Returns None on success, otherwise what went wrong."""
        error = ''
        for attempt in range(1, UPLOAD_ATTEMPTS + 1):
            try:
                await asyncio.to_thread(self.client.upload_file, str(path), self.bucket, key)
                return None
            except Exception as e:
                error = str(e)
                log.warning('upload of %s to %s failed (attempt %d): %s', path, key, attempt, e)
                if attempt < UPLOAD_ATTEMPTS:
                    await asyncio.sleep(self.retry_pause_s * attempt)
        return f'upload of {key} failed {UPLOAD_ATTEMPTS} times: {error}'

    async def upload_session(self, session_id: UUID, project_dir: Path, secrets: tuple[str, ...]) -> list[str]:
        """R20: the job's own transcript and its directory, when they exist, each file redacted just before its upload
        (D33); a file whose redaction fails isn't uploaded. Returns the problems."""
        files = []
        transcript = project_dir / f'{session_id}.jsonl'
        if transcript.is_file():
            files.append((transcript, session_key(session_id)))
        session_dir = project_dir / str(session_id)
        if session_dir.is_dir():
            for path in sorted(p for p in session_dir.rglob('*') if p.is_file()):
                files.append((path, session_dir_prefix(session_id) + path.relative_to(session_dir).as_posix()))
        problems = []
        for path, key in files:
            try:
                await asyncio.to_thread(redact_file, path, secrets)
            except OSError as e:
                problems.append(f'redacting {path}: {e}')
                continue
            problem = await self.upload(path, key)
            if problem:
                problems.append(problem)
        return problems
