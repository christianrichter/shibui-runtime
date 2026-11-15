"""The worker's configuration, from the environment (worker R1), and the environment Claude Code runs in (R3, R15)."""

from __future__ import annotations

import os
import socket
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cached_property

from shibui_runtime.factory.contracts import DEFAULT_POOL
from shibui_runtime.factory.contracts import jobs_queue
from shibui_runtime.factory.redact import Redactor

REQUIRED = ('AMQP_URL', 'FACTORY_S3_BUCKET', 'GITHUB_TOKEN', 'GITLAB_TOKEN', 'CLAUDE_CODE_OAUTH_TOKEN')

# Variables the worker needs and the job's commands don't (worker D18): kept out of their environment, so nothing in a
# job picks them up by itself; a tool that reads the worker's /proc/<pid>/environ still gets them (D18's accepted
# risk). ANTHROPIC_API_KEY would take precedence over the OAuth token (R3). The OAuth token is kept out of the setup
# commands, `make init` included, with and without credentials; claude_env gives it back to Claude Code alone (R15).
WORKER_ONLY = ('ANTHROPIC_API_KEY', 'AMQP_URL', 'CLAUDE_CODE_OAUTH_TOKEN')
WORKER_ONLY_PREFIXES = ('AWS_', 'FACTORY_')
# What a job without credentials (R32, D22) doesn't get either: its setup after the clone, and Claude Code
GIT_TOKENS = ('GITHUB_TOKEN', 'GITLAB_TOKEN')


class ConfigError(Exception):
    """The configuration check failed (R2): the worker exits with 3 and takes no message."""


@dataclass(frozen=True)
class Config:
    amqp_url: str
    pool: str
    bucket: str
    region: str
    github_token: str
    gitlab_token: str
    oauth_token: str
    heartbeat_s: int
    stop_grace_s: int
    worker_name: str

    @cached_property
    def redactor(self) -> Redactor:
        """R19: the worker's one redactor, of its three tokens, built once per configuration."""
        return Redactor((self.github_token, self.gitlab_token, self.oauth_token))

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Config:
        """Read R1's variables; a missing required one or an invalid value raises ConfigError (R2)."""
        env = os.environ if env is None else env
        missing = [name for name in REQUIRED if not env.get(name)]
        if missing:
            raise ConfigError(f'missing environment variables: {", ".join(missing)}')
        pool = env.get('FACTORY_POOL') or DEFAULT_POOL
        try:
            jobs_queue(pool)
        except ValueError as e:
            raise ConfigError(f'FACTORY_POOL: {e}') from e
        return cls(
            amqp_url=env['AMQP_URL'],
            pool=pool,
            bucket=env['FACTORY_S3_BUCKET'],
            region=env.get('AWS_REGION') or 'eu-central-1',
            github_token=env['GITHUB_TOKEN'],
            gitlab_token=env['GITLAB_TOKEN'],
            oauth_token=env['CLAUDE_CODE_OAUTH_TOKEN'],
            heartbeat_s=_positive_int(env, 'FACTORY_HEARTBEAT_S', 60),
            stop_grace_s=_positive_int(env, 'FACTORY_STOP_GRACE_S', 30),
            worker_name=env.get('FACTORY_WORKER_NAME') or socket.gethostname(),
        )


def _positive_int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name)
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f'{name} is not an integer: {raw!r}') from None
    if value <= 0:
        raise ConfigError(f'{name} must be positive: {value}')
    return value


def job_env(env: Mapping[str, str] | None = None, *, credentials: bool = True) -> dict[str, str]:
    """The worker's environment without its own credentials (D18), the OAuth token among them: what the setup commands
    run in (`make init` runs the repo's code at the job's ref), and the base of Claude Code's (`claude_env`). Without
    `credentials` (R32), without the GitLab and GitHub tokens too."""
    env = os.environ if env is None else env
    drop = WORKER_ONLY if credentials else (*WORKER_ONLY, *GIT_TOKENS)
    return {k: v for k, v in env.items() if k not in drop and not k.startswith(WORKER_ONLY_PREFIXES)}


def claude_env(config: Config, env: Mapping[str, str] | None = None, *, credentials: bool = True) -> dict[str, str]:
    """The environment of `claude -p`: the worker's, without its own credentials (R3, D18), plus R15's variables, the
    OAuth token among them, which `job_env` drops; without `credentials`, without the GitLab and GitHub tokens (R32)."""
    result = job_env(env, credentials=credentials)
    result |= {
        'CLAUDE_CODE_OAUTH_TOKEN': config.oauth_token,
        'CLAUDE_CODE_DISABLE_AUTO_MEMORY': '1',
        'DISABLE_AUTOUPDATER': '1',
    }
    return result
