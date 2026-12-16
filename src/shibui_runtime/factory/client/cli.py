"""`srt`, the factory's command line (docs/specs/clients.md R1 to R4): an HTTP and SSE client of the API.

    srt tasks [--state <state>]... [--limit <n>]
    srt show <id>
    srt submit [<repo> <prompt>] [--playbook <name>] [--template <file>] [--ref <ref>] [--attach <file>]... [--follow]
    srt follow <id> [--forever]
    srt reply <id> <text> [--attach <file>]... [--follow]          (`-` reads the text from stdin)
    srt approve <id> [<text>] | srt reject <id> [<text>] | srt cancel <id> [<reason>]
    srt queues
    srt session pull <session id> <repo>
    srt tui
    srt replay <id>... [--playbooks <dir>] [--model <model>]   (and $FACTORY_CONF_DIR/playbooks when it is set)
    srt conf check <dir> [--values <file>] [--playbooks <dir>]
    srt playbook render <dir>...

Exit codes (R4): 0 done; 1 the API or the orchestrator refused; 2 a usage error; 3 the API doesn't answer, or answers
500 or above; 4 a reply not taken within 180 seconds; for a command that follows a task: 5 failed, 6 cancelled,
7 waiting; 8 `srt replay` found a decision whose action or template changed; 9 the API answered `srt session pull`
404, 10 `srt session pull` failed to write under ~/.claude/projects/ (D11); 11 `srt conf check` found a failing check.

M5 (R13, D14): every command that calls the API, `tui`, `replay` and `session pull` included, sends the API's token,
found once per run before any request: FACTORY_API_TOKEN, or else its line in the checkout's `docker/.env`; without
either it stops with exit 2. A 401 ends any command with exit 1, a stream that had opened included, and nothing retries
it. `conf check` and (M10, R14) `playbook render` don't call the API and don't look for the token. `session pull`
downloads through the API (D19) and finds its setting FACTORY_WORK_ROOT, the directory that holds the host's
checkouts, the same way (R2); without it, it stops with exit 2 before any request.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import sys
import time
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from typing import TextIO
from uuid import UUID

import httpx

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.api_client import ApiClient
from shibui_runtime.factory.api_client import ApiError
from shibui_runtime.factory.api_client import ApiTokenError
from shibui_runtime.factory.api_client import ApiUnavailableError
from shibui_runtime.factory.api_client import ResolveError
from shibui_runtime.factory.client.checkout import CHECKOUT
from shibui_runtime.factory.client.checkout import WORK_ROOT_VARIABLE
from shibui_runtime.factory.client.checkout import NoTokenError
from shibui_runtime.factory.client.checkout import api_token
from shibui_runtime.factory.client.checkout import setting
from shibui_runtime.factory.client.conf_check import check_conf
from shibui_runtime.factory.client.conf_check import check_values
from shibui_runtime.factory.client.follow import RECONNECT_S
from shibui_runtime.factory.client.follow import STATES
from shibui_runtime.factory.client.follow import Printer
from shibui_runtime.factory.client.follow import follow
from shibui_runtime.factory.client.playbook import FolderError
from shibui_runtime.factory.client.playbook import render_playbooks
from shibui_runtime.factory.client.replay import Call
from shibui_runtime.factory.client.replay import ReplayError
from shibui_runtime.factory.client.replay import replay
from shibui_runtime.factory.client.replay import router_call
from shibui_runtime.factory.client.replay import workspace_playbooks
from shibui_runtime.factory.client.show import age_str
from shibui_runtime.factory.client.show import short
from shibui_runtime.factory.client.show import show_lines
from shibui_runtime.factory.router.call import MODEL

EXIT_OK = 0
EXIT_REFUSED = 1
EXIT_USAGE = 2
EXIT_UNAVAILABLE = 3
EXIT_NOT_TAKEN = 4
EXIT_NOT_FOUND = 9  # clients R4, D11: the API answered `session pull` 404, its listing or a file
EXIT_WRITE = 10  # clients R4, D11: `session pull` failed to write under ~/.claude/projects/
EXIT_CONF = 11  # clients R4: `conf check` found a failing check
REPLY_WAIT_S = 180.0  # R2 (M3): `reply --follow` waits up to 180 s for its message to be taken
TEMPLATE_PLAYBOOK = 'job'  # clients D10: `--template` means the playbook that runs a task's job template
NO_WORK_ROOT = f"{WORK_ROOT_VARIABLE} is neither set nor in docker/.env (the directory that holds the host's checkouts)"
ATTACH_HELP = "a file for the task's jobs, in local_state/inputs/ under its base name; repeatable (inputs R16)"


class UsageError(Exception):
    pass


class PullError(Exception):
    """clients D11: `session pull`'s failure, with its exit code (R4: 1, 3, 9 or 10) and its one line."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


class Cli:
    def __init__(
        self,
        api: ApiClient | None,
        out: TextIO,
        stdin: TextIO,
        sleep: Callable[[float], Awaitable[None]],
        reconnect_s: float = RECONNECT_S,
        call: Call | None = None,
        env: Mapping[str, str] | None = None,
        checkout: Path | None = None,
    ) -> None:
        self._api = api  # none for `conf check` and `playbook render`, which don't call the API (R13)
        self.out = out
        self.stdin = stdin
        self.sleep = sleep
        self.reconnect_s = reconnect_s
        self.call = call  # `srt replay`'s router call; R12's own when none is given
        self.env = env  # where `session pull` finds its setting (D14): the environment, then checkout's docker/.env
        self.checkout = checkout
        self.printer = Printer(out)

    @property
    def api(self) -> ApiClient:
        """The API's client, which every command but `conf check` and `playbook render` has (R13)."""
        assert self._api is not None, 'a command that calls the API runs without a client'
        return self._api

    def say(self, text: str) -> None:
        self.out.write(text + '\n')
        self.out.flush()

    async def tasks(self, args: argparse.Namespace) -> int:
        for task in await self.api.tasks(states=args.state, limit=args.limit):
            line = f'{short(task["id"])}  {task["state"]:<9}  {task["repo"]:<10}  {age_str(task["created_at"]):>8}  '
            line += f'${task["cost_usd"]:.4f}'
            if task['state'] == 'waiting' and task.get('question'):
                line += f'  {task["question"]}'
            self.say(line)
        return EXIT_OK

    async def show(self, args: argparse.Namespace) -> int:
        task = await self.api.task(await self.api.resolve(args.id))
        for line in show_lines(task):
            self.say(line)
        return EXIT_OK

    def request(self, args: argparse.Namespace) -> dict[str, Any]:
        """R2 (M3, D10): with `--template`, a task of the `job` playbook from the template file (any template field,
        api R4), the arguments overriding the file; otherwise the repo, the prompt and the ref, and the playbook only
        when `--playbook` names one (the API's default otherwise)."""
        if args.template:
            if args.playbook not in (None, TEMPLATE_PLAYBOOK):
                raise UsageError(
                    f'--template runs the {TEMPLATE_PLAYBOOK} playbook: --playbook {args.playbook} with it'
                )
            try:
                request = json.loads(Path(args.template).read_text())
            except (OSError, ValueError) as e:
                raise UsageError(f'the template {args.template}: {e}') from e
            if not isinstance(request, dict):
                raise UsageError(f'the template {args.template} is not a JSON object')
            request['playbook'] = TEMPLATE_PLAYBOOK
        elif args.repo is None:
            raise UsageError('srt submit needs <repo> <prompt>, or --template <file>')
        else:
            request = {}
            if args.playbook:
                request['playbook'] = args.playbook
        if args.repo is not None:
            request['repo'] = args.repo
        if args.prompt is not None:
            request['prompt'] = args.prompt
        if args.ref:
            request['ref'] = args.ref
        return request

    @staticmethod
    def attachments(args: argparse.Namespace) -> list[tuple[str, bytes]]:
        """inputs R16: each `--attach` file read, named by its base name; one that can't be read is a usage error,
        before any request."""
        files = []
        for given in args.attach:
            path = Path(given)
            try:
                files.append((path.name, path.read_bytes()))
            except OSError as e:
                raise UsageError(f'--attach {given}: {e.strerror or e}') from e
        return files

    async def submit(self, args: argparse.Namespace) -> int:
        if args.repo is not None and args.prompt is None:
            raise UsageError('srt submit <repo> <prompt>: the prompt is missing')
        files = self.attachments(args)
        task_id = await self.api.submit(self.request(args), files=files)
        self.say(str(task_id))
        if not args.follow:
            return EXIT_OK
        # the API creates a task `running`: a state that shows it ended came after the orchestrator or a cancel
        return await follow(self.api, task_id, self.printer, reconnect_s=self.reconnect_s, sleep=self.sleep)

    async def follow(self, args: argparse.Namespace) -> int:
        task_id = await self.api.resolve(args.id)
        return await follow(
            self.api, task_id, self.printer, forever=args.forever, reconnect_s=self.reconnect_s, sleep=self.sleep
        )

    async def reply(self, args: argparse.Namespace) -> int:
        files = self.attachments(args)  # inputs R16: before the prefix's lookup
        task_id = await self.api.resolve(args.id)
        text = self.stdin.read() if args.text == '-' else args.text
        message_id = await self.api.reply(task_id, text, files=files)
        self.say(f'reply {message_id}')
        if not args.follow:
            return EXIT_OK
        # R2: the reply may not have reached the orchestrator yet, which takes a message only between decisions: wait
        # until it is taken (store R19); the task is `running` from then on, so every `state` after it is the reply's
        deadline = time.monotonic() + REPLY_WAIT_S
        while True:
            pause = 1.0
            try:
                task = await self.api.task(task_id)
            except ApiTokenError:  # R13: never asked again
                raise
            except ApiUnavailableError as e:  # R2: asked again, within the same wait
                self.say(f'[disconnected] {e}; again in {self.reconnect_s:.0f} s')
                pause = self.reconnect_s
            else:
                message = next((m for m in task['messages'] if m['id'] == str(message_id)), None)
                if message is not None and message.get('refused'):
                    self.say(f'the orchestrator refused the reply: task {short(task_id)} is {task["state"]}')
                    return EXIT_REFUSED
                if message is not None and message.get('taken_at'):
                    self.say(f'the reply was taken at {message["taken_at"]}')
                    return await follow(self.api, task_id, self.printer, reconnect_s=self.reconnect_s, sleep=self.sleep)
            if time.monotonic() >= deadline:
                self.say(
                    f'the reply was not taken after {REPLY_WAIT_S:.0f} s: it may still be (is the orchestrator up?)'
                )
                return EXIT_NOT_TAKEN
            await self.sleep(pause)

    async def approve(self, args: argparse.Namespace) -> int:
        message_id = await self.api.approve(await self.api.resolve(args.id), args.command == 'approve', args.text or '')
        self.say(f'{args.command} {message_id}')
        return EXIT_OK

    async def cancel(self, args: argparse.Namespace) -> int:
        message_id = await self.api.cancel(await self.api.resolve(args.id), args.reason)
        self.say(f'cancel {message_id}')
        return EXIT_OK

    async def queues(self, args: argparse.Namespace) -> int:
        for queue in (await self.api.queues())['queues']:
            if not queue['exists']:
                self.say(f'{queue["name"]}: does not exist')
                continue
            self.say(
                f'{queue["name"]}: {queue["messages_ready"]} ready, {queue["messages_unacknowledged"]} unacknowledged, '
                f'{queue["consumers"]} consumer(s)'
            )
        return EXIT_OK

    async def tui(self, args: argparse.Namespace) -> int:
        """R5: the TUI on this client, until the user quits (0). Textual is imported only here."""
        from shibui_runtime.factory.client.tui.app import run_tui

        return await run_tui(self.api)

    async def replay(self, args: argparse.Namespace) -> int:
        """R12: the stored decisions made again on the host with a checkout's playbooks; writes nothing."""
        try:
            call = self.call or router_call()
            return await replay(
                self.api,
                args.ids,
                playbooks_dir=Path(args.playbooks),
                workspace_dir=workspace_playbooks(),
                model=args.model,
                call=call,
                out=self.out,
            )
        except ReplayError as e:
            raise UsageError(str(e)) from e

    async def session_pull(self, args: argparse.Namespace) -> int:
        """R2's: the session's files, listed and downloaded through the API (api R26, D19), written where `claude -r
        <id>` finds them on the host, under FACTORY_WORK_ROOT (without it a usage error, before any request, D14); only
        the transcript and the files under its directory (`pulled`). A failure is one line and R4's code (D11): 9 for
        the API's 404, 10 for a local write, 1 and 3 as for every command; a pull that fails after writing files leaves
        them and says so."""
        try:
            session_id = UUID(args.session_id)
        except ValueError as e:
            raise UsageError(f'not a session ID: {args.session_id}') from e
        work_root = setting(WORK_ROOT_VARIABLE, self.env, self.checkout)
        if work_root is None:
            raise UsageError(NO_WORK_ROOT)
        checkout = f'{work_root}/{args.repo}'  # the value as given (R2)
        project_dir = Path.home() / '.claude' / 'projects' / c.project_dir_name(checkout)
        written: list[Path] = []
        what = f'session {session_id}'  # the request a 404 answered (D11)
        try:
            for file in await self.api.session_files(session_id):
                if not pulled(session_id, file['path']):  # D19: nothing outside the session's own files
                    continue
                what = f'session {session_id}, file {file["path"]}'
                data = await self.api.session_file(session_id, file['path'])
                path = project_dir / file['path']
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
                except OSError as e:
                    raise PullError(EXIT_WRITE, f'writing {path}: {e}') from e
                written.append(path)
        except (PullError, ApiError, ApiUnavailableError) as e:
            failure = pull_failure(e, what)
            if written:  # D11: nothing is deleted
                failure = PullError(
                    failure.code,
                    f'{failure}; the pull of session {session_id} is incomplete ({len(written)} file(s) written under '
                    f'{project_dir} stay; running it again overwrites them)',
                )
            if failure is e:
                raise
            raise failure from e
        for path in written:
            self.say(str(path))
        self.say(f'open it with: cd {checkout} && claude -r {session_id}')
        return EXIT_OK

    async def conf_check(self, args: argparse.Namespace) -> int:
        """R2: a workspace's files, or with `--values` the workspace of a values file for the chart and the playbooks
        in `<dir>`, checked as the factory reads them (`conf_check.py`); it writes nothing and calls no API (R13). Each
        failure is one line, `<file>: <check>`; R4: 0 when every check passes, 11 when any fails."""
        conf, builtin = Path(args.dir), Path(args.playbooks)
        if not conf.is_dir():
            raise UsageError(f'{conf} is not a directory')
        if args.values is not None and not Path(args.values).is_file():
            raise UsageError(f'--values {args.values} is not a file')
        if not builtin.is_dir():
            raise UsageError(f'--playbooks {builtin} is not a directory')
        if args.values is None:
            failures = check_conf(conf, builtin)
        else:
            failures = check_values(Path(args.values), conf, builtin)
        for failure in failures:
            self.say(f'{failure.file}: {failure.check}')
        if failures:
            return EXIT_CONF
        self.say(f'{conf}: every check passed')
        return EXIT_OK

    async def playbook_render(self, args: argparse.Namespace) -> int:
        """R14 (M10, D20): each folder printed as a `Playbook` manifest (`playbook.py`); it calls no API (R13) and
        checks nothing else. A usage error prints one `srt:` line and nothing on stdout (R4: 2)."""
        try:
            text = render_playbooks(args.dirs)
        except FolderError as e:
            raise UsageError(str(e)) from e
        self.out.write(text)
        self.out.flush()
        return EXIT_OK


def pulled(session_id: UUID, path: str) -> bool:
    """clients D19: a path of the API's listing that `session pull` writes: the transcript, or a file under its
    directory as `contracts.session_path` gives it; any other path is skipped."""
    if path == f'{session_id}.jsonl':
        return True
    return c.session_path(session_id, path.removeprefix(f'{session_id}/')) == path


def pull_failure(error: PullError | ApiError | ApiUnavailableError, what: str) -> PullError:
    """clients R4, D11: `session pull`'s failure as its one line and its code; `what` names the request a 404
    answered (R4: 9), the listing's or a file's. A refused token is 1 (R13), another 4xx 1, an API that fails or
    doesn't answer 3, each in the words `run` uses for every command."""
    if isinstance(error, PullError):
        return error
    if isinstance(error, ApiTokenError):  # before ApiUnavailableError, its base
        return PullError(EXIT_REFUSED, str(error))
    if isinstance(error, ApiUnavailableError):
        return PullError(EXIT_UNAVAILABLE, str(error))
    if error.status == 404:
        return PullError(
            EXIT_NOT_FOUND,
            f'{what}: the API answered 404: {error.detail}; `srt show <task>` lists the session each job reported',
        )
    return PullError(EXIT_REFUSED, f'the API refused ({error.status}): {error.detail}')


def task_limit(value: str) -> int:
    """api R7's limit: a value outside it is a usage error (R4: exit 2), not the API's 422."""
    number = int(value)
    if not 1 <= number <= 500:
        raise argparse.ArgumentTypeError(f'{number} is not from 1 to 500')
    return number


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog='srt', description='The software factory from the command line.')
    p.add_argument('--api-url', default=None, help='default: FACTORY_API_URL, or http://127.0.0.1:8000')
    sub = p.add_subparsers(dest='command', required=True)

    tasks = sub.add_parser('tasks', help='a line per task, newest first')
    tasks.add_argument('--state', action='append', choices=STATES)
    tasks.add_argument('--limit', type=task_limit, default=50, help='from 1 to 500 (default 50)')

    show = sub.add_parser('show', help="a task's timeline")
    show.add_argument('id', help='a task ID or a unique prefix')

    submit = sub.add_parser('submit', help="a new task of a playbook (the API's default), or of a job template")
    submit.add_argument('repo', nargs='?')
    submit.add_argument('prompt', nargs='?')
    submit.add_argument('--playbook', help="the task's playbook; without it, the API's default")
    submit.add_argument('--template', help='a JSON file with template fields: a task of the job playbook')
    submit.add_argument('--ref')
    submit.add_argument('--attach', action='append', default=[], metavar='file', help=ATTACH_HELP)
    submit.add_argument('--follow', action='store_true')

    follow_ = sub.add_parser('follow', help="a task's stream, until it leaves running")
    follow_.add_argument('id')
    follow_.add_argument('--forever', action='store_true')

    reply = sub.add_parser('reply', help='reply to a task (- reads stdin)')
    reply.add_argument('id')
    reply.add_argument('text')
    reply.add_argument('--attach', action='append', default=[], metavar='file', help=ATTACH_HELP)
    reply.add_argument('--follow', action='store_true')

    for name in ('approve', 'reject'):
        approve = sub.add_parser(name, help=f'{name} what the task waits for')
        approve.add_argument('id')
        approve.add_argument('text', nargs='?')

    cancel = sub.add_parser('cancel', help='cancel a task')
    cancel.add_argument('id')
    cancel.add_argument('reason', nargs='?')

    sub.add_parser('queues', help='the queue depths')

    session = sub.add_parser('session', help="a job's sessions, through the API")
    session_sub = session.add_subparsers(dest='session_command', required=True)
    pull = session_sub.add_parser('pull', help='download a session through the API, so `claude -r <id>` opens it')
    pull.add_argument('session_id')
    pull.add_argument('repo', help='the repo the session ran in')

    sub.add_parser('tui', help='the interactive view')

    replay_ = sub.add_parser('replay', help="stored decisions made again with a checkout's playbooks")
    replay_.add_argument('ids', nargs='+', metavar='id')
    replay_.add_argument(
        '--playbooks',
        default=str(CHECKOUT / 'playbooks'),
        help="default: the checkout's playbooks/; a workspace's from $FACTORY_CONF_DIR/playbooks when it is set",
    )
    replay_.add_argument('--model', help=f"the router's model; default {MODEL}")

    conf = sub.add_parser('conf', help="a workspace's files")
    conf_sub = conf.add_subparsers(dest='conf_command', required=True)
    check = conf_sub.add_parser('check', help="check a workspace's files as the factory reads them")
    check.add_argument(
        'dir',
        help="the workspace's directory (repos.toml, mcp-servers.json, workspace.md, playbooks/); with --values, "
        'the directory of its playbooks/',
    )
    check.add_argument(
        '--values',
        metavar='file',
        help='a values file for the chart, whose `workspace` is checked (examples/values.yaml)',
    )
    check.add_argument(
        '--playbooks',
        default=str(CHECKOUT / 'playbooks'),
        help="the built-in playbooks; default: the checkout's playbooks/",
    )

    playbook = sub.add_parser('playbook', help="a workspace playbook's folder as a Playbook resource")
    playbook_sub = playbook.add_subparsers(dest='playbook_command', required=True)
    render = playbook_sub.add_parser(
        'render',
        help='print each folder as a Playbook manifest for `kubectl apply --server-side -f -`; it calls no API and '
        'needs no token',
    )
    render.add_argument('dirs', nargs='*', metavar='dir', help="a playbook's folder, named like the playbook")
    return p


async def run(
    argv: list[str],
    *,
    api: ApiClient | None = None,
    out: TextIO = sys.stdout,
    err: TextIO = sys.stderr,
    stdin: TextIO = sys.stdin,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    reconnect_s: float = RECONNECT_S,
    call: Call | None = None,
    env: Mapping[str, str] | None = None,
    checkout: Path | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> int:
    """`srt`'s commands. Without `api`, a command that calls the API builds its client with the token found once,
    before any request (for `srt tui`, before Textual starts), from `env` (default the process's) or else
    `checkout`'s `docker/.env` (default the package's checkout), D14, R13: without either, exit 2; the TUI's client
    sends `source` `tui` (R7); `session pull` finds its setting in the same places (R2); `transport` is httpx's, for
    the tests."""
    try:
        args = parser().parse_args(argv)
    except SystemExit as e:
        return EXIT_OK if e.code == 0 else EXIT_USAGE
    client = api
    if client is None and args.command not in ('conf', 'playbook'):  # R13: these two don't call the API
        try:
            token = api_token(env, checkout)
        except NoTokenError as e:
            err.write(f'srt: {e}\n')
            return EXIT_USAGE
        source = 'tui' if args.command == 'tui' else 'api'
        client = ApiClient(args.api_url, token=token, source=source, transport=transport)
    cli = Cli(client, out, stdin, sleep, reconnect_s, call, env, checkout)
    commands: dict[str, Callable[[argparse.Namespace], Awaitable[int]]] = {
        'tasks': cli.tasks,
        'show': cli.show,
        'submit': cli.submit,
        'follow': cli.follow,
        'reply': cli.reply,
        'approve': cli.approve,
        'reject': cli.approve,
        'cancel': cli.cancel,
        'queues': cli.queues,
        'session': cli.session_pull,
        'tui': cli.tui,
        'replay': cli.replay,
        'conf': cli.conf_check,
        'playbook': cli.playbook_render,
    }
    try:
        return await commands[args.command](args)
    except UsageError as e:
        err.write(f'srt: {e}\n')
        return EXIT_USAGE
    except ResolveError as e:
        err.write(f'srt: {e}\n')
        return EXIT_USAGE
    except ApiError as e:
        err.write(f'srt: the API refused ({e.status}): {e.detail}\n')
        return EXIT_REFUSED
    except ApiTokenError as e:  # R13: before ApiUnavailableError, its base; R4: exit 1
        err.write(f'srt: {e}\n')
        return EXIT_REFUSED
    except ApiUnavailableError as e:
        err.write(f'srt: {e}\n')
        return EXIT_UNAVAILABLE
    except PullError as e:  # clients D11: only `session pull` raises it
        err.write(f'srt: {e}\n')
        return e.code
    finally:
        if api is None and client is not None:
            await client.close()


def main(argv: list[str] | None = None) -> int:
    """The console script: `run` on the arguments; 130 when Ctrl-C stops it (R4), which inside `srt tui` Textual takes
    as a key."""
    with contextlib.suppress(KeyboardInterrupt):
        return asyncio.run(run(sys.argv[1:] if argv is None else argv))
    return 130
