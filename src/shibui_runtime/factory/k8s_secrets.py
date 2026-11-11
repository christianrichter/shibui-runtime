"""The factory's Secrets on x500, made from the env files on tp2 (docs/specs/k8s.md R9, D14, D15): `make -C k8s secrets
env=x500`, which runs `python -m shibui_runtime.factory.k8s_secrets`.

Every line of the four files is checked first, before any `kubectl` call: `kubectl create secret --from-env-file`
reads a line differently from Compose, so only lines both read alike pass. Each Secret is built in memory and applied
server-side from stdin (a client-side apply would copy the values into an annotation), with the SHA-256 of its content
as an annotation; the old one is read back, never the values, so the end names the restarts the changed Secrets need.
Nothing here prints, logs or writes a value, and no file is written: a refusal names the file and the line's number, or
a variable R9 asks for, never a line's text; of a failed call's stderr it shows only the start of a line of a known form,
kubectl's own words (a reason, the server's address, the context), with every value read hidden in it, and withholds the
rest of that line and any other message: kubectl can write an object it was given there, or quote a value in any
encoding."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import subprocess
import sys
from collections.abc import Iterable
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
HIDDEN = '<a value>'
WITHHELD = "its message withheld: only kubectl's messages of a known form are shown, since another could hold a value"

_ASSIGNMENT = re.compile(r'([A-Za-z_][A-Za-z0-9_]*)=(.*)')
_COMMENT = re.compile(r'\s*#')
_NOT_FOUND = '(NotFound)'  # kubectl's "Error from server (NotFound): …"
# The kubectl messages a refusal shows, from the start of a line, as kubectl 1.36 writes them: kubectl's own words, with
# nothing of an object it was given (an error's details are left out); anything else is withheld (R9: no value printed,
# in whatever encoding)
_KNOWN = (
    re.compile(r'Error from server \([A-Za-z]+\)'),
    re.compile(r'error: You must be logged in to the server \([A-Za-z ]{1,80}\)'),
    re.compile(r'The connection to the server [A-Za-z0-9.:\[\]-]{1,255} was refused'),
    re.compile(r'Unable to connect to the server'),
    re.compile(r'Error in configuration: context was not found for specified context: [A-Za-z0-9._@:/-]{1,253}'),
    re.compile(r'error: error executing jsonpath'),
)


class RefusedError(Exception):
    """A file, a line or a call that stops the target. Its text names files, line numbers, variables and kubectl's
    arguments, never a value."""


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
    """What keeps a line from being read alike by Compose and by kubectl, or None for a line both read alike: a blank
    line, a whole-line comment, or `NAME=value` whose value, possibly empty, has no quote, no `#`, no `$` and no white
    space at either end."""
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
    """A file's variables in file order, a name given twice keeping its first place and its last value (as Compose
    does), and the problems of its lines, each naming the file and the line's number."""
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
    `.env.<env>` and `docker/.env`, by the files' keys: `docker`, `env`, `linear`, `compose`."""
    files = {
        'docker': ('.env.docker', root / '.env.docker'),
        'env': (f'.env.{env}', root / f'.env.{env}'),
        'linear': ('.env.linear', root / '.env.linear'),
        'compose': ('docker/.env', root / 'docker' / '.env'),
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
        f'docker/.env: {name} is missing or empty' for name in FACTORY_ENV_KEYS if not read['compose'].get(name)
    ]
    if problems:
        raise RefusedError('\n'.join(problems))
    return read


def secrets(read: Mapping[str, Mapping[str, str]]) -> list[Secret]:
    """R9's four Secrets from the files read."""
    merged = {**read['docker'], **read['env']}  # .env.<env>'s in place of .env.docker's, or appended (D15)
    factory_env = {name: read['compose'][name] for name in FACTORY_ENV_KEYS}
    return [
        Secret('factory-env-docker', merged, digest(merged)),
        Secret('factory-env-docker-file', {'.env.docker': render(merged)}, digest(merged)),
        Secret('factory-env-linear', dict(read['linear']), digest(read['linear'])),
        Secret('factory-env', factory_env, digest(factory_env)),
    ]


def hidden(read: Mapping[str, Mapping[str, str]], made: Iterable[Secret]) -> list[str]:
    """The texts a refusal hides in what it shows of kubectl's message: every value read, as it is and in base64, and
    every value of a Secret's manifest (base64: the rendered `.env.docker` too)."""
    texts = {value for values in read.values() for value in values.values()}
    texts |= {base64.b64encode(text.encode()).decode('ascii') for text in texts}
    for secret in made:
        texts |= set(secret.manifest()['data'].values())
    return sorted(text for text in texts if text)


def _hide(text: str, hide: Iterable[str], end: int) -> str:
    """`text[:end]` with every character of an occurrence of a text of `hide` in all of `text` hidden (occurrences that
    overlap, lie inside one another or run past `end` included), each run of them by one HIDDEN."""
    covered = [False] * len(text)
    for value in hide:
        at = text.find(value)
        while at >= 0:
            covered[at : at + len(value)] = [True] * len(value)
            at = text.find(value, at + 1)
    parts = []
    for index, char in enumerate(text[:end]):
        if not covered[index]:
            parts.append(char)
        elif index == 0 or not covered[index - 1]:
            parts.append(HIDDEN)
    return ''.join(parts)


def message(stderr: str, hide: Iterable[str]) -> str:
    """What a refusal shows of a failed call's stderr (R9): of the first line that starts, white space aside, with a known
    form (_KNOWN), the form's text, every text of `hide` found in the whole line hidden where it reaches into it;
    WITHHELD when no line does."""
    for line in stderr.splitlines():
        text = line.strip()
        for form in _KNOWN:
            match = form.match(text)
            if match is not None:
                return _hide(text, hide, match.end())
    return WITHHELD if stderr.strip() else 'nothing on stderr'


class Kubectl:
    """`kubectl` with the context; its stdout is never printed, its stdin (a Secret) never named, and of its stderr only
    what `message` leaves."""

    def __init__(self, context: str, hide: Sequence[str] = ()) -> None:
        self.context = context
        self.hide = hide

    def __call__(self, *args: str, stdin: str | None = None, missing_ok: bool = False) -> str | None:
        """The call's stdout; None for a NotFound when `missing_ok`; any other failure raises."""
        command = ['kubectl', '--context', self.context, *args]
        shown = ' '.join(command)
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
            raise RefusedError(f'`{shown}` did not end within {TIMEOUT_S} s') from None
        if done.returncode == 0:
            return done.stdout
        if missing_ok and _NOT_FOUND in done.stderr:
            return None
        raise RefusedError(f'`{shown}` exited {done.returncode}: {message(done.stderr, self.hide)}')


def ensure_namespace(kubectl: Kubectl) -> bool:
    """R9: the namespace made when it is missing; True when it was made."""
    if kubectl('get', 'namespace', NAMESPACE, missing_ok=True) is not None:
        return False
    kubectl('create', 'namespace', NAMESPACE)
    return True


def stored_digest(kubectl: Kubectl, name: str) -> str | None:
    """The hash annotation of the Secret in the cluster, and nothing else of it; None when the Secret is missing."""
    path = HASH_ANNOTATION.replace('.', '\\.')
    out = kubectl(
        '-n', NAMESPACE, 'get', 'secret', name, '-o', f'jsonpath={{.metadata.annotations.{path}}}', missing_ok=True
    )
    return out.strip() if out is not None else None


def apply(kubectl: Kubectl, secret: Secret) -> None:
    kubectl(
        '-n',
        NAMESPACE,
        'apply',
        '--server-side',
        f'--field-manager={FIELD_MANAGER}',
        '-f',
        '-',
        stdin=json.dumps(secret.manifest()),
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


def stored_anyway(kubectl: Kubectl, secret: Secret, context: str) -> list[str]:
    """After a changed Secret's apply failed, the restart it needs (R9), which a run that finds it unchanged wouldn't
    name: when its hash, read again, shows the server stored it all the same, that restart; else that restart in case
    the next run finds it unchanged, since a write that timed out can still be stored after the read (a run that finds
    it changed names it itself)."""
    try:
        stored = stored_digest(kubectl, secret.name) == secret.digest
    except RefusedError as e:
        state = f'whether it was stored all the same is unknown ({e})'
    else:
        if stored:
            return ['stored all the same, with the restart it needs:', report(secret, True, context)]
        state = 'not stored when its hash was read right after'
    return [f'{secret.name}: {state}; if the next run finds it unchanged, it needs: {hint(secret.name, context)}']


def run(root: Path, env: str, context: str) -> list[str]:
    """The lines to print: the namespace, then each Secret, changed or not, with its restart. An apply that fails stops
    the run, naming the Secrets applied before it with their restarts, and the one whose apply failed with the restart
    it needs if it was stored (`stored_anyway`): a run after it finds those unchanged."""
    read = read_files(root, env)
    made = secrets(read)
    kubectl = Kubectl(context, hidden(read, made))
    lines = [f'made the namespace {NAMESPACE}'] if ensure_namespace(kubectl) else []
    changed = {secret.name: stored_digest(kubectl, secret.name) != secret.digest for secret in made}
    for index, secret in enumerate(made):
        try:
            apply(kubectl, secret)
        except RefusedError as e:
            applied = [report(before, changed[before.name], context) for before in made[:index]]
            listed = (
                ['applied before it, with the restarts they need:', *applied]
                if applied
                else ['applied before it: none']
            )
            if changed[secret.name]:
                listed += stored_anyway(kubectl, secret, context)
            raise RefusedError('\n'.join([str(e), *listed])) from None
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
