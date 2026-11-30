"""The factory's Secrets on x500, made from the env files on tp2 (docs/specs/k8s.md R9, D14, D15, D31): `make -C k8s
secrets env=x500`, which runs `python -m shibui_runtime.factory.k8s_secrets`.

Every line of the four files is checked first, before any `kubectl` call, and only then are the values read, by
`envfile.parse_env`, which also reads the orchestrator's mounted `.env.docker` and `srt`'s `docker/.env`. It reads a
value otherwise than as written when it has quotes, `export`, white space at an end or a comment after it (a `#` after
white space), a shell that sources `docker/.env` expands a `$`, and `parse_env` splits a line at a line break other than
`\\n`; so only lines all read alike pass, as written, which is what `kubectl create secret --from-env-file` would read
too. The check refuses every `#` in a value, the simpler rule, though one that follows no white space (`a#b`) is read
alike, and a file that isn't UTF-8. Each Secret is built in memory and applied server-side from stdin (a client-side
apply would copy the values into an annotation). Nothing here prints, logs or writes a value, and no file is written: a
refusal names the file and the line's number, or a variable R9 asks for, never a line's text. After the probe (`get
namespace`, the first call), and the namespace's creation when it is missing, every run applies the namespace's
`default` ServiceAccount with `automountServiceAccountToken: false` (R9, D8), before the Secrets. Of kubectl's output
only the stderr of the probe, of `create namespace` and of the ServiceAccount's apply, which neither send nor read a
Secret, is printed; a failed apply of a Secret names it and the exit code. A run that succeeds ends with one fixed line,
the restarts of what reads the Secrets (R9, D31)."""

from __future__ import annotations

import argparse
import base64
import json
import re
import subprocess
import sys
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from shibui_runtime.factory.envfile import parse_env

ENVS = ('x500',)  # the environments k8s/Makefile knows (R11)
NAMESPACE = 'factory'
FIELD_MANAGER = 'factory-k8s-secrets'
LABELS = {'app.kubernetes.io/part-of': 'factory'}  # R1
OVERRIDES = ('FACTORY_S3_BUCKET', 'AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY')  # .env.<env>'s, exactly (D14, D15)
FACTORY_ENV_KEYS = ('FACTORY_RABBITMQ_PASSWORD', 'FACTORY_POSTGRES_PASSWORD', 'FACTORY_API_TOKEN')  # docker/.env's
TIMEOUT_S = 60
# the namespace's `default` ServiceAccount, which mounts no token (R9, D8), holding only that field
DEFAULT_ACCOUNT = {
    'apiVersion': 'v1',
    'kind': 'ServiceAccount',
    'metadata': {'name': 'default', 'namespace': NAMESPACE},
    'automountServiceAccountToken': False,
}
# a run's last line (R9, D31): the workers need no restart, and the broker and the database one only with a password
RESTART = (
    'restart what reads the Secrets: kubectl --context {context} -n factory rollout restart deployment/api '
    'statefulset/orchestrator statefulset/linear statefulset/starter; after a new FACTORY_RABBITMQ_PASSWORD or '
    'FACTORY_POSTGRES_PASSWORD, set first in the running broker and database, statefulset/rabbitmq statefulset/postgres '
    'too (docs/RUNTIME.md, "The Secrets")'
)

_ASSIGNMENT = re.compile(r'([A-Za-z_][A-Za-z0-9_]*)=(.*)')
_COMMENT = re.compile(r'\s*#')
_NOT_FOUND = '(NotFound)'  # kubectl's "Error from server (NotFound): …"


class RefusedError(Exception):
    """A file, a line or a call that stops the target. Its text names files, line numbers, variables, kubectl's
    arguments and exit codes, and holds kubectl's stderr only for a call that neither sends nor reads a Secret (R9);
    never a value."""


@dataclass(frozen=True)
class Secret:
    name: str
    data: dict[str, str]

    def manifest(self) -> dict[str, Any]:
        return {
            'apiVersion': 'v1',
            'kind': 'Secret',
            'type': 'Opaque',
            'metadata': {'name': self.name, 'namespace': NAMESPACE, 'labels': dict(LABELS)},
            'data': {key: base64.b64encode(value.encode()).decode('ascii') for key, value in self.data.items()},
        }


def _problem(line: str) -> str | None:
    """What the check refuses in a line, or None for a line it passes: a blank line, a whole-line comment, or
    `NAME=value` whose value, possibly empty, has no quote, no `#`, no `$` and no white space at either end; and in any
    line, a line break other than `\\n`, at which `envfile.parse_env` (`str.splitlines`) would split it. Each refused
    form means one thing as written and another to `envfile.parse_env` (or to a shell, for a `$`), but a `#` that
    follows no white space (`a#b`), which both read alike: every `#` is refused, the simpler rule."""
    if line.splitlines() not in ([], [line]):
        return 'a line break other than \\n'
    if not line.strip() or _COMMENT.match(line):
        return None
    match = _ASSIGNMENT.fullmatch(line)
    if match is None:
        if line.lstrip().startswith('export '):
            return '`export` is not allowed'
        return 'not NAME=value'
    value = match.group(2)
    if "'" in value or '"' in value:
        return 'a quote in its value'
    if '#' in value:
        return 'a # in its value'
    if '$' in value:
        return 'a $ in its value'
    if value != value.strip():
        return 'white space at the start or the end of its value'
    return None


def read_env(path: Path, shown: str) -> tuple[str, list[str]]:
    """A file's text, and its problems: the file missing, unreadable or not UTF-8, or each line's, naming the file and
    the line's number."""
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return '', [f'{shown} is missing']
    except OSError as e:
        return '', [f'{shown} cannot be read: {e.strerror or type(e).__name__}']
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError:
        return '', [f'{shown}: not UTF-8']
    problems = []
    for number, line in enumerate(text.split('\n'), start=1):
        problem = _problem(line)
        if problem is not None:
            problems.append(f'{shown}: line {number}: {problem}')
    return text, problems


def render(values: Mapping[str, str]) -> str:
    """The variables as an env file: `NAME=value` lines in their order, as the orchestrator reads them back."""
    return ''.join(f'{name}={value}\n' for name, value in values.items())


def read_files(root: Path, env: str) -> dict[str, dict[str, str]]:
    """The four files under `root`, every line of every file checked before anything else, then read by
    `envfile.parse_env` (a name given twice keeps its first place and its last value), and the variables R9 asks of
    `.env.<env>` and `docker/.env`, by the files' keys: `docker`, `env`, `linear`, `factory`."""
    files = {
        'docker': ('.env.docker', root / '.env.docker'),
        'env': (f'.env.{env}', root / f'.env.{env}'),
        'linear': ('.env.linear', root / '.env.linear'),
        'factory': ('docker/.env', root / 'docker' / '.env'),
    }
    texts: dict[str, str] = {}
    problems: list[str] = []
    for key, (shown, path) in files.items():
        texts[key], found = read_env(path, shown)
        problems += found
    if problems:
        raise RefusedError('\n'.join(problems))
    read = {key: parse_env(text) for key, text in texts.items()}
    shown_env = files['env'][0]
    if any(name not in OVERRIDES for name in read['env']):
        problems.append(f'{shown_env}: holds a variable other than {", ".join(OVERRIDES)}')
    problems += [f'{shown_env}: {name} is missing or empty' for name in OVERRIDES if not read['env'].get(name)]
    problems += [
        f'docker/.env: {name} is missing or empty' for name in FACTORY_ENV_KEYS if not read['factory'].get(name)
    ]
    if problems:
        raise RefusedError('\n'.join(problems))
    return read


def secrets(read: Mapping[str, Mapping[str, str]]) -> list[Secret]:
    """R9's four Secrets from the files read."""
    merged = {**read['docker'], **read['env']}  # .env.<env>'s in place of .env.docker's, or appended (D15)
    return [
        Secret('factory-env-docker', merged),
        Secret('factory-env-docker-file', {'.env.docker': render(merged)}),
        Secret('factory-env-linear', dict(read['linear'])),
        Secret('factory-env', {name: read['factory'][name] for name in FACTORY_ENV_KEYS}),
    ]


class Kubectl:
    """`kubectl` with the context (R9); its stdout is never printed, its stdin (a Secret) never named, and its stderr
    printed only for a call made with `show_stderr`, one that neither sends nor reads a Secret."""

    def __init__(self, context: str) -> None:
        self.context = context

    def __call__(
        self,
        *args: str,
        stdin: str | None = None,
        missing_ok: bool = False,
        show_stderr: bool = False,
        named: str | None = None,
    ) -> str | None:
        """The call's stdout; None for a NotFound when `missing_ok` (its stderr read, never printed). Any other failure,
        or a call that doesn't end within TIMEOUT_S, raises, naming `named` (by default the call) and the exit code, and
        kubectl's stderr in full only with `show_stderr` (R9)."""
        command = ['kubectl', '--context', self.context, *args]
        if named is None:
            named = '`' + ' '.join(command) + '`'
        try:
            done = subprocess.run(  # noqa: S603 (kubectl from PATH, with names and flags only)
                command,
                input=stdin if stdin is not None else '',
                capture_output=True,
                text=True,
                timeout=TIMEOUT_S,
                check=False,
            )
        except FileNotFoundError:
            raise RefusedError('kubectl is not on PATH') from None
        except subprocess.TimeoutExpired:
            raise RefusedError(f'{named} did not end within {TIMEOUT_S} s') from None
        if done.returncode == 0:
            return done.stdout
        if missing_ok and _NOT_FOUND in done.stderr:
            return None
        failed = f'{named} exited {done.returncode}'
        if not show_stderr:
            raise RefusedError(failed)
        stderr = done.stderr.rstrip('\n')
        raise RefusedError(f'{failed}:\n{stderr}' if stderr.strip() else f'{failed}: nothing on stderr')


def ensure_namespace(kubectl: Kubectl) -> bool:
    """R9's probe, the first kubectl call, and the namespace made when it is missing; True when it was made. Neither call
    sends or reads a Secret, so a failure shows kubectl's stderr."""
    if kubectl('get', 'namespace', NAMESPACE, missing_ok=True, show_stderr=True) is not None:
        return False
    kubectl('create', 'namespace', NAMESPACE, show_stderr=True)
    return True


APPLY = ('-n', NAMESPACE, 'apply', '--server-side', f'--field-manager={FIELD_MANAGER}', '-f', '-')


def default_account(kubectl: Kubectl) -> None:
    """R9, D8: the namespace's `default` ServiceAccount applied server-side from stdin, holding only
    `automountServiceAccountToken: false`, which also creates it when k8s's controller hasn't yet. The call neither
    sends nor reads a Secret, so a failure shows kubectl's stderr."""
    kubectl(*APPLY, stdin=json.dumps(DEFAULT_ACCOUNT), show_stderr=True, named='the ServiceAccount default: its apply')


def apply(kubectl: Kubectl, secret: Secret) -> None:
    """The Secret applied server-side from stdin; a failure names the Secret and shows nothing of kubectl's output
    (R9)."""
    kubectl(*APPLY, stdin=json.dumps(secret.manifest()), named=f'{secret.name}: its apply')


def run(root: Path, env: str, context: str) -> list[str]:
    """The lines to print: the namespace when it was made, then RESTART (R9, D31). The `default` ServiceAccount is
    applied on every run, before the Secrets. An apply that fails or doesn't end stops the run, naming its Secret or
    the ServiceAccount; running the target again is safe."""
    made = secrets(read_files(root, env))
    kubectl = Kubectl(context)
    lines = [f'made the namespace {NAMESPACE}'] if ensure_namespace(kubectl) else []
    default_account(kubectl)
    for secret in made:
        apply(kubectl, secret)
    return [*lines, RESTART.format(context=context)]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog='python -m shibui_runtime.factory.k8s_secrets', description="The factory's Secrets (k8s R9)"
    )
    parser.add_argument('--env', required=True, choices=ENVS)
    parser.add_argument('--root', required=True, type=Path, help="the checkout's root, which holds the env files")
    parser.add_argument('--context', required=True, help="kubectl's context")
    args = parser.parse_args(argv)
    try:
        lines = run(args.root, args.env, args.context)
    except RefusedError as e:
        print(f'k8s secrets: stopped:\n{e}', file=sys.stderr)
        return 1
    print('\n'.join(lines))
    return 0


if __name__ == '__main__':
    sys.exit(main())
