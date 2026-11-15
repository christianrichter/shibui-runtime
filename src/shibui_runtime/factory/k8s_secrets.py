"""The factory's Secrets on x500, made from the env files on tp2 (docs/specs/k8s.md R9, D14, D15): `make -C k8s secrets
env=x500`, which runs `python -m shibui_runtime.factory.k8s_secrets`.

Every line of the four files is checked first, before any `kubectl` call: this module reads a value as written, as
`kubectl create secret --from-env-file` would, and `envfile.parse_env` (the orchestrator's mounted `.env.docker`,
`srt`'s `docker/.env`) reads it otherwise when it has quotes, `export`, white space at an end or a comment after it (a
`#` after white space), and a shell that sources `docker/.env` expands a `$`; so only lines all read alike pass. The
check refuses every `#` in a value, the simpler rule, though one that follows no white space (`a#b`) is read alike. Each
Secret is built in memory and applied server-side from stdin (a client-side apply would copy the values into an
annotation), with the SHA-256 of its content as an annotation; the old one is read back, never the values, so the end
names the restarts the changed Secrets need. Nothing here prints, logs or writes a value, and no file is written: a
refusal names the file and the line's number, or a variable R9 asks for, never a line's text. Of kubectl's output only
the stderr of the probe (`get namespace`, the first call) and of `create namespace`, which neither send nor read a
Secret, is printed; a failed hash read or apply names its call or its Secret and the exit code, and a failed apply ends
with the restarts of the Secrets changed so far (R9)."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import subprocess
import sys
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ENVS = ('x500',)  # the overlays k8s/Makefile knows (R11)
NAMESPACE = 'factory'
FIELD_MANAGER = 'factory-k8s-secrets'
HASH_ANNOTATION = 'factory.shibui.finance/source-sha256'
LABELS = {'app.kubernetes.io/part-of': 'factory'}  # R1
OVERRIDES = ('FACTORY_S3_BUCKET', 'AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY')  # .env.<env>'s, exactly (D14, D15)
FACTORY_ENV_KEYS = ('FACTORY_RABBITMQ_PASSWORD', 'FACTORY_POSTGRES_PASSWORD', 'FACTORY_API_TOKEN')  # docker/.env's
WORKLOADS = (
    'statefulset/rabbitmq',
    'statefulset/postgres',
    'deployment/api',
    'statefulset/orchestrator',
    'statefulset/linear',
    'statefulset/starter',
)
TIMEOUT_S = 60
# after a failed apply (R9), the module's own text
RERUN = 'running `make -C k8s secrets env={env}` again is safe, and reports what changed (by the hash annotations)'
SO_FAR = (
    'restarts needed once a run succeeds (the next run finds the Secrets already stored unchanged), of the Secrets '
    'changed so far:'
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
    digest: str  # the SHA-256 of its source's content (R9)

    def manifest(self) -> dict[str, Any]:
        return {
            'apiVersion': 'v1',
            'kind': 'Secret',
            'type': 'Opaque',
            'metadata': {
                'name': self.name,
                'namespace': NAMESPACE,
                'labels': dict(LABELS),
                'annotations': {HASH_ANNOTATION: self.digest},
            },
            'data': {key: base64.b64encode(value.encode()).decode('ascii') for key, value in self.data.items()},
        }


def _problem(line: str) -> str | None:
    """What the check refuses in a line, or None for a line it passes: a blank line, a whole-line comment, or
    `NAME=value` whose value, possibly empty, has no quote, no `#`, no `$` and no white space at either end. Each
    refused form means one thing as written and another to `envfile.parse_env` (or to a shell, for a `$`), but a `#`
    that follows no white space (`a#b`), which both read alike: every `#` is refused, the simpler rule."""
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


def read_env(path: Path, shown: str) -> tuple[dict[str, str], list[str]]:
    """A file's variables in file order, a name given twice keeping its first place and its last value (as
    `envfile.parse_env` does), and the problems of its lines, each naming the file and the line's number."""
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return {}, [f'{shown} is missing']
    except OSError as e:
        return {}, [f'{shown} cannot be read: {e.strerror or type(e).__name__}']
    values: dict[str, str] = {}
    problems = []
    for number, raw in enumerate(data.split(b'\n'), start=1):
        try:
            line = raw.decode('utf-8')
        except UnicodeDecodeError:
            problems.append(f'{shown}: line {number}: not UTF-8')
            continue
        problem = _problem(line)
        if problem is not None:
            problems.append(f'{shown}: line {number}: {problem}')
            continue
        match = _ASSIGNMENT.fullmatch(line)
        if match is not None:
            values[match.group(1)] = match.group(2)
    return values, problems


def render(values: Mapping[str, str]) -> str:
    """The variables as an env file: `NAME=value` lines in their order, the content each hash is of."""
    return ''.join(f'{name}={value}\n' for name, value in values.items())


def digest(values: Mapping[str, str]) -> str:
    return hashlib.sha256(render(values).encode()).hexdigest()


def read_files(root: Path, env: str) -> dict[str, dict[str, str]]:
    """The four files under `root`, every line of every file checked before anything else, and the variables R9 asks of
    `.env.<env>` and `docker/.env`, by the files' keys: `docker`, `env`, `linear`, `factory`."""
    files = {
        'docker': ('.env.docker', root / '.env.docker'),
        'env': (f'.env.{env}', root / f'.env.{env}'),
        'linear': ('.env.linear', root / '.env.linear'),
        'factory': ('docker/.env', root / 'docker' / '.env'),
    }
    read: dict[str, dict[str, str]] = {}
    problems: list[str] = []
    for key, (shown, path) in files.items():
        read[key], found = read_env(path, shown)
        problems += found
    if problems:
        raise RefusedError('\n'.join(problems))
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
    factory_env = {name: read['factory'][name] for name in FACTORY_ENV_KEYS}
    return [
        Secret('factory-env-docker', merged, digest(merged)),
        Secret('factory-env-docker-file', {'.env.docker': render(merged)}, digest(merged)),
        Secret('factory-env-linear', dict(read['linear']), digest(read['linear'])),
        Secret('factory-env', factory_env, digest(factory_env)),
    ]


class Kubectl:
    """`kubectl` with the context (R9); its stdout is never printed, its stdin (a Secret) never named, and its stderr
    printed only for a call made with `show_stderr`, one that neither sends nor reads a Secret."""

    def __init__(self, context: str) -> None:
        self.context = context

    def shown(self, *args: str) -> str:
        """A call as a refusal names it: kubectl, the context and `args`."""
        return '`' + ' '.join(['kubectl', '--context', self.context, *args]) + '`'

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
            named = self.shown(*args)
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


def stored_digest(kubectl: Kubectl, name: str) -> str | None:
    """The hash annotation of the Secret in the cluster, and nothing else of it; None when the Secret is missing. A
    failure names the call without its `-o` and shows nothing of kubectl's output (R9)."""
    path = HASH_ANNOTATION.replace('.', '\\.')
    out = kubectl(
        '-n',
        NAMESPACE,
        'get',
        'secret',
        name,
        '-o',
        f'jsonpath={{.metadata.annotations.{path}}}',
        missing_ok=True,
        named=kubectl.shown('-n', NAMESPACE, 'get', 'secret', name),
    )
    return out.strip() if out is not None else None


def apply(kubectl: Kubectl, secret: Secret) -> None:
    """The Secret applied server-side from stdin; a failure names the Secret and shows nothing of kubectl's output
    (R9)."""
    kubectl(
        '-n',
        NAMESPACE,
        'apply',
        '--server-side',
        f'--field-manager={FIELD_MANAGER}',
        '-f',
        '-',
        stdin=json.dumps(secret.manifest()),
        named=f'{secret.name}: its apply',
    )


def hint(name: str, context: str) -> str:
    """The restart a changed Secret needs (R9): a pod reads a Secret only when it is made."""
    restart = f'kubectl --context {context} -n {NAMESPACE} rollout restart'
    if name == 'factory-env-docker':
        return 'no restart: the next workers take it, and running ones keep theirs'
    if name == 'factory-env-docker-file':
        return f'restart the orchestrator: {restart} statefulset/orchestrator'
    if name == 'factory-env-linear':
        return f'restart the Linear adapter: {restart} statefulset/linear'
    return (
        'before the restarts, set a new FACTORY_RABBITMQ_PASSWORD or FACTORY_POSTGRES_PASSWORD in the running broker '
        'and database, where it takes effect only on an empty volume (rabbitmqctl change_password, ALTER USER: '
        f'docs/RUNTIME.md, "The factory on x500"); then restart all six: {restart} {" ".join(WORKLOADS)}'
    )


def report(secret: Secret, changed: bool, context: str) -> str:
    """A Secret's line: changed, with the restart it needs (R9), or unchanged."""
    return f'{secret.name}: changed; {hint(secret.name, context)}' if changed else f'{secret.name}: unchanged'


def restarts(made: Sequence[Secret], changed: Mapping[str, bool], context: str) -> list[str]:
    """After a failed apply, the restarts of the Secrets the run found changed among `made`, in their order, under SO_FAR
    (R9); SO_FAR with `none` when none changed. The hash is not read again."""
    listed = [report(secret, True, context) for secret in made if changed[secret.name]]
    return [SO_FAR, *listed] if listed else [f'{SO_FAR} none']


def run(root: Path, env: str, context: str) -> list[str]:
    """The lines to print: the namespace, then each Secret, changed or not, with its restart (R9). An apply that fails
    or doesn't end stops the run: its Secret, RERUN and the restarts of the Secrets changed up to and including it."""
    read = read_files(root, env)
    made = secrets(read)
    kubectl = Kubectl(context)
    lines = [f'made the namespace {NAMESPACE}'] if ensure_namespace(kubectl) else []
    changed = {secret.name: stored_digest(kubectl, secret.name) != secret.digest for secret in made}
    for index, secret in enumerate(made):
        try:
            apply(kubectl, secret)
        except RefusedError as e:
            listed = restarts(made[: index + 1], changed, context)
            raise RefusedError('\n'.join([str(e), RERUN.format(env=env), *listed])) from None
    return lines + [report(secret, changed[secret.name], context) for secret in made]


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
