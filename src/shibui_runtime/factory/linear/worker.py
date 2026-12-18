"""The Linear adapter's one worker (docs/specs/linear.md R7 to R10, D18): one loop, one thing at a time, so that a
prompt and a pass never race for a session.

- **A round** handles the prompts not yet handled, oldest first by `(created_at, id)` (R7). It runs when the webhook
  or the sweep wakes the worker, and on each tick.
- **The released prompts** (R18b, D22): the webhook hands over the activity's ID of a repeated `prompted` delivery
  (`released`), which wakes the worker; at the end of each round, after the prompts, each ID is checked
  (`Prompts.release`), and kept for the next tick or dropped. The IDs are in memory only.
- **Holding back** (R8): a prompt that fails for now holds back its session's later prompts for the rest of the round,
  and no other session's; a stop, the signal or a typed `/stop` (`is_stop`, D21), is never held back. It isn't tried
  again before the next tick, a time in memory, so that a wake for another session doesn't repeat it.
- **The tick**, every FACTORY_LINEAR_POLL_S seconds: a round, then the pass (`follow`, R30 to R34, `follow.py`), over
  the worker's one poster, so that R26's hold and the sessions' activity times are the prompts' and the pass's alike.
  **The sweep** (R35) at start and every FACTORY_LINEAR_SWEEP_S seconds.
- **The checkpoint**: the pass and the sweep call it between any two calls; it runs a round when the worker was woken,
  so that a long catch-up doesn't hold back a first activity (R7).
- **The count**: `rounds` counts every round the worker ran, however it came, so that the pass can tell that a round
  ran during a task's turn and may have reset its `seen_seq` (R18a, R30).
- **Failures**: a database failure (the store's `is_db_failure`, orchestrator D9) is logged, the loop waits 5 seconds
  and goes on; any other exception while handling a prompt is logged with its traceback, and the prompt counts as
  failed for now, so that a bug can't stop the loop. M5 (R48): the API's 401 fails for now like a 5xx, and its line
  is an ERROR that names FACTORY_API_TOKEN (`log_for_now`); D31: a prompt that waits for the message before it
  (`WaitingError`) fails for now too, at INFO, and isn't counted; R8's other failures are warnings.
- **A prompt that keeps failing** (R8, D26): the worker counts, per prompt and in memory since the start, how often its
  handling raised a bug's exception, anything but R8's and a database failure, which neither count nor reset the
  count. On the third (`BUG_TRIES`) it doesn't try a fourth time: the prompt is set aside (`Prompts.set_aside`), its
  `error` activity posted and its outcome `refused`, so that its session's later prompts are handled. A post that
  fails for now is tried again at the next tick, still with no fourth handling, and so is setting it aside when that
  raises a bug's exception, logged with its traceback, so that a bug there can't stop the round either.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable
from collections.abc import Callable
from datetime import UTC
from datetime import datetime

from shibui_runtime.factory.api_client import ApiClient
from shibui_runtime.factory.linear.client import LinearClient
from shibui_runtime.factory.linear.client import LinearGraphQLError
from shibui_runtime.factory.linear.follow import Follow
from shibui_runtime.factory.linear.for_now import FOR_NOW
from shibui_runtime.factory.linear.for_now import log_for_now
from shibui_runtime.factory.linear.posts import Poster
from shibui_runtime.factory.linear.prompts import Prompts
from shibui_runtime.factory.linear.prompts import is_stop
from shibui_runtime.factory.linear.record import LinearPromptRow
from shibui_runtime.factory.linear.record import LinearRecord
from shibui_runtime.factory.linear.sweep import Sweep
from shibui_runtime.factory.store import is_db_failure

log = logging.getLogger(__name__)

POLL_S = 5.0  # R1: FACTORY_LINEAR_POLL_S
SWEEP_S = 60.0  # R1, D5: FACTORY_LINEAR_SWEEP_S
DB_RETRY_S = 5.0  # R8, orchestrator D9
BUG_TRIES = 3  # R8, D26: a prompt whose handling raised a bug's exception this often is set aside


def utcnow() -> datetime:
    return datetime.now(UTC)


class Worker:
    """Built from Linear's client, the API's client, the record, the owner (LINEAR_OWNER_ID), a clock and the
    intervals."""

    def __init__(
        self,
        *,
        linear: LinearClient,
        api: ApiClient,
        record: LinearRecord,
        owner: str,
        now: Callable[[], datetime] = utcnow,
        poll_s: float = POLL_S,
        sweep_s: float = SWEEP_S,
        db_retry_s: float = DB_RETRY_S,
    ) -> None:
        self.linear = linear
        self.api = api
        self.record = record
        self.owner = owner
        self.now = now
        self.poll_s = poll_s
        self.sweep_s = sweep_s
        self.db_retry_s = db_retry_s
        self.rounds = 0  # the rounds run since the start, a failed one too (R30: a task's turn knows one ran meanwhile)
        self.poster = Poster(linear, record, now)
        self.sweep = Sweep(linear, record, now, self.wake)
        self.following = Follow(
            poster=self.poster, api=api, record=record, now=now, checkpoint=self.checkpoint, rounds=lambda: self.rounds
        )
        self._woken = asyncio.Event()
        self._failed: set[str] = set()  # prompts that failed since the last tick (R8, in memory)
        self._bugs: dict[str, int] = {}  # D26: per prompt, how often its handling raised a bug's exception
        # R18b, D22: the activities a repeated `prompted` delivery handed over, in arrival order, in memory only; and
        # those kept for the next tick (a failure for now, an answer the session still owes, a bug)
        self._released: dict[str, None] = {}
        self._released_later: set[str] = set()
        self._prompts: Prompts | None = None

    @property
    def prompts(self) -> Prompts:
        if self._prompts is None:
            raise RuntimeError('the worker has not started')
        return self._prompts

    async def start(self) -> datetime:
        """R37: the first start and `sweep_from` set to now when no record of a first start exists; the first start,
        which R11 judges prompts by."""
        async with self.record.transaction() as tx:
            state = await tx.start(self.now())
        self._prompts = Prompts(
            poster=self.poster,
            linear=self.linear,
            api=self.api,
            record=self.record,
            now=self.now,
            owner=self.owner,
            first_start=state.first_start,
        )
        log.info('the first start was %s; the sweep reads from %s', state.first_start, state.sweep_from)
        return state.first_start

    def wake(self) -> None:
        """R6: a prompt was stored; the worker handles it in its next round."""
        self._woken.set()

    def released(self, activity_id: str) -> None:
        """R6, R18b (D22): a `prompted` delivery of a prompt stored already, which may be Linear's release of a prompt
        it held; the worker checks it in its next round. Kept in memory only: after a restart the session stays
        `pending`."""
        self._released[activity_id] = None
        self._woken.set()

    @property
    def woken(self) -> bool:
        return self._woken.is_set()

    async def round(self) -> None:
        """R7, R8: the prompts not yet handled, oldest first, then R18b's check of the released prompts; a database
        failure is raised (the loop waits). Counted in `rounds` before anything else, so that a round that fails
        partway counts too (R30)."""
        self.rounds += 1
        self._woken.clear()
        async with self.record.transaction() as tx:
            prompts = await tx.unhandled_prompts()
        held: set[str] = set()  # the sessions held back for the rest of the round
        for prompt in prompts:
            stop = is_stop(prompt)  # R8, D21: the signal or a typed `/stop`, never held back
            if prompt.id in self._failed or (prompt.session_id in held and not stop):
                held.add(prompt.session_id)
                continue
            if not await self._handle(prompt):
                self._failed.add(prompt.id)
                held.add(prompt.session_id)
        await self._release()

    async def _release(self) -> None:
        """R18b (D22): each released ID not kept for the next tick, once the round's prompts were handled. Kept, and
        tried again at the next tick (not on a wake, as R8 retries a prompt): a read or the post that failed for now,
        a session that still owes its own answer (a prompt the round held back or didn't reach, an end not yet
        posted), and a bug's exception, logged with its traceback. Dropped otherwise."""
        for activity_id in list(self._released):
            if activity_id in self._released_later:
                continue
            try:
                kept = await self.prompts.release(activity_id) == 'keep'
            except FOR_NOW as e:
                log_for_now(log, e, 'released prompt %s fails for now, again at the next tick: %s', activity_id, e)
                kept = True
            except Exception as e:
                if is_db_failure(e):
                    raise
                log.exception('the check of released prompt %s failed, again at the next tick', activity_id)
                kept = True
            if kept:
                self._released_later.add(activity_id)
            else:
                self._released.pop(activity_id, None)

    async def _handle(self, prompt: LinearPromptRow) -> bool:
        """Whether the prompt was handled, or set aside (D26); False when it failed for now. R8's errors (`FOR_NOW`) are
        logged without a traceback, the API's 401 at ERROR (R48); a database failure is raised; any other error is a
        bug's, logged with one. A bug while handling counts, and the third sets the prompt aside at once instead of a
        fourth try; a bug while setting it aside leaves it for the next tick."""
        aside = self._bugs.get(prompt.id, 0) >= BUG_TRIES
        try:
            await (self.prompts.set_aside(prompt) if aside else self.prompts.handle(prompt))
            return True
        except FOR_NOW as e:
            what = 'its post that sets it aside' if aside else 'its handling'
            log_for_now(log, e, 'prompt %s: %s fails for now, again at the next tick: %s', prompt.id, what, e)
            return False
        except Exception as e:
            if is_db_failure(e):
                raise
            if aside:
                log.exception('prompt %s: setting it aside failed, again at the next tick', prompt.id)
                return False
            self._bugs[prompt.id] = bugs = self._bugs.get(prompt.id, 0) + 1
            log.exception('prompt %s failed (%d of %d tries)', prompt.id, bugs, BUG_TRIES)
            if bugs < BUG_TRIES:
                return False
        return await self._handle(prompt)  # D26: the third bug sets the prompt aside at once

    async def checkpoint(self) -> None:
        """R7: between any two calls of the pass and the sweep, a round when the worker was woken."""
        if self._woken.is_set():
            await self.round()

    async def tick(self) -> None:
        """Every FACTORY_LINEAR_POLL_S seconds: a round, in which the prompts that failed are tried again (R8), and the
        released IDs kept (R18b), then the pass (R30)."""
        self._failed.clear()
        self._released_later.clear()
        await self.round()
        await self.following.run()

    async def sweep_once(self) -> None:
        """R35: a sweep; the prompts it stored wake the worker."""
        await self.sweep.run(self.checkpoint)

    async def guarded(self, step: Callable[[], Awaitable[None]], what: str) -> None:
        """R8: a database failure waits `db_retry_s`, as the orchestrator's D9 has it; any other error is logged. The
        loop goes on either way."""
        try:
            await step()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            if is_db_failure(e):
                log.error('%s: a database failure, the loop goes on in %.0f s: %r', what, self.db_retry_s, e)
                await asyncio.sleep(self.db_retry_s)
            elif isinstance(e, (*FOR_NOW, LinearGraphQLError)):  # R8; R26 for the sweep's reads (R36: it fails)
                log_for_now(log, e, '%s fails for now: %s', what, e)
            else:
                log.exception('%s failed', what)

    async def run(self) -> None:
        """R7: the sweep at start and on its timer, a tick every poll, a round on each wake; until cancelled."""
        loop = asyncio.get_running_loop()
        next_sweep = loop.time()
        next_tick = loop.time() + self.poll_s
        while True:
            now = loop.time()
            if now >= next_sweep:
                await self.guarded(self.sweep_once, 'the sweep')
                next_sweep = loop.time() + self.sweep_s
            elif now >= next_tick:
                await self.guarded(self.tick, 'the tick')
                next_tick = loop.time() + self.poll_s
            elif self._woken.is_set():
                await self.guarded(self.round, 'a round')
            else:
                try:
                    await asyncio.wait_for(self._woken.wait(), min(next_sweep, next_tick) - now)
                except TimeoutError:
                    pass
