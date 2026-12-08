"""Worker A22: `storage.s3_client` (D41), and from M8 the orchestrator's `storage.limited_s3_client` (orchestrator R46,
A20), offline, with a fake STS client. S3 answers from a handler on the client, before a request is sent, and nothing
reaches the network."""

from __future__ import annotations

import os
import re
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from pathlib import Path
from typing import Any

import boto3
import pytest
from botocore.awsrequest import AWSResponse
from botocore.exceptions import ClientError
from botocore.exceptions import NoCredentialsError
from botocore.httpsession import URLLib3Session

from shibui_runtime.factory import storage
from shibui_runtime.factory.storage import Storage
from shibui_runtime.factory.storage import StorageError

ROLE = 'arn:aws:iam::123456789012:role/factory-s3'
SOURCE_KEY = 'AKIASOURCE'
SOURCE_SECRET = 'source-secret'  # noqa: S105 (a fake)
BUCKET = 'factory-test'
ONE_HOUR = timedelta(hours=1)
CREDENTIAL = re.compile(r'Credential=([^/]+)/[^/]+/([^/]+)/s3/')  # SigV4's access key, and its scope's region


class Aws:
    """The fake STS client behind boto3.Session's `client('sts')`, and what reached S3 and the network."""

    def __init__(self) -> None:
        self.expiries: list[timedelta] = []  # how long each AssumeRole's credentials last, in turn; then an hour
        self.refuse = False  # AssumeRole answers AccessDenied
        self.sts_clients: list[dict[str, Any]] = []  # each STS client made: its region and the keys it signs with
        self.sts_configs: list[Any] = []  # each STS client's session's default client configuration (R46)
        self.assumed: list[dict[str, Any]] = []  # each AssumeRole's parameters
        self.signed: list[tuple[str, str | None]] = []  # each S3 request's access key and session token
        self.regions: list[str] = []  # the region each S3 request is signed for
        self.network: list[str] = []  # each request that would have left the process

    def assume_role(self, **kwargs: Any) -> dict[str, Any]:
        self.assumed.append(kwargs)
        if self.refuse:
            raise ClientError({'Error': {'Code': 'AccessDenied', 'Message': 'not authorized'}}, 'AssumeRole')
        n = len(self.assumed)
        lasts = self.expiries.pop(0) if self.expiries else ONE_HOUR
        return {
            'Credentials': {
                'AccessKeyId': f'ASIAROLE{n}',
                'SecretAccessKey': f'role-secret-{n}',
                'SessionToken': f'role-token-{n}',
                'Expiration': datetime.now(UTC) + lasts,
            },
            'AssumedRoleUser': {
                'AssumedRoleId': 'AROAFACTORY:factory',
                'Arn': f'arn:aws:sts::123456789012:assumed-role/factory-s3/{kwargs["RoleSessionName"]}',
            },
        }


@pytest.fixture
def aws(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Aws:
    """No AWS setting but the source keys: no other variable, empty config files, no instance metadata; a fake STS
    client from every boto3.Session, and every request that would be sent recorded and refused."""
    for name in list(os.environ):
        if name.startswith('AWS_') or name == storage.ROLE_VARIABLE:
            monkeypatch.delenv(name)
    empty = tmp_path / 'empty'
    empty.write_text('')
    for name in ('AWS_CONFIG_FILE', 'AWS_SHARED_CREDENTIALS_FILE', 'BOTO_CONFIG'):
        monkeypatch.setenv(name, str(empty))
    monkeypatch.setenv('AWS_EC2_METADATA_DISABLED', 'true')
    monkeypatch.setenv('AWS_ACCESS_KEY_ID', SOURCE_KEY)
    monkeypatch.setenv('AWS_SECRET_ACCESS_KEY', SOURCE_SECRET)
    fake = Aws()

    class Session(boto3.session.Session):
        def client(self, service_name: str, *args: Any, **kwargs: Any) -> Any:
            if service_name != 'sts':
                return super().client(service_name, *args, **kwargs)
            fake.sts_clients.append(
                {
                    'region': kwargs.get('region_name') or self.region_name,
                    'keys': (kwargs.get('aws_access_key_id'), kwargs.get('aws_secret_access_key')),
                    'token': kwargs.get('aws_session_token'),
                }
            )
            fake.sts_configs.append(self._session.get_default_client_config())
            return fake

    def send(session: URLLib3Session, request: Any) -> Any:
        fake.network.append(request.url)
        raise AssertionError(f'a request reached the network: {request.url}')

    monkeypatch.setattr(boto3, 'Session', Session)
    monkeypatch.setattr(URLLib3Session, 'send', send)
    return fake


class Raw:
    """An empty body."""

    def stream(self, **_: Any) -> Any:
        yield b''


def header(request: Any, name: str) -> str | None:
    value = request.headers.get(name)
    return value.decode() if isinstance(value, bytes) else value


def answered(client: Any, aws: Aws) -> Any:
    """`client`, every request of it answered 200 before it is sent, its access key, session token and region
    recorded."""

    def answer(request: Any, **_: Any) -> AWSResponse:
        match = CREDENTIAL.search(header(request, 'Authorization') or '')
        assert match, request.headers
        aws.signed.append((match.group(1), header(request, 'X-Amz-Security-Token')))
        aws.regions.append(match.group(2))
        return AWSResponse(request.url, 200, {}, Raw())

    client.meta.events.register('before-send.s3', answer)
    return client


def test_with_a_role_the_first_request_assumes_it(aws: Aws, monkeypatch: pytest.MonkeyPatch) -> None:
    """worker D41, with FACTORY_AWS_ROLE_ARN set: the build, then one request."""
    monkeypatch.setenv(storage.ROLE_VARIABLE, ROLE)
    client = answered(storage.s3_client('eu-west-1'), aws)
    assert (aws.sts_clients, aws.assumed, aws.signed) == ([], [], [])
    client.head_bucket(Bucket=BUCKET)
    assert aws.sts_clients == [{'region': 'eu-west-1', 'keys': (SOURCE_KEY, SOURCE_SECRET), 'token': None}]
    assert aws.assumed == [{'RoleArn': ROLE, 'RoleSessionName': 'factory'}]
    assert aws.signed == [('ASIAROLE1', 'role-token-1')]
    assert aws.regions == ['eu-west-1']  # S3's region is STS's
    assert aws.network == []


def test_the_roles_credentials_refresh_before_they_expire(aws: Aws, monkeypatch: pytest.MonkeyPatch) -> None:
    """worker D41's refresh: credentials 5 minutes from their expiry, then an hour's, and three requests."""
    monkeypatch.setenv(storage.ROLE_VARIABLE, ROLE)
    aws.expiries = [timedelta(minutes=5), ONE_HOUR]
    client = answered(storage.s3_client('eu-central-1'), aws)
    for _ in range(3):
        client.head_bucket(Bucket=BUCKET)
    assert aws.assumed == [{'RoleArn': ROLE, 'RoleSessionName': 'factory'}] * 2
    assert aws.signed == [('ASIAROLE1', 'role-token-1'), ('ASIAROLE2', 'role-token-2'), ('ASIAROLE2', 'role-token-2')]
    assert aws.network == []


@pytest.mark.parametrize('role', [None, ''], ids=['unset', 'empty'])
def test_without_a_role_the_chains_credentials_sign(
    aws: Aws, monkeypatch: pytest.MonkeyPatch, role: str | None
) -> None:
    """worker D41, with FACTORY_AWS_ROLE_ARN unset or empty."""
    if role is not None:
        monkeypatch.setenv(storage.ROLE_VARIABLE, role)
    client = answered(storage.s3_client('eu-central-1'), aws)
    client.head_bucket(Bucket=BUCKET)
    assert aws.sts_clients == []
    assert aws.signed == [(SOURCE_KEY, None)]
    assert aws.network == []


def test_with_a_role_and_no_credentials_the_first_request_fails(aws: Aws, monkeypatch: pytest.MonkeyPatch) -> None:
    """worker D41, with FACTORY_AWS_ROLE_ARN set and no credentials in the chain; clients D11's errors."""
    monkeypatch.setenv(storage.ROLE_VARIABLE, ROLE)
    monkeypatch.delenv('AWS_ACCESS_KEY_ID')
    monkeypatch.delenv('AWS_SECRET_ACCESS_KEY')
    client = answered(storage.s3_client('eu-central-1'), aws)
    with pytest.raises(NoCredentialsError) as raised:
        client.head_bucket(Bucket=BUCKET)
    assert isinstance(raised.value, storage._s3_errors())
    assert (aws.sts_clients, aws.signed, aws.network) == ([], [], [])


def limits(config: Any) -> tuple[Any, ...]:
    return config.connect_timeout, config.read_timeout, config.retries['total_max_attempts']


@pytest.mark.parametrize('role', ['', ROLE], ids=['without a role', 'with a role'])
def test_the_orchestrators_client_has_its_limits(aws: Aws, role: str) -> None:
    """orchestrator R46, D43: S3's client, and with a role its STS client, have connect and read timeouts of 10 seconds
    and one attempt; the build calls nothing, and a request signs as `s3_client`'s would (worker D41)."""
    client = answered(storage.limited_s3_client('eu-central-1', role), aws)
    assert limits(client.meta.config) == (10, 10, 1)
    assert (aws.sts_clients, aws.signed) == ([], [])
    client.head_bucket(Bucket=BUCKET)
    if role:
        assert [limits(config) for config in aws.sts_configs] == [(10, 10, 1)]
        assert aws.assumed == [{'RoleArn': ROLE, 'RoleSessionName': 'factory'}]
        assert aws.signed == [('ASIAROLE1', 'role-token-1')]
    else:
        assert aws.sts_clients == []
        assert aws.signed == [(SOURCE_KEY, None)]
    assert aws.regions == ['eu-central-1']
    assert aws.network == []


def test_the_orchestrators_client_tries_once(aws: Aws) -> None:
    """orchestrator R46: one attempt, so a 503 is not tried again."""
    client = storage.limited_s3_client('eu-central-1', '')
    sent: list[str] = []

    def unavailable(request: Any, **_: Any) -> AWSResponse:
        sent.append(request.url)
        return AWSResponse(request.url, 503, {}, Raw())

    client.meta.events.register('before-send.s3', unavailable)
    with pytest.raises(ClientError):
        client.head_bucket(Bucket=BUCKET)
    assert len(sent) == 1
    assert aws.network == []


async def test_a_role_that_cannot_be_assumed_fails_the_bucket_check(aws: Aws, monkeypatch: pytest.MonkeyPatch) -> None:
    """worker D41, R2, with an AssumeRole refused."""
    monkeypatch.setenv(storage.ROLE_VARIABLE, ROLE)
    aws.refuse = True
    client = answered(storage.s3_client('eu-central-1'), aws)
    with pytest.raises(StorageError, match='AccessDenied'):
        await Storage(client, BUCKET).check()
    assert len(aws.assumed) == 1
    assert (aws.signed, aws.network) == ([], [])
