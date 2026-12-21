"""A prompt, from its arrival to its outcome (docs/specs/linear.md R9 to R22a, D3, D5, D6, D16, D19, D21, D24, D27,
D32), and a released prompt's check (R18b, D22).

`Prompts.handle` applies R11 to R21 in the spec's order, the first that fits deciding, but for R15, which adds a post
and goes on; it ends with the prompt's outcome written (R9). A stop is the `stop` signal or a typed `/stop` (`is_stop`,
R16, D21), the one test of a stop here and in the worker's round (R8). A reply to a `done` or `failed` task goes by the
issue's state, read from Linear now (R19, D24), and `/new` always starts a new task (R18c). It raises when the prompt
fails for now (R8): a call to Linear that fails for now (`LinearUnavailableError`), a call to the API that doesn't
answer, whose answer was lost or that answered 5xx (`ApiUnavailableError`), a read of a task or (M12, R49) of the
repos' names that failed (`FailsForNowError`), or a wait (`WaitingError`, below); the prompt then stays unhandled, and
the worker tries it again at the next tick. When the API doesn't answer, answers 5xx or refuses the token, met directly
or as a read's cause (`for_now.api_away`), whatever the rule, the prompt first gets R21's notice, keyed
`api-down:<activity id>`, so once (R8, R21, D31).

M12 (R49, D33): the repos' names are `GET /repos`'s, read where R17 or R22 needs them, once per try and kept for that
try alone: R17 for the body it checks, R22 after the issue's labels and the playbook's; no `repos.toml` is read.

D31: a linked task whose read is the API's own 404 (`timeline.TaskGoneError`) has ended, its run refused or gone; the
rules leave it out of the session's and the issue's tasks, and post nothing about it (the pass does). A prompt waits
for the reply or approval before it (R10, D31): after the session's newest prompt that ended `forwarded` and isn't a
stop, an approval, a reply and `/new` with a request wait, once R10's check of their own write is done, until that
prompt's message is on a timeline of the session's tasks, or until 10 minutes (`WAIT_LIMIT`) after it was handled; a
stop waits only where it would post "Nothing is running here.". The wait is a `WaitingError`, R8's path with nothing
posted.

`Prompts.release` is R18b's check of a handled prompt Linear delivered again as `prompted` (D22: its release of a held
prompt, which puts the session back to `pending`): with no `running` or `waiting` task in the session, no answer of
its own still owed (a prompt not yet handled, a task's end not yet posted) and the session `pending`, one `response`
closes it again, R16's text for a stop and R18a's ended text otherwise, keyed `released:<activity id>`. It says whether
the worker keeps the ID for the next tick or drops it, and raises R8's errors as `handle` does.

M5 (R48): the API's 401 (`ApiTokenError`) is an `ApiUnavailableError`: the prompt waits for the next tick (posting
R21's notice once, by its key), never ending `refused` or `noted`, and a stop's cancel answered 401 goes again. The
worker logs it at ERROR.

A call to the API that sends something, a reply, an approval, a task or a stop's cancels, carries R10's ID (D25): the
`post_id` of the key `api-reply:<activity id>`, `api-approval:`, `api-task:`, or `api-cancel:<activity id>:<task id>`
for each of a stop's cancels, so that the API takes it once (api R25). The record keeps nothing of it before its
answer: a call whose outcome isn't known fails for now (R8), and the next try runs the prompt's rules again and sends
the same request with the same ID. A reply, an approval or a stop first looks for its own message, by that ID, on the
timelines of the session's tasks, so that one that landed isn't judged by the state it changed (R10, R16). A stop's
cancel answered 409 reads the task again: `cancelled` counts as stopped, any other state is a refusal; the API's own
404 means there is nothing to cancel, and any other 404 fails for now (R16, D31).

A prompt's own posts are keyed `<name>:<activity id>` (R25): `received`, R15's thought; `note`, the one note a prompt
gets; `options-again`, D27's Approve, Reject and Stop after a note that is an `elicitation`; `which-repo`, R22's
question; `api-down`, R21's notice; `refused`, R21's error, which ends a session's wait for a repo and drops its
request; `released`, R18b's `response`; `failed`, D26's `error` activity of a prompt set aside. A note's type follows
the session's task, so that the session's state does too (the spec's words); a note that is an `elicitation` is
followed by the options again once they were shown under the task's question (D27). Logs name a prompt by its
activity ID and never hold its text or a user's ID (R1).

`Prompts.set_aside` is R8's end of a prompt whose handling raised a bug's exception three times (D26, the worker
counts): its `error` activity, and the outcome `refused`, so that its session's later prompts are handled.

Inputs (docs/specs/inputs.md R18 to R22): a start and a reply download the uploads of their texts (inputs R19: for a
start the issue's description and the request, for a reply its body) only when they reach their write, a start once
its repo is known and a reply after R10's, R18a's and R19's checks, so that a session that waits for a repo, a reply
that landed and one that is dropped download nothing. The downloads and the write run inline in the one loop (inputs
D16), in inputs R18's order, each counted against inputs D7's limits of a request as it comes (inputs R20). The text
sent has each upload's URL replaced by its input's path (inputs R21); a reply leaves out the files whose names a
message of the task that wasn't refused holds. An upload that can't be passed refuses the prompt as the API's 4xx
would (inputs R22); a download that fails for now is R8's.
"""

from __future__ import annotations

import dataclasses
import logging
import re
from collections.abc import Awaitable
from collections.abc import Callable
from datetime import datetime
from datetime import timedelta
from typing import Any
from typing import Literal
from uuid import UUID

from shibui_runtime.factory.api_client import ApiClient
from shibui_runtime.factory.api_client import ApiError
from shibui_runtime.factory.api_models import MAX_REQUEST_FILE_BYTES
from shibui_runtime.factory.api_models import MAX_REQUEST_FILES
from shibui_runtime.factory.contracts import MAX_INPUT_BYTES
from shibui_runtime.factory.linear.client import ActivityType
from shibui_runtime.factory.linear.client import LinearClient
from shibui_runtime.factory.linear.client import LinearGraphQLError
from shibui_runtime.factory.linear.client import LinearUnavailableError
from shibui_runtime.factory.linear.client import UploadRefusedError
from shibui_runtime.factory.linear.for_now import FOR_NOW
from shibui_runtime.factory.linear.for_now import FailsForNowError
from shibui_runtime.factory.linear.for_now import WaitingError
from shibui_runtime.factory.linear.for_now import api_away
from shibui_runtime.factory.linear.posts import Poster
from shibui_runtime.factory.linear.posts import end_key
from shibui_runtime.factory.linear.posts import options_key
from shibui_runtime.factory.linear.posts import post_id
from shibui_runtime.factory.linear.posts import prompt_key
from shibui_runtime.factory.linear.posts import question_key
from shibui_runtime.factory.linear.record import LinearLinkRow
from shibui_runtime.factory.linear.record import LinearPromptRow
from shibui_runtime.factory.linear.record import LinearRecord
from shibui_runtime.factory.linear.record import LinearSessionRow
from shibui_runtime.factory.linear.record import Outcome
from shibui_runtime.factory.linear.render import APPROVE_IT
from shibui_runtime.factory.linear.render import options
from shibui_runtime.factory.linear.start import first_prompt
from shibui_runtime.factory.linear.start import follow_up_prompt
from shibui_runtime.factory.linear.start import new_task
from shibui_runtime.factory.linear.start import playbook_from_labels
from shibui_runtime.factory.linear.start import repo_from_labels
from shibui_runtime.factory.linear.timeline import ENDED
from shibui_runtime.factory.linear.timeline import UNFINISHED
from shibui_runtime.factory.linear.timeline import TaskGoneError
from shibui_runtime.factory.linear.timeline import TaskView
from shibui_runtime.factory.linear.timeline import own_404
from shibui_runtime.factory.linear.timeline import read_repos
from shibui_runtime.factory.linear.timeline import read_task
from shibui_runtime.factory.linear.uploads import ABOVE_ALL
from shibui_runtime.factory.linear.uploads import ABOVE_FILE
from shibui_runtime.factory.linear.uploads import ANSWERED
from shibui_runtime.factory.linear.uploads import TOO_MANY
from shibui_runtime.factory.linear.uploads import detail
from shibui_runtime.factory.linear.uploads import find
from shibui_runtime.factory.linear.uploads import input_name
from shibui_runtime.factory.linear.uploads import rewrite
from shibui_runtime.factory.store import is_db_failure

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
REFUSED = 'The factory refused it: {detail}'  # R18, R19, R16: the API's 4xx
TASK_REFUSED = 'The factory refused the task: {detail}'  # R21: the API's 4xx, an `error` activity
REQUEST_DROPPED = ' The request is dropped; send a new one.'  # R21: after TASK_REFUSED, when a wait for a repo ends
# R22a: TASK_REFUSED's detail when the issue's labels name two or more playbooks
TWO_PLAYBOOKS = (
    "the issue's labels name more than one playbook ({labels}): leave one of them and send the request again."
)
READ_FAILED = 'Linear answered with an error: {message}. Send it again to try once more.'  # R26: R19's, R22's, R23's
NEW_WITHOUT_REQUEST = 'Add the request after `/new`, as in `/new <request>`.'  # R18c
SET_ASIDE = (  # R8, D26
    'The adapter failed three times on this message and set it aside, so nothing came of it. Its log has the error.'
)

# --- the keys' names (R25) ---

RECEIVED_POST = 'received'
NOTE_POST = 'note'
OPTIONS_AGAIN_POST = 'options-again'  # D27
WHICH_REPO_POST = 'which-repo'
API_DOWN_POST = 'api-down'
REFUSED_POST = 'refused'
RELEASED_POST = 'released'  # R18b
FAILED_POST = 'failed'  # R8, D26

# --- the keys of the writes to the API, whose ID they carry (R10, D25, api R25) ---

API_TASK = 'api-task'  # R21
API_REPLY = 'api-reply'  # R19
API_APPROVAL = 'api-approval'  # R18
API_CANCEL = 'api-cancel'  # R16: `api-cancel:<activity id>:<task id>`, one per cancel

WAIT_LIMIT = timedelta(minutes=10)  # R10, D31: a prompt waits at most this long after the message before it was sent
STOP = 'stop'  # R16, D12: the prompt's signal
PENDING = 'pending'  # R18b, O5: the status a released prompt leaves its session in
Release = Literal['keep', 'drop']  # R18b: whether the worker keeps a released ID for the next tick
# R18: an approval or a rejection, by the one rule for a button and for typing (D10, D28)
_APPROVAL = re.compile(r'(/approve|/reject)(?=\s|$)')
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


def note_type(session: LinearSessionRow | None, task: TaskView | None) -> ActivityType:
    """The spec's note: a persistent `thought` while the session's task runs; an `elicitation` while it waits, or the
    session waits for a repo, which keeps the session waiting for the owner; a `response` otherwise, which closes it."""
    if task is not None and task.state == 'running':
        return 'thought'
    if (task is not None and task.state == 'waiting') or (session is not None and session.waits_for_repo):
        return 'elicitation'
    return 'response'


def holds(task: TaskView, message_id: UUID) -> bool:
    """R10: whether the task's timeline holds the message of that ID, a write of a prompt that landed (api R25)."""
    return any(message.id == message_id for message in task.messages)


def repo_options(repos: list[str]) -> dict[str, Any]:
    """R22: one option per name of `repos`, R49's read, sorted; a click puts the value into the reply box (R17)."""
    return {'options': [{'label': name, 'value': name} for name in sorted(repos)]}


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
        """The prompt to its outcome (R9), which it returns; it raises when the prompt fails for now (R8), after R21's
        notice when the API doesn't answer, answers 5xx or refuses the token (D31)."""
        handling = _Handling(self, prompt)
        try:
            return await handling.run()
        except FOR_NOW as e:
            if api_away(e):
                await handling.api_down()
            raise

    async def set_aside(self, prompt: LinearPromptRow) -> Outcome:
        """R8, D26: a prompt whose handling raised a bug's exception three times gets an `error` activity, keyed
        `failed:<activity id>`, and ends `refused`. The post is a prompt's own: Linear's error is logged (R26). One
        that fails for now is raised, as a database failure is, and the worker tries the post again at the next tick;
        any other exception is logged, and the prompt ends `refused` all the same."""
        handling = _Handling(self, prompt)
        try:
            await handling.post(FAILED_POST, 'error', SET_ASIDE)
        except Exception as e:
            if isinstance(e, FOR_NOW) or is_db_failure(e):
                raise
            log.exception('prompt %s: its post that sets it aside failed', prompt.id)
        log.warning('prompt %s is set aside after three failures (D26)', prompt.id)
        return await handling.finish('refused')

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
        self._tasks: dict[UUID, TaskView | None] = {}  # None: the API's own 404 (D31)

    # --- reads ---

    async def session(self) -> LinearSessionRow | None:
        if not self._session_read:
            async with self.p.record.transaction() as tx:
                self._session = await tx.get_session(self.prompt.session_id)
            self._session_read = True
        return self._session

    async def task(self, task_id: UUID) -> TaskView | None:
        """A linked task's timeline, read once per prompt; None for the API's own 404, a task that has ended (D31); a
        failed read is R8's."""
        if task_id not in self._tasks:
            try:
                self._tasks[task_id] = await read_task(self.p.api, task_id)
            except TaskGoneError:
                self._tasks[task_id] = None
        return self._tasks[task_id]

    async def session_tasks(self) -> list[TaskView]:
        """The session's tasks, oldest first by their link, but those the API answers 404 (D31)."""
        async with self.p.record.transaction() as tx:
            links = await tx.links_of_session(self.prompt.session_id)
        tasks = [await self.task(link.task_id) for link in links]
        return [task for task in tasks if task is not None]

    async def issue_tasks(self) -> list[tuple[LinearLinkRow, TaskView]]:
        """The issue's tasks, in whatever session, oldest first by their link (R20, R21, R23), but those the API
        answers 404 (D31)."""
        async with self.p.record.transaction() as tx:
            links = await tx.links_of_issue(self.prompt.issue_id or '')
        tasks = [(link, await self.task(link.task_id)) for link in links]
        return [(link, task) for link, task in tasks if task is not None]

    async def session_task(self) -> TaskView | None:
        """The session's task: its newest that is `running` or `waiting`, or else its newest."""
        tasks = await self.session_tasks()
        unfinished = [t for t in tasks if t.state in UNFINISHED]
        return unfinished[-1] if unfinished else (tasks[-1] if tasks else None)

    def request_id(self, name: str, *more: object) -> UUID:
        """R10 (D25): the ID a write to the API carries, R25's `post_id` of `<name>:<activity id>`, a cancel's with its
        task's ID after it, the same at every try."""
        return post_id(':'.join([prompt_key(name, self.prompt.id), *(str(part) for part in more)]))

    async def landed(self, request_id: UUID) -> bool:
        """R10: whether a timeline of the session's tasks holds the message this prompt sent with that ID."""
        return any(holds(task, request_id) for task in await self.session_tasks())

    async def wait(self) -> None:
        """R10, D31: raises `WaitingError` while the session's newest prompt that ended `forwarded` and isn't a stop,
        sent less than `WAIT_LIMIT` ago, has its message on no timeline of the session's tasks, taken or refused. Its
        message's ID is R10's: `api-approval:` for a body R18 takes as an approval or a rejection, `api-reply:`
        otherwise."""
        async with self.p.record.transaction() as tx:
            forwarded = await tx.forwarded_prompts(self.prompt.session_id)
        awaited = next((row for row in forwarded if not is_stop(row)), None)
        if awaited is None or awaited.handled_at is None or self.p.now() >= awaited.handled_at + WAIT_LIMIT:
            return
        name = API_APPROVAL if _APPROVAL.match(awaited.body) else API_REPLY
        if await self.landed(post_id(prompt_key(name, awaited.id))):
            return
        raise WaitingError(
            f"it waits until the message of prompt {awaited.id} is on its task's timeline, at most until "
            f'{(awaited.handled_at + WAIT_LIMIT).isoformat()} (R10, D31)'
        )

    # --- writes ---

    async def finish(self, outcome: Outcome, task_id: UUID | None = None) -> Outcome:
        """R9: the prompt is handled once its outcome is written."""
        async with self.p.record.transaction() as tx:
            await tx.finish_prompt(self.prompt.id, outcome, self.p.now(), task_id)
        log.info('prompt %s: %s', self.prompt.id, outcome)
        return outcome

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
        type: ActivityType,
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

    async def api_down(self) -> None:
        """R21, D31: the notice that the API doesn't answer, a persistent `thought` keyed `api-down:<activity id>`, so
        once per prompt; one that fails for now is logged, and the prompt fails for now all the same."""
        try:
            await self.post(API_DOWN_POST, 'thought', API_DOWN)
        except LinearUnavailableError as e:
            log.warning('prompt %s: the API-down notice failed for now: %s', self.prompt.id, e)

    async def note(self, text: str, outcome: Outcome) -> Outcome:
        """A note, its type following the session's task, the options again after it (D27), and the prompt's
        outcome."""
        kind = note_type(await self.session(), await self.session_task())
        await self.post(NOTE_POST, kind, text)
        await self.options_again(kind)
        return await self.finish(outcome)

    async def options_again(self, kind: ActivityType) -> None:
        """D27: after a note posted as an `elicitation`, R28 item 4's options post again, keyed
        `options-again:<activity id>`, when the session's task waits on a question that names a job and `options:<Q>`
        is recorded, so the buttons were shown before. A prompt's own post (R25, R26); one that fails for now is
        raised, and the next try skips the note, whose key is recorded."""
        if kind != 'elicitation':
            return
        task = await self.session_task()
        question = task.newest_question() if task is not None and task.state == 'waiting' else None
        if question is None or question.approves_job_id is None:
            return
        async with self.p.record.transaction() as tx:
            shown = await tx.get_post(options_key(question.id))
        if shown is None:
            return
        await self.post(OPTIONS_AGAIN_POST, 'elicitation', APPROVE_IT, signal='select', signal_metadata=options())

    # --- R11 to R22 ---

    async def run(self) -> Outcome:
        prompt = self.prompt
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
        running and waiting tasks cancelled at once, each with its own ID (R10); its older unhandled prompts end
        `ignored`; a session waiting for a repo stops waiting. A task whose timeline holds this stop's own cancel was
        cancelled by it, on a try whose answer was lost. With a task to cancel or one cancelled so, `forwarded`, and the
        pass posts the end; with neither a `response`, since a session in `stopping` waits for one. A cancel that fails
        for now is raised, and the next try cancels again the tasks that still run or wait; a 409 means the task is
        cancelled already once a read of it says so (D31); another 4xx gets the refusal as a `response`, `refused`, once
        the other cancels went. Where nothing would be cancelled, the stop waits for the reply or approval before it
        (D31), and only then posts "Nothing is running here.".

        An older prompt that may be a start (any but an approval) may have lost its answer (R10), its task
        linked nowhere: before the older prompts end, the stop cancels the task whose ID is each one's `api-task:` ID,
        and links a task the API answered 202 for, or 409 and reads `cancelled`, to the session, in the transaction that
        ends them, so that the pass posts its end; the API's own 404 means there is no such task."""
        tasks = await self.session_tasks()
        live = [task for task in tasks if task.state in UNFINISHED]
        cancelled = [task for task in tasks if holds(task, self.request_id(API_CANCEL, task.id))]
        prompt = self.prompt
        async with self.p.record.transaction() as tx:
            older = [
                row
                for row in await tx.unhandled_prompts(prompt.session_id)
                if (row.created_at, row.id) < (prompt.created_at, prompt.id)
            ]
        refused: list[str] = []
        found = []
        for row in older:
            if _APPROVAL.match(row.body):  # R18: an approval starts no task
                continue
            task_id = post_id(prompt_key(API_TASK, row.id))
            if await self.cancel(task_id, refused):
                found.append(task_id)
        now = self.p.now()
        async with self.p.record.transaction() as tx:
            for task_id in found:
                issue_id = prompt.issue_id or ''
                await tx.link_task(
                    LinearLinkRow(task_id=task_id, session_id=prompt.session_id, issue_id=issue_id, linked_at=now)
                )
            for row in older:
                await tx.finish_prompt(row.id, 'ignored', now)
        if found:
            log.info('prompt %s: cancelled and linked the task(s) of lost starts: %s', prompt.id, found)
        await self.stop_waiting()
        stopped = [task for task in live if await self.cancel(task.id, refused)]
        if not stopped and not cancelled and not found and not refused:
            await self.wait()  # D31: only where nothing would be cancelled
            await self.post(NOTE_POST, 'response', NOTHING_RUNNING)
            return await self.finish('noted')
        if refused:
            await self.post(NOTE_POST, 'response', REFUSED.format(detail=refused[0]))
            return await self.finish('refused')
        return await self.finish('forwarded')

    async def cancel(self, task_id: UUID, refused: list[str]) -> bool:
        """R16: one of the stop's cancels, with its own ID (R10); whether the task is stopped: the API answered 202, or
        409 and a fresh read of the task says `cancelled` (D31). A 409 with the task in another state is a refusal, its
        detail into `refused`, as another 4xx's is. The API's own 404, and a read of the 409's task that gets it, mean
        there is nothing to cancel; any other 404 fails for now (D31). A cancel, or a read, that fails for now is
        raised (R8)."""
        try:
            await self.p.api.cancel(task_id, STOP_REASON, request_id=self.request_id(API_CANCEL, task_id))
        except ApiError as e:
            if own_404(e, task_id):
                return False
            if e.status == 404:
                raise FailsForNowError(f'the cancel of task {task_id} was answered 404: {e.detail}') from None
            if e.status == 409:
                try:
                    task = await read_task(self.p.api, task_id)
                except TaskGoneError:
                    return False
                if task.state == 'cancelled':
                    return True
            log.warning('prompt %s: the cancel of task %s was refused (%s)', self.prompt.id, task_id, e.status)
            refused.append(e.detail)
            return False
        return True

    async def repo_reply(self, session: LinearSessionRow) -> Outcome:
        """R17: a repo's name, one of R49's names read for this body, goes to R20 with the request R22 stored; anything
        else gets R22's question again, with those names. A read that fails for now is raised (R8), and the wait and
        the request stay as they are."""
        repos = await read_repos(self.p.api)
        name = self.prompt.body.strip()
        if name in repos:
            return await self.gate(session.request or '', repo=name)
        await self.which_repo(repos)
        return await self.finish('noted')

    async def which_repo(self, repos: list[str]) -> None:
        """R22's `elicitation`, with the repos as buttons."""
        await self.post(
            WHICH_REPO_POST, 'elicitation', WHICH_REPO, signal='select', signal_metadata=repo_options(repos)
        )

    async def approval(self, approval: re.Match[str]) -> Outcome:
        """R18: `POST /tasks/{id}/approvals` on the session's task, the rest of the body its text; one that landed on a
        try whose answer was lost is `forwarded` with no call (R10)."""
        request_id = self.request_id(API_APPROVAL)
        if await self.landed(request_id):
            return await self.forwarded()
        await self.wait()  # D31
        task = await self.session_task()
        if task is None:
            return await self.note(NOTHING_TO_APPROVE, 'noted')
        if (early := await self.too_early(task)) is not None:
            return early
        approved = approval.group(1) != '/reject'
        text = self.prompt.body[approval.end() :].strip()
        return await self.forward(lambda: self.p.api.approve(task.id, approved, text, request_id=request_id))

    async def new(self, request: str) -> Outcome:
        """R18c: `/new <request>` goes to R20's gate, with no R18a check, once it has waited for the message before it
        (D31); without a request, a note. R20's refusal is the spec's note here, so that a session whose task runs or
        waits stays open."""
        if not request:
            return await self.note(NEW_WITHOUT_REQUEST, 'noted')
        await self.wait()
        return await self.gate(request, note=True)

    async def reply(self) -> Outcome:
        """R19, by the state of the session's task. A `done` or `failed` task (D24): R20's check of the issue's
        unfinished tasks first (D19), then the issue's state, read from Linear now; while the issue is open the reply
        goes to that task, as for a `waiting` one, and once it is closed R21 starts a new task, as after `cancelled`.
        A reply that landed on a try whose answer was lost is `forwarded` with no call, before all of that (R10), and
        then it waits for the message before it (D31)."""
        request_id = self.request_id(API_REPLY)
        if await self.landed(request_id):
            return await self.forwarded()
        await self.wait()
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
        fetched = await self.fetch(self.prompt.body)  # inputs R19: right before the write
        if isinstance(fetched, str):
            return await self.note(REFUSED.format(detail=fetched), 'refused')  # inputs R22
        names, files = fetched
        held = {i.name for message in task.messages if not message.refused for i in message.inputs}
        sent = [file for file in files if file[0] not in held]  # inputs R21
        text = rewrite(self.prompt.body, names)
        return await self.forward(lambda: self.p.api.reply(task.id, text, request_id=request_id, files=sent))

    async def fetch(self, *texts: str) -> tuple[dict[str, str], list[tuple[str, bytes]]] | str:
        """inputs R18, R20, R22: the uploads of the texts downloaded in inputs R18's order, each counted against inputs
        D7's limits of a request as it comes; their names by URL and the files, or inputs R22's `<detail>` of the first
        upload that refuses the prompt, after which nothing more is requested. A download that fails for now is raised
        (R8)."""
        names: dict[str, str] = {}
        files: list[tuple[str, bytes]] = []
        total = 0
        for index, upload in enumerate(find(*texts)):
            if index == MAX_REQUEST_FILES:
                return detail(upload, TOO_MANY)
            try:
                content, filename = await self.p.linear.download(upload.url, MAX_INPUT_BYTES + 1)
            except UploadRefusedError as e:
                return detail(upload, ANSWERED.format(status=e.status))
            if len(content) > MAX_INPUT_BYTES:
                return detail(upload, ABOVE_FILE)
            total += len(content)
            if total > MAX_REQUEST_FILE_BYTES:
                return detail(upload, ABOVE_ALL)
            names[upload.url] = input_name(upload, filename)
            files.append((names[upload.url], content))
        return names, files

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
        is read, and only `pending` gets the one `response` that closes it again: R16's text for a stop (D22),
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

    async def forward(self, send: Callable[[], Awaitable[Any]]) -> Outcome:
        """R18, R19: a 202 `forwarded` and the ephemeral "Got it."; a 409 a note with the API's detail, `noted`,
        another 4xx the same, `refused`. A call that fails for now is raised (R8), and the next try sends it again
        with the same ID (R10)."""
        try:
            await send()
        except ApiError as e:
            return await self.note(REFUSED.format(detail=e.detail), 'noted' if e.status == 409 else 'refused')
        return await self.forwarded()

    async def forwarded(self) -> Outcome:
        """R18, R19: `forwarded`, followed by the ephemeral "Got it."."""
        outcome = await self.finish('forwarded')
        await self.p.poster.ephemeral(self.prompt.session_id, 'thought', GOT_IT)
        return outcome

    async def refused_start(self, detail: str) -> Outcome:
        """R21: the API's 4xx to a task is an `error` activity, and the prompt is `refused`. When the session waits
        for a repo (R22), the text adds that the request is dropped, and the wait ends and the request goes in the
        transaction that writes the outcome. A failed write between the post and the outcome leaves the prompt to the
        next try, which asks the API again and gets the same text; the post's key keeps it from doubling (R25)."""
        session = await self.session()
        if session is None or not session.waits_for_repo:
            await self.post(REFUSED_POST, 'error', TASK_REFUSED.format(detail=detail))
            return await self.finish('refused')
        await self.post(REFUSED_POST, 'error', TASK_REFUSED.format(detail=detail) + REQUEST_DROPPED)
        return await self.drop_request(session)

    async def drop_request(self, session: LinearSessionRow) -> Outcome:
        """R21: a refused start ends the session's wait for a repo and drops its request, in the transaction that
        writes the prompt's outcome, `refused`."""
        async with self.p.record.transaction() as tx:
            await tx.finish_prompt(self.prompt.id, 'refused', self.p.now())
            await tx.set_waiting(session.id, False, None)
        self._session = session.model_copy(update={'waits_for_repo': False, 'request': None})
        log.info('prompt %s: refused, and its session no longer waits for a repo (R21)', self.prompt.id)
        return 'refused'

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
        await self.options_again(kind)
        await self.stop_waiting()
        return await self.finish('noted')

    async def start(self, request: str, repo: str | None, tasks: list[TaskView]) -> Outcome:
        """R21 to R23: the repo, R17's, else the issue's newest task's (D24), else R22's from the labels and R49's
        names, read only then, after the playbook's check; the issue read from Linear; the playbook its labels name
        (R22a), read for every start, and with two or more none: `refused_start`, before the repos' names are read,
        before a wait for a repo begins and before any upload; `POST /tasks` with R10's ID; the link and the outcome in
        one transaction, the link from the answer. A 4xx is `refused_start`'s, which ends a wait for a repo (R21); a
        call that fails for now leaves the wait and the request as they are, and the next try sends the same request
        with the same ID (R10)."""
        prompt = self.prompt
        if repo is None and tasks:
            repo = tasks[-1].repo
        try:
            issue = await self.p.linear.issue(prompt.issue_id or '')
        except LinearGraphQLError as e:  # R26: a read the prompt needs
            return await self.note(READ_FAILED.format(message=e.message), 'refused')
        playbook = playbook_from_labels(issue.labels)
        if isinstance(playbook, tuple):  # R22a: two or more playbooks named
            return await self.refused_start(TWO_PLAYBOOKS.format(labels=', '.join(f'`{label}`' for label in playbook)))
        repos: list[str] = []
        if repo is None:  # R22, R49: the names read once the labels and the playbook are, a failure R8's
            repos = await read_repos(self.p.api)
            repo = repo_from_labels(issue.labels, repos)
        if repo is None:  # R22: the session waits for a repo, with the request as it came
            await self.which_repo(repos)
            async with self.p.record.transaction() as tx:
                await tx.set_waiting(prompt.session_id, True, request)
            return await self.finish('noted')
        fetched = await self.fetch(issue.description, request)  # inputs R19: once the repo is known
        if isinstance(fetched, str):
            return await self.refused_start(fetched)  # inputs R22
        names, files = fetched
        issue = dataclasses.replace(issue, description=rewrite(issue.description, names))  # inputs R21
        request = rewrite(request, names)
        text = follow_up_prompt(issue, request, tasks) if tasks else first_prompt(issue, request)
        try:
            task_id = await self.p.api.submit(
                new_task(repo, text, issue.identifier, playbook), request_id=self.request_id(API_TASK), files=files
            )
        except ApiError as e:
            return await self.refused_start(e.detail)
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
