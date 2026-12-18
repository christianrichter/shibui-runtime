"""The pass (docs/specs/linear.md R30 to R32, D15) and the running line (R34, D17): what the adapter posts about the
tasks it follows, from their timelines and the record, each tick.

**The pass** (R30): the links, oldest first; with any, `GET /tasks?limit=500`. A listed task is read (`GET
/tasks/{id}`) when its `status_seq` isn't its link's `seen_seq`, and so is a running one whose session's last activity
is unknown or 10 minutes old, for R34. A linked task the list leaves out is read while its link's `seen_seq` is -1 and
the record holds no post with its ID, since a task not yet recorded, or whose run was refused, is never listed (D31);
any other is ignored (D15). Its posts are R28's (`render.plan`), made in order through the worker's poster, which skips
what the record holds (R25); a `done` task's decisions are read for its end's summary only while that end isn't
recorded (R29). A timeline with `status_seq` 0, a task not yet recorded (api R29), gets only R34's running line: no
keyed post and no `seen_seq` (D31). The worker's checkpoint runs before every call to the API or Linear (R7), so that a
prompt doesn't wait for a long catch-up.

**A task the API answers 404** (D31, `timeline.TaskGoneError`): its run was refused or is gone. One `error` activity
with the API's `detail`, keyed `gone:<task>` and recorded with the task's ID, so once, also after a restart; R26's
error holds it for 5 minutes as any of R28's posts. The pass goes on with the next task, and `seen_seq` stays.

**Left for later** (R26, R31): a post the poster answers `held`, one Linear answers with R26's error (the poster holds
it), or one whose required key isn't recorded when the pass reaches it (`Activity.requires`). The task's later posts go
on. A post or a read that fails for now (R8) ends the pass. Either way the next pass reads the task again.

**`seen_seq`** (R30, R32): the timeline's `status_seq` becomes it at the turn's end, after the running line, only when
no post of the task was left for later, in one transaction, and only when the link's `seen_seq` is still the value
read before the timeline and no round of prompts ran meanwhile: such a round may have reset it to -1 (R18a), which
only a pass that reads the task again may undo, since a question that repeats moves no `status_seq`. A round counts
by the worker's own count of the rounds it ran, read after the turn's first checkpoint, whether a wake or anything
else ran it. Such a round, at any later checkpoint of the turn (before the decisions' read, before a post, before the
running line), lets nothing more go out and leaves `seen_seq`: at the checkpoint before the decisions' read or a post,
`_follow` returns at once; at the running line's checkpoint, the line is left out and the turn goes on to the
left-for-later log or to `_seen`, which writes nothing after a round. So the next pass reads the task again and builds
what is left from the timeline as it is then, never a question the round made stale.

**The running line** (R34): while the timeline says `running`, after the task's posts, an ephemeral `thought` saying
what the task does: the newest queued or running job (`<template> is queued`, `<template> is running, <n> min`, with
the attempt above 1) or `Deciding what comes next`. It goes out when what it shows changed, and when the session's
last activity is unknown or 10 minutes old. A pass that reads the task in another state forgets what its line showed,
so that a task that comes back gets the line at once. What it showed and the activity times are in memory, so the
first pass after a start reads every running linked task and posts the line again.

A database failure is raised to the loop (R8). Any other error in a task's turn is logged with its traceback, and the
pass goes on with the next task, that task's `seen_seq` unchanged. Logs name tasks and keys, never a text (R1).
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable
from collections.abc import Callable
from datetime import datetime
from datetime import timedelta
from uuid import UUID

from shibui_runtime.factory.api_client import ApiClient
from shibui_runtime.factory.api_models import JobView
from shibui_runtime.factory.api_models import TaskSummary
from shibui_runtime.factory.linear.client import LinearGraphQLError
from shibui_runtime.factory.linear.for_now import FOR_NOW
from shibui_runtime.factory.linear.for_now import log_for_now
from shibui_runtime.factory.linear.posts import Poster
from shibui_runtime.factory.linear.posts import PostOutcome
from shibui_runtime.factory.linear.posts import gone_key
from shibui_runtime.factory.linear.prompts import TASK_REFUSED
from shibui_runtime.factory.linear.record import LinearLinkRow
from shibui_runtime.factory.linear.record import LinearRecord
from shibui_runtime.factory.linear.render import Activity
from shibui_runtime.factory.linear.render import Comment
from shibui_runtime.factory.linear.render import ExternalUrl
from shibui_runtime.factory.linear.render import Move
from shibui_runtime.factory.linear.render import Post
from shibui_runtime.factory.linear.render import current_end_key
from shibui_runtime.factory.linear.render import done_summary
from shibui_runtime.factory.linear.render import plan
from shibui_runtime.factory.linear.timeline import TaskGoneError
from shibui_runtime.factory.linear.timeline import TaskView
from shibui_runtime.factory.linear.timeline import read_decisions
from shibui_runtime.factory.linear.timeline import read_task
from shibui_runtime.factory.linear.timeline import read_tasks
from shibui_runtime.factory.store import is_db_failure

log = logging.getLogger(__name__)

REPEAT = timedelta(minutes=10)  # R34, D17: the running line again after 10 minutes without an activity

# R34's texts
QUEUED = '{template} is queued'
RUNNING = '{template} is running, {minutes} min'
ATTEMPT = ', attempt {attempt}'
DECIDING = 'Deciding what comes next'
NO_TEMPLATE = 'a job'

Shown = tuple[str | None, str, int] | None  # what a running line showed: the job's template, state and attempt


def current_job(task: TaskView) -> JobView | None:
    """R34: the newest queued or running job."""
    active = [job for job in task.jobs if job.state in ('queued', 'running')]
    return active[-1] if active else None


def shown(job: JobView | None) -> Shown:
    return (job.template, job.state, job.attempt) if job is not None else None


def running_line(job: JobView | None, now: datetime) -> str:
    """R34's text for the task's current job, or `Deciding what comes next` with none."""
    if job is None:
        return DECIDING
    template = job.template or NO_TEMPLATE
    if job.state == 'running':
        started = job.started_at or now
        text = RUNNING.format(template=template, minutes=max(0, int((now - started).total_seconds() // 60)))
    else:
        text = QUEUED.format(template=template)
    return text + (ATTEMPT.format(attempt=job.attempt) if job.attempt > 1 else '')


class Follow:
    """The pass over the worker's poster, the API's client, the record, a clock, the worker's checkpoint, and the
    worker's count of the rounds it ran (R30: a task's turn knows one ran meanwhile)."""

    def __init__(
        self,
        *,
        poster: Poster,
        api: ApiClient,
        record: LinearRecord,
        now: Callable[[], datetime],
        checkpoint: Callable[[], Awaitable[None]],
        rounds: Callable[[], int],
    ) -> None:
        self.poster = poster
        self.api = api
        self.record = record
        self.now = now
        self._checkpoint = checkpoint
        self._rounds = rounds
        self._shown: dict[UUID, Shown] = {}  # R34: what each task's running line showed last (in memory only)

    async def checkpoint(self) -> None:
        """R7: before every call; the worker's checkpoint, a round when it was woken."""
        await self._checkpoint()

    async def run(self) -> None:
        """R30: one pass. A database failure is raised; a failure for now ends it (R8)."""
        async with self.record.transaction() as tx:
            links = await tx.links()
        if not links:
            return
        try:
            await self.checkpoint()
            listed = {task.id: task for task in await read_tasks(self.api)}
            for link in links:
                task = listed.get(link.task_id)
                if task is None:
                    if link.seen_seq == -1 and not await self._posted(link.task_id):  # D31
                        await self._turn(link)
                elif self._due(link, task):
                    await self._turn(link)
        except FOR_NOW as e:  # R8: what ends the pass, to be tried again at the next one; R48: a 401 at ERROR
            log_for_now(log, e, 'the pass ends here, again at the next tick: %s', e)

    def _due(self, link: LinearLinkRow, task: TaskSummary) -> bool:
        """R30: a changed `status_seq`; R34: a running task whose session's last activity is unknown or old."""
        if task.status_seq != link.seen_seq:
            return True
        if task.state != 'running':
            return False
        last = self.poster.last_activity(link.session_id)
        return last is None or self.now() - last >= REPEAT

    async def _turn(self, link: LinearLinkRow) -> None:
        """One task's turn; an error that isn't a database's or R8's is logged, and the pass goes on."""
        try:
            await self._follow(link.task_id)
        except FOR_NOW:
            raise
        except Exception as e:
            if is_db_failure(e):
                raise
            log.exception('the pass failed on task %s, again at the next tick', link.task_id)

    async def _follow(self, task_id: UUID) -> None:
        await self.checkpoint()
        rounds = self._rounds()
        async with self.record.transaction() as tx:
            link = await tx.get_link(task_id)
            session = await tx.get_session(link.session_id) if link is not None else None
        if link is None:
            return
        seen = link.seen_seq
        try:
            task = await read_task(self.api, task_id)
        except TaskGoneError as e:
            await self._gone(link, e.detail, rounds)
            return
        if task.state != 'running':  # R34: forgotten before the posts, so that one left for later can't keep it
            self._shown.pop(task.id, None)
        if task.status_seq == 0:  # D31: not yet recorded, so nothing keyed and no seen_seq
            if task.state == 'running':
                await self._running_line(task, link.session_id, rounds)
            return
        end = current_end_key(task)
        end_recorded = end is not None and await self._recorded(end)
        summary = None
        if task.state == 'done' and end is not None and not end_recorded:
            await self.checkpoint()
            if self._round_ran(task_id, rounds):
                return
            summary = done_summary(await read_decisions(self.api, task_id))
        posts = plan(
            task,
            session_url=(session.url if session is not None else None) or '',
            summary=summary,
            recorded=lambda key: key == end and end_recorded,
        )
        left = []
        for post in posts:
            if isinstance(post, Activity) and post.requires is not None and not await self._recorded(post.requires):
                left.append(post.key)
                continue
            await self.checkpoint()
            if self._round_ran(task_id, rounds):
                return
            try:
                outcome = await self._send(post, link, task)
            except LinearGraphQLError:  # R26: the poster logged it and holds the key; the later posts go on
                left.append(post.key)
                continue
            if outcome == 'held':
                left.append(post.key)
        if task.state == 'running':
            await self._running_line(task, link.session_id, rounds)
        if left:
            log.info('task %s: %d post(s) left for later, seen_seq stays at %d', task_id, len(left), seen)
        else:
            await self._seen(task, seen, rounds)

    async def _recorded(self, key: str) -> bool:
        async with self.record.transaction() as tx:
            return await tx.get_post(key) is not None

    async def _posted(self, task_id: UUID) -> bool:
        """D31: whether the record holds any post with the task's ID."""
        async with self.record.transaction() as tx:
            return await tx.task_posted(task_id)

    async def _gone(self, link: LinearLinkRow, detail: str, rounds: int) -> None:
        """D31: the API's own 404 for a linked task, its run refused or gone: one `error` activity with its detail,
        keyed `gone:<task>`, with the task's ID; R26's error is held (the poster logged it), and the pass goes on;
        `seen_seq` stays."""
        await self.checkpoint()
        if self._round_ran(link.task_id, rounds):
            return
        text = TASK_REFUSED.format(detail=detail)
        key = gone_key(link.task_id)
        try:
            outcome = await self.poster.activity(key, link.session_id, 'error', text, task_id=link.task_id)
        except LinearGraphQLError:
            return
        if outcome == 'posted':
            log.info('task %s: the API answers 404, its run refused or gone; posted %s (D31)', link.task_id, key)

    async def _send(self, post: Post, link: LinearLinkRow, task: TaskView) -> PostOutcome:
        session, poster = link.session_id, self.poster
        if isinstance(post, Move):
            return await poster.move(post.key, session, link.issue_id, task_id=task.id, in_review=post.in_review)
        if isinstance(post, Comment):
            return await poster.comment(post.key, session, link.issue_id, post.body, task_id=task.id, tail=post.tail)
        if isinstance(post, ExternalUrl):
            return await poster.external_url(post.key, session, post.label, post.url, task_id=task.id)
        return await poster.activity(
            post.key,
            session,
            post.type,
            post.body,
            task_id=task.id,
            signal=post.signal,
            signal_metadata=post.signal_metadata,
        )

    async def _seen(self, task: TaskView, seen: int, rounds: int) -> None:
        """R30, R32: the timeline's `status_seq` becomes `seen_seq`, unless a round ran meanwhile or the link changed:
        then R18a's reset stays, and the next pass reads the task again."""
        if task.status_seq == seen:
            return
        if self._round_ran(task.id, rounds):
            return
        async with self.record.transaction() as tx:
            current = await tx.get_link(task.id)
            if current is None or current.seen_seq != seen:
                return
            await tx.set_seen_seq(task.id, task.status_seq)

    def _round_ran(self, task_id: UUID, rounds: int) -> bool:
        """R30: whether a round of prompts ran since the turn's first checkpoint, logged when one did."""
        if self._rounds() == rounds:
            return False
        log.info('task %s: a round of prompts ran during its turn, so the next pass reads it again', task_id)
        return True

    async def _running_line(self, task: TaskView, session_id: str, rounds: int) -> None:
        """R34: the running line, when what it shows changed or the session's last activity is unknown or old; not
        when a round ran at its checkpoint (R30)."""
        job = current_job(task)
        now = self.now()
        last = self.poster.last_activity(session_id)
        stale = last is None or now - last >= REPEAT
        if not stale and task.id in self._shown and self._shown[task.id] == shown(job):
            return
        await self.checkpoint()
        if self._round_ran(task.id, rounds):
            return
        if await self.poster.ephemeral(session_id, 'thought', running_line(job, now)):
            self._shown[task.id] = shown(job)
