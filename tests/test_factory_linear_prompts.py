"""A prompt, from its arrival to its outcome (docs/specs/linear.md A3: R11 to R20 and D21's typed `/stop`, A4: R21 to
R23, A5's two parts that belong to the prompts, and A12: R49's repos from `GET /repos`), over the fake Linear, the fake
API and the in-memory record, through a worker's round. R18b's check of a released prompt is
test_factory_linear_released.py's.

linear A3: what the pass posts after a prompt (an end after a stop, a question R18a sent back) is tested with the pass,
in test_factory_linear_follow.py; here a stop is `forwarded` with no post, and R18a's reset leaves the link's
`seen_seq` at -1. A test that ticks sees the pass's calls and its running line too."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from dataclasses import field
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Any
from uuid import UUID

import httpx
import pytest

from shibui_runtime.factory.linear.client import GRAPHQL_URL
from shibui_runtime.factory.linear.follow import DECIDING
from shibui_runtime.factory.linear.posts import end_key
from shibui_runtime.factory.linear.posts import options_key
from shibui_runtime.factory.linear.posts import post_id
from shibui_runtime.factory.linear.posts import prompt_key
from shibui_runtime.factory.linear.posts import question_key
from shibui_runtime.factory.linear.prompts import ALREADY_RUNNING
from shibui_runtime.factory.linear.prompts import API_DOWN
from shibui_runtime.factory.linear.prompts import BEFORE_END
from shibui_runtime.factory.linear.prompts import BEFORE_QUESTION
from shibui_runtime.factory.linear.prompts import ISSUES_ONLY
from shibui_runtime.factory.linear.prompts import JOB_RUNNING
from shibui_runtime.factory.linear.prompts import NEW_WITHOUT_REQUEST
from shibui_runtime.factory.linear.prompts import NOTHING_RUNNING
from shibui_runtime.factory.linear.prompts import NOTHING_TO_APPROVE
from shibui_runtime.factory.linear.prompts import OPTIONS_AGAIN_POST
from shibui_runtime.factory.linear.prompts import OWNER_ONLY
from shibui_runtime.factory.linear.prompts import READ_FAILED
from shibui_runtime.factory.linear.prompts import REQUEST_DROPPED
from shibui_runtime.factory.linear.prompts import TASK_REFUSED
from shibui_runtime.factory.linear.prompts import TWO_PLAYBOOKS
from shibui_runtime.factory.linear.prompts import WAIT_LIMIT
from shibui_runtime.factory.linear.prompts import WHICH_REPO
from shibui_runtime.factory.linear.prompts import is_stop
from shibui_runtime.factory.linear.record.memory import MemoryLinearTx
from shibui_runtime.factory.linear.render import APPROVE_IT
from shibui_runtime.factory.linear.render import options
from shibui_runtime.factory.linear.uploads import TOO_MANY
from shibui_runtime.factory.linear.uploads import UPLOADS
from shibui_runtime.factory.linear.webhook import prompt_of
from shibui_runtime.factory.linear.worker import Worker
from shibui_runtime.factory.testing import T0
from tests.factory_linear import HELD_REPLY
from tests.factory_linear import ISSUE
from tests.factory_linear import MENTION
from tests.factory_linear import ORGANIZATION
from tests.factory_linear import OTHER_SESSION
from tests.factory_linear import OTHER_USER
from tests.factory_linear import SESSION
from tests.factory_linear import START
from tests.factory_linear import STATE_OF_TYPE
from tests.factory_linear import STOP
from tests.factory_linear import Failure
from tests.factory_linear import Served
from tests.factory_linear import World
from tests.factory_linear import api_answer
from tests.factory_linear import api_dropped
from tests.factory_linear import api_lost
from tests.factory_linear import api_read_timeout
from tests.factory_linear import api_refused
from tests.factory_linear import api_text
from tests.factory_linear import api_token_refused
from tests.factory_linear import graphql_error
from tests.factory_linear import issue_node
from tests.factory_linear import job_view
from tests.factory_linear import load_payload
from tests.factory_linear import message_view
from tests.factory_linear import prompt_row
from tests.factory_linear import server_error
from tests.factory_linear import session_url
from tests.factory_linear import too_many

RECEIVED = 'thought: Received, looking at ENG-1.'
GOT_IT = 'ephemeral thought: Got it.'
RUNNING_LINE = f'ephemeral thought: {DECIDING}'  # R34: a new task's, with no job yet
THIS_URL = session_url(SESSION)
OTHER_URL = session_url(OTHER_SESSION)
FIXTURE_ISSUE = '7a8cb2db-9fa3-4037-a5f6-114d2714fa58'
FIXTURE_SESSION = '510a1a69-6c9b-4c75-b633-b1b11529133c'


def asked(
    w: World,
    *,
    approves: bool = True,
    posted_at: datetime | None = START,
    buttons: bool = False,
    session: str = SESSION,
    **fields: Any,
) -> UUID:
    """A task waiting on a question, which names a `shape` job to approve; its `question:` key posted at `posted_at`
    (none when None), and with `buttons` its `options:` key too (R28 item 4)."""
    shape = job_view('shape')
    question = message_view('question', START - timedelta(hours=2), approves_job_id=shape['id'] if approves else None)
    task_id = w.task('waiting', session=session, jobs=[shape], messages=[question], **fields)
    if posted_at is not None:
        w.post(question_key(UUID(question['id'])), posted_at, session)
        if buttons:
            w.post(options_key(UUID(question['id'])), posted_at, session)
    return task_id


def ended(w: World, state: str = 'done', *, posted: bool = True, session: str = SESSION, **fields: Any) -> UUID:
    """A task that ended, its end posted an hour after it (when `posted`)."""
    task_id = w.task(state, session=session, **fields)
    if posted:
        w.post(end_key(task_id, w.ended_at(task_id)), w.ended_at(task_id) + timedelta(hours=1), session)
    return task_id


@dataclass
class Case:
    """One row of A3: what is there (`given`), the prompt (its body and fields), and what follows: its outcome, the
    activities Linear took (`{t1}` a task's 8 hex digits), and the API's calls in order."""

    id: str
    given: Callable[[World], Any]
    outcome: str | None
    posts: list[str]
    api: list[str]
    body: str = 'please go on'
    prompt: dict[str, Any] = field(default_factory=dict)
    check: Callable[[World], Any] | None = None


def nothing(w: World) -> None:
    pass


def stop(**fields: Any) -> dict[str, Any]:
    return {'signal': 'stop'} | fields


def other_user(**fields: Any) -> dict[str, Any]:
    return {'user_id': OTHER_USER} | fields


def waiting_for_repo(w: World) -> None:
    w.session(waits_for_repo=True, request='@factory Fix the sweep')


def session_waits(w: World, waits: bool, request: str | None = None) -> None:
    row = w.record.tables.sessions[SESSION]
    assert (row.waits_for_repo, row.request) == (waits, request)


def first_api_call_after_the_thought(w: World) -> None:
    assert w.order.index('linear AgentActivityCreate') < min(i for i, e in enumerate(w.order) if e.startswith('api'))


def submitted(
    w: World, repo: str, *parts: str, absent: tuple[str, ...] = (), playbook: str = 'software-change'
) -> None:
    [body] = w.api.bodies('submit')
    assert (body['repo'], body['playbook'], body['ref'], body['linear_issue'], body['source']) == (
        repo,
        playbook,
        'master',
        'ENG-1',
        'linear',
    )
    for part in parts:
        assert part in body['prompt'], part
    for part in absent:
        assert part not in body['prompt'], part


def started(w: World, *, session: str = SESSION) -> None:
    """R21: the task the API created last, linked to the session and the issue, `seen_seq` -1."""
    created = list(w.api.names)[-1]
    link = w.record.tables.links[created]
    assert (link.session_id, link.issue_id, link.seen_seq) == (session, ISSUE, -1)


def recorded_without_url(w: World) -> None:
    """R12 records the session too, with an empty URL."""
    session = w.record.tables.sessions[SESSION]
    assert (session.url, session.issue_id) == (None, None)


def issue_in(w: World, kind: str | None) -> None:
    """The issue's state in the fake Linear: one of the type `kind`, or none (Linear gives no such issue). Without
    it, the fake's issue is `unstarted`, which is open (D24)."""
    w.linear.issue_states[ISSUE] = None if kind is None else STATE_OF_TYPE[kind]


def state_reads(w: World, count: int) -> None:
    """R19, D24: how many times the issue's state was read (`IssueState`)."""
    assert len(w.linear.reads('IssueState')) == count


def sent(w: World, operation: str) -> list[dict[str, Any]]:
    """The bodies of the API's calls of an operation, without R10's `request_id` (test_each_write_carries_its_id)."""
    return [{k: v for k, v in body.items() if k != 'request_id'} for body in w.api.bodies(operation)]


def replied(w: World) -> None:
    replied_with(w, '/approved')


def replied_with(w: World, text: str) -> None:
    assert sent(w, 'reply') == [{'text': text, 'source': 'linear'}]


def cancelled(*names: str) -> Callable[[World], None]:
    def check(w: World) -> None:
        assert sent(w, 'cancel') == [{'reason': 'Stopped in Linear', 'source': 'linear'}] * len(names)

    return check


def approval(approved: bool, text: str) -> Callable[[World], None]:
    def check(w: World) -> None:
        assert sent(w, 'approve') == [{'approved': approved, 'text': text, 'source': 'linear'}]

    return check


def cancelled_after_the_read(w: World) -> None:
    """A running task, cancelled from elsewhere once the stop read it, so the API answers the stop's cancel 409 (D31)."""
    task_id = w.task('running')
    done: list[bool] = []

    def after(operation: str) -> None:
        if operation == 'read' and not done:
            done.append(True)
            w.update(task_id, state='cancelled')

    w.api.after = after


def run_gone(w: World) -> None:
    """A running task whose cancel the API answers 409 because its run is gone (api R28)."""
    task_id = w.task('running')
    w.api.fail('cancel', api_answer(409, f'the run of task {task_id} is gone'))


def gone_after_a_409(w: World) -> None:
    """A running task whose cancel the API answers 409, and whose run is gone by the stop's fresh read (D31)."""
    task_id = w.task('running')
    w.api.fail('cancel', api_answer(409, f'task {task_id} is cancelled already'))
    done: list[bool] = []

    def after(operation: str) -> None:
        if operation == 'read' and not done:
            done.append(True)
            w.api.fail('read', api_answer(404, f'no task {task_id}'))

    w.api.after = after


def gone_at_the_cancel(w: World) -> None:
    """A running task, not yet recorded, whose run is gone by its cancel: the API's own 404 (api R29, D31)."""
    task_id = w.task('running')
    w.api.fail('cancel', api_answer(404, f'no task {task_id}'))


BUTTONS = f'elicitation[select]: {APPROVE_IT}'  # linear D27: R28 item 4's options post, after a note
# inputs R22: 21 uploads, one more than a request takes, each served
UPLOAD_URLS = [f'{UPLOADS}{ORGANIZATION}/{UUID(int=n)}/{UUID(int=1000 + n)}' for n in range(1, 22)]
TWENTY_ONE = ' '.join(f'[f{n}.txt]({url})' for n, url in enumerate(UPLOAD_URLS, 1))


def shown_again(w: World) -> None:
    """linear D27: the options post under the prompt's own key, with its ID and R28 item 4's options."""
    [prompt] = w.record.tables.prompts.values()
    key = prompt_key(OPTIONS_AGAIN_POST, prompt.id)
    assert key in w.record.tables.posts
    activity = w.linear.activities[str(post_id(key))]
    assert (activity['signal'], activity['signalMetadata']) == ('select', options())


def asked_with_21_uploads(w: World) -> None:
    asked(w, buttons=True)
    for url in UPLOAD_URLS:
        w.linear.uploads[url] = Served(b'x')


CASES = [
    # R11
    Case('r11-before-the-first-start', nothing, 'ignored', [], [], prompt={'at': START - timedelta(seconds=1)}),
    # R12
    Case(
        'r12-a-session-without-an-issue',
        nothing,
        'noted',
        [f'response: {ISSUES_ONLY}'],
        [],
        prompt={'issue_id': None, 'issue_identifier': None, 'session_url': None},
        check=recorded_without_url,
    ),
    # R13
    Case(
        'r13-another-creators-session',
        nothing,
        'noted',
        [f'response: {OWNER_ONLY}'],
        [],
        prompt={'session_creator_id': OTHER_USER, 'user_id': OTHER_USER},
    ),
    Case(
        'r13-another-users-reply',
        lambda w: w.task('running'),
        'noted',
        [f'thought: {OWNER_ONLY}'],
        ['read t1'],
        prompt=other_user(),
    ),
    Case(
        'r13-another-users-stop',
        lambda w: w.task('running'),
        'noted',
        [f'thought: {OWNER_ONLY}'],
        ['read t1'],
        body='stop',
        prompt=other_user(signal='stop'),
    ),
    Case(
        'r13-the-note-in-a-session-waiting-for-a-repo',
        waiting_for_repo,
        'noted',
        [f'elicitation: {OWNER_ONLY}'],
        [],
        prompt=other_user(),
    ),
    # R15: the first thought before any API call
    Case(  # D31: the read of the issue's task fails for now, the API away, so R21's notice follows
        'r15-the-api-down',
        lambda w: (w.task('done', session=OTHER_SESSION), setattr(w.api, 'down', True)),
        None,
        [RECEIVED, f'thought: {API_DOWN}'],
        ['read t1'],
        check=first_api_call_after_the_thought,
    ),
    Case(
        'r15-the-api-hung',
        lambda w: w.api.fail('submit', api_read_timeout()),
        None,
        [RECEIVED, f'thought: {API_DOWN}'],
        ['repos', 'submit'],
        check=first_api_call_after_the_thought,
    ),
    # R16
    Case(
        'r16-stop-running',
        lambda w: w.task('running'),
        'forwarded',
        [],
        ['read t1', 'cancel t1'],
        body='stop',
        prompt=stop(),
        check=cancelled('t1'),
    ),
    Case(
        'r16-stop-waiting',
        lambda w: w.task('waiting'),
        'forwarded',
        [],
        ['read t1', 'cancel t1'],
        body='stop',
        prompt=stop(),
        check=cancelled('t1'),
    ),
    *[
        Case(
            f'r16-stop-{state}',
            lambda w, state=state: w.task(state),
            'noted',
            [f'response: {NOTHING_RUNNING}'],
            ['read t1'],
            body='stop',
            prompt=stop(),
        )
        for state in ('done', 'failed', 'cancelled')
    ],
    Case(
        'r16-stop-an-older-task-brought-back',
        lambda w: (w.task('waiting'), w.task('done')),
        'forwarded',
        [],
        ['read t1', 'read t2', 'cancel t1'],
        body='stop',
        prompt=stop(),
    ),
    Case(
        'r16-stop-two-unfinished',
        lambda w: (w.task('waiting'), w.task('running')),
        'forwarded',
        [],
        ['read t1', 'read t2', 'cancel t1', 'cancel t2'],
        body='stop',
        prompt=stop(),
        check=cancelled('t1', 't2'),
    ),
    Case(  # D31: the API's 409, and a fresh read says `cancelled`
        'r16-stop-a-409',
        cancelled_after_the_read,
        'forwarded',
        [],
        ['read t1', 'cancel t1', 'read t1'],
        body='stop',
        prompt=stop(),
    ),
    Case(  # D31: a 409 whose task reads another state is a refusal
        'r16-stop-a-409-run-gone',
        run_gone,
        'refused',
        ['response: The factory refused it: the run of task {t1id} is gone'],
        ['read t1', 'cancel t1', 'read t1'],
        body='stop',
        prompt=stop(),
    ),
    Case(  # D31: a 409, and the fresh read gets the API's own 404: nothing to cancel
        'r16-stop-a-409-then-the-run-is-gone',
        gone_after_a_409,
        'noted',
        [f'response: {NOTHING_RUNNING}'],
        ['read t1', 'cancel t1', 'read t1'],
        body='stop',
        prompt=stop(),
    ),
    Case(  # D31: the API's own 404 to the cancel: nothing to cancel
        'r16-stop-a-task-whose-run-is-gone',
        gone_at_the_cancel,
        'noted',
        [f'response: {NOTHING_RUNNING}'],
        ['read t1', 'cancel t1'],
        body='stop',
        prompt=stop(),
    ),
    Case(
        'r16-stop-a-422',
        lambda w: (w.task('running'), w.api.fail('cancel', api_answer(422, 'the reason is above 64 KiB of UTF-8'))),
        'refused',
        ['response: The factory refused it: the reason is above 64 KiB of UTF-8'],
        ['read t1', 'cancel t1'],
        body='stop',
        prompt=stop(),
    ),
    Case(
        'r16-stop-one-of-two-refused',
        lambda w: (w.task('waiting'), w.task('running'), w.api.fail('cancel', api_answer(422, 'not this one'))),
        'refused',
        ['response: The factory refused it: not this one'],
        ['read t1', 'read t2', 'cancel t1', 'cancel t2'],
        body='stop',
        prompt=stop(),
    ),
    Case(
        'r16-stop-with-none',
        lambda w: w.session(),
        'noted',
        [f'response: {NOTHING_RUNNING}'],
        [],
        body='stop',
        prompt=stop(),
    ),
    Case(
        'r16-stop-while-waiting-for-a-repo',
        waiting_for_repo,
        'noted',
        [f'response: {NOTHING_RUNNING}'],
        [],
        body='stop',
        prompt=stop(),
        check=lambda w: session_waits(w, False),
    ),
    # D21: a typed `/stop`, alone and followed by text, is R16's stop; the rest of the body is ignored
    *[
        Case(
            f'd21-typed-stop-{state}-{"alone" if body == "/stop" else "with-text"}',
            given,
            'forwarded',
            [],
            ['read t1', 'cancel t1'],
            body=body,
            check=cancelled('t1'),
        )
        for state, given in (('running', lambda w: w.task('running')), ('waiting', asked))
        for body in ('/stop', '/stop wrong repo, sorry')
    ],
    Case(
        'd21-typed-stop-with-none', lambda w: w.session(), 'noted', [f'response: {NOTHING_RUNNING}'], [], body='/stop'
    ),
    Case(
        'd21-typed-stop-ends-the-wait-for-a-repo',
        waiting_for_repo,
        'noted',
        [f'response: {NOTHING_RUNNING}'],
        [],
        body='/stop',
        check=lambda w: session_waits(w, False),
    ),
    Case(
        'd21-another-users-typed-stop',
        lambda w: w.task('running'),
        'noted',
        [f'thought: {OWNER_ONLY}'],
        ['read t1'],
        body='/stop',
        prompt=other_user(),
    ),
    # D21: not a stop, so R19's path: a reply to the waiting task, its text the body as it came
    *[
        Case(
            f'd21-not-a-stop-{name}',
            asked,
            'forwarded',
            [GOT_IT],
            ['read t1', 'reply t1'],
            body=body,
            check=lambda w, body=body: replied_with(w, body),
        )
        for name, body in (
            ('stopped', '/stopped'),
            ('stops', '/stops'),
            ('without-the-slash', 'stop'),
            ('after-a-space', ' /stop'),
            ('capitalized', '/Stop'),
        )
    ],
    # R17
    Case(
        'r17-a-repo-reply',
        waiting_for_repo,
        'started',
        [],
        ['repos', 'submit'],  # R49: read for this body, and not again for the start
        body=' delta\n',
        check=lambda w: (
            submitted(w, 'delta', '\nFix the sweep\n', absent=('@factory',)),
            started(w),
            session_waits(w, False),
        ),
    ),
    Case(
        'r17-not-a-repo',
        waiting_for_repo,
        'noted',
        [f'elicitation[select]: {WHICH_REPO}'],
        ['repos'],
        body='the second one',
        check=lambda w: session_waits(w, True, '@factory Fix the sweep'),
    ),
    Case(
        'r17-d6-another-session-started-a-task',
        lambda w: (waiting_for_repo(w), w.task('running', session=OTHER_SESSION)),
        'noted',
        [f'response: {ALREADY_RUNNING.format(url=OTHER_URL, task="{t1}")}'],
        ['repos', 'read t1'],
        body='alpha',
        check=lambda w: session_waits(w, False),
    ),
    # R18
    *[
        Case(
            f'r18-{body.replace("/", "").replace(" ", "-")}',
            asked,
            'forwarded',
            [GOT_IT],
            ['read t1', 'approve t1'],
            body=body,
            check=approval(approved, text),
        )
        for body, approved, text in (
            ('/approve', True, ''),
            ('/approve and add a test', True, 'and add a test'),
            ('/reject', False, ''),
            ('/reject\ntoo big, split it', False, 'too big, split it'),
        )
    ],
    Case(
        'r18-approved-is-a-reply',
        asked,
        'forwarded',
        [GOT_IT],
        ['read t1', 'reply t1'],
        body='/approved',
        check=replied,
    ),
    # D28: not an approval, so R19's path: a reply to the waiting task, its text the body as it came
    Case(
        'r19-go-is-a-reply',
        asked,
        'forwarded',
        [GOT_IT],
        ['read t1', 'reply t1'],
        body='/go',
        check=lambda w: replied_with(w, '/go'),
    ),
    Case(
        'r19-go-with-text-is-a-reply',
        asked,
        'forwarded',
        [GOT_IT],
        ['read t1', 'reply t1'],
        body='/go  looks good ',
        check=lambda w: replied_with(w, '/go  looks good '),
    ),
    Case(
        'r18-a-409',
        lambda w: asked(w, approves=False),
        'noted',
        [
            'elicitation: The factory refused it: the question task {t1id} waits on names no job to approve: '
            'reply to it instead'
        ],
        ['read t1', 'approve t1'],
        body='/approve',
    ),
    Case(
        'r18-a-422',
        lambda w: (asked(w), w.api.fail('approve', api_answer(422, 'the text is above 64 KiB of UTF-8'))),
        'refused',
        ['elicitation: The factory refused it: the text is above 64 KiB of UTF-8'],
        ['read t1', 'approve t1'],
        body='/approve',
    ),
    Case(
        'r18-with-no-task',
        lambda w: w.session(),
        'noted',
        [f'response: {NOTHING_TO_APPROVE}'],
        [],
        body='/approve',
    ),
    # R18c: `/new <request>` goes to R20 and R21, the request the rest of the body, stripped
    Case(
        'r18c-new-after-done-with-the-issue-open',
        ended,
        'started',
        [],
        ['read t1', 'submit'],
        body='/new  add a test \n',
        check=lambda w: (
            submitted(w, 'alpha', 'It follows task', '\nadd a test\n', absent=('/new',)),
            started(w),
            state_reads(w, 0),
        ),
    ),
    Case(
        'r18c-new-with-no-task',
        lambda w: w.session(),
        'started',
        [],
        ['repos', 'submit'],
        body='/new fix the sweep',
        check=lambda w: (submitted(w, 'alpha', '\nfix the sweep\n', absent=('/new', 'It follows')), started(w)),
    ),
    *[
        Case(
            f'r18c-new-without-a-request-{name}',
            ended,
            'noted',
            [f'response: {NEW_WITHOUT_REQUEST}'],
            ['read t1'],
            body=body,
        )
        for name, body in (('alone', '/new'), ('blank', '/new   '))
    ],
    # R18c: not `/new`, so R19's path: a reply to the waiting task, its text the body as it came
    *[
        Case(
            f'r18c-not-new-{name}',
            asked,
            'forwarded',
            [GOT_IT],
            ['read t1', 'reply t1'],
            body=body,
            check=lambda w, body=body: replied_with(w, body),
        )
        for name, body in (
            ('news', '/news'),
            ('after-a-space', ' /new'),
            ('capitalized', '/New'),
            ('a-hyphen', '/new-ish idea'),
            ('a-full-stop', '/new.'),
        )
    ],
    # R18c, R20: refused while the session's task runs or waits, as the spec's note, which keeps the session open
    Case(
        'r18c-new-while-running',
        lambda w: w.task('running'),
        'noted',
        [f'thought: {ALREADY_RUNNING.format(url=THIS_URL, task="{t1}")}'],
        ['read t1'],
        body='/new x',
    ),
    Case(
        'r18c-new-while-waiting',
        asked,
        'noted',
        [f'elicitation: {ALREADY_RUNNING.format(url=THIS_URL, task="{t1}")}'],
        ['read t1'],
        body='/new x',
    ),
    Case(
        'r18c-new-refused-for-another-session',
        lambda w: (ended(w), w.task('running', session=OTHER_SESSION)),
        'noted',
        [f'response: {ALREADY_RUNNING.format(url=OTHER_URL, task="{t2}")}'],
        ['read t1', 'read t2'],
        body='/new x',
    ),
    Case(
        'r18c-new-while-waiting-for-a-repo',
        waiting_for_repo,
        'noted',
        [f'elicitation[select]: {WHICH_REPO}'],
        ['repos'],
        body='/new alpha',
        check=lambda w: session_waits(w, True, '@factory Fix the sweep'),
    ),
    Case(
        'r18c-another-users-new',
        lambda w: w.task('running'),
        'noted',
        [f'thought: {OWNER_ONLY}'],
        ['read t1'],
        body='/new x',
        prompt=other_user(),
    ),
    # R19: a reply for each task state
    Case('r19-waiting', asked, 'forwarded', [GOT_IT], ['read t1', 'reply t1']),
    Case('r19-running', lambda w: w.task('running'), 'noted', [f'thought: {JOB_RUNNING}'], ['read t1']),
    # R19, D24: a `done` or `failed` task goes by the issue's state; a closed issue's reply goes to R20
    *[
        Case(
            f'r19-{state}-goes-to-r20',
            lambda w, state=state: (ended(w, state), issue_in(w, 'completed')),
            'started',
            [],
            ['read t1', 'submit'],
            check=lambda w: (
                submitted(w, 'alpha', 'It follows task', 'please go on'),
                started(w),
                state_reads(w, 1),
            ),
        )
        for state in ('done', 'failed')
    ],
    Case(
        'r19-cancelled-goes-to-r20',
        lambda w: ended(w, 'cancelled'),
        'started',
        [],
        ['read t1', 'submit'],
        check=lambda w: (submitted(w, 'alpha', 'It follows task', 'please go on'), started(w), state_reads(w, 0)),
    ),
    # D24: while the issue is open, the reply goes to the ended task, as to a waiting one
    *[
        Case(
            f'd24-{state}-continues-while-the-issue-is-{kind}',
            lambda w, state=state, kind=kind: (ended(w, state), issue_in(w, kind)),
            'forwarded',
            [GOT_IT],
            ['read t1', 'reply t1'],
            check=lambda w: (replied_with(w, 'please go on'), state_reads(w, 1)),
        )
        for state in ('done', 'failed')
        for kind in ('triage', 'backlog', 'unstarted', 'started', 'duplicate')
    ],
    *[
        Case(
            f'd24-{state}-a-new-task-once-the-issue-is-canceled',
            lambda w, state=state: (ended(w, state), issue_in(w, 'canceled')),
            'started',
            [],
            ['read t1', 'submit'],
            check=lambda w: (
                submitted(w, 'alpha', 'It follows task', 'please go on'),
                started(w),
                state_reads(w, 1),
            ),
        )
        for state in ('done', 'failed')
    ],
    # D24, D19: the issue's unfinished task in another session first, with no read of its state
    *[
        Case(
            f'd24-{state}-d19-before-the-state',
            lambda w, state=state: (ended(w, state), w.task('running', session=OTHER_SESSION)),
            'noted',
            [f'response: {ALREADY_RUNNING.format(url=OTHER_URL, task="{t2}")}'],
            ['read t1', 'read t2'],
            check=lambda w: state_reads(w, 0),
        )
        for state in ('done', 'failed')
    ],
    # D24, R26: Linear's error on the read refuses the prompt
    Case(
        'd24-r26-no-such-issue',
        lambda w: (ended(w), issue_in(w, None)),
        'refused',
        [f'response: {READ_FAILED.format(message="no such issue")}'],
        ['read t1'],
        check=lambda w: state_reads(w, 1),
    ),
    Case(
        'r19-a-422',
        lambda w: (asked(w), w.api.fail('reply', api_answer(422, 'the reply is above 64 KiB of UTF-8'))),
        'refused',
        ['elicitation: The factory refused it: the reply is above 64 KiB of UTF-8'],
        ['read t1', 'reply t1'],
    ),
    Case(
        'r19-a-409',
        lambda w: (asked(w), w.api.fail('reply', api_answer(409, 'a job of the task is queued or running'))),
        'noted',
        ['elicitation: The factory refused it: a job of the task is queued or running'],
        ['read t1', 'reply t1'],
    ),
    # a note's type for each task state
    *[
        Case(
            f'a-notes-type-{state}',
            lambda w, state=state: w.task(state),
            'noted',
            [f'{kind}: {OWNER_ONLY}'],
            ['read t1'],
            prompt=other_user(),
        )
        for state, kind in (
            ('running', 'thought'),
            ('waiting', 'elicitation'),
            ('done', 'response'),
            ('failed', 'response'),
            ('cancelled', 'response'),
        )
    ],
    # D6, D24, D19
    Case(
        'd6-in-a-new-session',
        lambda w: w.task('running', session=OTHER_SESSION),
        'noted',
        [RECEIVED, f'response: {ALREADY_RUNNING.format(url=OTHER_URL, task="{t1}")}'],
        ['read t1'],
    ),
    Case(
        'd6-in-an-old-session',
        lambda w: (ended(w), w.task('running', session=OTHER_SESSION)),
        'noted',
        [f'response: {ALREADY_RUNNING.format(url=OTHER_URL, task="{t2}")}'],
        ['read t1', 'read t2'],
    ),
    Case(
        'd4-after-it',
        lambda w: (ended(w), ended(w, 'cancelled', session=OTHER_SESSION, repo='delta'), issue_in(w, 'completed')),
        'started',
        [],
        ['read t1', 'read t2', 'submit'],
        check=lambda w: submitted(w, 'delta', 'It follows task {t2}'.format(**w.shorts()), 'which is cancelled'),
    ),
    Case(
        'd24-after-it-while-the-issue-is-open',
        lambda w: (ended(w), ended(w, 'cancelled', session=OTHER_SESSION, repo='delta')),
        'forwarded',
        [GOT_IT],
        ['read t1', 'read t2', 'reply t1'],
        check=lambda w: (replied_with(w, 'please go on'), state_reads(w, 1)),
    ),
    Case(
        'a-new-session-on-an-ended-task',
        lambda w: ended(w, session=OTHER_SESSION),
        'started',
        [RECEIVED],
        ['read t1', 'submit'],
        check=lambda w: (submitted(w, 'alpha', 'It follows task'), started(w), state_reads(w, 0)),
    ),
    Case(
        'a-mention-with-no-task',
        nothing,
        'started',
        [RECEIVED],
        ['repos', 'submit'],
        body='@factory fix the sweep',
        check=lambda w: (submitted(w, 'alpha', '\nfix the sweep\n', absent=('@factory', 'It follows')), started(w)),
    ),
    # linear D27: the options again after a note, once they were shown
    Case(
        'd27-a-409-on-a-reply',
        lambda w: (
            asked(w, buttons=True),
            w.api.fail('reply', api_answer(409, 'a job of the task is queued or running')),
        ),
        'noted',
        ['elicitation: The factory refused it: a job of the task is queued or running', BUTTONS],
        ['read t1', 'reply t1'],
        check=shown_again,
    ),
    Case(
        'd27-new-while-waiting',
        lambda w: asked(w, buttons=True),
        'noted',
        [f'elicitation: {ALREADY_RUNNING.format(url=THIS_URL, task="{t1}")}', BUTTONS],
        ['read t1'],
        body='/new x',
        check=shown_again,
    ),
    Case(
        'd27-another-users-reply',
        lambda w: asked(w, buttons=True),
        'noted',
        [f'elicitation: {OWNER_ONLY}', BUTTONS],
        ['read t1'],
        prompt=other_user(),
        check=shown_again,
    ),
    Case(
        'd27-a-reply-with-21-uploads',
        asked_with_21_uploads,
        'refused',
        [f'elicitation: The factory refused it: {UPLOAD_URLS[20]}: {TOO_MANY}', BUTTONS],
        ['read t1'],
        body=TWENTY_ONE,
        check=shown_again,
    ),
    Case(
        'd27-r18a-after-the-options-went-out',
        lambda w: asked(w, posted_at=t0_plus(30), buttons=True),
        'noted',
        [f'elicitation: {BEFORE_QUESTION}', BUTTONS],
        ['read t1'],
        check=shown_again,
    ),
    # linear D27: no options after the note
    Case(
        'd27-not-when-the-question-names-no-job',
        lambda w: asked(w, approves=False, buttons=True),
        'noted',
        [f'elicitation: {ALREADY_RUNNING.format(url=THIS_URL, task="{t1}")}'],
        ['read t1'],
        body='/new x',
    ),
    Case(
        'd27-not-r18a-before-the-options-went-out',
        lambda w: asked(w, posted_at=t0_plus(30)),
        'noted',
        [f'elicitation: {BEFORE_QUESTION}'],
        ['read t1'],
    ),
    Case(
        'd27-not-while-the-task-runs',
        lambda w: w.update(asked(w, buttons=True), state='running'),
        'noted',
        [f'thought: {JOB_RUNNING}'],
        ['read t1'],
    ),
    Case(
        'd27-not-once-the-task-ended',
        lambda w: w.update(asked(w, buttons=True), state='done'),
        'noted',
        [f'response: {OWNER_ONLY}'],
        ['read t1'],
        prompt=other_user(),
    ),
    Case(  # R13's note is an `elicitation` here because the session waits for a repo; its task doesn't wait
        'd27-not-while-the-session-waits-for-a-repo',
        lambda w: (waiting_for_repo(w), w.update(asked(w, buttons=True), state='done')),
        'noted',
        [f'elicitation: {OWNER_ONLY}'],
        ['read t1'],
        prompt=other_user(),
    ),
]


async def handle(w: World, case: Case) -> str:
    worker = await w.started()
    case.given(w)
    prompt = w.prompt(case.body, **case.prompt)
    await worker.round()
    return prompt.id


@pytest.mark.parametrize('case', CASES, ids=lambda case: case.id)
async def test_r11_to_r20_table(world: World, case: Case) -> None:
    """A3: every row, through a round: the outcome, the posts and the API's calls."""
    prompt_id = await handle(world, case)
    names = world.shorts() | {f'{name}id': str(task_id) for task_id, name in world.api.names.items()}
    assert world.outcome(prompt_id) == case.outcome
    assert world.posts() == [post.format(**names) for post in case.posts]
    assert world.api.ops() == case.api
    for _, _, body in world.api.requests:
        assert body is None or body['source'] == 'linear'
    if case.check is not None:
        case.check(world)


@pytest.mark.parametrize(
    ('fields', 'expected'),
    [
        ({'signal': 'stop', 'body': 'stop'}, True),
        ({'signal': 'stop', 'body': ''}, True),
        ({'body': '/stop'}, True),
        ({'body': '/stop now'}, True),
        ({'body': '/stop\nplease'}, True),
        ({'body': '/stop\t'}, True),
        ({'body': '/stopped'}, False),
        ({'body': '/stops'}, False),
        ({'body': 'stop'}, False),
        ({'body': ' /stop'}, False),
        ({'body': '/Stop'}, False),
        ({'body': 'please /stop'}, False),
        ({'signal': 'select', 'body': 'alpha'}, False),
    ],
)
def test_d21_is_stop(fields: dict[str, Any], expected: bool) -> None:
    """R16, D21: the signal, or a body that starts with `/stop` followed by white space or the end;
    anchored, case-sensitive, nothing stripped."""
    assert is_stop(prompt_row(SESSION, **fields)) is expected


async def test_d21_the_stop_options_value_is_a_stop(world: World) -> None:
    """R28 item 4, D21: a click on the Stop option under a question puts its value into the reply box, which is a
    stop: the waiting task is cancelled, "Stopped in Linear"."""
    [stop_option] = [option for option in options()['options'] if option['label'] == 'Stop']
    assert is_stop(prompt_row(SESSION, body=stop_option['value']))
    worker = await world.started()
    asked(world)
    prompt = world.prompt(stop_option['value'])
    await worker.round()
    assert world.outcome(prompt.id) == 'forwarded'
    assert world.api.ops() == ['read t1', 'cancel t1']
    cancelled('t1')(world)


async def test_r11_records_no_session_and_r15_records_it_after_the_thought(world: World) -> None:
    """R11 records nothing; R15's thought first, then the session; an R8 failure of the thought leaves the session
    unrecorded, so the next try posts it again."""
    worker = await world.started()
    world.prompt(at=START - timedelta(seconds=1))
    world.linear.fail('AgentActivityCreate', graphql_error('Rate limit exceeded', 'RATELIMITED'))
    prompt = world.prompt('Fix it')
    await worker.round()
    assert world.record.tables.sessions == {}
    assert world.outcome(prompt.id) is None
    await worker.tick()
    assert world.outcome(prompt.id) == 'started'
    session = world.record.tables.sessions[SESSION]
    assert (session.url, session.issue_id, session.creator_id) == (session_url(SESSION), ISSUE, prompt.user_id)
    assert world.posts() == [RECEIVED, RUNNING_LINE]  # the tick's pass reads the new task (R34)


# --- R18a (D19) ---


async def test_r18a_written_before_the_question_or_the_end(world: World) -> None:
    """R18a: an approval and a reply written while the task ran, handled once it waits on a question not yet posted,
    get the note and go no further; after the question was posted they go on. A reply written after a task's end and
    before that end was posted, for each end, gets the note; the link's `seen_seq` goes back to -1 (A3: the pass
    posts what is missing)."""
    worker = await world.started()
    task_id = asked(world, posted_at=None)
    early = [world.prompt('/approve'), world.prompt('a reply')]
    await worker.round()
    assert [world.outcome(p.id) for p in early] == ['noted', 'noted']
    assert world.posts() == [f'elicitation: {BEFORE_QUESTION}'] * 2
    assert world.record.tables.links[task_id].seen_seq == -1
    assert world.api.ops() == ['read t1', 'read t1']

    question = world.api.tasks[task_id]['messages'][-1]['id']
    world.post(question_key(UUID(question)), t0_plus(30))
    after = world.prompt('/approve', at=t0_plus(31))
    await worker.round()
    assert world.outcome(after.id) == 'forwarded'
    late = world.prompt('/approve', at=t0_plus(29))  # written before the question reached the chat
    await worker.round()
    assert world.outcome(late.id) == 'noted'


@pytest.mark.parametrize('state', ['done', 'failed', 'cancelled'])
async def test_r18a_a_reply_before_the_end_was_posted(world: World, state: str) -> None:
    """R18a before R19 (D24): the note, with no read of the issue's state; once the end was posted, a reply goes on,
    here to a new task, the issue closed."""
    worker = await world.started()
    issue_in(world, 'completed')
    task_id = ended(world, state, posted=False)
    world.record.tables.links[task_id] = world.record.tables.links[task_id].model_copy(update={'seen_seq': 7})
    reply = world.prompt('one more thing')
    await worker.round()
    assert world.outcome(reply.id) == 'noted'
    assert world.posts() == [f'response: {BEFORE_END}']
    assert world.record.tables.links[task_id].seen_seq == -1
    assert world.api.ops() == ['read t1']
    state_reads(world, 0)
    world.post(end_key(task_id, world.ended_at(task_id)), t0_plus(60))
    later = world.prompt('one more thing', at=t0_plus(61))
    await worker.round()
    assert world.outcome(later.id) == 'started'


@pytest.mark.parametrize('failure', [server_error(), too_many()], ids=['5xx', '429'])
async def test_d24_a_state_read_failing_for_now_holds_the_session_back(world: World, failure: Any) -> None:
    """R19, D24, R8: the read of the issue's state failing for now leaves the reply unhandled and holds back the
    session's next prompt; the next tick, Linear back, forwards both, in their order."""
    worker = await world.started()
    ended(world)
    world.linear.fail('IssueState', failure)
    reply = world.prompt('one more thing')
    later = world.prompt('and another')
    await worker.round()
    assert world.outcome(reply.id) is None
    assert world.outcome(later.id) is None
    assert world.api.ops() == ['read t1']
    assert world.posts() == []
    await worker.tick()
    assert (world.outcome(reply.id), world.outcome(later.id)) == ('forwarded', 'forwarded')
    assert [body['text'] for body in world.api.bodies('reply')] == ['one more thing', 'and another']


def t0_plus(seconds: float) -> datetime:
    """A prompt's time: the world's prompts are written from the tests' T0 on, a second apart."""
    return T0 + timedelta(seconds=seconds)


def fixture_prompt(w: World, name: str) -> Any:
    """The fixture's prompt as the webhook stores it, stored."""
    row, missing = prompt_of(load_payload(name), w.clock())
    assert row is not None, missing
    w.record.tables.prompts[row.id] = row
    return row


def fixture_world(w: World) -> None:
    w.issues[FIXTURE_ISSUE] = issue_node(
        FIXTURE_ISSUE, 'ENG-223', title='test issue', description='test the linear integration', labels=('Other',)
    )


@pytest.mark.parametrize(
    ('posted', 'outcome'), [(datetime(2026, 11, 8, 21, 38, tzinfo=UTC), 'noted'), (None, 'started')]
)
async def test_r18a_judges_the_held_reply_by_its_createdat(world: World, posted: datetime | None, outcome: str) -> None:
    """R18a, O5, R6: the held reply was written at 21:36:55 and released at 21:39:35. The task's end, posted at 21:38,
    reached the chat after it was written: the note, a `response`. With the end posted before it was written, it goes
    on, and with the issue closed (D24) to R20, which starts a follow-up."""
    fixture_world(world)
    world.linear.issue_states[FIXTURE_ISSUE] = STATE_OF_TYPE['completed']
    worker = await world.started()
    task_id = world.task('done', session=FIXTURE_SESSION, issue=FIXTURE_ISSUE, linear_issue='ENG-223', repo='delta')
    world.record.tables.sessions[FIXTURE_SESSION] = world.record.tables.sessions[FIXTURE_SESSION].model_copy(
        update={'issue_identifier': 'ENG-223', 'url': session_url(FIXTURE_SESSION)}
    )
    key_at = posted or datetime(2026, 11, 8, 21, 36, tzinfo=UTC)
    world.post(end_key(task_id, world.ended_at(task_id)), key_at, FIXTURE_SESSION)
    prompt = fixture_prompt(world, HELD_REPLY)
    assert prompt.created_at == datetime(2026, 11, 8, 21, 36, 55, 505000, tzinfo=UTC)
    await worker.round()
    assert world.outcome(prompt.id) == outcome
    if outcome == 'noted':
        assert world.posts() == [f'response: {BEFORE_END}']
        assert world.record.tables.links[task_id].seen_seq == -1
    else:
        [body] = world.api.bodies('submit')
        assert (body['repo'], body['linear_issue']) == ('delta', 'ENG-223')
        assert "\nhey, what's up\n" in body['prompt']


async def test_the_stop_fixture_cancels_and_is_forwarded_with_no_post(world: World) -> None:
    """R16, R6, A3: the spike's stop, with a running task in its session: the cancel, `forwarded`, no post (the
    pass posts the end)."""
    fixture_world(world)
    worker = await world.started()
    world.task('running', session='3aae48be-c0c0-4295-92fc-d34a3fbc0717', issue=FIXTURE_ISSUE)
    prompt = fixture_prompt(world, STOP)
    await worker.round()
    assert world.outcome(prompt.id) == 'forwarded'
    assert world.posts() == []
    assert world.api.ops() == ['read t1', 'cancel t1']


async def test_a_mention_from_the_fixture_starts_a_task(world: World) -> None:
    """A3, A4, O4: the mention's `created`, on an issue with no task: R15's thought, then the task, its request
    without the leading `@factory`; the issue's labels name no repo, so it waits for one first."""
    fixture_world(world)
    worker = await world.started()
    prompt = fixture_prompt(world, MENTION)
    await worker.round()
    assert world.outcome(prompt.id) == 'noted'
    assert world.posts() == ['thought: Received, looking at ENG-223.', f'elicitation[select]: {WHICH_REPO}']
    session = world.record.tables.sessions[FIXTURE_SESSION]
    assert (session.waits_for_repo, session.request) == (True, prompt.body)  # R23: R22 stores the raw body
    reply = world.prompt('alpha', session_id=FIXTURE_SESSION, issue_id=FIXTURE_ISSUE, issue_identifier='ENG-223')
    await worker.round()
    assert world.outcome(reply.id) == 'started'
    [body] = world.api.bodies('submit')
    assert body['linear_issue'] == 'ENG-223'
    assert '\nO4 test: read this comment and say what it asks\n' in body['prompt']
    assert '@factory' not in body['prompt']
    assert '# ENG-223: test issue' in body['prompt']
    assert 'test the linear integration' in body['prompt']


# --- R10 (D25): each write carries the ID of its key; one that landed isn't sent again ---


async def test_each_write_carries_the_id_of_its_key(world: World) -> None:
    """R10, D25: a task's, a reply's, an approval's and each of a stop's cancels' `request_id` is R25's ID of
    `api-task:`, `api-reply:`, `api-approval:` and `api-cancel:<activity id>:<task id>`."""
    worker = await world.started()
    world.session()
    start = world.prompt('Fix it')
    await worker.round()
    [submitted_body] = world.api.bodies('submit')
    assert submitted_body['request_id'] == str(post_id(f'api-task:{start.id}'))
    task_id = UUID(submitted_body['request_id'])
    shape = job_view('shape')
    question = message_view('question', START, approves_job_id=shape['id'])
    world.update(task_id, state='waiting', jobs=[shape], messages=[question])
    world.post(question_key(UUID(question['id'])), START)
    approve = world.prompt('/approve')
    reply = world.prompt('one more thing')
    await worker.round()
    other = world.task('running')
    stop = world.prompt('stop', signal='stop')
    await worker.round()
    assert [body['request_id'] for body in world.api.bodies('approve')] == [str(post_id(f'api-approval:{approve.id}'))]
    assert [body['request_id'] for body in world.api.bodies('reply')] == [str(post_id(f'api-reply:{reply.id}'))]
    assert [body['request_id'] for body in world.api.bodies('cancel')] == [
        str(post_id(f'api-cancel:{stop.id}:{task_id}')),
        str(post_id(f'api-cancel:{stop.id}:{other}')),
    ]


@pytest.mark.parametrize('after', ['running', 'waiting-on-a-newer-question', 'unchanged'])
@pytest.mark.parametrize('body', ['a reply', '/approve'])
async def test_d25_a_reply_and_an_approval_on_the_timeline_are_forwarded_with_no_call(
    world: World, body: str, after: str
) -> None:
    """R10, D25: a reply or an approval that landed on a try whose answer was lost (the API acted, then the answer was
    lost) is found by its ID on the task's timeline at the next try, after a restart here: `forwarded`, with "Got
    it.", and no second call, before R18a's check and R19's state rules, so also once the task runs, or waits on a
    newer question not yet posted. The lost answer got R21's notice once (D31)."""
    worker = await world.started()
    task_id = asked(world)
    operation = 'approve' if body == '/approve' else 'reply'
    world.api.fail(operation, api_lost())
    prompt = world.prompt(body)
    await worker.round()
    assert world.outcome(prompt.id) is None
    landed = world.api.tasks[task_id]['messages']
    if after == 'running':
        world.update(task_id, state='running')
    elif after == 'waiting-on-a-newer-question':
        world.update(task_id, messages=[*landed, message_view('question', T0, text='What now?')])
    restarted = await world.started()
    await restarted.round()
    assert world.outcome(prompt.id) == 'forwarded'
    assert world.posts() == [f'thought: {API_DOWN}', GOT_IT]
    assert world.api.ops().count(f'{operation} t1') == 1


# --- A4: R21 to R23 ---


LISTED = ['web-app', 'alpha', 'omega']  # linear A12: `GET /repos`'s names, which differ from the fixture's repos.toml
FIVE_SECONDS = {'connect': 5.0, 'read': 5.0, 'write': 5.0, 'pool': 5.0}  # R7


def which_repo_options(w: World) -> Any:
    """The `signalMetadata` of R22's question, the newest activity."""
    question = w.activities()[-1]
    assert (question['content'], question['signal']) == ({'type': 'elicitation', 'body': WHICH_REPO}, 'select')
    return question['signalMetadata']


def options_of(*names: str) -> dict[str, Any]:
    return {'options': [{'label': n, 'value': n} for n in names]}


@pytest.mark.parametrize(
    ('labels', 'listed', 'names'),
    [
        ((), LISTED, ('alpha', 'omega', 'web-app')),
        (('repo:alpha', 'repo:omega'), LISTED, ('alpha', 'omega', 'web-app')),  # two
        (('repo:unknown',), LISTED, ('alpha', 'omega', 'web-app')),
        (('repo:beta',), LISTED, ('alpha', 'omega', 'web-app')),  # only the fixture's repos.toml holds it
        (('repo:alpha',), [], ()),  # an empty list is an answer
    ],
    ids=['none', 'two', 'unknown', 'the-files-alone', 'an-empty-list'],
)
async def test_the_options_of_which_repo(
    world: World, labels: tuple[str, ...], listed: list[str], names: tuple[str, ...]
) -> None:
    """A12, R22, R49, D33: no label, two, an unknown name, a name only the fixture's repos.toml holds, and any label
    when the list is empty: the session waits, with the request stored, and the question has one option per name
    `GET /repos` lists, sorted, read once, with R7's 5 seconds."""
    world.api.repos = listed
    world.issues[ISSUE] = issue_node(labels=labels)
    worker = await world.started()
    prompt = world.prompt('Fix it')
    await worker.round()
    assert world.outcome(prompt.id) == 'noted'
    assert which_repo_options(world) == options_of(*names)
    session_waits(world, True, 'Fix it')
    assert world.api.ops() == ['repos']
    assert world.api.timeouts == [('repos', FIVE_SECONDS)]


async def test_a_repo_label_chooses_a_listed_repo_in_any_case(world: World) -> None:
    """A12, R22, R49: a label naming a repo `GET /repos` lists, in any case, chooses it, by the name as listed."""
    world.api.repos = ['omega', 'Web-App']
    world.issues[ISSUE] = issue_node(labels=('Repo:OMEGA',))
    worker = await world.started()
    world.session()
    prompt = world.prompt('Fix it')
    await worker.round()
    assert world.outcome(prompt.id) == 'started'
    submitted(world, 'omega', '\nFix it\n')
    assert world.api.ops() == ['repos', 'submit']


async def test_r17_checks_a_typed_name_against_the_read_for_that_body(world: World) -> None:
    """A12, R17, R49, D33: a list that changes while the session waits, with no restart: a typed name is checked
    against the names read for that body, and the question comes again with them, the request unchanged; a name of
    the new list starts the stored request."""
    worker = await waits_for_a_repo(world, 'Fix it')
    world.api.repos = ['omega']
    typed = world.prompt('alpha')
    await worker.round()
    assert world.outcome(typed.id) == 'noted'
    assert which_repo_options(world) == options_of('omega')
    session_waits(world, True, 'Fix it')
    chosen = world.prompt(' omega\n')
    await worker.round()
    assert world.outcome(chosen.id) == 'started'
    submitted(world, 'omega', '\nFix it\n')
    assert world.api.ops() == ['repos', 'repos', 'repos', 'submit']


def fails(failure: Any) -> Callable[[World], None]:
    return lambda w: w.api.fail('repos', failure)


REPOS_FAILURES = [  # R49, R8: each answer but a 200 that reads as api R35's, and whether it gets R21's notice
    pytest.param(fails(api_refused()), True, id='no-answer'),
    pytest.param(fails(api_answer(503, 'the database does not answer')), True, id='5xx'),
    pytest.param(fails(api_token_refused()), True, id='401'),
    pytest.param(fails(api_answer(404, 'Not Found')), False, id='404'),  # an API before M12's step 3
    pytest.param(fails(api_answer(200, 'no list')), False, id='an-object-without-repos'),
    pytest.param(fails(api_text(200, 'not JSON')), False, id='not-json'),
    pytest.param(lambda w: setattr(w.api, 'repos', [5]), False, id='a-name-not-a-string'),
]


@pytest.mark.parametrize(('broken', 'notice'), REPOS_FAILURES)
async def test_a_failing_read_of_the_repos_fails_r22s_start_for_now(
    world: World, broken: Callable[[World], None], notice: bool
) -> None:
    """A12, R22, R49, R8, R21: the prompt stays unhandled, no wait begun, no request stored, nothing submitted; R21's
    notice for no answer, a 5xx and a 401 alone. The next tick starts the task once the read passes."""
    worker = await world.started()
    world.session()
    broken(world)
    prompt = world.prompt('Fix it')
    await worker.round()
    assert world.outcome(prompt.id) is None
    session_waits(world, False)
    assert world.api.ops() == ['repos']
    assert world.posts() == ([f'thought: {API_DOWN}'] if notice else [])
    world.api.repos = ['alpha', 'beta', 'delta', 'gamma']
    await worker.tick()
    assert world.outcome(prompt.id) == 'started'


@pytest.mark.parametrize(('broken', 'notice'), REPOS_FAILURES)
async def test_a_failing_read_of_the_repos_leaves_r17s_body_unhandled(
    world: World, broken: Callable[[World], None], notice: bool
) -> None:
    """A12, R17, R49, R8, R21: the typed name stays unhandled, the wait and the request as they are; R21's notice for
    no answer, a 5xx and a 401 alone. The next tick takes the name once the read passes."""
    worker = await waits_for_a_repo(world, 'Fix it')
    broken(world)
    click = world.prompt('alpha')
    await worker.round()
    assert world.outcome(click.id) is None
    session_waits(world, True, 'Fix it')
    assert world.api.ops() == ['repos', 'repos']
    assert world.posts()[2:] == ([f'thought: {API_DOWN}'] if notice else [])
    world.api.repos = ['alpha', 'beta', 'delta', 'gamma']
    await worker.tick()
    assert world.outcome(click.id) == 'started'
    session_waits(world, False)


async def test_a_repo_from_r17_and_from_the_newest_task(world: World) -> None:
    """R21: R17's repo over the labels; else the issue's newest task's (D24) over the labels, with no read of the
    repos (R49); else the labels. The issue is closed, so that the reply starts a task (D24)."""
    worker = await world.started()
    issue_in(world, 'completed')
    ended(world, repo='gamma')
    ended(world, repo='beta')
    prompt = world.prompt('again')
    await worker.round()
    assert world.outcome(prompt.id) == 'started'
    submitted(world, 'beta')
    assert 'repos' not in world.api.ops()


# --- R22a (D32): the playbook a label names ---


@pytest.mark.parametrize(
    ('labels', 'playbook'),
    [
        (('repo:alpha',), 'software-change'),
        (('repo:alpha', 'playbook:small-change'), 'small-change'),
        (('Playbook:Small-Change', 'repo:alpha'), 'small-change'),
    ],
    ids=['none', 'one-beside-a-repo-label', 'in-capitals'],
)
async def test_a_playbook_label_chooses_the_tasks_playbook(
    world: World, labels: tuple[str, ...], playbook: str
) -> None:
    """A4, R22a, R21, D32: without a playbook label the task is `software-change`; with one, beside the `repo:` label
    that names its repo, the playbook it names, in lower case."""
    world.issues[ISSUE] = issue_node(labels=labels)
    worker = await world.started()
    world.session()
    prompt = world.prompt('Fix it')
    await worker.round()
    assert world.outcome(prompt.id) == 'started'
    submitted(world, 'alpha', '\nFix it\n', playbook=playbook)


TWO = ('playbook:small-change', 'Playbook:question')  # R22a: two playbooks named
TWO_REFUSED = 'error: ' + TASK_REFUSED.format(
    detail=TWO_PLAYBOOKS.format(labels='`playbook:small-change`, `Playbook:question`')
)


async def test_two_playbook_labels_start_nothing(world: World) -> None:
    """A4, R22a: two playbooks named: no `POST /tasks`, an `error` activity naming the labels and saying to leave one
    and send the request again, the prompt `refused`, and no wait for a repo begins, though no label names one; the
    repos aren't read (A12, R49)."""
    world.issues[ISSUE] = issue_node(labels=TWO)
    worker = await world.started()
    world.session()
    prompt = world.prompt('Fix it')
    await worker.round()
    assert world.outcome(prompt.id) == 'refused'
    assert world.posts() == [TWO_REFUSED]
    assert world.api.ops() == []
    session_waits(world, False)


async def test_two_playbook_labels_end_the_wait_for_a_repo(world: World) -> None:
    """A4, R22a, R21: the session waits for a repo, and the labels then name two playbooks: the click on a repo starts
    nothing, the `error` activity says the request is dropped, and the wait and the stored request go, as for any
    refused start."""
    worker = await waits_for_a_repo(world, 'Fix it')
    world.issues[ISSUE] = issue_node(labels=TWO)
    click = world.prompt('alpha')
    await worker.round()
    assert world.outcome(click.id) == 'refused'
    assert world.posts()[-1] == TWO_REFUSED + REQUEST_DROPPED
    session_waits(world, False)
    assert 'submit' not in world.api.ops()


async def test_an_unknown_playbook_label_is_sent_and_the_apis_refusal_shown(world: World) -> None:
    """A4, R22a, D32, R21: the adapter knows no list of playbooks: the name goes as it is, and the API's 4xx is R21's
    `error` activity with its detail."""
    world.issues[ISSUE] = issue_node(labels=('repo:alpha', 'playbook:nope'))
    detail = "no playbook 'nope': recorded: job, question, small-change, software-change"
    world.api.fail('submit', api_answer(422, detail))
    worker = await world.started()
    world.session()
    prompt = world.prompt('Fix it')
    await worker.round()
    assert world.outcome(prompt.id) == 'refused'
    assert world.posts() == [f'error: {TASK_REFUSED.format(detail=detail)}']
    [body] = world.api.bodies('submit')
    assert body['playbook'] == 'nope'


async def test_each_task_of_the_issue_reads_the_label_again(world: World) -> None:
    """A4, R22a, D32: the label is read for every task started from the issue: a follow-up of a `software-change` task
    starts `small-change` while the issue has the label, and the next follow-up `software-change` once it is gone."""
    worker = await world.started()
    ended(world)  # a software-change task of the issue, done
    world.issues[ISSUE] = issue_node(labels=('repo:alpha', 'playbook:small-change'))
    first = world.prompt('/new name the exit code')
    await worker.round()
    assert world.outcome(first.id) == 'started'
    task_id = list(world.api.names)[-1]
    world.update(task_id, state='done', ended_at=T0 + timedelta(minutes=1))
    world.post(end_key(task_id, world.ended_at(task_id)), T0 + timedelta(minutes=2))
    world.issues[ISSUE] = issue_node(labels=('repo:alpha',))
    second = world.prompt('/new and log it', at=T0 + timedelta(minutes=3))
    await worker.round()
    assert world.outcome(second.id) == 'started'
    assert [body['playbook'] for body in world.api.bodies('submit')] == ['small-change', 'software-change']


async def test_a_4xx_on_post_tasks_is_an_error_activity_and_refused(world: World) -> None:
    """R21, R10: the API's 4xx is an `error` activity with its detail; when the activity fails for now, the record
    keeps nothing of the answer, and the next try asks the API again with the same ID and posts it once."""
    worker = await world.started()
    world.session()
    world.api.fail('submit', api_answer(422, 'the prompt is above 64 KiB of UTF-8'), times=2)
    world.linear.fail('AgentActivityCreate', graphql_error('Service unavailable', 'RATELIMITED'))
    prompt = world.prompt('Fix it')
    await worker.round()
    assert world.outcome(prompt.id) is None
    await worker.tick()
    assert world.outcome(prompt.id) == 'refused'
    assert world.posts() == ['error: The factory refused the task: the prompt is above 64 KiB of UTF-8']
    assert world.api.ops() == ['repos', 'submit'] * 2  # R49: the names read at each try
    first, second = world.api.bodies('submit')
    assert first['request_id'] == second['request_id']
    session_waits(world, False)  # R21: a session that never waited for a repo, so nothing was dropped


async def test_a_request_above_64_kib_is_refused_by_the_api(world: World) -> None:
    """R23: a request still above 64 KiB is sent, and the API's 422 is R21's `error` activity."""
    worker = await world.started()
    world.session()
    prompt = world.prompt('x' * (64 * 1024 + 1))
    await worker.round()
    assert world.outcome(prompt.id) == 'refused'
    assert world.posts() == ['error: The factory refused the task: the prompt is above 64 KiB of UTF-8']
    session_waits(world, False)  # R21: a session that never waited for a repo, so nothing was dropped


# --- R21: a refused start while the session waits for a repo (R22) ---

BIG = 'x' * (64 * 1024 + 1)  # a request the API refuses: the task's prompt above 64 KiB of UTF-8 (api R5)
DROPPED = (
    'error: The factory refused the task: the prompt is above 64 KiB of UTF-8 The request is dropped; send a new one.'
)


async def waits_for_a_repo(w: World, request: str) -> Worker:
    """R22: an issue with no `repo:` label, and a first prompt whose request the session stores while it waits."""
    w.issues[ISSUE] = issue_node(labels=())
    worker = await w.started()
    first = w.prompt(request)
    await worker.round()
    assert w.outcome(first.id) == 'noted'
    assert w.posts() == [RECEIVED, f'elicitation[select]: {WHICH_REPO}']
    session_waits(w, True, request)
    return worker


async def test_a_refused_start_ends_the_wait_for_a_repo(world: World) -> None:
    """R21, R17, R22, A4: a click on a repo sends the stored request, which the API refuses with a 422: the wait ends
    and the request goes, and the `error` activity says so. A new message, the old button's value again, is then a
    new request: no second `POST /tasks`, and R22 stores it and asks for the repo again."""
    worker = await waits_for_a_repo(world, BIG)
    click = world.prompt('alpha')
    await worker.round()
    assert world.outcome(click.id) == 'refused'
    assert world.posts()[-1] == DROPPED
    session_waits(world, False)
    again = world.prompt('alpha')
    await worker.round()
    assert world.outcome(again.id) == 'noted'
    assert world.api.ops() == ['repos', 'repos', 'submit', 'repos']  # R22's, R17's, then R22's again (R49)
    session_waits(world, True, 'alpha')
    assert world.posts()[2:] == [DROPPED, f'elicitation[select]: {WHICH_REPO}']


@pytest.mark.parametrize(
    'failure',
    [api_read_timeout(), api_dropped(), api_lost(httpx.ReadTimeout), api_lost(httpx.RemoteProtocolError)],
    ids=['read-timeout', 'dropped', 'lost-after-acting', 'dropped-after-acting'],
)
async def test_a_start_whose_answer_was_lost_keeps_the_wait_and_is_sent_again(world: World, failure: Any) -> None:
    """R21, R10, A4: a `POST /tasks` whose answer was lost, before or after the API acted, fails for now with R21's
    notice: the wait and the request stay, and the next tick sends the same request with the same ID; one task,
    linked, and the prompt `started`."""
    worker = await waits_for_a_repo(world, 'Fix it')
    world.api.fail('submit', failure)
    click = world.prompt('alpha')
    await worker.round()
    assert world.outcome(click.id) is None
    assert world.posts()[-1] == f'thought: {API_DOWN}'
    session_waits(world, True, 'Fix it')
    await worker.tick()
    assert world.outcome(click.id) == 'started'
    first, second = world.api.bodies('submit')
    assert first == second
    assert '\nFix it\n' in first['prompt']
    [task_id] = world.api.tasks
    assert str(task_id) == first['request_id']
    assert world.record.tables.links[task_id].session_id == SESSION
    assert world.stored(click.id).task_id == task_id
    session_waits(world, False)


def fail_after_the_post(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The record goes away once Linear took the refusal's `error` activity, before the post and the outcome are
    written."""
    handler = w.linear.handler
    tripped: list[bool] = []

    def took(request: httpx.Request) -> httpx.Response:
        response = handler(request)
        if not tripped and str(request.url) == GRAPHQL_URL:
            payload = json.loads(request.content)
            if payload['operationName'] == 'AgentActivityCreate':
                if payload['variables']['input']['content']['type'] == 'error':
                    tripped.append(True)
                    w.record.unavailable = OSError('the database went away')
        return response

    monkeypatch.setattr(w.linear, 'handler', took)


def fail_in_the_outcomes_transaction(name: str, refusal: Callable[..., bool]) -> Callable[..., None]:
    """The record goes away in the transaction that writes the refusal's outcome, at `name`, the memory record's
    method, so that the transaction commits nothing."""

    def arm(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
        real = getattr(MemoryLinearTx, name)
        tripped: list[bool] = []

        async def wrapped(self: MemoryLinearTx, *args: Any) -> Any:
            if not tripped and refusal(*args):
                tripped.append(True)
                w.record.unavailable = OSError('the database went away')
            return await real(self, *args)

        monkeypatch.setattr(MemoryLinearTx, name, wrapped)

    return arm


@pytest.mark.parametrize(
    'arm',
    [
        fail_after_the_post,
        fail_in_the_outcomes_transaction('finish_prompt', lambda prompt_id, outcome, *_: outcome == 'refused'),
        fail_in_the_outcomes_transaction('set_waiting', lambda session_id, waits, *_: not waits),
    ],
    ids=['after-the-post', 'finish_prompt', 'set_waiting'],
)
async def test_a_failed_write_before_the_refusals_outcome_changes_neither(
    world: World, monkeypatch: pytest.MonkeyPatch, arm: Callable[..., None]
) -> None:
    """R21, R10, A4: the record fails after the `error` activity went out, before the outcome is written or inside the
    transaction that writes it: neither the outcome nor the wait changes. Once the record is back, a tick asks the API
    again, which refuses again, and ends the prompt `refused`, the wait gone and the request with it; the chat shows
    one error, by its key (R25)."""
    worker = await waits_for_a_repo(world, BIG)
    arm(world, monkeypatch)
    click = world.prompt('alpha')
    await worker.guarded(worker.round, 'a round')
    assert world.outcome(click.id) is None
    session_waits(world, True, BIG)
    world.record.unavailable = None
    await worker.tick()
    assert world.outcome(click.id) == 'refused'
    session_waits(world, False)
    assert world.api.ops() == ['repos', 'repos', 'submit', 'repos', 'submit']  # R22's read, then R17's at each try
    assert [post for post in world.posts() if post.startswith('error:')] == [DROPPED]


async def test_the_api_down_then_back_with_its_one_notice(world: World) -> None:
    """R21: an API that can't be reached gets one persistent `thought`, and R8 tries again until it answers."""
    worker = await world.started()
    world.session()
    world.api.fail('submit', api_refused(), times=2)
    world.api.fail('submit', api_answer(503, 'the database does not answer'))
    prompt = world.prompt('Fix it')
    await worker.round()
    for _ in range(2):
        assert world.outcome(prompt.id) is None
        await worker.tick()
    await worker.tick()
    assert world.outcome(prompt.id) == 'started'
    assert world.posts() == [f'thought: {API_DOWN}', RUNNING_LINE]  # the tick's pass reads the new task (R34)
    assert world.api.ops() == ['repos', 'submit'] * 4 + ['list', 'read t1']  # R49: the names read at each try


async def test_the_api_down_and_the_notice_failing_for_now(world: World) -> None:
    """R21, R8: when the notice itself can't go out, the prompt is tried again all the same."""
    worker = await world.started()
    world.session()
    world.api.fail('submit', api_refused())
    world.linear.fail('AgentActivityCreate', graphql_error('Rate limit exceeded', 'RATELIMITED'))
    prompt = world.prompt('Fix it')
    await worker.round()
    assert world.outcome(prompt.id) is None
    await worker.tick()
    assert world.outcome(prompt.id) == 'started'
    assert world.posts() == [RUNNING_LINE]  # the tick's pass reads the new task (R34)


# --- A5's parts that belong to the prompts (R26) ---


async def test_a_reads_r26_error_refuses_its_prompt_with_linears_message(world: World) -> None:
    """R26: a read the prompt needs (R22, R23) answered with an error refuses it, with a note giving Linear's
    message; R8's error leaves it unhandled."""
    worker = await world.started()
    world.session()
    world.linear.fail('Issue', graphql_error('Entity not found: Issue', 'INVALID_INPUT'))
    prompt = world.prompt('Fix it')
    await worker.round()
    assert world.outcome(prompt.id) == 'refused'
    assert world.posts() == [
        'response: Linear answered with an error: Entity not found: Issue. Send it again to try once more.'
    ]
    assert world.api.requests == []
    world.linear.fail('Issue', graphql_error('Rate limit exceeded', 'RATELIMITED'))
    again = world.prompt('Fix it')
    await worker.round()
    assert world.outcome(again.id) is None


async def test_a_prompts_own_post_with_an_r26_error_is_dropped_and_the_prompt_goes_on(world: World) -> None:
    """R26: a prompt's own post is an answer of the moment: logged, not tried again, and the prompt goes on."""
    worker = await world.started()
    world.linear.fail('AgentActivityCreate', graphql_error('Argument Validation Error', 'INPUT_ERROR'))
    prompt = world.prompt('Fix it')
    await worker.round()
    assert world.outcome(prompt.id) == 'started'
    assert world.posts() == []
    assert len(world.linear.calls('AgentActivityCreate')) == 1
    assert SESSION in world.record.tables.sessions


async def test_the_session_is_recorded_once_with_its_first_prompt(world: World) -> None:
    """R12 and R13 record the session too, without the thought; R15's thought goes to a session the record
    doesn't hold."""
    worker = await world.started()
    first = world.prompt('hi', user_id=OTHER_USER)
    await worker.round()
    assert world.outcome(first.id) == 'noted'
    assert SESSION in world.record.tables.sessions
    second = world.prompt('Fix it')
    await worker.round()
    assert world.outcome(second.id) == 'started'
    assert RECEIVED not in world.posts()


async def test_a_worker_without_a_start_has_no_prompts() -> None:
    w = World()
    worker: Worker = w.worker()
    with pytest.raises(RuntimeError, match='not started'):
        _ = worker.prompts
    await w.close()


# --- linear D27: the options again after a note ---


def fail_the_buttons(failure: Failure) -> Callable[..., None]:
    """The first options post after a note answered with `failure`."""

    def arm(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
        handler = w.linear.handler
        tripped: list[bool] = []

        def took(request: httpx.Request) -> httpx.Response:
            if not tripped and str(request.url) == GRAPHQL_URL:
                payload = json.loads(request.content)
                if payload['operationName'] == 'AgentActivityCreate':
                    if payload['variables']['input']['content']['body'] == APPROVE_IT:
                        tripped.append(True)
                        w.linear.fail('AgentActivityCreate', failure)
            return handler(request)

        monkeypatch.setattr(w.linear, 'handler', took)

    return arm


def buttons_calls(w: World) -> list[dict[str, Any]]:
    return [call for call in w.linear.calls('AgentActivityCreate') if call['input']['content']['body'] == APPROVE_IT]


@pytest.mark.parametrize(
    'arm',
    [
        fail_in_the_outcomes_transaction('finish_prompt', lambda prompt_id, outcome, *_: outcome == 'noted'),
        fail_the_buttons(too_many()),
    ],
    ids=['after-the-options', 'the-options-for-now'],
)
async def test_d27_a_repeat_posts_the_options_once(
    world: World, monkeypatch: pytest.MonkeyPatch, arm: Callable[..., None]
) -> None:
    """linear D27, R25, R8: the prompt left unhandled after the options went out, or by the options failing for now;
    the next try posts the note once and the options once."""
    worker = await world.started()
    asked(world, buttons=True)
    arm(world, monkeypatch)
    prompt = world.prompt('/new x')
    await worker.guarded(worker.round, 'a round')
    assert world.outcome(prompt.id) is None
    world.record.unavailable = None
    await worker.tick()
    assert world.outcome(prompt.id) == 'noted'
    note = ALREADY_RUNNING.format(url=THIS_URL, task=world.shorts()['t1'])
    assert world.posts() == [f'elicitation: {note}', BUTTONS]
    notes = [c for c in world.linear.calls('AgentActivityCreate') if c['input']['content']['body'] == note]
    assert len(notes) == 1
    shown_again(world)


async def test_d27_linears_error_on_the_options_is_logged(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """linear D27, R26: Linear's error on the options is logged and not tried again; the prompt's outcome is as
    without them."""
    caplog.set_level(logging.WARNING)
    worker = await world.started()
    asked(world, buttons=True)
    fail_the_buttons(graphql_error('Argument Validation Error', 'INPUT_ERROR'))(world, monkeypatch)
    prompt = world.prompt('/new x')
    await worker.round()
    assert world.outcome(prompt.id) == 'noted'
    note = ALREADY_RUNNING.format(url=THIS_URL, task=world.shorts()['t1'])
    assert world.posts() == [f'elicitation: {note}']
    assert prompt_key(OPTIONS_AGAIN_POST, prompt.id) not in world.record.tables.posts
    assert [r for r in caplog.records if f'its post {OPTIONS_AGAIN_POST} was dropped (R26)' in r.getMessage()]
    await worker.tick()
    assert len(buttons_calls(world)) == 1


async def test_d31_a_start_whose_task_is_not_recorded_links_at_once(world: World) -> None:
    """D31, R21, A4: the API's 201 for a task the orchestrator hasn't recorded yet (api R29): one round links it, with
    `seen_seq` -1, and ends the prompt `started`; one `POST /tasks` and one download of its upload."""
    worker = await world.started()
    world.session()
    world.api.lag = True
    world.linear.uploads[UPLOAD_URLS[0]] = Served(b'x')
    start = world.prompt(f'Fix it: [f1.txt]({UPLOAD_URLS[0]})')
    await worker.round()
    assert world.outcome(start.id) == 'started'
    [task_id] = world.api.tasks
    assert task_id in world.api.runs  # not recorded, so not listed (api R29)
    assert world.api.ops() == ['repos', 'submit']  # R49: the repo from the labels
    assert world.linear.upload_requests() == [UPLOAD_URLS[0]]
    link = world.record.tables.links[task_id]
    assert (link.session_id, link.issue_id, link.seen_seq) == (SESSION, ISSUE, -1)
    assert world.stored(start.id).task_id == task_id
    assert world.posts() == []


# --- linear D31: a task the API answers 404, the wait for the message before, and R21's notice for every prompt ---


async def test_d31_a_404_task_is_left_out_of_the_prompts_rules(world: World) -> None:
    """D31, R16, R20, R21, R23: the session's only task and the issue's running task in another session read the API's
    own 404, each text once. A stop finds nothing to cancel; a reply passes R20 and starts a first task, its repo from
    the labels and no follow-up. Nothing is posted about the 404s."""
    worker = await world.started()
    mine = world.task('running', repo='delta')
    theirs = world.task('running', session=OTHER_SESSION, repo='gamma')
    world.api.gone[mine] = f'task {mine}: its run is refused: no playbook named software-change'
    world.api.gone[theirs] = f'no task {theirs}'
    stop = world.prompt('stop', signal='stop')
    reply = world.prompt('Fix it')
    await worker.round()
    assert (world.outcome(stop.id), world.outcome(reply.id)) == ('noted', 'started')
    assert world.api.ops() == ['read t1', 'read t1', 'read t2', 'repos', 'submit']
    submitted(world, 'alpha', '\nFix it\n', absent=('It follows',))
    assert world.posts() == [f'response: {NOTHING_RUNNING}']


@pytest.mark.parametrize(
    'failure',
    [api_answer(404, 'Not Found'), api_text(404, 'Not Found'), api_text(404, '[]'), api_text(404, '"not found"')],
    ids=['json', 'text', 'json-array', 'json-string'],
)
@pytest.mark.parametrize('case', ['read', 'cancel', 'lost-start-cancel'])
async def test_d31_another_404_fails_for_now_and_posts_nothing(world: World, case: str, failure: Any) -> None:
    """D31, R8, R16: a 404 that isn't the API's own, with a JSON object, other JSON or none, to a reply's read of its
    task, a stop's cancel of a live task, or of a lost start's task (past a start Linear holds up, R8): the prompt
    stays unhandled, fails for now and isn't counted as a bug (D26), and nothing is posted, no notice either."""
    worker = await world.started()
    if case == 'read':
        asked(world)
        world.api.fail('read', failure)
        prompt = world.prompt('a reply')
    elif case == 'cancel':
        world.task('running')
        world.api.fail('cancel', failure)
        prompt = world.prompt('stop', signal='stop')
    else:
        world.session()
        world.linear.fail('Issue', too_many())
        world.prompt('Fix it')
        world.api.fail('cancel', failure)
        prompt = world.prompt('stop', signal='stop')
    await worker.round()
    assert world.outcome(prompt.id) is None
    assert worker._bugs == {}
    assert world.posts() == []
    assert world.api.ops()[-1].startswith('read' if case == 'read' else 'cancel')


async def replied_with_lag(w: World, worker: Worker) -> UUID:
    """A task waiting on a question, and a reply the API takes while the orchestrator hasn't recorded it yet, so its
    message isn't on the timeline (api D26)."""
    task_id = asked(w)
    w.api.lag = True
    reply = w.prompt('looks good, but add a test')
    await worker.round()
    assert w.outcome(reply.id) == 'forwarded'
    return task_id


@pytest.mark.parametrize(
    ('body', 'note'),
    [
        ('/approve', 'The factory refused it: task {t1id} is running: an approval answers a question it waits on'),
        ('one more thing', JOB_RUNNING),
        ('/new x', ALREADY_RUNNING.format(url=THIS_URL, task='{t1}')),
    ],
    ids=['approval', 'reply', 'new'],
)
async def test_d31_a_prompt_waits_for_the_reply_before_it(
    world: World, caplog: pytest.LogCaptureFixture, body: str, note: str
) -> None:
    """D31, R10, R8: right after a reply the API took, an approval, a second reply and `/new` wait while the task's
    timeline lacks the reply: no call, nothing posted (no notice), a line at INFO, no bug counted. Once the reply is
    recorded and the task runs, the next tick judges the prompt by that state."""
    caplog.set_level(logging.INFO)
    worker = await world.started()
    task_id = await replied_with_lag(world, worker)
    second = world.prompt(body)
    await worker.round()
    assert world.outcome(second.id) is None
    assert world.api.ops() == ['read t1', 'reply t1', 'read t1']
    assert world.posts() == [GOT_IT]
    waits = [r for r in caplog.records if second.id in r.getMessage() and 'waits until the message' in r.getMessage()]
    assert {r.levelno for r in waits} == {logging.INFO}
    assert worker._bugs == {}
    world.api.record(task_id)
    world.update(task_id, state='running')
    await worker.tick()
    assert world.outcome(second.id) == 'noted'
    names = world.shorts() | {f'{name}id': str(task_id) for task_id, name in world.api.names.items()}
    assert f'thought: {note.format(**names)}' in world.posts()
    assert world.api.ops().count('reply t1') == 1
    assert 'submit' not in world.api.ops()


async def test_d31_a_stop_after_a_reply_to_a_done_task_cancels_it_once_it_runs(world: World) -> None:
    """D31, R16: a reply to a `done` task, its issue open (D24), then at once a stop: with no task to cancel yet, the
    stop waits for the reply instead of answering "Nothing is running here."; once the reply is recorded and the task
    runs, the stop cancels it."""
    worker = await world.started()
    task_id = ended(world)
    world.api.lag = True
    reply = world.prompt('one more thing')
    await worker.round()
    assert world.outcome(reply.id) == 'forwarded'
    stop = world.prompt('stop', signal='stop')
    await worker.round()
    assert world.outcome(stop.id) is None
    assert 'cancel t1' not in world.api.ops()
    world.api.record(task_id)
    world.update(task_id, state='running')
    await worker.tick()
    assert world.outcome(stop.id) == 'forwarded'
    assert world.api.ops().count('cancel t1') == 1
    assert f'response: {NOTHING_RUNNING}' not in world.posts()


@pytest.mark.parametrize('state', ['waiting', 'running'])
async def test_d31_a_stop_cancels_at_once_after_a_reply(world: World, state: str) -> None:
    """D31, R16: a stop with a task to cancel doesn't wait, also right after a reply not yet on the timeline."""
    worker = await world.started()
    task_id = await replied_with_lag(world, worker)
    if state == 'running':
        world.update(task_id, state='running')
    stop = world.prompt('stop', signal='stop')
    await worker.round()
    assert world.outcome(stop.id) == 'forwarded'
    assert world.api.ops()[-1] == 'cancel t1'


async def test_d31_the_wait_ends_after_10_minutes(world: World) -> None:
    """linear R10, D31 (the wait's end): a reply never recorded, and an approval after it, a microsecond before the
    reply's handling time plus 10 minutes and at that time exactly."""
    worker = await world.started()
    await replied_with_lag(world, worker)
    [reply] = [row for row in world.record.tables.prompts.values() if row.outcome == 'forwarded']
    assert reply.handled_at is not None
    approval = world.prompt('/approve')
    await worker.round()
    assert world.outcome(approval.id) is None
    end = reply.handled_at + WAIT_LIMIT
    worker.prompts.now = lambda: end - timedelta(microseconds=1)
    await worker.tick()
    assert world.outcome(approval.id) is None
    assert 'approve t1' not in world.api.ops()
    worker.prompts.now = lambda: end
    await worker.tick()
    assert world.outcome(approval.id) == 'forwarded'
    assert world.api.ops().count('approve t1') == 1


@pytest.mark.parametrize('fields', [{'body': 'stop', 'signal': 'stop'}, {'body': '/stop'}], ids=['signal', 'typed'])
async def test_d31_a_forwarded_stop_is_not_waited_for(world: World, fields: dict[str, Any]) -> None:
    """linear R10, D31 (the prompt waited for): a reply after a stop whose cancel the API took, the signal's and a
    typed `/stop`."""
    worker = await world.started()
    world.task('running')
    stop = world.prompt(**fields)
    await worker.round()
    assert world.outcome(stop.id) == 'forwarded'
    reply = world.prompt('one more thing')
    await worker.round()
    assert world.outcome(reply.id) == 'noted'
    assert world.posts() == [f'thought: {JOB_RUNNING}']


@pytest.mark.parametrize(
    'failure', [api_refused(), api_answer(503, 'the database does not answer'), api_token_refused()],
    ids=['no-answer', '5xx', '401'],
)  # fmt: skip
@pytest.mark.parametrize('case', ['reply', 'approval', 'stop', 'start'])
async def test_d31_the_api_away_gets_one_notice_per_prompt(world: World, case: str, failure: Any) -> None:
    """D31, R21, R8, R48: a prompt that can't go on because the API doesn't answer, answers 5xx or refuses the token
    gets R21's notice once, over two failing tries, and is handled once the API answers: a reply's and an approval's
    write, a stop's cancel, and a start in a new session whose read of the issue's task fails."""
    worker = await world.started()
    if case in ('reply', 'approval'):
        asked(world)
        world.api.fail('reply' if case == 'reply' else 'approve', failure, times=2)
        prompt = world.prompt('a reply' if case == 'reply' else '/approve')
        expected = 'forwarded'
    elif case == 'stop':
        world.task('running')
        world.api.fail('cancel', failure, times=2)
        prompt = world.prompt('stop', signal='stop')
        expected = 'forwarded'
    else:
        world.task('done', session=OTHER_SESSION)
        world.api.fail('read', failure, times=2)
        prompt = world.prompt('Fix it')
        expected = 'started'
    await worker.round()
    await worker.tick()
    assert world.outcome(prompt.id) is None
    await worker.tick()
    assert world.outcome(prompt.id) == expected
    assert world.posts().count(f'thought: {API_DOWN}') == 1
