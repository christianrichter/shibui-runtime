"""Worker A7: the configuration check exits with 3 before a message is taken (R1, R2); R3's environment."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from shibui_runtime.factory.worker.config import Config
from shibui_runtime.factory.worker.config import ConfigError
from shibui_runtime.factory.worker.config import claude_env
from shibui_runtime.factory.worker.job import EXIT_CONFIG
from shibui_runtime.factory.worker.job import EXIT_FINISHED
from shibui_runtime.factory.worker.main import claude_version
from shibui_runtime.factory.worker.main import run_worker
from shibui_runtime.factory.worker.repo import CmdResult
from shibui_runtime.factory.worker.repo import SetupError
from shibui_runtime.factory.worker.storage import Storage
from tests.factory_fakes import ENV
from tests.factory_fakes import FakeBroker
from tests.factory_fakes import FakeRunner
from tests.factory_fakes import FakeS3
from tests.factory_fakes import config
from tests.factory_fakes import paths


class Start:
    """run_worker with the fakes; records whether the broker was ever reached."""

    def __init__(self, tmp_path: Path) -> None:
        self.s3 = FakeS3()
        self.broker = FakeBroker()
        self.runner = FakeRunner()
        self.broker_connected = False
        self.tmp_path = tmp_path

    async def __call__(self, env: dict[str, str]) -> int:
        async def connect(_: Config) -> FakeBroker:
            self.broker_connected = True
            return self.broker

        return await run_worker(
            env,
            storage_factory=lambda cfg: Storage(self.s3, cfg.bucket),
            broker_factory=connect,
            runner=self.runner,  # type: ignore[arg-type]
            paths=paths(self.tmp_path),
        )


async def test_an_s3_client_that_cannot_be_made_exits_3(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """R2: boto3 raises ProfileNotFound for an AWS_PROFILE that doesn't exist, before any request."""
    empty = tmp_path / 'aws-config'
    empty.write_text('')
    monkeypatch.setenv('AWS_PROFILE', 'factory-test-missing')
    monkeypatch.setenv('AWS_CONFIG_FILE', str(empty))
    monkeypatch.setenv('AWS_SHARED_CREDENTIALS_FILE', str(empty))
    connected = False

    async def connect(_: Config) -> FakeBroker:
        nonlocal connected
        connected = True
        return FakeBroker()

    code = await run_worker(ENV, broker_factory=connect, runner=FakeRunner(), paths=paths(tmp_path))  # type: ignore[arg-type]
    assert code == EXIT_CONFIG
    assert not connected


@pytest.mark.parametrize(
    'missing', ['AMQP_URL', 'FACTORY_S3_BUCKET', 'GITHUB_TOKEN', 'GITLAB_TOKEN', 'CLAUDE_CODE_OAUTH_TOKEN']
)
async def test_a_missing_variable_exits_3_before_a_message_is_taken(tmp_path: Path, missing: str) -> None:
    start = Start(tmp_path)
    env = {k: v for k, v in ENV.items() if k != missing}
    assert await start(env) == EXIT_CONFIG
    assert not start.broker_connected
    assert start.s3.calls == []


async def test_a_bucket_that_does_not_answer_exits_3(tmp_path: Path) -> None:
    start = Start(tmp_path)
    start.s3.head_fails = True
    assert await start(dict(ENV)) == EXIT_CONFIG
    assert start.s3.calls == [('head_bucket', 'shibui-factory-test')]
    assert not start.broker_connected


async def test_a_broker_that_does_not_answer_exits_3(tmp_path: Path) -> None:
    async def refuse(_: Config) -> Any:
        raise ConnectionRefusedError('no broker')

    assert (
        await run_worker(
            dict(ENV),
            storage_factory=lambda cfg: Storage(FakeS3(), cfg.bucket),
            broker_factory=refuse,
            runner=FakeRunner(),
        )
        == EXIT_CONFIG
    )  # type: ignore[arg-type]


async def test_a_missing_claude_exits_3(tmp_path: Path) -> None:
    start = Start(tmp_path)

    async def no_claude(args: list[str], **_: Any) -> CmdResult:
        return CmdResult(127, '', 'claude: not found')

    start.runner = no_claude  # type: ignore[assignment]
    assert await start(dict(ENV)) == EXIT_CONFIG
    assert not start.broker_connected


async def test_all_checks_pass_then_one_message_is_taken(tmp_path: Path) -> None:
    start = Start(tmp_path)
    assert await start(dict(ENV)) == EXIT_FINISHED  # the queue is empty
    assert start.broker.log == ['get']
    assert start.broker.closed
    assert ['git', 'config', '--global', '--replace-all', 'user.name', 'Claude'] in start.runner.commands()


def test_defaults() -> None:
    cfg = Config.from_env(ENV)
    assert (cfg.pool, cfg.region, cfg.heartbeat_s, cfg.stop_grace_s) == ('default', 'eu-central-1', 60, 30)
    assert cfg.worker_name
    cfg = Config.from_env({**ENV, 'FACTORY_POOL': '5950x', 'FACTORY_HEARTBEAT_S': '15', 'FACTORY_WORKER_NAME': 'w1'})
    assert (cfg.pool, cfg.heartbeat_s, cfg.worker_name) == ('5950x', 15, 'w1')


@pytest.mark.parametrize(
    'override',
    [{'FACTORY_HEARTBEAT_S': 'often'}, {'FACTORY_STOP_GRACE_S': '0'}, {'FACTORY_POOL': 'Bad Pool'}],
)
def test_invalid_values(override: dict[str, str]) -> None:
    with pytest.raises(ConfigError):
        Config.from_env({**ENV, **override})


def test_claude_env_drops_the_workers_credentials() -> None:
    """R3, D18, R15."""
    env = {
        **ENV,
        'ANTHROPIC_API_KEY': 'sk',
        'AWS_ACCESS_KEY_ID': 'a',
        'AWS_SECRET_ACCESS_KEY': 'b',
        'AWS_REGION': 'eu-central-1',
        'FACTORY_HEARTBEAT_S': '60',
        'HOME': '/home/richter',
        'PATH': '/usr/bin',
    }
    result = claude_env(config(), env)
    assert result == {
        'GITHUB_TOKEN': 'gh-secret',
        'GITLAB_TOKEN': 'gl-secret',
        'CLAUDE_CODE_OAUTH_TOKEN': 'oauth-secret',
        'HOME': '/home/richter',
        'PATH': '/usr/bin',
        'CLAUDE_CODE_DISABLE_AUTO_MEMORY': '1',
        'DISABLE_AUTOUPDATER': '1',
    }


async def test_claude_version() -> None:
    assert await claude_version(FakeRunner()) == '2.1.316'  # type: ignore[arg-type]

    async def broken(args: list[str], **_: Any) -> CmdResult:
        return CmdResult(0, '', '')

    with pytest.raises(SetupError):
        await claude_version(broken)  # type: ignore[arg-type]
