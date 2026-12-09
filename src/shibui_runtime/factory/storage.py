"""S3: the bucket check (worker R2), the prompt (R11), the session restore (R12) and the uploads (R20), with the
session's files redacted before they go (D33); a task's inputs, put by the API (inputs R6) and downloaded by the worker
(inputs R13); a session's files, listed and read for the API (api R26); from M8 the orchestrator's bucket check (R1)
and a job's `result.json` (orchestrator R46), through a client with its own limits, built when it is first needed.

boto3 is synchronous; every call runs in a thread, so the alive file, the stream, the API's other requests and the
orchestrator's other units go on meanwhile.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any
from typing import NamedTuple
from uuid import UUID

from shibui_runtime.factory.contracts import session_dir_prefix
from shibui_runtime.factory.contracts import session_key
from shibui_runtime.factory.contracts import session_path
from shibui_runtime.factory.redact import Redactor

log = logging.getLogger(__name__)

UPLOAD_ATTEMPTS = 3
DOWNLOAD_CHUNK = 1024 * 1024  # inputs R13: an input is read in parts, so a cancel stops it between two
# worker D41: the role S3 goes through, when set and not empty, assumed as `factory` with the default chain's credentials
ROLE_VARIABLE = 'FACTORY_AWS_ROLE_ARN'
ROLE_SESSION_NAME = 'factory'
ROLE_METHOD = 'factory-assume-role'  # the credentials' source, as botocore names one
LIMIT_S = 10  # orchestrator R46: the connect and the read timeout of every client its session makes, with one attempt


class StorageError(Exception):
    pass


class MissingObjectError(StorageError):
    pass


class InputMismatchError(StorageError):
    """inputs R13: a downloaded input that isn't the size or the SHA-256 its spec gives; not tried again, since the key
    holds the same object on a second read."""


class RestoreError(StorageError):
    """R12: the restore failed on S3 or on the disk; `written` are the files it wrote before, left in place."""

    def __init__(self, message: str, written: list[Path]) -> None:
        super().__init__(message)
        self.written = written


class SessionObject(NamedTuple):
    """api R26: a file of a session, its path relative to the directory `claude -r` reads, its key and its size."""

    path: str
    key: str
    size: int


def _s3_errors() -> tuple[type[Exception], ...]:
    """worker R12, api R26, clients D11: what a download, a read or a listing raises for S3, AWS, the network or the
    disk, and nothing else, so a bug is not taken for a failing S3. Imported here: a slow import, only where S3 is
    used."""
    from boto3.exceptions import Boto3Error
    from botocore.exceptions import BotoCoreError
    from botocore.exceptions import ClientError
    from s3transfer.exceptions import S3DownloadFailedError

    return BotoCoreError, ClientError, Boto3Error, S3DownloadFailedError, OSError


def s3_client(region: str) -> Any:
    """The workers' identity, for the worker and the API (worker R2, R28, D41; inputs R2; api D21): boto3's default
    credentials (the environment, the AWS config files, EKS's web identity or Pod Identity) or, with FACTORY_AWS_ROLE_ARN
    set and not empty, the role it names, assumed with them. No call to S3 or STS here: the role is assumed on the
    client's first request, and again on a request near its credentials' expiry."""
    import boto3  # a slow import, only where S3 is used
    from botocore.config import Config

    session = boto3.Session(region_name=region)
    role_arn = os.environ.get(ROLE_VARIABLE, '')
    if role_arn:
        source = session.get_credentials()
        if source is not None:  # none: the first request raises NoCredentialsError, as without a role
            session = _role_session(session, source, role_arn)
    return session.client('s3', config=Config(retries={'mode': 'standard'}))


def limited_s3_client(region: str, role_arn: str) -> Any:
    """The orchestrator's client (orchestrator R1, R46, D43): the workers' identity as `s3_client` finds it, the role
    `role_arn` names when it isn't empty, from a boto3 session whose default client configuration is connect and read
    timeouts of 10 seconds and one attempt, so that they hold for every client the session makes: S3's, and the STS
    client behind the role or IRSA's. No call to S3 or STS here."""
    import boto3  # a slow import, only where S3 is used
    import botocore.session

    limits = _limits()
    core = botocore.session.get_session()
    core.set_default_client_config(limits)
    session = boto3.Session(region_name=region, botocore_session=core)
    if role_arn:
        source = session.get_credentials()
        if source is not None:  # none: the first request raises NoCredentialsError, as without a role
            session = _role_session(session, source, role_arn, limits)
    return session.client('s3')


def _limits() -> Any:
    from botocore.config import Config

    return Config(connect_timeout=LIMIT_S, read_timeout=LIMIT_S, retries={'total_max_attempts': 1})


def _role_session(source: Any, credentials: Any, role_arn: str, limits: Any = None) -> Any:
    """worker D41: a boto3 session in `source`'s region whose credentials are `role_arn`'s, assumed through `source`'s
    STS client with `credentials`, as `factory`, when a request first needs them and again before they expire: botocore's
    fetcher and refreshing credentials, the ones its own assume-role provider uses, behind a resolver of their own. With
    `limits`, the orchestrator's (R46), they are the new session's default client configuration too."""
    import boto3
    import botocore.session
    from botocore.credentials import AssumeRoleCredentialFetcher
    from botocore.credentials import CredentialProvider
    from botocore.credentials import CredentialResolver
    from botocore.credentials import DeferredRefreshableCredentials

    fetcher = AssumeRoleCredentialFetcher(
        source.client, credentials, role_arn, extra_args={'RoleSessionName': ROLE_SESSION_NAME}
    )
    assumed = DeferredRefreshableCredentials(fetcher.fetch_credentials, ROLE_METHOD)

    class Role(CredentialProvider):
        METHOD = ROLE_METHOD

        def load(self) -> Any:
            return assumed

    session = botocore.session.get_session()
    session.register_component('credential_provider', CredentialResolver([Role()]))
    if limits is not None:
        session.set_default_client_config(limits)
    return boto3.Session(region_name=source.region_name, botocore_session=session)


def _is_missing(error: Exception) -> bool:
    response = getattr(error, 'response', None)
    code = str((response or {}).get('Error', {}).get('Code', ''))
    return code in ('404', 'NoSuchKey', 'NotFound')


class Storage:
    """The worker's, the API's and the orchestrator's view of the bucket, over a boto3 S3 client (a stub in the
    tests)."""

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
        return (await self.read_bytes(key)).decode()

    async def read_bytes(self, key: str) -> bytes:
        """One object (R11's prompt, orchestrator R46's `result.json`). A missing one raises MissingObjectError, any
        other failure StorageError."""
        try:
            response = await asyncio.to_thread(self.client.get_object, Bucket=self.bucket, Key=key)
            body = await asyncio.to_thread(response['Body'].read)
        except Exception as e:
            if _is_missing(e):
                raise MissingObjectError(f's3://{self.bucket}/{key} does not exist') from e
            raise StorageError(f'reading s3://{self.bucket}/{key}: {e}') from e
        return bytes(body)

    async def _objects(self, prefix: str) -> list[tuple[str, int]]:
        """Each object under `prefix`, its key and its size, in the listing's order, page after page."""
        objects: list[tuple[str, int]] = []
        token: str | None = None
        while True:
            kwargs: dict[str, Any] = {'Bucket': self.bucket, 'Prefix': prefix}
            if token:
                kwargs['ContinuationToken'] = token
            page = await asyncio.to_thread(self.client.list_objects_v2, **kwargs)
            objects += [(obj['Key'], obj['Size']) for obj in page.get('Contents', [])]
            if not page.get('IsTruncated'):
                return objects
            token = page['NextContinuationToken']

    async def _list(self, prefix: str) -> list[str]:
        return [key for key, _ in await self._objects(prefix)]

    async def _download(self, key: str, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(self.client.download_file, self.bucket, key, str(path))

    async def restore_session(self, session_id: UUID, project_dir: Path) -> list[Path]:
        """R12: the transcript and every object under the session's directory, into `project_dir`.

        A missing transcript raises MissingObjectError (`session_restore`). Any other failure of S3, AWS or the disk
        raises RestoreError with the files written before it; anything else, a bug, is not wrapped. Returns the files
        written.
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

    async def session_files(self, session_id: UUID) -> list[SessionObject]:
        """api R26: the session's files as R12 restores them, from one listing: the transcript first, as
        `<session id>.jsonl`, then each object under the session's directory, in the listing's order, as
        `contracts.session_path` gives its path; a key it refuses is skipped, as the restore skips it.

        A missing transcript raises MissingObjectError; a failure of S3, AWS or the network StorageError; anything
        else, a bug, is not wrapped."""
        prefix = session_dir_prefix(session_id).removesuffix('/')  # the transcript and the directory, both
        try:
            objects = await self._objects(prefix)
        except _s3_errors() as e:
            raise StorageError(f'listing s3://{self.bucket}/{prefix}: {e}') from e
        transcript = session_key(session_id)
        files = [SessionObject(f'{session_id}.jsonl', key, size) for key, size in objects if key == transcript]
        if not files:
            raise MissingObjectError(f's3://{self.bucket}/{transcript} does not exist')
        directory = session_dir_prefix(session_id)
        for key, size in objects:
            if not key.startswith(directory):
                continue
            path = session_path(session_id, key[len(directory) :])
            if path is None:
                log.warning('skipping s3://%s/%s: not a file under the session directory', self.bucket, key)
                continue
            files.append(SessionObject(path, key, size))
        return files

    async def read_session_file(self, session_id: UUID, path: str) -> bytes:
        """api R26: one file of the session, by the path `session_files` gives it, checked against a fresh listing.
        A path it doesn't hold, a missing transcript or an object gone since the listing raise MissingObjectError; a
        failure of S3, AWS or the network StorageError; anything else, a bug, is not wrapped."""
        found = next((file for file in await self.session_files(session_id) if file.path == path), None)
        if found is None:
            raise MissingObjectError(f'session {session_id} has no file {path}')
        try:
            response = await asyncio.to_thread(self.client.get_object, Bucket=self.bucket, Key=found.key)
            body = await asyncio.to_thread(response['Body'].read)
        except _s3_errors() as e:
            if _is_missing(e):
                raise MissingObjectError(f's3://{self.bucket}/{found.key} does not exist') from e
            raise StorageError(f'reading s3://{self.bucket}/{found.key}: {e}') from e
        return bytes(body)

    async def _put(self, key: str, call: Callable[[], Any]) -> str | None:
        """R20's tries: `call` in a thread, three times. Returns None on success, otherwise what went wrong."""
        error = ''
        for attempt in range(1, UPLOAD_ATTEMPTS + 1):
            try:
                await asyncio.to_thread(call)
                return None
            except Exception as e:
                error = str(e)
                log.warning('upload of %s failed (attempt %d): %s', key, attempt, e)
                if attempt < UPLOAD_ATTEMPTS:
                    await asyncio.sleep(self.retry_pause_s * attempt)
        return f'upload of {key} failed {UPLOAD_ATTEMPTS} times: {error}'

    async def upload(self, path: Path, key: str) -> str | None:
        """R20: one file, tried three times. Returns None on success, otherwise what went wrong."""
        return await self._put(key, lambda: self.client.upload_file(str(path), self.bucket, key))

    async def put_bytes(self, data: bytes, key: str) -> str | None:
        """inputs R6: one object from bytes, tried three times as R20's uploads are. Returns None on success, otherwise
        what went wrong."""
        return await self._put(key, lambda: self.client.put_object(Bucket=self.bucket, Key=key, Body=data))

    async def download_input(self, key: str, path: Path, size: int, sha256: str) -> None:
        """inputs R13: one input to `path`, stopped once it passes `size`, then its size and SHA-256 checked. A missing
        object raises MissingObjectError at once, another size or SHA-256 InputMismatchError; a failure of S3, AWS, the
        network or the disk is tried three times, as R20's uploads are, then raises StorageError."""
        errors = _s3_errors()
        error = ''
        for attempt in range(1, UPLOAD_ATTEMPTS + 1):
            try:
                await self._download_checked(key, path, size, sha256)
                return
            except errors as e:
                if _is_missing(e):
                    raise MissingObjectError(f's3://{self.bucket}/{key} does not exist') from e
                error = str(e)
                log.warning('download of %s failed (attempt %d): %s', key, attempt, e)
                if attempt < UPLOAD_ATTEMPTS:
                    await asyncio.sleep(self.retry_pause_s * attempt)
        raise StorageError(f'download of s3://{self.bucket}/{key} failed {UPLOAD_ATTEMPTS} times: {error}')

    async def _download_checked(self, key: str, path: Path, size: int, sha256: str) -> None:
        """One try: the object's body read in parts, each in a thread, so a cancel stops it between two."""
        response = await asyncio.to_thread(self.client.get_object, Bucket=self.bucket, Key=key)
        body = response['Body']
        digest = hashlib.sha256()
        read = 0
        try:
            with path.open('wb') as out:
                while chunk := await asyncio.to_thread(body.read, DOWNLOAD_CHUNK):
                    read += len(chunk)
                    if read > size:
                        raise InputMismatchError(f's3://{self.bucket}/{key} is longer than its {size} bytes')
                    digest.update(chunk)
                    await asyncio.to_thread(out.write, chunk)
        finally:
            body.close()
        if read != size:
            raise InputMismatchError(f's3://{self.bucket}/{key} is {read} bytes, not {size}')
        if digest.hexdigest() != sha256:
            raise InputMismatchError(f's3://{self.bucket}/{key} has another SHA-256 than {sha256}')

    async def upload_session(self, session_id: UUID, project_dir: Path, redactor: Redactor) -> list[str]:
        """R20: the job's own transcript and its directory, when they exist, each file redacted in place by `redactor`
        just before its upload (D33); a file whose redaction fails isn't uploaded. Returns the problems."""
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
                await asyncio.to_thread(redactor.file, path)
            except OSError as e:
                problems.append(f'redacting {path}: {e}')
                continue
            problem = await self.upload(path, key)
            if problem:
                problems.append(problem)
        return problems


class LazyStorage:
    """The orchestrator's view of the bucket (R46): its client built by `build` at the first read, in a thread off the
    event loop, and kept once built; a build that fails raises StorageError for that read, and the next read builds
    again (R1: nothing of S3 is built before the ready file)."""

    def __init__(self, build: Callable[[], Any], bucket: str) -> None:
        self.build = build
        self.bucket = bucket
        self._storage: Storage | None = None

    async def read_bytes(self, key: str) -> bytes:
        """As `Storage.read_bytes`, after the build when the client isn't built yet."""
        if self._storage is None:
            try:
                client = await asyncio.to_thread(self.build)
            except Exception as e:
                raise StorageError(f'building the S3 client: {e}') from e
            self._storage = Storage(client, self.bucket)
        return await self._storage.read_bytes(key)
