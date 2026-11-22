"""Worker A7: the configuration check exits with 3 before a message is taken (R1, R2); R3's environment. A13 and R23:
the image's files, no plugin (D26, D27), the locked dependencies (D28), Ruby 3.4 (D39)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from shibui_runtime.factory.playbooks import PLAYBOOKS_DIR
from shibui_runtime.factory.proc import CmdResult
from shibui_runtime.factory.storage import Storage
from shibui_runtime.factory.worker.config import Config
from shibui_runtime.factory.worker.config import ConfigError
from shibui_runtime.factory.worker.config import claude_env
from shibui_runtime.factory.worker.job import EXIT_CONFIG
from shibui_runtime.factory.worker.job import EXIT_FINISHED
from shibui_runtime.factory.worker.main import claude_version
from shibui_runtime.factory.worker.main import run_worker
from shibui_runtime.factory.worker.repo import WORKSPACE_FILE
from shibui_runtime.factory.worker.repo import SetupError
from tests.factory_fakes import ENV
from tests.factory_fakes import FakeBroker
from tests.factory_fakes import FakeRunner
from tests.factory_fakes import FakeS3
from tests.factory_fakes import config
from tests.factory_fakes import paths

ROOT = Path(__file__).resolve().parents[1]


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


def test_the_redactor_is_built_once_from_the_three_tokens() -> None:
    """R19."""
    cfg = Config.from_env(ENV)
    assert cfg.redactor.secrets == ('gh-secret', 'gl-secret', 'oauth-secret')
    assert cfg.redactor is cfg.redactor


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


# --- R23: the image holds the playbooks and the workspace file ---


def test_the_image_holds_the_playbooks_and_the_workspace_file() -> None:
    """R23, R31, D27, D35; playbooks D47: the file is the one home of the rules about a job's environment."""
    dockerfile = (ROOT / 'Dockerfile').read_text()
    assert f'COPY --chown=richter:richter playbooks {PLAYBOOKS_DIR}\n' in dockerfile
    assert f'COPY --chown=richter:richter docker/workspace.md {WORKSPACE_FILE}\n' in dockerfile
    allowed = (ROOT / '.dockerignore').read_text().splitlines()
    assert '!playbooks' in allowed
    assert '!docker' in allowed
    assert (ROOT / 'docker' / 'workspace.md').is_file()
    text = (ROOT / 'docker' / 'workspace.md').read_text()
    flat = ' '.join(text.split())
    for point in (
        'fresh clone',
        'Work in it directly',
        'worktrees',
        'the main checkout kept on master',
        'the submit skill',
        'local_state/',
        '.local/',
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
    # R31, R33: "this file" is the image's part, which the context repos' line follows
    clause = "no other repo of the workspace is there but the context repos named right after this file's own part"
    assert f'{clause}, when the job has any.' in flat
    for rule in (  # D35: the rules every job follows that no target repo owns, and where a proposed rule goes
        "- **`uv run <tool>`, never the bare tool.** No virtual environment is active in the job's shell. A Python "
        "repo's tools run through its make targets (its CLAUDE.md lists them), and anything without a target (one test "
        'file, `ruff check --fix`, a CLI) as `uv run <tool>`, which uses the `.venv` that `make init` made in the '
        'clone.',
        "- **A pipeline returns its last command's exit code,** so `<check> | tail` succeeds when the check fails: "
        "check `${PIPESTATUS[0]}` or use `set -o pipefail`. Don't trim the output of a linter, a type check or the "
        "tests with `head` or `tail` before you've seen their errors.",
        "- **`pgrep -f` and `pkill -f` match their own shell.** A Bash call runs as one string, so the shell's command "
        'line holds the pattern: `pkill -f` kills that shell, and `until ! pgrep -f ...` never ends. A quoted bracket '
        "(`'[g]ame'`) helps only if the same command doesn't also name the script. To wait for a process, start it "
        'with `run_in_background`, or have it write a done file and wait on that. To stop one, use its pid: `$!`, or '
        '`pgrep` in a separate call, then `kill <pid>`.',
        "- **Don't state things as fact without verification,** in the result too. If no data supports a claim, say "
        'so, and don\'t invent evidence to make an argument sound stronger. When unsure, hedge: "I think", "I found '
        'no data on this". Never attribute a statement, question or interest to a person without a source the job '
        'read (an issue, a comment, a message, a commit).',
        'as a proposal, with its reason and the file it goes into',
        "A rule about one subject (a repo's workflow, SQL, content) goes into the repo that owns the subject",
        "Any other rule for factory jobs goes into runtime's `docker/workspace.md`, also one that isn't Shibui's",
        "One for interactive sessions in every repo goes into shibuihq's `WORKSPACE.md`",
        "Christian's global `~/.claude/CLAUDE.md`",
    ):
        assert flat.count(rule) == 1, rule
    assert 'shared rules' not in flat  # D21: the file carries no other rules file
    for sentence in (
        '- **Build the least that meets the spec.**',
        "No behaviour the spec doesn't ask for.",
        'Remove or narrow code before adding any.',
        'When a requirement can be met by not doing something (staying silent, refusing), do that.',
    ):
        assert flat.count(sentence) == 1, sentence


def test_the_image_installs_no_plugin() -> None:
    """A13, R23, D26."""
    dockerfile = (ROOT / 'Dockerfile').read_text()
    assert 'claude plugin install' not in dockerfile
    added = re.findall(r'claude plugin marketplace add (\S+)', dockerfile)
    assert added == ['anthropics/claude-plugins-official', 'anthropics/knowledge-work-plugins']
    assert 'shibui-workflow' not in dockerfile


def test_the_image_installs_the_locked_dependencies() -> None:
    """A13, R23, D28: the dependencies at uv.lock's versions, exported with their hashes, then the package without its
    own; no install from pyproject.toml alone, and no uv cache in the layer."""
    dockerfile = (ROOT / 'Dockerfile').read_text().replace('\\\n', ' ')
    assert 'COPY --chown=richter:richter pyproject.toml README.md uv.lock /tmp/runtime-pkg/\n' in dockerfile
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
