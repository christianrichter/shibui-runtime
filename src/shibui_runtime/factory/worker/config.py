"""The worker's configuration, from the environment (worker R1), with from M8 R2's cap on `FACTORY_HEARTBEAT_S` and
from M8b `FACTORY_RESULT_DIR` (R39), and from M11 no broker (R1, D52); and the environment Claude Code runs in (R3,
R15)."""

from __future__ import annotations

import os
import socket
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from functools import cached_property
from pathlib import Path

from shibui_runtime.factory.envfile import EnvFileError
from shibui_runtime.factory.envfile import claude_credential
from shibui_runtime.factory.redact import Redactor

# and exactly one of Claude Code's credentials, CLAUDE_CODE_OAUTH_TOKEN or ANTHROPIC_API_KEY (R1, R2)
REQUIRED = ('FACTORY_JOB_FILE', 'FACTORY_S3_BUCKET', 'GITHUB_TOKEN', 'GITLAB_TOKEN')

# Variables the worker needs and the job's commands don't (worker D18): kept out of their environment, so nothing in a
# job picks them up by itself; a tool that reads the worker's /proc/<pid>/environ still gets them (D18's accepted
# risk). Both of Claude Code's credentials are kept out of the setup commands, `make init` included, with and without
# credentials, and out of Claude Code's environment; claude_env gives the one given back to Claude Code alone (R3, R15).
WORKER_ONLY = ('ANTHROPIC_API_KEY', 'CLAUDE_CODE_OAUTH_TOKEN')
WORKER_ONLY_PREFIXES = ('AWS_', 'FACTORY_')
# What a job without credentials (R32, D22) doesn't get either: its setup after the clone, and Claude Code
GIT_TOKENS = ('GITHUB_TOKEN', 'GITLAB_TOKEN')
# R2: the alive file (R37) is touched well inside the liveness probe's 300 seconds (k8s R4)
MAX_HEARTBEAT_S = 120
# R19: the environment's variables whose values the worker redacts, by their names' ending, and their shortest value
SECRET_SUFFIXES = ('_TOKEN', '_KEY', '_SECRET', '_PASSWORD')
MIN_SECRET_CHARS = 8


class ConfigError(Exception):
    """The configuration check failed (R2): the worker exits with 3 and reads no job."""


@dataclass(frozen=True)
class Config:
    job_file: str  # R5, D42: the job's file, which the operator mounts
    bucket: str
    region: str
    github_token: str
    gitlab_token: str
    credential: tuple[str, str]  # Claude Code's: the name of the variable given and its value (R1, R3)
    heartbeat_s: int
    stop_grace_s: int
    worker_name: str
    git_name: str  # the commit identity git's global config gets (R4, D40)
    git_email: str
    result_dir: Path | None  # R1, R39: the directory shared with the result sidecar; None: no handover (D48)
    # R19: the values of the environment's credential-named variables (SECRET_SUFFIXES, MIN_SECRET_CHARS); not in repr
    env_secrets: tuple[str, ...] = field(repr=False)

    @cached_property
    def redactor(self) -> Redactor:
        """R19: the worker's one redactor, of its two tokens, Claude Code's credential and the environment's
        credential-named variables, built once per configuration."""
        return Redactor((self.github_token, self.gitlab_token, self.credential[1], *self.env_secrets))

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Config:
        """Read R1's variables; a missing required one, both of Claude Code's credentials or neither, or an invalid
        value raises ConfigError (R2)."""
        env = os.environ if env is None else env
        missing = [name for name in REQUIRED if not env.get(name)]
        if missing:
            raise ConfigError(f'missing environment variables: {", ".join(missing)}')
        try:
            credential = claude_credential(env, 'the environment')
        except EnvFileError as e:
            raise ConfigError(str(e)) from None
        return cls(
            job_file=env['FACTORY_JOB_FILE'],
            bucket=env['FACTORY_S3_BUCKET'],
            region=env.get('AWS_REGION') or 'eu-central-1',
            github_token=env['GITHUB_TOKEN'],
            gitlab_token=env['GITLAB_TOKEN'],
            credential=credential,
            heartbeat_s=_positive_int(env, 'FACTORY_HEARTBEAT_S', 60, maximum=MAX_HEARTBEAT_S),
            stop_grace_s=_positive_int(env, 'FACTORY_STOP_GRACE_S', 30),
            worker_name=env.get('FACTORY_WORKER_NAME') or socket.gethostname(),
            # R1, D40: the defaults' one home; unset or empty takes them
            git_name=env.get('FACTORY_GIT_NAME') or 'Claude',
            git_email=env.get('FACTORY_GIT_EMAIL') or 'claude@localhost',
            # R1: optional, an empty value counting as unset; R2 doesn't check the directory (R39 fails the job)
            result_dir=Path(env['FACTORY_RESULT_DIR']) if env.get('FACTORY_RESULT_DIR') else None,
            env_secrets=tuple(
                value
                for name, value in env.items()
                if name.endswith(SECRET_SUFFIXES) and len(value) >= MIN_SECRET_CHARS
            ),
        )


def _positive_int(env: Mapping[str, str], name: str, default: int, *, maximum: int | None = None) -> int:
    raw = env.get(name)
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f'{name} is not an integer: {raw!r}') from None
    if value <= 0:
        raise ConfigError(f'{name} must be positive: {value}')
    if maximum is not None and value > maximum:
        raise ConfigError(f'{name} must be at most {maximum}: {value}')
    return value


def job_env(env: Mapping[str, str] | None = None, *, credentials: bool = True) -> dict[str, str]:
    """The worker's environment without its own credentials (D18), both of Claude Code's among them: what the setup
    commands run in (`make init` runs the repo's code at the job's ref), and the base of Claude Code's (`claude_env`).
    Without `credentials` (R32), without the GitLab and GitHub tokens too."""
    env = os.environ if env is None else env
    drop = WORKER_ONLY if credentials else (*WORKER_ONLY, *GIT_TOKENS)
    return {k: v for k, v in env.items() if k not in drop and not k.startswith(WORKER_ONLY_PREFIXES)}


def claude_env(config: Config, env: Mapping[str, str] | None = None, *, credentials: bool = True) -> dict[str, str]:
    """The environment of `claude -p`: the worker's, without its own credentials (R3, D18), plus R15's variables, the
    credential given among them (never the other one, which `job_env` drops with it); without `credentials`, without
    the GitLab and GitHub tokens (R32)."""
    name, value = config.credential
    result = job_env(env, credentials=credentials)
    result |= {
        name: value,
        'CLAUDE_CODE_DISABLE_AUTO_MEMORY': '1',
        'DISABLE_AUTOUPDATER': '1',
    }
    return result
