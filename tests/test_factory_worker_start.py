"""Worker A7: the configuration check exits with 3 before the job is read (R1, R2), `FACTORY_RESULT_DIR` among the
required variables, and the variables that went ignored; R3's environment. A23: the job file's variable, and a job file
that can't be read (R5, D42). A13 and R23: the image's files, no plugin (D26, D27), the locked dependencies (D28), Ruby
3.4 (D39), the JDK 25 (D44). A24: the alive file from the start (R37, D46). A27: no broker (R1, R2, D52). A12: R32's
environment, without credentials and with them."""

from __future__ import annotations

import asyncio
import os
import re
import socket
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from shibui_runtime.factory.proc import CmdResult
from shibui_runtime.factory.storage import Storage
from shibui_runtime.factory.worker.config import Config
from shibui_runtime.factory.worker.config import ConfigError
from shibui_runtime.factory.worker.config import claude_env
from shibui_runtime.factory.worker.config import job_env
from shibui_runtime.factory.worker.job import EXIT_CONFIG
from shibui_runtime.factory.worker.job import EXIT_INVALID
from shibui_runtime.factory.worker.job import Worker
from shibui_runtime.factory.worker.main import AliveFile
from shibui_runtime.factory.worker.main import claude_version
from shibui_runtime.factory.worker.main import run_worker
from shibui_runtime.factory.worker.repo import WORKSPACE_FILE
from shibui_runtime.factory.worker.repo import SetupError
from tests.factory_fakes import ENV
from tests.factory_fakes import FakeRunner
from tests.factory_fakes import FakeS3
from tests.factory_fakes import config
from tests.factory_fakes import paths
from tests.factory_fakes import until

ROOT = Path(__file__).resolve().parents[1]


class Start:
    """run_worker with the fakes."""

    def __init__(self, tmp_path: Path) -> None:
        self.s3 = FakeS3()
        self.runner = FakeRunner()
        self.tmp_path = tmp_path

    async def __call__(self, env: dict[str, str]) -> int:
        return await run_worker(
            env,
            storage_factory=lambda cfg: Storage(self.s3, cfg.bucket),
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
    code = await run_worker(ENV, runner=FakeRunner(), paths=paths(tmp_path))  # type: ignore[arg-type]
    assert code == EXIT_CONFIG


@pytest.mark.parametrize('value', [None, ''], ids=['missing', 'empty'])
@pytest.mark.parametrize(
    'name',
    [
        'FACTORY_JOB_FILE',
        'FACTORY_S3_BUCKET',
        'GITHUB_TOKEN',
        'GITLAB_TOKEN',
        'CLAUDE_CODE_OAUTH_TOKEN',
        'FACTORY_RESULT_DIR',
    ],
)
async def test_a_missing_variable_exits_3_before_the_job_is_read(
    tmp_path: Path, name: str, value: str | None, caplog: pytest.LogCaptureFixture
) -> None:
    """R1, R2, R5, D42: a required variable missing or empty, FACTORY_JOB_FILE and FACTORY_RESULT_DIR among them: no
    S3 call, so the check stopped before the job file."""
    start = Start(tmp_path)
    env = {k: v for k, v in ENV.items() if k != name} | ({} if value is None else {name: value})
    assert await start(env) == EXIT_CONFIG
    assert start.s3.calls == []
    assert 'the job file' not in caplog.text
    if name != 'CLAUDE_CODE_OAUTH_TOKEN':  # the credential has its own message (R2)
        assert f'configuration check failed: missing environment variables: {name}' in caplog.text


KEY = 'sk-ant-secret'  # a fake API key
WITHOUT_CREDENTIAL = {k: v for k, v in ENV.items() if k != 'CLAUDE_CODE_OAUTH_TOKEN'}


@pytest.mark.parametrize(
    ('given', 'credential'),
    [
        ({'CLAUDE_CODE_OAUTH_TOKEN': 'oauth-secret'}, ('CLAUDE_CODE_OAUTH_TOKEN', 'oauth-secret')),
        ({'ANTHROPIC_API_KEY': KEY}, ('ANTHROPIC_API_KEY', KEY)),
        (
            {'CLAUDE_CODE_OAUTH_TOKEN': 'oauth-secret', 'ANTHROPIC_API_KEY': ''},
            ('CLAUDE_CODE_OAUTH_TOKEN', 'oauth-secret'),
        ),
        ({'CLAUDE_CODE_OAUTH_TOKEN': '', 'ANTHROPIC_API_KEY': KEY}, ('ANTHROPIC_API_KEY', KEY)),
    ],
)
def test_the_credential_is_the_one_variable_set(given: dict[str, str], credential: tuple[str, str]) -> None:
    """R1, R2, R19: each credential alone, and each beside the other set empty; the secrets the longest first."""
    cfg = Config.from_env({**WITHOUT_CREDENTIAL, **given})
    assert cfg.credential == credential
    assert cfg.redactor.secrets == (credential[1], 'gh-secret', 'gl-secret')


@pytest.mark.parametrize(
    'given',
    [
        {'CLAUDE_CODE_OAUTH_TOKEN': 'oauth-secret', 'ANTHROPIC_API_KEY': KEY},
        {},
        {'CLAUDE_CODE_OAUTH_TOKEN': '', 'ANTHROPIC_API_KEY': ''},
        {'CLAUDE_CODE_OAUTH_TOKEN': ''},
        {'ANTHROPIC_API_KEY': ''},
    ],
)
async def test_both_credentials_or_neither_exit_3_before_the_job_is_read(
    tmp_path: Path, given: dict[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    """R1, R2: both, neither, both empty, and each alone set empty."""
    start = Start(tmp_path)
    assert await start({**WITHOUT_CREDENTIAL, **given}) == EXIT_CONFIG
    assert start.s3.calls == []
    [line] = [r.getMessage() for r in caplog.records if r.getMessage().startswith('configuration check failed')]
    which = 'both' if all(given.values()) and len(given) == 2 else 'neither'
    assert f'the environment sets {which} of CLAUDE_CODE_OAUTH_TOKEN and ANTHROPIC_API_KEY' in line
    for value in ('oauth-secret', KEY, 'gh-secret', 'gl-secret'):
        assert value not in caplog.text


async def test_a_bucket_that_does_not_answer_exits_3(tmp_path: Path) -> None:
    start = Start(tmp_path)
    start.s3.head_fails = True
    assert await start(dict(ENV)) == EXIT_CONFIG
    assert start.s3.calls == [('head_bucket', 'factory-test')]
    assert not alive_task_pending()  # R37: no alive task is left once run_worker returns


async def test_a_missing_claude_exits_3(tmp_path: Path) -> None:
    start = Start(tmp_path)

    async def no_claude(args: list[str], **_: Any) -> CmdResult:
        return CmdResult(127, '', 'claude: not found')

    start.runner = no_claude  # type: ignore[assignment]
    assert await start(dict(ENV)) == EXIT_CONFIG


async def test_all_checks_pass_then_the_job_file_is_read(tmp_path: Path) -> None:
    """R2, R5, R6: every check first, then the job file, here one that doesn't validate: exit 2."""
    path = tmp_path / 'job.json'
    path.write_text('not json')
    start = Start(tmp_path)
    assert await start({**ENV, 'FACTORY_JOB_FILE': str(path)}) == EXIT_INVALID
    assert ['git', 'config', '--global', '--replace-all', 'user.name', 'Claude'] in start.runner.commands()
    assert ['git', 'config', '--global', '--replace-all', 'user.email', 'claude@localhost'] in start.runner.commands()


@pytest.mark.parametrize('amqp_url', ['amqp://test/', None], ids=['set', 'unset'])
async def test_the_worker_starts_without_a_broker(
    tmp_path: Path, amqp_url: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A27: R1, R2, D52: every check passes and the job file is read (here one that doesn't validate), with no
    connection tried."""
    connections: list[Any] = []

    def connect(self: socket.socket, address: Any) -> None:
        connections.append(address)
        raise OSError('no network in the tests')

    monkeypatch.setattr(socket.socket, 'connect', connect)
    path = tmp_path / 'job.json'
    path.write_text('not json')
    env = {**ENV, 'FACTORY_JOB_FILE': str(path)}
    if amqp_url is not None:
        env['AMQP_URL'] = amqp_url
    assert await Start(tmp_path)(env) == EXIT_INVALID
    assert connections == []


@pytest.mark.parametrize('where', ['missing', 'directory'])
async def test_a_job_file_that_cannot_be_read_exits_3(
    tmp_path: Path, where: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Worker A23: R2, R5; a directory can't be read even by root."""
    path = tmp_path / 'job.json'
    if where == 'directory':
        path.mkdir()
    start = Start(tmp_path)
    assert await start({**ENV, 'FACTORY_JOB_FILE': str(path)}) == EXIT_CONFIG
    assert 'configuration check failed: the job file' in caplog.text


@pytest.mark.parametrize(
    'given',
    [
        {'FACTORY_HEARTBEAT_S': 'often'},
        {'FACTORY_HEARTBEAT_S': '0'},
        {'FACTORY_HEARTBEAT_S': '121'},
        {'FACTORY_HEARTBEAT_S': '15'},
        {'FACTORY_WORKER_NAME': 'w1'},
        {'FACTORY_WORKER_NAME': ''},
    ],
)
async def test_the_heartbeat_and_the_worker_name_are_ignored(
    tmp_path: Path, given: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """R1, R2, R37: either variable still set, whatever it holds, changes nothing: every check passes and the job file
    is read (here one that doesn't validate), the alive file is touched every 60 seconds, and the worker's name is the
    host name."""
    intervals: list[float] = []
    start_alive = AliveFile.start

    def starting(self: AliveFile, interval_s: float) -> None:
        intervals.append(interval_s)
        start_alive(self, interval_s)

    monkeypatch.setattr(AliveFile, 'start', starting)
    path = tmp_path / 'job.json'
    path.write_text('not json')
    env = {**ENV, 'FACTORY_JOB_FILE': str(path)}
    assert await Start(tmp_path)(env | given) == EXIT_INVALID
    assert intervals == [60]
    assert Config.from_env(env | given) == Config.from_env(env)
    assert Config.from_env(env | given).worker_name == socket.gethostname()


async def test_the_alive_file_is_there_when_the_check_fails(tmp_path: Path) -> None:
    """A24, R37, R36, R38: touched before the configuration check; an exit with 3 writes no outcome and no ready
    file."""
    start = Start(tmp_path)
    assert await start({k: v for k, v in ENV.items() if k != 'FACTORY_S3_BUCKET'}) == EXIT_CONFIG
    p = paths(tmp_path)
    assert p.alive_file.is_file()
    assert not p.termination_log.exists()
    assert not p.ready_file.exists()


def alive_task_pending() -> bool:
    """Whether AliveFile's task, which touches the alive file (R37), is pending: created and not yet done, whether or
    not it has run yet."""
    return any(task.get_name() == 'alive-file' for task in asyncio.all_tasks())


async def test_the_alive_file_is_touched_during_the_checks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A24, R37, R2, R5: at each step of the start, from the configuration's read through the job file's (here one
    that doesn't validate)."""
    seen: list[tuple[str, bool]] = []
    s3, runner = FakeS3(), FakeRunner()
    from_env, check, read_job = Config.from_env, Storage.check, Worker.read_job

    def configuring(env: Mapping[str, str] | None = None) -> Config:
        seen.append(('the configuration', alive_task_pending()))
        return from_env(env)

    def storage(cfg: Config) -> Storage:
        seen.append(('the S3 client', alive_task_pending()))
        return Storage(s3, cfg.bucket)

    async def checked(self: Storage) -> None:
        seen.append(('the bucket check', alive_task_pending()))
        await check(self)

    async def run(args: list[str], **kwargs: Any) -> CmdResult:
        seen.append((' '.join(args[:2]), alive_task_pending()))  # `claude --version`, then git's config
        return await runner(args, **kwargs)

    def reading(self: Worker, path: str) -> Any:
        seen.append(('the job file', alive_task_pending()))
        return read_job(self, path)

    monkeypatch.setattr(Config, 'from_env', configuring)
    monkeypatch.setattr(Storage, 'check', checked)
    monkeypatch.setattr(Worker, 'read_job', reading)
    job_file = tmp_path / 'job.json'
    job_file.write_text('not json')
    env = {**ENV, 'FACTORY_JOB_FILE': str(job_file)}
    code = await run_worker(env, storage_factory=storage, runner=run, paths=paths(tmp_path))  # type: ignore[arg-type]
    assert code == EXIT_INVALID
    steps = ['the configuration', 'the S3 client', 'the bucket check', 'claude --version', 'git config', 'the job file']
    assert list(dict.fromkeys(step for step, _ in seen)) == steps
    assert all(pending for _, pending in seen), seen
    assert not alive_task_pending()


async def test_the_alive_file_is_touched_again_within_an_interval(tmp_path: Path) -> None:
    """A24, R37."""
    path = tmp_path / 'factory-alive'
    alive = AliveFile(path)
    alive.touch()
    os.utime(path, (0, 0))
    alive.start(0.05)
    try:
        await until(lambda: path.stat().st_mtime > 0, within_s=2)
    finally:
        await alive.stop()


async def test_a_failed_touch_is_logged_and_retried(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """A24, R37: the next touch is tried at the next interval."""
    path = tmp_path / 'missing' / 'factory-alive'
    alive = AliveFile(path)
    alive.start(0.05)
    try:
        await until(lambda: f'touching the alive file {path} failed: ' in caplog.text, within_s=2)
        path.parent.mkdir()
        await until(path.is_file, within_s=2)
    finally:
        await alive.stop()


def test_the_job_file() -> None:
    """Worker A23: R1, D42: FACTORY_JOB_FILE, as given."""
    assert Config.from_env({**ENV, 'FACTORY_JOB_FILE': '/opt/factory/job/other.json'}).job_file == (
        '/opt/factory/job/other.json'
    )


def test_the_redactor_is_built_once_from_the_three_tokens() -> None:
    """R19: the longest first."""
    cfg = Config.from_env(ENV)
    assert cfg.redactor.secrets == ('oauth-secret', 'gh-secret', 'gl-secret')
    assert cfg.redactor is cfg.redactor


def test_the_redactor_takes_every_credential_named_variable() -> None:
    """R19, D33: each ending, values at and below the shortest length R19 masks, a duplicate, another name; the repr."""
    given = {
        'X_BEARER_TOKEN': 'x-bearer-1',
        'X_CONSUMER_KEY': 'x-consumer-2',
        'X_CONSUMER_SECRET': 'x-consumer-secret-3',
        'MCP_EMAIL_SERVER_PASSWORD': 'mail-password-4',
        'OTHER_TOKEN': 'x-bearer-1',  # X_BEARER_TOKEN's value again
        'EIGHT_PASSWORD': 'pw-eight',  # 8 characters
        'SHORT_TOKEN': 'seven77',  # 7 characters
        'X_TOKEN_ID': 'not-a-secret-5',  # another name
    }
    cfg = Config.from_env({**ENV, **given})
    assert cfg.redactor.secrets == (
        'x-consumer-secret-3',
        'mail-password-4',
        'oauth-secret',
        'x-consumer-2',
        'x-bearer-1',
        'gh-secret',
        'gl-secret',
        'pw-eight',
    )
    assert not [value for value in given.values() if value in repr(cfg)]


def test_defaults() -> None:
    """R1: the defaults; the worker's name is the host name, the result directory as given."""
    cfg = Config.from_env(ENV)
    assert (cfg.region, cfg.stop_grace_s, cfg.worker_name) == ('eu-central-1', 30, socket.gethostname())
    assert cfg.result_dir == Path(ENV['FACTORY_RESULT_DIR'])


@pytest.mark.parametrize(
    ('given', 'identity'),
    [
        ({}, ('Claude', 'claude@localhost')),
        ({'FACTORY_GIT_NAME': '', 'FACTORY_GIT_EMAIL': ''}, ('Claude', 'claude@localhost')),
        (
            {'FACTORY_GIT_NAME': 'Factory Bot', 'FACTORY_GIT_EMAIL': 'bot@example.com'},
            ('Factory Bot', 'bot@example.com'),
        ),
        ({'FACTORY_GIT_EMAIL': 'bot@example.com'}, ('Claude', 'bot@example.com')),
    ],
    ids=['unset', 'empty', 'set', 'email-only'],
)
def test_the_commit_identity(given: dict[str, str], identity: tuple[str, str]) -> None:
    """R1, D40."""
    cfg = Config.from_env({**ENV, **given})
    assert (cfg.git_name, cfg.git_email) == identity


@pytest.mark.parametrize(
    'override',
    [{'FACTORY_STOP_GRACE_S': 'often'}, {'FACTORY_STOP_GRACE_S': '0'}],
)
def test_invalid_values(override: dict[str, str]) -> None:
    with pytest.raises(ConfigError):
        Config.from_env({**ENV, **override})


def test_claude_env_drops_the_workers_credentials() -> None:
    """R3, D18, R15; D41: the role, and the variables EKS's IRSA and Pod Identity add; R39's FACTORY_RESULT_DIR; R1's
    AMQP_URL still set (M11), which is none of D18's `AWS_*` and `FACTORY_*` variables."""
    env = {
        **ENV,
        'AMQP_URL': 'amqp://test/',  # R1, D18 (M11)
        'ANTHROPIC_API_KEY': 'sk',
        'AWS_ACCESS_KEY_ID': 'a',
        'AWS_SECRET_ACCESS_KEY': 'b',
        'AWS_REGION': 'eu-central-1',
        'FACTORY_AWS_ROLE_ARN': 'arn:aws:iam::123456789012:role/factory-s3',
        'AWS_ROLE_ARN': 'arn:aws:iam::123456789012:role/factory-eks',
        'AWS_WEB_IDENTITY_TOKEN_FILE': '/var/run/secrets/eks.amazonaws.com/serviceaccount/token',
        'AWS_CONTAINER_CREDENTIALS_FULL_URI': 'http://169.254.170.23/v1/credentials',
        'AWS_CONTAINER_AUTHORIZATION_TOKEN_FILE': '/var/run/secrets/pods.eks.amazonaws.com/serviceaccount/eks-pod-identity-token',
        'FACTORY_STOP_GRACE_S': '30',
        'FACTORY_RESULT_DIR': '/opt/factory/result',  # worker R39, D18: the worker's, never the job's
        'HOME': '/home/factory',
        'PATH': '/usr/bin',
    }
    result = claude_env(config(), env)
    assert result == {
        'AMQP_URL': 'amqp://test/',
        'GITHUB_TOKEN': 'gh-secret',
        'GITLAB_TOKEN': 'gl-secret',
        'CLAUDE_CODE_OAUTH_TOKEN': 'oauth-secret',
        'HOME': '/home/factory',
        'PATH': '/usr/bin',
        'CLAUDE_CODE_DISABLE_AUTO_MEMORY': '1',
        'DISABLE_AUTOUPDATER': '1',
    }


def test_claude_env_with_the_api_key() -> None:
    """R3, R15, D18: the API key given, the token set empty in the worker's environment."""
    env = {
        **WITHOUT_CREDENTIAL,
        'ANTHROPIC_API_KEY': KEY,
        'CLAUDE_CODE_OAUTH_TOKEN': '',
        'AWS_ACCESS_KEY_ID': 'a',
        'AWS_SECRET_ACCESS_KEY': 'b',
        'AWS_REGION': 'eu-central-1',
        'FACTORY_STOP_GRACE_S': '30',
        'HOME': '/home/factory',
        'PATH': '/usr/bin',
    }
    result = claude_env(Config.from_env(env), env)
    assert result == {
        'GITHUB_TOKEN': 'gh-secret',
        'GITLAB_TOKEN': 'gl-secret',
        'ANTHROPIC_API_KEY': KEY,
        'HOME': '/home/factory',
        'PATH': '/usr/bin',
        'CLAUDE_CODE_DISABLE_AUTO_MEMORY': '1',
        'DISABLE_AUTOUPDATER': '1',
    }


# R32: a variable for each of SECRET_SUFFIXES' endings, two of them shorter than R19's shortest secret, and variables
# with none of the endings
CREDENTIAL_NAMED = {
    'EXAMPLE_TOKEN': 'example-token-value',
    'EXAMPLE_KEY': 'k',
    'EXAMPLE_SECRET': 's',
    'EXAMPLE_PASSWORD': 'example-password-value',
}
NOT_CREDENTIAL_NAMED = {'EXAMPLE_URL': 'https://example.com/', 'HOME': '/home/factory', 'PATH': '/usr/bin'}
CLAUDE_CODE_VARIABLES = {'CLAUDE_CODE_DISABLE_AUTO_MEMORY': '1', 'DISABLE_AUTOUPDATER': '1'}  # R15


@pytest.mark.parametrize(
    'credential',
    [('CLAUDE_CODE_OAUTH_TOKEN', 'oauth-secret'), ('ANTHROPIC_API_KEY', KEY)],
    ids=['oauth-token', 'api-key'],
)
def test_without_credentials_every_credential_named_variable_is_dropped(credential: tuple[str, str]) -> None:
    """R32, D22; R3, R15: Claude Code still gets the credential given."""
    name, value = credential
    env = {**WITHOUT_CREDENTIAL, name: value, **CREDENTIAL_NAMED, **NOT_CREDENTIAL_NAMED}
    assert job_env(env, credentials=False) == NOT_CREDENTIAL_NAMED
    assert claude_env(Config.from_env(env), env, credentials=False) == {
        **NOT_CREDENTIAL_NAMED,
        name: value,
        **CLAUDE_CODE_VARIABLES,
    }


def test_with_credentials_the_credential_named_variables_stay() -> None:
    """R32, D22."""
    env = {**ENV, **CREDENTIAL_NAMED, **NOT_CREDENTIAL_NAMED}
    kept = {'GITHUB_TOKEN': 'gh-secret', 'GITLAB_TOKEN': 'gl-secret', **CREDENTIAL_NAMED, **NOT_CREDENTIAL_NAMED}
    assert job_env(env) == kept
    assert claude_env(config(), env) == {**kept, 'CLAUDE_CODE_OAUTH_TOKEN': 'oauth-secret', **CLAUDE_CODE_VARIABLES}


async def test_claude_version() -> None:
    assert await claude_version(FakeRunner()) == '2.1.316'  # type: ignore[arg-type]

    async def broken(args: list[str], **_: Any) -> CmdResult:
        return CmdResult(0, '', '')

    with pytest.raises(SetupError):
        await claude_version(broken)  # type: ignore[arg-type]


# --- R23: the image holds the workspace file, and no playbooks ---


def test_the_image_holds_the_workspace_file_and_no_playbooks() -> None:
    """R23, R31, D27, D35, D54; playbooks D47, D61: the factory's file is the one home of the rules about a job's
    environment that hold for every job of the factory, and names no person; the image holds no workspace, whose part a
    job carries in its spec (R23, D54), and no playbooks, which reach a deployment as `Playbook`s (playbooks R1)."""
    dockerfile = (ROOT / 'Dockerfile').read_text()
    assert f'COPY --chown=factory:factory docker/workspace.md {WORKSPACE_FILE}\n' in dockerfile
    assert not [line for line in dockerfile.splitlines() if line.startswith('COPY') and 'playbooks' in line]
    assert not re.findall(r'.*\bconf\b.*', dockerfile)  # R23, D54: the image holds no workspace
    assert 'mcp-servers.json' not in dockerfile  # the catalog is the workspace's (D15, D31, D54)
    allowed = (ROOT / '.dockerignore').read_text().splitlines()
    assert not [line for line in allowed if line.lstrip().startswith('!') and 'playbooks' in line]
    assert '!docker' in allowed
    assert not [line for line in allowed if line.lstrip().startswith('!') and 'conf' in line]  # R23, D54
    assert (ROOT / 'docker' / 'workspace.md').is_file()
    text = (ROOT / 'docker' / 'workspace.md').read_text()
    flat = ' '.join(text.split())
    for point in (
        'fresh clone',
        'Work in the clone directly',
        "instructions in the repo's docs for interactive sessions (worktrees, skills, memory) don't apply to it",
        'local_state/',
        '/tmp',
        '`acceptEdits` covers only the checkout',
        'with the Write tool to a file under `local_state/`',
        "Claude Code refuses a Bash command it can't parse",
        'A read-only job writes nothing',
        'No memory',
        'schema',
        'proposal',
    ):
        assert point in flat, point
    # R9, D24; inputs R15
    assert "The worker creates `local_state/` in the clone, empty but for the task's inputs" in flat
    # R31, R33: the workspace's rules follow the factory's text, and the context repos' line follows them
    clause = "no other repo of the workspace is there but the context repos named after the workspace's rules"
    assert f'{clause}, when the job has any.' in flat
    for rule in (  # D35: where a proposal goes
        'as a proposal, with its reason and the file it goes into.',
        "A rule about one subject (a repo's workflow, SQL, content) goes into the repo that owns the subject",
    ):
        assert flat.count(rule) == 1, rule
    assert 'shared rules' not in flat  # D21: the file carries no other rules file
    assert 'Christian' not in flat  # D35: no person
    for sentence in (
        '- **Build the least that meets the spec.**',
        "No behaviour the spec doesn't ask for.",
        'Remove or narrow code before adding any.',
        'When a requirement can be met by not doing something (staying silent, refusing), do that.',
    ):
        assert flat.count(sentence) == 1, sentence


def test_the_image_puts_claude_codes_config_in_its_users_home() -> None:
    """R23, D16; orchestrator R32."""
    dockerfile = (ROOT / 'Dockerfile').read_text()
    assert '\nUSER factory\n' in dockerfile
    assert 'COPY --chown=factory:factory docker/settings.json /home/factory/.claude/settings.json\n' in dockerfile
    assert 'COPY --chown=factory:factory docker/claude.json /home/factory/.claude.json\n' in dockerfile


def test_the_image_installs_no_plugin() -> None:
    """A13, R23, D26."""
    dockerfile = (ROOT / 'Dockerfile').read_text()
    assert 'claude plugin install' not in dockerfile
    added = re.findall(r'claude plugin marketplace add (\S+)', dockerfile)
    assert added == ['anthropics/claude-plugins-official', 'anthropics/knowledge-work-plugins']


def test_the_image_installs_the_locked_dependencies() -> None:
    """A13, R23, D28: the dependencies at uv.lock's versions, exported with their hashes, then the package without its
    own; no install from pyproject.toml alone, and no uv cache in the layer."""
    dockerfile = (ROOT / 'Dockerfile').read_text().replace('\\\n', ' ')
    assert 'COPY --chown=factory:factory pyproject.toml README.md uv.lock /tmp/runtime-pkg/\n' in dockerfile
    calls = [call.strip() for call in re.findall(r'\buv (?:export|pip install)\b[^&\n]*', dockerfile)]
    [export] = [call.split() for call in calls if call.startswith('uv export')]
    for flag in ('--frozen', '--no-dev', '--no-emit-project'):
        assert flag in export, flag
    assert export[export.index('-o') + 1] == '/tmp/runtime-pkg/requirements.txt'
    assert '--no-hashes' not in export
    installs = [call for call in calls if call.startswith('uv pip install')]
    assert len(installs) == 2
    assert installs[0].endswith('-r /tmp/runtime-pkg/requirements.txt')
    assert installs[1].endswith('--no-deps /tmp/runtime-pkg/')
    for call in calls:
        assert '--no-cache' in call.split(), call
    assert '!uv.lock' in (ROOT / '.dockerignore').read_text().splitlines()


def test_the_image_has_ruby_3_4_from_its_ppa() -> None:
    """R23, D39."""
    dockerfile = (ROOT / 'Dockerfile').read_text()
    [fingerprint] = re.findall(r'\b[0-9A-F]{40}\b', dockerfile, re.IGNORECASE)
    assert f'ARG RUBY_PPA_FINGERPRINT={fingerprint}\n' in dockerfile
    runs = [' '.join(line.split()) for line in dockerfile.replace('\\\n', ' ').splitlines() if line.startswith('RUN ')]
    key_and_source = (
        ' && curl -fsSL -o /tmp/mubiinc-ruby.asc '
        '"https://keyserver.ubuntu.com/pks/lookup?op=get&search=0x${RUBY_PPA_FINGERPRINT}" && '
        "{ [ \"$(gpg --show-keys --with-colons /tmp/mubiinc-ruby.asc | grep -A1 '^pub:' | grep '^fpr:' | cut -d: -f10)\" "
        '= "${RUBY_PPA_FINGERPRINT}" ] || { echo "the key from keyserver.ubuntu.com is not exactly the one primary key '
        '${RUBY_PPA_FINGERPRINT}" >&2; exit 1; }; } && '
        'gpg --dearmor -o /etc/apt/keyrings/mubiinc-ruby.gpg /tmp/mubiinc-ruby.asc && rm /tmp/mubiinc-ruby.asc && '
        'chmod go+r /etc/apt/keyrings/mubiinc-ruby.gpg && '
        'echo "deb [signed-by=/etc/apt/keyrings/mubiinc-ruby.gpg] https://ppa.launchpadcontent.net/mubiinc/ruby/ubuntu '
        'noble main" > /etc/apt/sources.list.d/mubiinc-ruby.list'
    )
    check = (
        'RUN { ruby -v | grep \'^ruby 3\\.4\\.\' || { echo "ruby -v is not 3.4: $(ruby -v)" >&2; exit 1; }; } && '
        '{ bundle -v || { echo "bundle -v failed" >&2; exit 1; }; } && '
        '{ test -f "$(ruby -e \'print RbConfig::CONFIG["rubyhdrdir"]\')/ruby.h" || '
        '{ echo "no ruby.h under $(ruby -e \'print RbConfig::CONFIG["rubyhdrdir"]\')" >&2; exit 1; }; }'
    )
    assert runs[0].endswith(key_and_source)
    install = runs[1][runs[1].index('apt-get install -y --no-install-recommends') :]
    assert 'ruby3.4' in install[: install.index('apt-get clean')].split()
    assert runs[2] == check
    assert 'add-apt-repository' not in dockerfile
    assert 'gem install' not in dockerfile


def test_the_image_has_a_jdk_25_from_temurins_tarball() -> None:
    """R23, D44."""
    dockerfile = (ROOT / 'Dockerfile').read_text()
    [version] = re.findall(r'^ARG JDK_VERSION=(.*)$', dockerfile, re.MULTILINE)
    assert re.fullmatch(r'25\.[\d.]+\+[\d.]+', version)
    [sha256] = re.findall(r'^ARG JDK_SHA256=(.*)$', dockerfile, re.MULTILINE)
    assert re.fullmatch(r'[0-9a-f]{64}', sha256)
    # the RUN instructions with their continuation lines; D44's is the only one with the tarball
    [run] = [run for run in re.findall(r'^RUN (?:.*\\\n)*.*$', dockerfile, re.MULTILINE) if 'jdk.tar.gz' in run]
    steps = (
        'curl -fsSL -o /tmp/jdk.tar.gz',
        '"https://github.com/adoptium/temurin25-binaries/releases/download/jdk-${JDK_VERSION%+*}%2B${JDK_VERSION#*+}/'
        'OpenJDK25U-jdk_x64_linux_hotspot_${JDK_VERSION%+*}_${JDK_VERSION#*+}.tar.gz"',
        'echo "${JDK_SHA256}  /tmp/jdk.tar.gz" | sha256sum -c -',
        'tar xzf /tmp/jdk.tar.gz -C "$JAVA_HOME" --strip-components=1',
        'rm /tmp/jdk.tar.gz',
        'java -version 2>&1 | grep -qF "Temurin-${JDK_VERSION} "',
        'javac -version ||',
    )
    positions = [run.index(step) for step in steps]
    assert positions == sorted(positions)
    lines = ('\nENV JAVA_HOME=/opt/java/openjdk\n', '\nENV PATH="$JAVA_HOME/bin:$PATH"\n', '\nUSER factory\n')
    order = [dockerfile.index(line) for line in lines]
    assert order == sorted(order)
    assert 'openjdk-' not in dockerfile  # no JDK from apt
