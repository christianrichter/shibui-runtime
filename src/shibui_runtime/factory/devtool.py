"""The dev tool (worker R26): starts jobs by hand and shows what they do, until the API and the orchestrator (M2).

    python -m shibui_runtime.factory.devtool submit <job.json> [--follow] [--run]
    python -m shibui_runtime.factory.devtool follow <task id>
    python -m shibui_runtime.factory.devtool session pull <session id> <repo>

`submit` and `follow` read `factory.results`, which has no other consumer before M2, and acknowledge every message they
read. M1 runs one task at a time; another task's messages are printed marked as such.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import sys
from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import Any
from typing import TextIO
from uuid import UUID
from uuid import uuid4

import aio_pika
from pydantic import TypeAdapter
from pydantic import ValidationError

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.topology import declare_dead_letters
from shibui_runtime.factory.topology import declare_durable_queue
from shibui_runtime.factory.topology import declare_events_exchange
from shibui_runtime.factory.worker.broker import amqp_message

DEFAULT_AMQP_URL = 'amqp://admin:admin@localhost/'
COMPOSE_FILE = 'docker/docker-compose.yml'
AWS_PROFILE = 'richter'  # the host's profile, not the workers' identity
WORK_ROOT = '/home/richter/work/shibui'

EVENTS: TypeAdapter[Any] = TypeAdapter(c.Event)
RESULTS: TypeAdapter[Any] = TypeAdapter(c.ResultMessage)


def fill_job(raw: dict[str, Any]) -> c.ClaudeJob:
    """A job spec with the missing IDs, `attempt` and `created_at` filled in, validated."""
    spec = dict(raw)
    spec.setdefault('job_id', str(uuid4()))
    spec.setdefault('task_id', str(uuid4()))
    spec.setdefault('attempt', 1)
    spec.setdefault('created_at', datetime.now(UTC).isoformat())
    session = dict(spec.get('session') or {'mode': 'new'})
    if session.get('mode') == 'new':
        session.setdefault('session_id', str(uuid4()))
    spec['session'] = session
    return c.ClaudeJob.model_validate(spec)


class Printer:
    """Prints a task's events and result messages: deltas inline, everything else on its own line."""

    def __init__(self, task_id: UUID, job_id: UUID | None = None, out: TextIO = sys.stdout) -> None:
        self.task_id = task_id
        self.job_id = job_id
        self.out = out
        self._inline: str | None = None  # the kind of delta being printed inline

    def _line(self, text: str) -> None:
        if self._inline is not None:
            self.out.write('\n')
            self._inline = None
        self.out.write(text + '\n')
        self.out.flush()

    def _delta(self, kind: str, text: str) -> None:
        if self._inline != kind:
            if self._inline is not None:
                self.out.write('\n')
            self.out.write(f'[{kind}] ')
            self._inline = kind
        self.out.write(text)
        self.out.flush()

    def event(self, body: bytes) -> None:
        try:
            event = EVENTS.validate_json(body)
        except ValidationError as e:
            self._line(f'[invalid event] {e.errors()[0]["msg"]}: {body[:200]!r}')
            return
        if event.task_id != self.task_id:
            self._line(f'[other task {event.task_id}] event {event.kind}')
        elif isinstance(event, c.ThinkingDelta | c.TextDelta):
            self._delta(event.kind, event.text)
        elif isinstance(event, c.ResultDelta):
            self._delta(event.kind, event.partial_json)
        elif isinstance(event, c.ToolUse):
            self._line(f'[tool_use #{event.seq}] {event.name} {event.input_preview[:300]}')
        else:
            self._line(
                f'[{event.kind} #{event.seq}] {event.model_dump_json(exclude={"version", "task_id", "sent_at"})}'
            )

    def result(self, body: bytes) -> bool:
        """Prints a result message; True when it is the final message of the followed task's job."""
        try:
            message = RESULTS.validate_json(body)
        except ValidationError as e:
            self._line(f'[invalid result message] {e.errors()[0]["msg"]}: {body[:200]!r}')
            return False
        if message.task_id != self.task_id or (self.job_id is not None and message.job_id != self.job_id):
            self._line(f'[other task {message.task_id}] {message.type} (job {message.job_id})')
            return False
        if isinstance(message, c.JobStarted):
            self._line(
                f'[started] worker {message.worker}, Claude Code {message.claude_version}, attempt {message.attempt}'
            )
        elif isinstance(message, c.JobHeartbeat):
            self._line(f'[heartbeat] {message.sent_at:%H:%M:%S}')
        elif isinstance(message, c.JobFinished):
            self._line(
                f'[finished] session {message.session_id}, ${message.cost_usd:.4f}, {message.num_turns} turns, '
                f'{message.duration_s:.0f} s\n{json.dumps(message.result, indent=2)}'
            )
            for warning in message.warnings:
                self._line(f'[warning] {warning}')
            for key in message.artifact_keys:
                self._line(f'[artifact] {key}')
        else:
            self._line(f'[failed] {message.reason}, session {message.session_id}\n{message.detail}')
            for key in message.artifact_keys:
                self._line(f'[artifact] {key}')
        return isinstance(message, c.JobFinished | c.JobFailed)


class Follower:
    """Binds its own queue to the task's events before anything is published, then prints until the job ends."""

    def __init__(self, connection: aio_pika.abc.AbstractConnection, printer: Printer) -> None:
        self.connection = connection
        self.printer = printer
        self.done = asyncio.Event()

    async def setup(self) -> None:
        channel = await self.connection.channel()
        await declare_dead_letters(channel)
        events = await declare_events_exchange(channel)
        self._events = await channel.declare_queue('', exclusive=True, auto_delete=True)
        await self._events.bind(events, routing_key=f'task.{self.printer.task_id}.#')
        self._results = await declare_durable_queue(channel, c.RESULTS_QUEUE)

    async def _on_event(self, message: aio_pika.abc.AbstractIncomingMessage) -> None:
        self.printer.event(message.body)

    async def _on_result(self, message: aio_pika.abc.AbstractIncomingMessage) -> None:
        try:
            if self.printer.result(message.body):
                self.done.set()
        finally:
            await message.ack()

    async def run(self, stop: asyncio.Event | None = None) -> None:
        """Until the job's final message, or until `stop` is set (the container exited without one)."""
        await self._events.consume(self._on_event, no_ack=True)
        await self._results.consume(self._on_result)
        waiters = [asyncio.ensure_future(self.done.wait())]
        if stop is not None:
            waiters.append(asyncio.ensure_future(stop.wait()))
        try:
            await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for waiter in waiters:
                waiter.cancel()


async def publish_job(connection: aio_pika.abc.AbstractConnection, job: c.ClaudeJob) -> None:
    """Persistent, with a confirm (contracts R7), to the job's pool."""
    channel = await connection.channel(publisher_confirms=True, on_return_raises=True)
    await declare_dead_letters(channel)
    queue = await declare_durable_queue(channel, c.jobs_queue(job.pool))
    await channel.default_exchange.publish(amqp_message(job, persistent=True), routing_key=queue.name, timeout=30)


async def run_container(compose_file: str) -> int:
    proc = await asyncio.create_subprocess_exec(
        'docker', 'compose', '-f', compose_file, 'run', '--rm', 'factory-worker'
    )
    return await proc.wait()


async def submit(args: argparse.Namespace) -> int:
    job = fill_job(json.loads(Path(args.job).read_text()))
    print(f'job {job.job_id}, task {job.task_id}, attempt {job.attempt}, session {job.session.model_dump_json()}')
    connection = await aio_pika.connect(args.amqp_url)
    async with connection:
        follower = None
        if args.follow:
            follower = Follower(connection, Printer(job.task_id, job.job_id))
            await follower.setup()  # before the publish, so no event is missed
        await publish_job(connection, job)
        print(f'published to {c.jobs_queue(job.pool)}')
        container: asyncio.Task[int] | None = None
        exited = asyncio.Event()
        if args.run:
            container = asyncio.create_task(run_container(args.compose_file))
            container.add_done_callback(lambda _: exited.set())
        if follower is not None:
            await follower.run(exited if container is not None else None)
            if container is not None and not follower.done.is_set():
                await asyncio.sleep(1)  # the last messages still in flight
        if container is not None:
            code = await container
            print(f'the worker exited with {code}')
            return code
    return 0


async def follow(args: argparse.Namespace) -> int:
    connection = await aio_pika.connect(args.amqp_url)
    async with connection:
        follower = Follower(connection, Printer(UUID(args.task_id)))
        await follower.setup()
        await follower.run()
    return 0


async def session_pull(args: argparse.Namespace) -> int:
    from shibui_runtime.factory.worker.storage import Storage
    from shibui_runtime.factory.worker.storage import s3_client

    if not args.bucket:
        print('no bucket: pass --bucket or set FACTORY_S3_BUCKET', file=sys.stderr)
        return 2
    project_dir = Path.home() / '.claude' / 'projects' / c.project_dir_name(f'{WORK_ROOT}/{args.repo}')
    storage = Storage(s3_client(args.region, profile=args.profile), args.bucket)
    files = await storage.restore_session(UUID(args.session_id), project_dir)
    for path in files:
        print(path)
    print(f'open it with: cd {WORK_ROOT}/{args.repo} && claude -r {args.session_id}')
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog='python -m shibui_runtime.factory.devtool', description=__doc__.split('\n')[0])
    p.add_argument('--amqp-url', default=os.environ.get('AMQP_URL', DEFAULT_AMQP_URL))
    sub = p.add_subparsers(dest='command', required=True)

    s = sub.add_parser('submit', help='publish a job spec, filling in missing IDs and created_at')
    s.add_argument('job', help='a JSON file with a job spec')
    s.add_argument('--follow', action='store_true', help="print the task's events and result messages")
    s.add_argument('--run', action='store_true', help='start one factory-worker container')
    s.add_argument('--compose-file', default=COMPOSE_FILE)

    f = sub.add_parser('follow', help="print a running task's events and result messages")
    f.add_argument('task_id')

    session = sub.add_parser('session', help='sessions in S3')
    session_sub = session.add_subparsers(dest='session_command', required=True)
    pull = session_sub.add_parser('pull', help='download a session so `claude -r <id>` opens it on the host')
    pull.add_argument('session_id')
    pull.add_argument('repo', help='the repo the session ran in')
    pull.add_argument('--bucket', default=os.environ.get('FACTORY_S3_BUCKET'))
    pull.add_argument('--profile', default=AWS_PROFILE)
    pull.add_argument('--region', default=os.environ.get('AWS_REGION', 'eu-central-1'))
    return p


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    commands = {'submit': submit, 'follow': follow, 'session': session_pull}
    with contextlib.suppress(KeyboardInterrupt):
        return asyncio.run(commands[args.command](args))
    return 130


if __name__ == '__main__':
    sys.exit(main())
