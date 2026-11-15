"""The starter's backend (starter D8, R12 to R16; k8s D8, D10, D11): a Job per worker, made from the worker's Job
template, through `kubectl` with the starter pod's ServiceAccount (its in-cluster configuration). A worker's state comes
only from the poll's listing (R15), which the launches wait on; a launch makes no reads of its own but its worker's log
(R14). A worker's Job carries no task or job ID (k8s D11)."""

from __future__ import annotations

import asyncio
import contextlib
import copy
import json
import logging
import math
import re
import socket
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from shibui_runtime.factory.starter.backend import LaunchEnd
from shibui_runtime.factory.starter.backend import Worker

log = logging.getLogger(__name__)

SERVICE = 'factory-worker'
KUBECTL_TIMEOUT_S = 60.0  # R12: every kubectl call but the log's; a call to an API server that doesn't answer is cut
LINE_LIMIT = 1024 * 1024  # a worker's output line, as the reader takes it (R14)
NAME_LABEL = 'app.kubernetes.io/name'
LABELS = {NAME_LABEL: SERVICE, 'app.kubernetes.io/part-of': 'factory'}  # R14, k8s R1: on the Job and on its pod
JOB_NAME_LABEL = 'batch.kubernetes.io/job-name'  # the label k8s gives a Job's pods
NAMESPACE_FILE = '/var/run/secrets/kubernetes.io/serviceaccount/namespace'
BACKSTOP_S = 300  # D8: a Job's activeDeadlineSeconds is the starter's deadline plus 5 minutes
LOG_REST_S = 30.0  # R14: the rest of the log once the container terminated
STOPPED = 'stopped by the starter (deadline or not started)'
GONE = 'the Job or its pod is gone'
NO_CODE = "the Job finished without its container's exit code"
# `kubectl logs --timestamps`: an RFC 3339 time, a space, the line; `read_lines` strips a line's trailing space
_STAMPED = re.compile(r'(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2}))(?: (.*))?', re.DOTALL)


def parse_time(value: str) -> datetime:
    """k8s's RFC 3339 times; `kubectl logs --timestamps` gives nanoseconds, and Python takes microseconds."""
    value = re.sub(r'(\.\d{6})\d+', r'\1', value).replace('Z', '+00:00')
    return datetime.fromisoformat(value).astimezone(UTC)


async def read_lines(stream: asyncio.StreamReader, on_line: Callable[[str], None]) -> None:
    """A worker's output, line by line, from a stream whose limit is `LINE_LIMIT`, until it ends. A line above the
    limit is dropped whole when its end has come; otherwise its first MiB is, and its rest comes as a line of its own
    (R14)."""
    while True:
        try:
            line = await stream.readline()
        except ValueError:
            continue
        if not line:
            break
        on_line(line.decode(errors='replace').rstrip())


async def kill(proc: asyncio.subprocess.Process) -> None:
    """Kills the process and waits for it, so that its pipes close with it."""
    with contextlib.suppress(ProcessLookupError):
        proc.kill()
    await proc.wait()


async def exec_cli(*args: str, timeout_s: float, stdin: bytes | None = None) -> tuple[int, str, str]:
    """A CLI call within `timeout_s` (R12): one that hangs (an API server that doesn't answer) is killed and raises, so
    the poll goes on (R7, R8 work only while it does). A cancelled call is killed too."""
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdin=asyncio.subprocess.DEVNULL if stdin is None else asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(stdin), timeout_s)
    except TimeoutError:
        await kill(proc)
        raise RuntimeError(f'`{" ".join(args)}` did not return within {timeout_s:.0f} s') from None
    except asyncio.CancelledError:
        await kill(proc)
        raise
    assert proc.returncode is not None
    return proc.returncode, out.decode(errors='replace'), err.decode(errors='replace')


def _dig(data: Any, *keys: str) -> Any:
    for key in keys:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def _time(value: Any) -> datetime | None:
    """k8s's RFC 3339 times; k8s gives a container that terminated without starting the zero time of 1970."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = parse_time(value)
    except ValueError:
        return None
    return parsed if parsed.year > 1970 else None


def _items(out: str, what: str) -> list[dict[str, Any]]:
    try:
        answer = json.loads(out)
    except ValueError:
        raise RuntimeError(f'`kubectl get {what}` printed no JSON: {out[:200]!r}') from None
    items = answer.get('items') if isinstance(answer, dict) else None
    if not isinstance(items, list):
        raise RuntimeError(f'`kubectl get {what}` printed no list')
    return [item for item in items if isinstance(item, dict)]


def load_template(path: str) -> dict[str, Any]:
    """R12: exactly one document, a Job with a container, whose pod mounts no ServiceAccount token (k8s D8); anything
    else fails the start (`SystemExit`, a non-zero exit), naming the file and what is wrong. Empty documents (a `---`
    with nothing after it) aren't documents."""
    try:
        text = Path(path).read_text()
    except OSError as e:
        raise SystemExit(f'the Job template {path}: {e.strerror or e}') from None
    try:
        documents = [document for document in yaml.safe_load_all(text) if document is not None]
    except yaml.YAMLError as e:
        raise SystemExit(f'the Job template {path} is no YAML: {e}') from None
    if len(documents) != 1:
        raise SystemExit(f'the Job template {path} holds {len(documents)} documents, not one Job')
    [job] = documents
    if not isinstance(job, dict) or job.get('kind') != 'Job':
        raise SystemExit(f'the Job template {path} is not a Job')
    pod = _dig(job, 'spec', 'template', 'spec')
    containers = _dig(pod, 'containers')
    if not isinstance(containers, list) or not containers or not _dig(containers[0], 'name'):
        raise SystemExit(f'the Job template {path} has no container, or its first has no name')
    if pod.get('automountServiceAccountToken') is not False:
        raise SystemExit(
            f"the Job template {path} doesn't set automountServiceAccountToken: false in its pod's spec (k8s D8)"
        )
    return job


@dataclass(frozen=True)
class _Seen:
    """What a launch takes from one listing of its Job (R14, R15)."""

    finished: bool
    pod: str | None  # its newest pod's name
    running: bool  # the worker container
    terminated: bool  # the worker container, with an exit code
    exit_code: int | None
    failed: str  # the reason of its condition Failed (or, before it, FailureTarget): DeadlineExceeded, D8's backstop


@dataclass(frozen=True)
class _Listing:
    number: int  # listings are numbered as they begin
    jobs: dict[str, _Seen]


class K8sCli:
    def __init__(
        self,
        template_path: str,
        *,
        deadline_s: float,
        namespace: str | None = None,
        namespace_file: str = NAMESPACE_FILE,
        pod_name: str | None = None,
        timeout_s: float = KUBECTL_TIMEOUT_S,
        log_rest_s: float = LOG_REST_S,
    ) -> None:
        self.template_path = template_path
        self.deadline_s = deadline_s
        self.namespace = namespace or None
        self.namespace_file = namespace_file
        self.pod_name = pod_name or socket.gethostname()
        self.timeout_s = timeout_s
        self.log_rest_s = log_rest_s
        self.template: dict[str, Any] | None = None
        self.container = ''  # the worker container: the template's first (k8s R4's has one)
        self.image: str | None = None
        self._began = 0
        self._listing = _Listing(0, {})
        self._listed = asyncio.Condition()
        self._launching: set[str] = set()
        self._stopped: set[str] = set()  # the Jobs its `stop` deleted, for a launch's reason (R14)

    async def start(self) -> None:
        """R12, R13: the template read once and checked, the namespace, the starter pod's own image. Any failure fails
        the start (`SystemExit`, a non-zero exit). A change to the template takes effect at the starter's restart."""
        self.template = load_template(self.template_path)
        self.container = str(self.template['spec']['template']['spec']['containers'][0]['name'])
        if self.namespace is None:
            self.namespace = self._read_namespace()
        self.image = await self._own_image()
        log.info('k8s: Jobs in %s from %s, running %s', self.namespace, self.template_path, self.image)

    def _read_namespace(self) -> str:
        """R12: without FACTORY_K8S_NAMESPACE, the pod's own, from its ServiceAccount."""
        try:
            namespace = Path(self.namespace_file).read_text().strip()
        except OSError as e:
            raise SystemExit(f'no FACTORY_K8S_NAMESPACE, and {self.namespace_file}: {e.strerror or e}') from None
        if not namespace:
            raise SystemExit(f'no FACTORY_K8S_NAMESPACE, and {self.namespace_file} is empty')
        return namespace

    async def _own_image(self) -> str:
        """R13: the starter pod's image, which every Job it creates runs (k8s D10)."""
        try:
            pod = json.loads(await self._kubectl('get', 'pod', self.pod_name, '-o', 'json'))
        except (OSError, RuntimeError, ValueError) as e:
            raise SystemExit(f"the starter's own image: {e}") from None
        containers = _dig(pod, 'spec', 'containers')
        image = _dig(containers[0], 'image') if isinstance(containers, list) and containers else None
        if not isinstance(image, str) or not image:
            raise SystemExit(f"the starter's own pod {self.pod_name} names no image")
        return image

    async def _kubectl(self, *args: str, stdin: bytes | None = None) -> str:
        """R12: in the namespace, with the pod's in-cluster configuration (no context, no kubeconfig), within
        `KUBECTL_TIMEOUT_S`; a call that fails or times out raises."""
        assert self.namespace is not None
        code, out, err = await exec_cli('kubectl', '-n', self.namespace, *args, timeout_s=self.timeout_s, stdin=stdin)
        if code != 0:
            raise RuntimeError(f'`kubectl {" ".join(args)}` exited {code}: {err.strip()}')
        return out

    def job(self, name: str) -> dict[str, Any]:
        """R14: the template named as R4 names a container, both labels on it and on its pod (the template's others
        kept), R13's image, and the deadline plus 5 minutes as k8s's backstop (D8)."""
        if self.template is None or self.image is None:
            raise RuntimeError('the k8s backend has not started')
        job = copy.deepcopy(self.template)
        metadata = job.get('metadata') or {}
        metadata.pop('generateName', None)
        metadata['name'] = name
        metadata['labels'] = {**(metadata.get('labels') or {}), **LABELS}
        job['metadata'] = metadata
        pod = job['spec']['template']
        pod_metadata = pod.get('metadata') or {}
        pod_metadata['labels'] = {**(pod_metadata.get('labels') or {}), **LABELS}
        pod['metadata'] = pod_metadata
        pod['spec']['containers'][0]['image'] = self.image
        job['spec']['activeDeadlineSeconds'] = math.ceil(self.deadline_s) + BACKSTOP_S
        return job

    async def workers(self) -> list[Worker]:
        """R15: what one poll lists, with two calls, the Jobs and their pods; kept for the launches, which it wakes
        (R14). A listing that fails raises and wakes nothing: the launches wait for the next."""
        self._began += 1
        number = self._began
        selector = f'{NAME_LABEL}={SERVICE}'
        jobs = _items(await self._kubectl('get', 'jobs', '-l', selector, '-o', 'json'), 'jobs')
        pods = _items(await self._kubectl('get', 'pods', '-l', selector, '-o', 'json'), 'pods')
        newest: dict[str, dict[str, Any]] = {}
        for pod in pods:  # a Job's pod, by the label k8s gives it; the newest when there are more
            job_name = _dig(pod, 'metadata', 'labels', JOB_NAME_LABEL)
            current = newest.get(job_name) if isinstance(job_name, str) else None
            if isinstance(job_name, str) and (current is None or self._created(pod) >= self._created(current)):
                newest[job_name] = pod
        workers = []
        seen = {}
        for job in jobs:
            worker, seen_job = self._read(job, newest)
            workers.append(worker)
            seen[worker.name] = seen_job
        self._stopped &= set(seen) | self._launching
        async with self._listed:
            if number > self._listing.number:
                self._listing = _Listing(number, seen)
            self._listed.notify_all()
        return workers

    @staticmethod
    def _created(item: dict[str, Any]) -> str:
        return str(_dig(item, 'metadata', 'creationTimestamp') or '')

    def _read(self, job: dict[str, Any], newest: dict[str, dict[str, Any]]) -> tuple[Worker, _Seen]:
        """R15: a Job's worker. A Job that hasn't finished is running, its pod pending included, and so is one being
        deleted, until it is gone."""
        name = _dig(job, 'metadata', 'name')
        if not isinstance(name, str) or not name:
            raise RuntimeError('`kubectl get jobs` listed a Job without a name')
        created = _time(_dig(job, 'metadata', 'creationTimestamp'))
        if created is None:
            raise RuntimeError(f'the Job {name} has no creation time')
        conditions = [
            condition
            for condition in _dig(job, 'status', 'conditions') or []
            if isinstance(condition, dict) and condition.get('status') == 'True'
        ]
        finished = any(condition.get('type') in ('Complete', 'Failed') for condition in conditions)
        failed = next(
            (
                str(condition.get('reason') or '')
                for kind in ('Failed', 'FailureTarget')
                for condition in conditions
                if condition.get('type') == kind
            ),
            '',
        )
        pod = newest.get(name)
        state = self._state(pod)
        terminated = _dig(state, 'terminated')
        code = _dig(terminated, 'exitCode')
        exit_code = code if isinstance(code, int) and not isinstance(code, bool) else None
        started = _time(_dig(state, 'running', 'startedAt')) or _time(_dig(terminated, 'startedAt'))
        worker = Worker(
            name=name,
            created=created,
            started=started,
            finished=finished,
            exit_code=exit_code,
            reason='' if started is not None else self._reason(pod, state),
        )
        pod_name = _dig(pod, 'metadata', 'name')
        return worker, _Seen(
            finished=finished,
            pod=pod_name if isinstance(pod_name, str) else None,
            running=isinstance(_dig(state, 'running'), dict),
            terminated=exit_code is not None,
            exit_code=exit_code,
            failed=failed,
        )

    def _state(self, pod: dict[str, Any] | None) -> dict[str, Any]:
        """The worker container's state in its pod, found by its name; empty while the pod has none."""
        for status in _dig(pod, 'status', 'containerStatuses') or []:
            if isinstance(status, dict) and status.get('name') == self.container:
                state = status.get('state')
                return state if isinstance(state, dict) else {}
        return {}

    @staticmethod
    def _reason(pod: dict[str, Any] | None, state: dict[str, Any]) -> str:
        """R17's reason for a worker without a start: its container's waiting reason (ErrImagePull, ImagePullBackOff);
        for a pod not yet scheduled, its PodScheduled condition's (Unschedulable); "no pod" for a Job without one."""
        if pod is None:
            return 'no pod'
        waiting = _dig(state, 'waiting', 'reason')
        if isinstance(waiting, str) and waiting:
            return waiting
        for condition in _dig(pod, 'status', 'conditions') or []:
            if isinstance(condition, dict) and condition.get('type') == 'PodScheduled':
                if condition.get('status') != 'True':
                    return str(condition.get('reason') or 'not scheduled')
        return ''

    async def _next(self, after: int) -> _Listing:
        async with self._listed:
            await self._listed.wait_for(lambda: self._listing.number > after)
            return self._listing

    async def launch(self, name: str, on_line: Callable[[str], None]) -> LaunchEnd:
        """R14: the Job created, then its worker's state from each poll's listing, with no reads of its own but the
        log. It ends with the exit code the listing gives once the container terminated, its log read to its end; or
        without one when the Job, or the pod it had seen, is gone first, or when the Job finished without its
        container's exit code (a pod the kubelet rejected or evicted before the container started): a finished Job is
        no longer running (R15), and the shared loop removes it once its launch has ended (R8, D5). A failed create
        raises; one that timed out may still have made the Job, which the listing then shows as a worker taken over
        (R8)."""
        body = json.dumps(self.job(name)).encode()
        self._launching.add(name)
        follow = _Log(self, name, on_line)
        try:
            await self._kubectl('create', '-f', '-', stdin=body)
            after = self._began  # a listing that began before the Job was made may not show it
            pod: str | None = None
            failed = ''
            while True:
                listing = await self._next(after)
                after = listing.number
                seen = listing.jobs.get(name)
                if seen is not None and seen.failed:
                    failed = seen.failed
                if seen is None or (pod is not None and seen.pod != pod) or (seen.finished and seen.pod is None):
                    return LaunchEnd(None, self._why_ended(name, failed, GONE))
                if seen.finished and not seen.terminated and not seen.running:  # its pod listed without the code
                    return LaunchEnd(None, self._why_ended(name, failed, NO_CODE))
                if seen.pod is not None:
                    pod = seen.pod
                if seen.terminated:
                    await follow.rest(self.log_rest_s)
                    return LaunchEnd(seen.exit_code)
                if seen.running:
                    follow.ensure()
        finally:
            await follow.close()
            self._launching.discard(name)
            self._stopped.discard(name)

    def _why_ended(self, name: str, failed: str, otherwise: str) -> str:
        """R14: the reason the starter knows: its own stop (R7, R17), or the reason k8s ended the Job for; else what
        the listing showed: the Job or its pod gone, or the Job finished with its pod listed without the code."""
        if name in self._stopped:
            return STOPPED
        if failed:
            return f'k8s ended the Job ({failed})'
        return otherwise

    async def stop(self, worker: Worker) -> None:
        """R16: k8s sends the worker SIGTERM and kills it after its pod's grace period; the Job stays, being deleted,
        until its pod is gone (R15)."""
        await self._kubectl('delete', 'job', worker.name, '--cascade=foreground', '--wait=false')
        self._stopped.add(worker.name)

    async def remove(self, worker: Worker) -> None:
        """R16, R8, D5: a finished Job."""
        await self._kubectl('delete', 'job', worker.name, '--wait=false')


class _Log:
    """R14: a launch's worker log, followed into the starter's log through `read_lines`. A stream that ends while the
    container runs is followed again from the time of the last line that carried one, and the lines already passed on,
    by their time and text, are dropped; a line without a time (the rest of a line above 1 MiB) is passed on as it
    comes. A stream that fails is logged and tried again at the next listing."""

    def __init__(self, cli: K8sCli, name: str, on_line: Callable[[str], None]) -> None:
        self.cli = cli
        self.name = name
        self.on_line = on_line
        self.passed: set[tuple[str, str]] = set()
        self.since: str | None = None
        self.task: asyncio.Task[None] | None = None

    def command(self) -> list[str]:
        """`--tail=-1`: with a selector kubectl gives only the last 10 lines (Christian, Nov 10 2026)."""
        assert self.cli.namespace is not None
        args = ['kubectl', '-n', self.cli.namespace, 'logs', '-f', '--timestamps', '--tail=-1']
        args += ['-l', f'{JOB_NAME_LABEL}={self.name}']
        if self.since is not None:
            args.append(f'--since-time={self.since}')
        return args

    def ensure(self) -> None:
        """A stream, unless one runs."""
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self._follow())

    async def _follow(self) -> None:
        try:
            proc = await asyncio.create_subprocess_exec(
                *self.command(),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=LINE_LIMIT,
            )
        except OSError as e:
            log.warning('%s: its log could not be followed: %r; tried again at the next poll', self.name, e)
            return
        assert proc.stdout is not None
        assert proc.stderr is not None
        errors = asyncio.create_task(proc.stderr.read())
        try:
            await read_lines(proc.stdout, self._line)
            code = await proc.wait()
            err = (await errors).decode(errors='replace').strip().splitlines()
        except asyncio.CancelledError:
            errors.cancel()
            await kill(proc)
            raise
        if code != 0:
            log.warning(
                '%s: following its log exited %d: %s; tried again at the next poll',
                self.name,
                code,
                err[-1] if err else 'nothing on stderr',
            )

    def _line(self, line: str) -> None:
        match = _STAMPED.fullmatch(line)
        if match is None:
            self.on_line(line)
            return
        stamp, text = match.group(1), match.group(2) or ''
        self.since = stamp
        if (stamp, text) in self.passed:
            return
        self.passed.add((stamp, text))
        self.on_line(text)

    async def rest(self, timeout_s: float) -> None:
        """R14: once the container terminated, the rest of its log until its stream ends, at most `timeout_s`, so that
        the last lines (a configuration check's reason before an exit with 3) reach the starter's log."""
        self.ensure()
        assert self.task is not None
        done, _ = await asyncio.wait({self.task}, timeout=timeout_s)
        if not done:
            log.warning('%s: its log did not end within %.0f s of its exit; the rest is dropped', self.name, timeout_s)

    async def close(self) -> None:
        if self.task is not None and not self.task.done():
            self.task.cancel()
            await asyncio.wait({self.task})
