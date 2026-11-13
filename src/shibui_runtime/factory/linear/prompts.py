"""A prompt, from its arrival to its outcome (docs/specs/linear.md R9 to R22, D3, D5, D6, D16, D19, D21, D24), and a
released prompt's check (R18b, D22).

`Prompts.handle` applies R11 to R21 in the spec's order, the first that fits deciding, but for R15, which adds a post
and goes on; it ends with the prompt's outcome written (R9). A stop is the `stop` signal or a typed `/stop` (`is_stop`,
R16, D21), the one test of a stop here and in the worker's round (R8). A reply to a `done` or `failed` task goes by the
issue's state, read from Linear now (R19, D24), and `/new` always starts a new task (R18c). It raises when the prompt
fails for now (R8): a call to Linear that fails for now (`LinearUnavailableError`), an API that took no effect
(`ApiUnavailableError`) or a read of a task that failed (`FailsForNowError`); the prompt then stays unhandled, and the
worker tries it again at the next tick.

`Prompts.release` is R18b's check of a handled prompt Linear delivered again as `prompted` (D22: its release of a held
prompt, which puts the session back to `pending`): with no `running` or `waiting` task in the session, no answer of
its own still owed (a prompt not yet handled, a task's end not yet posted) and the session `pending`, one `response`
closes it again, R16's text for a stop and R18a's ended text otherwise, keyed `released:<activity id>`. It says whether
the worker keeps the ID for the next tick or drops it, and raises R8's errors as `handle` does.

M5 (R48): the API's 401 (`ApiTokenError`) is an `ApiUnavailableError`, a call that took no effect, since the API answers
it before anything else (api R24): a reply's, an approval's or a task's clears R10's record and the prompt waits for the
next tick (a task's posts R21's notice once, by its key), never ending `refused` or `noted`; a stop's cancel answered
401 isn't answered, so its `sending` stays and the cancels go again. The worker logs it at ERROR.

A call to the API that sends something, a reply, an approval, a task or a stop's cancels, is recorded in the prompt's
`sending` before it goes out (R10, D16): `{"call": "reply" | "approval" | "task" | "cancel", ...}`, with the task's ID,
or the cancels' task IDs, and once the API refused, its answer (`{"status", "detail"}`). A prompt found with `sending`
and no outcome, after a crash or a failed write, never sends again, but for a stop's cancels: its answer's note, or
R10's note that it may not have gone through.

A prompt's own posts are keyed `<name>:<activity id>` (R25): `received`, R15's thought; `note`, the one note a prompt
gets; `which-repo`, R22's question; `api-down`, R21's notice; `refused`, R21's error, which ends a session's wait for
a repo and drops its request; `released`, R18b's `response`. A note's type follows the session's task, so that the
session's state does too (the spec's words). Logs name a prompt by its activity ID and never hold its text or a user's
ID (R1).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable
from collections.abc import Callable
from datetime import datetime
from typing import Any
from typing import Literal
from uuid import UUID

from shibui_runtime.factory.client.api import ApiClient
from shibui_runtime.factory.client.api import ApiError
from shibui_runtime.factory.client.api import ApiMayHaveLandedError
from shibui_runtime.factory.client.api import ApiUnavailableError
from shibui_runtime.factory.linear.client import LinearClient
from shibui_runtime.factory.linear.client import LinearGraphQLError
from shibui_runtime.factory.linear.client import LinearUnavailableError
from shibui_runtime.factory.linear.posts import Poster
from shibui_runtime.factory.linear.posts import end_key
from shibui_runtime.factory.linear.posts import prompt_key
from shibui_runtime.factory.linear.posts import question_key
from shibui_runtime.factory.linear.record import LinearLinkRow
from shibui_runtime.factory.linear.record import LinearPromptRow
from shibui_runtime.factory.linear.record import LinearRecord
from shibui_runtime.factory.linear.record import LinearSessionRow
from shibui_runtime.factory.linear.record import Outcome
from shibui_runtime.factory.linear.start import first_prompt
from shibui_runtime.factory.linear.start import follow_up_prompt
from shibui_runtime.factory.linear.start import new_task
from shibui_runtime.factory.linear.start import repo_from_labels
from shibui_runtime.factory.linear.timeline import ENDED
from shibui_runtime.factory.linear.timeline import UNFINISHED
from shibui_runtime.factory.linear.timeline import TaskView
from shibui_runtime.factory.linear.timeline import read_task
from shibui_runtime.factory.worker.repo import REPO_URLS

log = logging.getLogger(__name__)

# --- the texts ---

RECEIVED = 'Received, looking at {issue}.'  # R15
ISSUES_ONLY = 'The factory works on issues only.'  # R12
OWNER_ONLY = 'The factory takes work only from its owner.'  # R13
NOTHING_RUNNING = 'Nothing is running here.'  # R16
STOP_REASON = 'Stopped in Linear'  # R16
GOT_IT = 'Got it.'  # R18, R19
NOTHING_TO_APPROVE = 'There is nothing to approve here.'  # R18
BEFORE_QUESTION = "Written before the factory's latest question, so not passed on."  # R18a
BEFORE_END = "Written before the task's end reached you, so not passed on. Send it again if it still holds."  # R18a
JOB_RUNNING = "A job is running, I'll ask when it's done."  # R19, D5
ALREADY_RUNNING = 'Already running in {url}, task {task}. Nothing was started.'  # R20, D6
API_DOWN = "The factory's API doesn't answer. I'll keep trying."  # R21
WHICH_REPO = 'Which repo?'  # R22
MAY_NOT_HAVE_GONE_THROUGH = "This may not have gone through. Check, and send it again if it didn't."  # R10
REFUSED = 'The factory refused it: {detail}'  # R18, R19: the API's 4xx
TASK_REFUSED = 'The factory refused the task: {detail}'  # R21: the API's 4xx, an `error` activity
REQUEST_DROPPED = ' The request is dropped; send a new one.'  # R21: after TASK_REFUSED, when a wait for a repo ends
READ_FAILED = 'Linear answered with an error: {message}. Send it again to try once more.'  # R26: R19's, R22's, R23's
NEW_WITHOUT_REQUEST = 'Add the request after `/new`, as in `/new <request>`.'  # R18c

# --- the keys' names (R25) ---

RECEIVED_POST = 'received'
NOTE_POST = 'note'
WHICH_REPO_POST = 'which-repo'
API_DOWN_POST = 'api-down'
REFUSED_POST = 'refused'
RELEASED_POST = 'released'  # R18b

STOP = 'stop'  # R16, D12: the prompt's signal
PENDING = 'pending'  # R18b, O5: the status a released prompt leaves its session in
Release = Literal['keep', 'drop']  # R18b: whether the worker keeps a released ID for the next tick
# R18: an approval or a rejection, by the one rule for a button and for typing (D10, D19: `/go` counts as `/approve`)
_APPROVAL = re.compile(r'(/approve|/go|/reject)(?=\s|$)')
# R16, R18, D21: a typed stop, by the same rule; the Stop option's value (R28 item 4) is `/stop`
_STOP_TYPED = re.compile(r'/stop(?=\s|$)')
# R18, R18c: a new task, by the same rule
_NEW = re.compile(r'/new(?=\s|$)')
CLOSED = ('completed', 'canceled')  # R19, D24: the state types of a closed issue, whose reply starts a new task


def is_stop(prompt: LinearPromptRow) -> bool:
    """R16 (D12, D21): a stop is the `stop` signal, Linear's "Stop session", or a body that starts with `/stop`,
    followed by white space or the end, typed or put into the reply box by the Stop option. Anchored at the body's
    first character and case-sensitive, like an approval, with nothing stripped: `/stopped`, `stop` and ` /stop` are
    not stops. The one test of a stop, for the prompt's rules (R16 before R17) and the worker's round (R8)."""
    return prompt.signal == STOP or _STOP_TYPED.match(prompt.body) is not None


def note_type(session: LinearSessionRow | None, task: TaskView | None) -> str:
    """The spec's note: a persistent `thought` while the session's task runs; an `elicitation` while it waits, or the
    session waits for a repo, which keeps the session waiting for Christian; a `response` otherwise, which closes it."""
    if task is not None and task.state == 'running':
        return 'thought'
    if (task is not None and task.state == 'waiting') or (session is not None and session.waits_for_repo):
        return 'elicitation'
    return 'response'


def repo_options() -> dict[str, Any]:
    """R22: one option per name of REPO_URLS, sorted; a click puts the value into the reply box (R17)."""
    return {'options': [{'label': name, 'value': name} for name in sorted(REPO_URLS)]}


class Prompts:
    """R9 to R22 over the poster, the API's client, Linear's client and the record. `owner` is LINEAR_OWNER_ID's user
    (D3), `first_start` the adapter's first start (R11, D20)."""

    def __init__(
        self,
        *,
        poster: Poster,
        linear: LinearClient,
        api: ApiClient,
        record: LinearRecord,
        now: Callable[[], datetime],
        owner: str,
        first_start: datetime,
    ) -> None:
        self.poster = poster
        self.linear = linear
        self.api = api
        self.record = record
        self.now = now
        self.owner = owner
        self.first_start = first_start

    async def handle(self, prompt: LinearPromptRow) -> Outcome:
        """The prompt to its outcome (R9), which it returns; it raises when the prompt fails for now (R8)."""
        return await _Handling(self, prompt).run()

    async def release(self, activity_id: str) -> Release:
        """R18b (D22): the check of a prompt delivered again as `prompted`, which the worker runs once its round
        handled the prompts. A prompt not yet handled isn't handled here: the worker's rounds handle it as any other,
        and this only drops the ID. A `released:` key recorded already drops it too, with nothing read or posted. It
        raises when a read or the post fails for now (R8): the worker keeps the ID."""
        async with self.record.transaction() as tx:
            prompt = await tx.get_prompt(activity_id)
            if prompt is None or prompt.handled_at is None:
                return 'drop'
            if await tx.get_post(prompt_key(RELEASED_POST, prompt.id)) is not None:
                return 'drop'
        return await _Handling(self, prompt).release()


class _Handling:
    """One prompt's handling: its reads, kept for the prompt (the session, its links, the tasks' timelines)."""

    def __init__(self, prompts: Prompts, prompt: LinearPromptRow) -> None:
        self.p = prompts
        self.prompt = prompt
        self._session: LinearSessionRow | None = None
        self._session_read = False
        self._tasks: dict[UUID, TaskView] = {}

    # --- reads ---

    async def session(self) -> LinearSessionRow | None:
        if not self._session_read:
            async with self.p.record.transaction() as tx:
                self._session = await tx.get_session(self.prompt.session_id)
            self._session_read = True
        return self._session

    async def task(self, task_id: UUID) -> TaskView:
        """A linked task's timeline, read once per prompt; a failed read is R8's."""
        if task_id not in self._tasks:
            self._tasks[task_id] = await read_task(self.p.api, task_id)
        return self._tasks[task_id]

    async def session_tasks(self) -> list[TaskView]:
        """The session's tasks, oldest first by their link."""
        async with self.p.record.transaction() as tx:
            links = await tx.links_of_session(self.prompt.session_id)
        return [await self.task(link.task_id) for link in links]

    async def issue_tasks(self) -> list[tuple[LinearLinkRow, TaskView]]:
        """The issue's tasks, in whatever session, oldest first by their link (R20, R21, R23)."""
        async with self.p.record.transaction() as tx:
            links = await tx.links_of_issue(self.prompt.issue_id or '')
        return [(link, await self.task(link.task_id)) for link in links]

    async def session_task(self) -> TaskView | None:
        """The session's task: its newest that is `running` or `waiting`, or else its newest."""
        tasks = await self.session_tasks()
        unfinished = [t for t in tasks if t.state in UNFINISHED]
        return unfinished[-1] if unfinished else (tasks[-1] if tasks else None)

    # --- writes ---

    async def finish(self, outcome: Outcome, task_id: UUID | None = None) -> Outcome:
        """R9: the prompt is handled once its outcome is written."""
        async with self.p.record.transaction() as tx:
            await tx.finish_prompt(self.prompt.id, outcome, self.p.now(), task_id)
        log.info('prompt %s: %s', self.prompt.id, outcome)
        return outcome

    async def set_sending(self, sending: dict[str, Any]) -> None:
        """R10: what the prompt is about to send, written before it goes out."""
        async with self.p.record.transaction() as tx:
            await tx.set_sending(self.prompt.id, sending)

    async def stop_waiting(self) -> None:
        """R16, R20, R21: the session stops waiting for a repo."""
        session = await self.session()
        if session is not None and session.waits_for_repo:
            async with self.p.record.transaction() as tx:
                await tx.set_waiting(session.id, False, None)
            self._session = session.model_copy(update={'waits_for_repo': False, 'request': None})

    async def record_session(self, *, url: str | None) -> None:
        """R12, R13, R15: the session, recorded with its first prompt; nothing on a conflict."""
        prompt = self.prompt
        row = LinearSessionRow(
            id=prompt.session_id,
            issue_id=prompt.issue_id,
            issue_identifier=prompt.issue_identifier,
            url=url,
            creator_id=prompt.session_creator_id,
            recorded_at=self.p.now(),
        )
        async with self.p.record.transaction() as tx:
            await tx.insert_session(row)
        self._session_read = False

    # --- posts ---

    async def post(
        self,
        name: str,
        type: str,
        body: str,
        *,
        signal: str | None = None,
        signal_metadata: dict[str, Any] | None = None,
    ) -> None:
        """R25, R26: a prompt's own post, keyed `<name>:<activity id>`. R26's error is an answer of the moment:
        logged, not tried again, and the prompt goes on; R8's is raised."""
        key = prompt_key(name, self.prompt.id)
        try:
            await self.p.poster.activity(
                key, self.prompt.session_id, type, body, signal=signal, signal_metadata=signal_metadata
            )
        except LinearGraphQLError as e:
            log.warning('prompt %s: its post %s was dropped (R26): %s', self.prompt.id, name, e)

    async def note(self, text: str, outcome: Outcome) -> Outcome:
        """A note, its type following the session's task, and the prompt's outcome."""
        kind = note_type(await self.session(), await self.session_task())
        await self.post(NOTE_POST, kind, text)
        return await self.finish(outcome)

    # --- R11 to R22 ---

    async def run(self) -> Outcome:
        prompt = self.prompt
        if prompt.sending is not None:
            return await self.resume(prompt.sending)  # R10
        if prompt.created_at < self.p.first_start:  # R11, D20
            return await self.finish('ignored')
        if not prompt.issue_id:  # R12, D19
            await self.post(NOTE_POST, 'response', ISSUES_ONLY)
            await self.record_session(url=None)
            return await self.finish('noted')
        if prompt.session_creator_id != self.p.owner or prompt.user_id != self.p.owner:  # R13, D3
            await self.record_session(url=prompt.session_url)
            return await self.note(OWNER_ONLY, 'noted')
        if await self.session() is None:  # R15: before anything else, the API's calls included
            await self.post(RECEIVED_POST, 'thought', RECEIVED.format(issue=prompt.issue_identifier or prompt.issue_id))
            await self.record_session(url=prompt.session_url)
        if is_stop(prompt):
            return await self.stop()  # R16, D21: the signal or a typed `/stop`
        session = await self.session()
        if session is not None and session.waits_for_repo:
            return await self.repo_reply(session)  # R17
        approval = _APPROVAL.match(prompt.body)
        if approval is not None:
            return await self.approval(approval)  # R18
        new = _NEW.match(prompt.body)
        if new is not None:
            return await self.new(prompt.body[new.end() :].strip())  # R18c
        return await self.reply()  # R19

    async def stop(self) -> Outcome:
        """R16 (D12, D21), for the signal and a typed `/stop` alike, the rest of the body ignored: the session's
        running and waiting tasks cancelled at once; its older unhandled prompts end `ignored`; a session waiting for a
        repo stops waiting. With such a task `forwarded`, and the pass posts the end; with none a `response`, since a
        session in `stopping` waits for one."""
        live = [t for t in await self.session_tasks() if t.state in UNFINISHED]
        prompt = self.prompt
        async with self.p.record.transaction() as tx:
            for older in await tx.unhandled_prompts(prompt.session_id):
                if (older.created_at, older.id) >= (prompt.created_at, prompt.id):
                    continue
                call = (older.sending or {}).get('call')
                if older.sending is not None and call != 'cancel':
                    # R16: it may have started a task without a link, which `srt tasks` shows
                    log.warning('prompt %s ends ignored with a %s it may have sent (R16, R10)', older.id, call)
                await tx.finish_prompt(older.id, 'ignored', self.p.now())
        await self.stop_waiting()
        if not live:
            await self.post(NOTE_POST, 'response', NOTHING_RUNNING)
            return await self.finish('noted')
        sending = {'call': 'cancel', 'tasks': [str(t.id) for t in live]}
        await self.set_sending(sending)
        return await self.cancel(sending)

    async def cancel(self, sending: dict[str, Any]) -> Outcome:
        """R10, R16: the stop's cancels, sent again until they answer, after a timeout as after a crash; a 409 means
        the task is cancelled already. An API that doesn't answer leaves `sending`, and the next tick sends them
        again."""
        for task in sending.get('tasks', []):
            try:
                await self.p.api.cancel(UUID(task), STOP_REASON)
            except ApiError as e:
                if e.status != 409:
                    log.warning(
                        'prompt %s: the cancel of task %s was refused (%s), taken as answered',
                        self.prompt.id,
                        task,
                        e.status,
                    )
        return await self.finish('forwarded')

    async def repo_reply(self, session: LinearSessionRow) -> Outcome:
        """R17: a repo's name goes to R20 with the request R22 stored; anything else gets R22's question again."""
        name = self.prompt.body.strip()
        if name in REPO_URLS:
            return await self.gate(session.request or '', repo=name)
        await self.which_repo()
        return await self.finish('noted')

    async def which_repo(self) -> None:
        """R22's `elicitation`, with the repos as buttons."""
        await self.post(WHICH_REPO_POST, 'elicitation', WHICH_REPO, signal='select', signal_metadata=repo_options())

    async def approval(self, approval: re.Match[str]) -> Outcome:
        """R18: `POST /tasks/{id}/approvals` on the session's task, the rest of the body its text."""
        task = await self.session_task()
        if task is None:
            return await self.note(NOTHING_TO_APPROVE, 'noted')
        if (early := await self.too_early(task)) is not None:
            return early
        approved = approval.group(1) != '/reject'
        text = self.prompt.body[approval.end() :].strip()
        return await self.forward('approval', task, lambda: self.p.api.approve(task.id, approved, text))

    async def new(self, request: str) -> Outcome:
        """R18c: `/new <request>` goes to R20's gate, with no R18a check; without a request, a note. R20's refusal is
        the spec's note here, so that a session whose task runs or waits stays open."""
        if not request:
            return await self.note(NEW_WITHOUT_REQUEST, 'noted')
        return await self.gate(request, note=True)

    async def reply(self) -> Outcome:
        """R19, by the state of the session's task. A `done` or `failed` task (D24): R20's check of the issue's
        unfinished tasks first (D19), then the issue's state, read from Linear now; while the issue is open the reply
        goes to that task, as for a `waiting` one, and once it is closed R21 starts a new task, as after `cancelled`."""
        task = await self.session_task()
        if task is None:
            return await self.gate(self.prompt.body)
        if task.state == 'running':
            return await self.note(JOB_RUNNING, 'noted')  # D5
        if (early := await self.too_early(task)) is not None:
            return early
        if task.state in ('done', 'failed'):
            tasks = await self.issue_tasks()
            if (refused := await self.already_running(tasks)) is not None:
                return refused
            try:
                kind = await self.p.linear.issue_state_type(self.prompt.issue_id or '')
            except LinearGraphQLError as e:  # R26: a read the prompt needs
                return await self.note(READ_FAILED.format(message=e.message), 'refused')
            if kind in CLOSED:  # R20's check passed above: R21 starts the task
                return await self.start(self.prompt.body, None, [t for _, t in tasks])
        elif task.state == 'cancelled':  # D24: the API refuses a reply to a cancelled task
            return await self.gate(self.prompt.body)
        return await self.forward('reply', task, lambda: self.p.api.reply(task.id, self.prompt.body))

    async def too_early(self, task: TaskView) -> Outcome | None:
        """R18a (D19): a prompt older than what it would answer, the task's newest question or its end, gets a note;
        the link's `seen_seq` goes back to -1, so the next pass posts what is missing."""
        if task.state == 'waiting':
            question = task.newest_question()
            if question is None:
                return None
            key, text = question_key(question.id), BEFORE_QUESTION
        elif task.state in ENDED and task.ended_at is not None:
            key, text = end_key(task.id, task.ended_at), BEFORE_END
        else:
            return None
        async with self.p.record.transaction() as tx:
            seen = await tx.get_post(key)
        if seen is not None and seen.posted_at <= self.prompt.created_at:
            return None
        async with self.p.record.transaction() as tx:
            await tx.set_seen_seq(task.id, -1)
        log.info('prompt %s was written before %s reached the chat (R18a)', self.prompt.id, key)
        return await self.note(text, 'noted')

    async def release(self) -> Release:
        """R18b (D22): a handled prompt delivered again may be Linear's release of a prompt it held (O5), which puts
        the session back to `pending`. A session with a `running` or `waiting` task gets nothing. A session that still
        owes its own answer keeps the ID (`owes_answer`), so that this doesn't overtake it. Else the session's status
        is read, and only `pending` gets the one `response` that closes it again: R16's text for a stop (decision 13),
        R18a's ended text otherwise. Linear's error on the read drops the ID, logged; the post is a prompt's own (R26:
        logged, not tried again)."""
        prompt = self.prompt
        tasks = await self.session_tasks()
        if any(task.state in UNFINISHED for task in tasks):
            return 'drop'
        if await self.owes_answer(tasks):
            return 'keep'
        try:
            status = await self.p.linear.session_status(prompt.session_id)
        except LinearGraphQLError as e:
            log.warning('prompt %s: the status of its session could not be read (R18b, R26): %s', prompt.id, e)
            return 'drop'
        if status != PENDING:
            return 'drop'
        if await self.owes_answer(tasks):  # a prompt stored while the status was read
            return 'keep'
        await self.post(RELEASED_POST, 'response', NOTHING_RUNNING if is_stop(prompt) else BEFORE_END)
        log.info('prompt %s: delivered again to a pending session, which a response closes again (R18b)', prompt.id)
        return 'drop'

    async def owes_answer(self, tasks: list[TaskView]) -> bool:
        """R18b: whether the session still owes its own answer, which R18b's `response` must not overtake: a prompt of
        the session not yet handled, one the round held back (R8) or one stored while the check ran; or a task of the
        session that ended and whose end (R28 item 5) isn't posted yet, such as the end a stop's cancel leads to (R16),
        which a delivery Linear repeats can come before."""
        ends = [end_key(task.id, task.ended_at) for task in tasks if task.state in ENDED and task.ended_at is not None]
        async with self.p.record.transaction() as tx:
            if await tx.unhandled_prompts(self.prompt.session_id):
                return True
            for key in ends:
                if await tx.get_post(key) is None:
                    return True
        return False

    async def forward(self, call: str, task: TaskView, send: Callable[[], Awaitable[Any]]) -> Outcome:
        """R18, R19 with R10: `sending` first; a 202 `forwarded` and the ephemeral "Got it."; a 409 a note with the
        API's detail, `noted`, another 4xx the same, `refused`; a call that may have landed R10's note."""
        sending: dict[str, Any] = {'call': call, 'task': str(task.id)}
        await self.set_sending(sending)
        try:
            await send()
        except ApiMayHaveLandedError:
            log.warning('prompt %s: the %s to task %s may have gone through (R10)', self.prompt.id, call, task.id)
            return await self.note(MAY_NOT_HAVE_GONE_THROUGH, 'refused')
        except ApiUnavailableError:
            await self.clear_sending()
            raise
        except ApiError as e:
            sending['answer'] = {'status': e.status, 'detail': e.detail}
            await self.set_sending(sending)
            return await self.answered(sending)
        outcome = await self.finish('forwarded')
        await self.p.poster.ephemeral(self.prompt.session_id, 'thought', GOT_IT)
        return outcome

    async def clear_sending(self) -> None:
        """R10: a call that took no effect clears its record, and R8 tries again."""
        async with self.p.record.transaction() as tx:
            await tx.clear_sending(self.prompt.id)

    async def answered(self, sending: dict[str, Any]) -> Outcome:
        """R10: the note of the API's 4xx, from `sending`, so that a retry posts it without calling the API again.

        A task's (linear R21) is an `error` activity, and the prompt is `refused`. When the session waits for a repo
        (R22), the text adds that the request is dropped, and the wait ends and the request goes in the transaction
        that writes the outcome. The session is read here, so that a retry after a crash or a failed write between the
        post and the outcome (R10's `resume`) finds it still waiting and gives the same text; the post's key keeps it
        from doubling (R25)."""
        answer = sending['answer']
        detail = str(answer.get('detail', ''))
        if sending.get('call') == 'task':  # R21: an `error` activity
            session = await self.session()
            if session is None or not session.waits_for_repo:
                await self.post(REFUSED_POST, 'error', TASK_REFUSED.format(detail=detail))
                return await self.finish('refused')
            await self.post(REFUSED_POST, 'error', TASK_REFUSED.format(detail=detail) + REQUEST_DROPPED)
            return await self.drop_request(session)
        return await self.note(REFUSED.format(detail=detail), 'noted' if answer.get('status') == 409 else 'refused')

    async def drop_request(self, session: LinearSessionRow) -> Outcome:
        """R21: a refused start ends the session's wait for a repo and drops its request, in the transaction that
        writes the prompt's outcome, `refused`."""
        async with self.p.record.transaction() as tx:
            await tx.finish_prompt(self.prompt.id, 'refused', self.p.now())
            await tx.set_waiting(session.id, False, None)
        self._session = session.model_copy(update={'waits_for_repo': False, 'request': None})
        log.info('prompt %s: refused, and its session no longer waits for a repo (R21)', self.prompt.id)
        return 'refused'

    async def resume(self, sending: dict[str, Any]) -> Outcome:
        """R10: a prompt found with `sending` and no outcome, after a crash or a failed write."""
        if sending.get('call') == 'cancel':
            return await self.cancel(sending)
        if 'answer' in sending:
            return await self.answered(sending)
        log.warning('prompt %s: its %s may have gone through (R10)', self.prompt.id, sending.get('call'))
        return await self.note(MAY_NOT_HAVE_GONE_THROUGH, 'refused')

    async def gate(self, request: str, repo: str | None = None, *, note: bool = False) -> Outcome:
        """R20 (D3, D6, D19, D24): an unfinished task of the issue, in whatever session, starts nothing; otherwise R21
        starts the task. `note` is R18c's: the refusal as the spec's note."""
        tasks = await self.issue_tasks()
        if (refused := await self.already_running(tasks, note=note)) is not None:
            return refused
        return await self.start(request, repo, [task for _, task in tasks])

    async def already_running(
        self, tasks: list[tuple[LinearLinkRow, TaskView]], *, note: bool = False
    ) -> Outcome | None:
        """R20 (D19): with an unfinished task among the issue's `tasks`, in whatever session, "Already running",
        `noted`, and the session stops waiting for a repo; a `response`, or with `note` (R18c) the spec's note. None
        without one."""
        unfinished = [(link, task) for link, task in tasks if task.state in UNFINISHED]
        if not unfinished:
            return None
        link, task = unfinished[-1]
        async with self.p.record.transaction() as tx:
            other = await tx.get_session(link.session_id)
        url = (other.url if other is not None else None) or ''
        text = ALREADY_RUNNING.format(url=url, task=task.short)
        kind = note_type(await self.session(), await self.session_task()) if note else 'response'
        await self.post(NOTE_POST, kind, text)
        await self.stop_waiting()
        return await self.finish('noted')

    async def start(self, request: str, repo: str | None, tasks: list[TaskView]) -> Outcome:
        """R21 to R23: the repo, R17's, else the issue's newest task's (D24), else R22's; the issue read from Linear;
        `POST /tasks`; the link and the outcome in one transaction. A 4xx is `answered`'s, which ends a wait for a
        repo (R21); a call that may have landed (R10) leaves the wait and the request, so that a click on the repo
        sends the same request again (R17)."""
        prompt = self.prompt
        if repo is None and tasks:
            repo = tasks[-1].repo
        try:
            issue = await self.p.linear.issue(prompt.issue_id or '')
        except LinearGraphQLError as e:  # R26: a read the prompt needs
            return await self.note(READ_FAILED.format(message=e.message), 'refused')
        if repo is None:
            repo = repo_from_labels(issue.labels)
        if repo is None:  # R22: the session waits for a repo, with the request as it came
            await self.which_repo()
            async with self.p.record.transaction() as tx:
                await tx.set_waiting(prompt.session_id, True, request)
            return await self.finish('noted')
        text = follow_up_prompt(issue, request, tasks) if tasks else first_prompt(issue, request)
        sending: dict[str, Any] = {'call': 'task'}
        await self.set_sending(sending)
        try:
            task_id = await self.p.api.submit(new_task(repo, text, issue.identifier))
        except ApiMayHaveLandedError:
            log.warning('prompt %s: its task may have started, without a link (R10)', prompt.id)
            return await self.note(MAY_NOT_HAVE_GONE_THROUGH, 'refused')
        except ApiUnavailableError:
            await self.clear_sending()
            try:
                await self.post(API_DOWN_POST, 'thought', API_DOWN)
            except LinearUnavailableError as e:
                log.warning('prompt %s: the API-down notice failed for now: %s', prompt.id, e)
            raise
        except ApiError as e:
            sending['answer'] = {'status': e.status, 'detail': e.detail}
            await self.set_sending(sending)
            return await self.answered(sending)
        now = self.p.now()
        async with self.p.record.transaction() as tx:  # R21, R38: the link and the outcome commit together
            await tx.link_task(
                LinearLinkRow(
                    task_id=task_id, session_id=prompt.session_id, issue_id=prompt.issue_id or '', linked_at=now
                )
            )
            await tx.finish_prompt(prompt.id, 'started', now, task_id)
            session = await tx.get_session(prompt.session_id)
            if session is not None and session.waits_for_repo:
                await tx.set_waiting(prompt.session_id, False, None)
        log.info('prompt %s: started task %s in %s', prompt.id, task_id, repo)
        return 'started'
