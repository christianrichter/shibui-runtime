"""The Linear adapter's client, its keyed posts and the cut (docs/specs/linear.md R24 to R27; A5's items that need no
pass and no prompt), over the fake Linear on httpx's mock transport (tests/factory_linear.py).

Every test runs with every logger at DEBUG, and afterwards no log record holds the client secret, the Basic header, a
token or a body that was posted (R1)."""

from __future__ import annotations

import base64
import json
import logging
from collections.abc import AsyncIterator
from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from typing import Any
from urllib.parse import parse_qsl
from uuid import UUID
from uuid import uuid4
from uuid import uuid5

import httpx
import pytest

from shibui_runtime.factory.linear.client import GRAPHQL_URL
from shibui_runtime.factory.linear.client import TOKEN_URL
from shibui_runtime.factory.linear.client import LinearClient
from shibui_runtime.factory.linear.client import LinearGraphQLError
from shibui_runtime.factory.linear.client import LinearIdConflictError
from shibui_runtime.factory.linear.client import LinearIssue
from shibui_runtime.factory.linear.client import LinearUnavailableError
from shibui_runtime.factory.linear.client import is_id_conflict
from shibui_runtime.factory.linear.client import operation_name
from shibui_runtime.factory.linear.posts import HOLD_S
from shibui_runtime.factory.linear.posts import LIMIT
from shibui_runtime.factory.linear.posts import NAMESPACE
from shibui_runtime.factory.linear.posts import Poster
from shibui_runtime.factory.linear.posts import comment_key
from shibui_runtime.factory.linear.posts import end_key
from shibui_runtime.factory.linear.posts import fit
from shibui_runtime.factory.linear.posts import in_review_key
from shibui_runtime.factory.linear.posts import line_key
from shibui_runtime.factory.linear.posts import mr_key
from shibui_runtime.factory.linear.posts import options_key
from shibui_runtime.factory.linear.posts import post_id
from shibui_runtime.factory.linear.posts import prompt_key
from shibui_runtime.factory.linear.posts import question_key
from shibui_runtime.factory.linear.posts import started_key
from shibui_runtime.factory.linear.record import LinearPostRow
from shibui_runtime.factory.linear.record import MemoryLinearRecord
from tests.factory_linear import CLIENT_ID
from tests.factory_linear import CLIENT_SECRET
from tests.factory_linear import FIRST_STARTED
from tests.factory_linear import IN_REVIEW_STATE
from tests.factory_linear import STATE_OF_TYPE
from tests.factory_linear import TOKEN
from tests.factory_linear import Failure
from tests.factory_linear import FakeLinear
from tests.factory_linear import activity_node
from tests.factory_linear import conflict
from tests.factory_linear import connect
from tests.factory_linear import error_entry
from tests.factory_linear import graphql_error
from tests.factory_linear import graphql_errors
from tests.factory_linear import issue_node
from tests.factory_linear import post_row
from tests.factory_linear import prompt_pages
from tests.factory_linear import rate_limited
from tests.factory_linear import read_timeout
from tests.factory_linear import server_error
from tests.factory_linear import too_many
from tests.factory_linear import unauthorized
from tests.factory_linear import unsuccessful
from tests.factory_rows import Clock

VIEWER = 'query Viewer { viewer { id } }'
SESSION = 'session-5f0e'
ISSUE = 'issue-8c1d'
TASK = UUID('1a2b3c4d-0000-4000-8000-000000000001')
BODY = 'The factory asks: which of the two layouts, the record or the client, goes first?'
TAIL = '\n\nReply in the agent chat: https://linear.app/acme/issue/ENG-1#agent-session'
BASIC = base64.b64encode(f'{CLIENT_ID}:{CLIENT_SECRET}'.encode()).decode()


@pytest.fixture
def fake() -> FakeLinear:
    linear = FakeLinear()
    linear.answers['Viewer'] = {'viewer': {'id': 'app-user'}}
    return linear


@pytest.fixture
async def client(fake: FakeLinear) -> AsyncIterator[LinearClient]:
    linear = LinearClient(CLIENT_ID, CLIENT_SECRET, transport=fake.transport())
    yield linear
    await linear.close()


@pytest.fixture
def record() -> MemoryLinearRecord:
    return MemoryLinearRecord()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def poster(client: LinearClient, record: MemoryLinearRecord, clock: Clock) -> Poster:
    return Poster(client, record, now=clock)


def secrets(fake: FakeLinear) -> list[str]:
    return [CLIENT_SECRET, BASIC, *fake.tokens]


@pytest.fixture(autouse=True)
def nothing_secret_is_logged(caplog: pytest.LogCaptureFixture, fake: FakeLinear) -> Iterator[None]:
    """R1: at DEBUG across all loggers, no log record of any test holds the client secret, a token or a posted body."""
    caplog.set_level(logging.DEBUG)
    yield
    records = [*caplog.get_records('setup'), *caplog.get_records('call')]  # teardown's own `caplog.text` is empty
    if fake.requests:  # httpx logs every request: without those records, the check would check nothing
        assert records
    formatter = logging.Formatter('%(name)s %(levelname)s %(message)s')
    logged = '\n'.join(formatter.format(record) for record in records)  # with any traceback
    for secret in secrets(fake):
        assert secret not in logged
    for body in fake.posted_bodies():
        assert body not in logged


def assert_clean(error: BaseException, fake: FakeLinear) -> None:
    """No secret, token or posted body in an exception's text."""
    text = f'{error} {error!r}'
    for secret in [*secrets(fake), *fake.posted_bodies()]:
        assert secret not in text


async def posted(record: MemoryLinearRecord, key: str) -> LinearPostRow | None:
    async with record.transaction() as tx:
        return await tx.get_post(key)


# --- R24: the token ---


async def test_the_token_comes_at_the_first_call(
    fake: FakeLinear, client: LinearClient, caplog: pytest.LogCaptureFixture
) -> None:
    """R24, D11: no request before the first call; then client credentials with HTTP Basic auth, and the token as a
    Bearer; kept in memory for the next call."""
    assert fake.requests == []
    assert await client.graphql(VIEWER) == {'viewer': {'id': 'app-user'}}
    token_request, call = fake.requests
    assert (token_request.method, str(token_request.url)) == ('POST', TOKEN_URL)
    assert dict(parse_qsl(token_request.content.decode())) == {
        'grant_type': 'client_credentials',
        'scope': 'read,write,app:assignable,app:mentionable',
    }
    assert token_request.headers['authorization'] == f'Basic {BASIC}'
    assert (call.method, str(call.url)) == ('POST', GRAPHQL_URL)
    assert call.headers['authorization'] == 'Bearer token-1'
    assert json.loads(call.content) == {'query': VIEWER, 'variables': {}, 'operationName': 'Viewer'}
    await client.graphql(VIEWER)
    assert fake.tokens == ['token-1']
    assert len(fake.requests) == 3
    assert 'fetched a Linear token' in caplog.text


async def test_every_request_has_a_5_second_timeout(fake: FakeLinear, client: LinearClient) -> None:
    """R7: every call to Linear, the token's included, times out after 5 seconds."""
    assert client.http.timeout == httpx.Timeout(5.0)
    await client.graphql(VIEWER)
    fake.expire_token()
    await client.graphql(VIEWER)
    assert [str(r.url) for r in fake.requests] == [TOKEN_URL, GRAPHQL_URL, GRAPHQL_URL, TOKEN_URL, GRAPHQL_URL]
    for request in fake.requests:
        assert request.extensions['timeout'] == {'connect': 5.0, 'read': 5.0, 'write': 5.0, 'pool': 5.0}


async def test_a_401_fetches_a_new_token_once(fake: FakeLinear, client: LinearClient) -> None:
    """R24: a 401 fetches a new token and tries once more."""
    await client.graphql(VIEWER)
    fake.expire_token()
    assert await client.graphql(VIEWER) == {'viewer': {'id': 'app-user'}}
    assert fake.tokens == ['token-1', 'token-2']
    calls = [r.headers['authorization'] for r in fake.requests if str(r.url) == GRAPHQL_URL]
    assert calls == ['Bearer token-1', 'Bearer token-1', 'Bearer token-2']


async def test_a_second_401_fails_for_now(fake: FakeLinear, client: LinearClient) -> None:
    """R8, R24: a 401 after a new token fails for now; the next call starts with a new token."""
    fake.fail('Viewer', unauthorized(), times=2)
    with pytest.raises(LinearUnavailableError, match='401 after a new token') as raised:
        await client.graphql(VIEWER)
    assert fake.tokens == ['token-1', 'token-2']
    assert_clean(raised.value, fake)
    assert await client.graphql(VIEWER) == {'viewer': {'id': 'app-user'}}
    assert fake.tokens == ['token-1', 'token-2', 'token-3']


@pytest.mark.parametrize(
    'failure',
    [
        connect(),
        read_timeout(),
        server_error(500),
        Failure(status=400, body={'error': 'invalid_client'}),
        Failure(status=401, body={'error': 'invalid_client'}),
        Failure(status=200, body={'token_type': 'Bearer'}),
        Failure(status=200, text='not JSON'),
    ],
    ids=['connect', 'read-timeout', '500', '400', '401', 'no-token', 'no-json'],
)
async def test_a_token_request_that_fails_fails_for_now(
    fake: FakeLinear, client: LinearClient, failure: Failure
) -> None:
    """R8, R24: a token request that fails in any way, its status included, fails for now; nothing reaches GraphQL."""
    fake.fail(TOKEN, failure)
    with pytest.raises(LinearUnavailableError, match='token request') as raised:
        await client.graphql(VIEWER)
    assert_clean(raised.value, fake)
    assert [str(r.url) for r in fake.requests] == [TOKEN_URL]
    assert await client.graphql(VIEWER) == {'viewer': {'id': 'app-user'}}


# --- R8 and R26: the errors ---


@pytest.mark.parametrize(
    ('failure', 'reason'),
    [
        (connect(), r'no answer from Linear \(ConnectError\)'),
        (read_timeout(), r'no answer from Linear \(ReadTimeout\)'),
        (server_error(500), 'answered 500'),
        (server_error(503), 'answered 503'),
        (too_many(), r'rate-limited by Linear \(HTTP 429\)'),
        (rate_limited(200), r'rate-limited by Linear \(HTTP 200\)'),
        (rate_limited(400), r'rate-limited by Linear \(HTTP 400\)'),
        (rate_limited(401), r'rate-limited by Linear \(HTTP 401\)'),
    ],
    ids=['connect', 'read-timeout', '500', '503', '429', 'ratelimited-200', 'ratelimited-400', 'ratelimited-401'],
)
async def test_what_fails_for_now(fake: FakeLinear, client: LinearClient, failure: Failure, reason: str) -> None:
    """R8: no answer, a 5xx, a 429, and a GraphQL error whose code is RATELIMITED whatever the status; a
    RATELIMITED 401 fetches no new token."""
    await client.graphql(VIEWER)
    fake.fail('Viewer', failure)
    with pytest.raises(LinearUnavailableError, match=reason) as raised:
        await client.graphql(VIEWER)
    assert_clean(raised.value, fake)
    assert fake.tokens == ['token-1']
    assert await client.graphql(VIEWER) == {'viewer': {'id': 'app-user'}}


@pytest.mark.parametrize(
    ('failure', 'message', 'code'),
    [
        (graphql_error('Entity not found: Issue', 'ENTITY_NOT_FOUND'), 'Entity not found: Issue', 'ENTITY_NOT_FOUND'),
        (
            graphql_error('Argument Validation Error', 'INVALID_INPUT', 400),
            'Argument Validation Error',
            'INVALID_INPUT',
        ),
        (Failure(status=403), 'HTTP 403', None),
        (Failure(status=404, body={'message': 'Not found'}), 'Not found', None),
        (Failure(status=200, body={'data': None}), 'an answer without data', None),
        (Failure(status=200, text='not JSON'), 'an answer without data', None),
    ],
    ids=['200-errors', '400-errors', '403-no-body', '404-message', 'no-data', 'no-json'],
)
async def test_what_is_r26s_error(
    fake: FakeLinear,
    client: LinearClient,
    caplog: pytest.LogCaptureFixture,
    failure: Failure,
    message: str,
    code: str | None,
) -> None:
    """R26: every other answer that isn't a success, with Linear's message and code, logged with the
    operation's name."""
    fake.fail('Viewer', failure)
    with pytest.raises(LinearGraphQLError) as raised:
        await client.graphql(VIEWER)
    assert (raised.value.message, raised.value.code) == (message, code)
    assert_clean(raised.value, fake)
    assert f'Viewer: Linear answered with an error: {message} (code {code})' in caplog.text


async def test_a_mutation_that_does_not_succeed_is_r26s_error(fake: FakeLinear, client: LinearClient) -> None:
    """R26: a mutation whose payload says `success: false`."""
    fake.fail('CommentCreate', unsuccessful())
    with pytest.raises(LinearGraphQLError, match='commentCreate did not succeed'):
        await client.create_comment(str(post_id('comment:a')), ISSUE, BODY)
    assert fake.comments == {}


def test_is_id_conflict() -> None:
    """R25: HTTP 200, and one error with the code INPUT_ERROR and the message `conflict on insert of`."""
    found = conflict('Comment')
    assert found == {
        'message': 'conflict on insert of Comment',
        'extensions': {'code': 'INPUT_ERROR', 'type': 'invalid input'},
    }
    assert is_id_conflict(200, [found])
    assert is_id_conflict(200, [conflict('AgentActivity')])
    assert is_id_conflict(200, [error_entry('Something else', 'OTHER'), found])
    refused = [
        (200, [error_entry('Argument Validation Error', 'INPUT_ERROR')]),  # INPUT_ERROR with another message
        (200, [error_entry('conflict on insert of Comment', 'INVALID_INPUT')]),  # the prefix with another code
        (200, [error_entry('Conflict on insert of Comment', 'INPUT_ERROR')]),
        (400, [found]),  # both under another status
        (500, [found]),
        # the prefix and the code on two different errors
        (200, [error_entry('conflict on insert of Comment', 'OTHER'), error_entry('Invalid', 'INPUT_ERROR')]),
        (200, [{'message': 'conflict on insert of Comment'}]),
        (200, [{'message': 'conflict on insert of Comment', 'extensions': 'INPUT_ERROR'}]),
        (200, [{'extensions': {'code': 'INPUT_ERROR'}}]),
        (200, ['conflict on insert of Comment']),
        (200, []),
    ]
    for status, errors in refused:
        assert not is_id_conflict(status, errors), (status, errors)


async def test_an_id_conflict_is_its_own_error(fake: FakeLinear, client: LinearClient) -> None:
    """R25: Linear's answer that the ID exists raises neither R8's error nor R26's, and creates nothing."""
    item = str(post_id('comment:b'))
    await client.create_comment(item, ISSUE, BODY)
    with pytest.raises(LinearIdConflictError) as raised:
        await client.create_comment(item, ISSUE, BODY + ' again')
    assert not isinstance(raised.value, LinearUnavailableError | LinearGraphQLError)
    assert raised.value.operation == 'CommentCreate'
    assert list(fake.comments) == [item]
    assert fake.comments[item]['body'] == BODY


# --- the calls ---


async def test_the_calls_send_what_linear_takes(fake: FakeLinear, client: LinearClient) -> None:
    """R25: `agentActivityCreate` with `id`, `ephemeral`, `signal` and `signalMetadata` only when given;
    `commentCreate` with no session and no parent; `agentSessionUpdate` with `addedExternalUrls`."""
    activity = str(post_id('question:q1'))
    assert await client.create_activity(activity, SESSION, 'thought', BODY) == activity
    options = {'options': [{'label': 'Approve', 'value': '/approve'}, {'label': 'Reject', 'value': '/reject'}]}
    choice = str(post_id('options:q1'))
    await client.create_activity(
        choice, SESSION, 'elicitation', 'Approve it?', signal='select', signal_metadata=options
    )
    line = await client.create_activity(None, SESSION, 'thought', 'implement is running, 12 min', ephemeral=True)
    assert line is not None
    comment = str(post_id('comment:j1'))
    assert await client.create_comment(comment, ISSUE, BODY) == comment
    await client.add_external_url(SESSION, 'MR', 'https://gitlab.example/runtime/-/merge_requests/1')
    assert fake.mutations == [
        ('AgentActivityCreate', {'input': {'agentSessionId': SESSION, 'content': {'type': 'thought', 'body': BODY},
                                           'id': activity}}),
        ('AgentActivityCreate', {'input': {'agentSessionId': SESSION,
                                           'content': {'type': 'elicitation', 'body': 'Approve it?'}, 'id': choice,
                                           'signal': 'select', 'signalMetadata': options}}),
        ('AgentActivityCreate', {'input': {'agentSessionId': SESSION,
                                           'content': {'type': 'thought', 'body': 'implement is running, 12 min'},
                                           'ephemeral': True}}),
        ('CommentCreate', {'input': {'id': comment, 'issueId': ISSUE, 'body': BODY}}),
        ('AgentSessionUpdate', {'id': SESSION, 'input': {'addedExternalUrls': [
            {'label': 'MR', 'url': 'https://gitlab.example/runtime/-/merge_requests/1'}]}}),
    ]  # fmt: skip
    assert set(fake.activities) == {activity, choice, line}
    assert fake.external_urls == {
        SESSION: [{'label': 'MR', 'url': 'https://gitlab.example/runtime/-/merge_requests/1'}]
    }


async def test_graphql_answers_a_named_query(fake: FakeLinear, client: LinearClient) -> None:
    """The generic call the reads use: a named query or mutation only, with its variables."""
    fake.answers['Issue'] = lambda variables: {'issue': {'id': variables['id'], 'identifier': 'ENG-1'}}
    query = 'query Issue($id: String!) { issue(id: $id) { id identifier } }'
    assert await client.graphql(query, {'id': ISSUE}) == {'issue': {'id': ISSUE, 'identifier': 'ENG-1'}}
    assert operation_name('\n  mutation CommentCreate($input: CommentCreateInput!) { x }') == 'CommentCreate'
    for unnamed in ('{ viewer { id } }', 'query { viewer { id } }', 'subscription S { x }'):
        with pytest.raises(ValueError, match='named'):
            await client.graphql(unnamed)
    with pytest.raises(LinearGraphQLError, match='Unknown operation Teams'):
        await client.graphql('query Teams { teams { nodes { id } } }')


async def test_the_fake_refuses_an_id_that_is_not_v4(fake: FakeLinear, client: LinearClient) -> None:
    """R25: Linear asks for IDs in the v4 format; anything else is a GraphQL error, R26's."""
    for wrong in ('not-a-uuid', str(uuid5(NAMESPACE, 'comment:c')), str(uuid4()).upper()):
        with pytest.raises(LinearGraphQLError, match='Argument Validation Error'):
            await client.create_comment(wrong, ISSUE, BODY)
    assert fake.comments == {}


# --- R22, R23, R35: the reads, as Christian checked them live ---

# The queries' texts, word for word as Christian checked them live, but for each query's name
T15A = """
query PromptActivities($after: DateTimeOrDuration!, $cursor: String) {
  agentActivities(first: 50, after: $cursor, filter: {type: {eq: "prompt"}, createdAt: {gte: $after}}, orderBy: createdAt) {
    pageInfo { hasNextPage endCursor }
    nodes { id createdAt signal user { id } promptAuthor { id }
      content { ... on AgentActivityPromptContent { body } }
      agentSession { id url creator { id } appUser { id } issue { id identifier } } } } }
"""
T15B = """
query Issue($id: String!) { issue(id: $id) {
  id identifier title description url
  labels { nodes { id name } } team { id key } state { id name type } } }
"""


def folded(text: str) -> str:
    return ' '.join(text.split())


def sent_query(fake: FakeLinear, operation: str) -> str:
    for request in fake.requests:
        if str(request.url) == GRAPHQL_URL:
            payload = json.loads(request.content)
            if payload['operationName'] == operation:
                return str(payload['query'])
    raise AssertionError(f'no {operation}')


async def test_the_reads_send_t15s_queries(fake: FakeLinear, client: LinearClient) -> None:
    """R35: each read sends Christian's query, with its name and nothing else changed."""
    fake.answers['PromptActivities'] = prompt_pages([])
    fake.answers['Issue'] = {'issue': issue_node(ISSUE)}
    await client.viewer_id()
    await client.prompt_activities(datetime(2026, 11, 8, 21, 0, tzinfo=UTC))
    await client.issue(ISSUE)
    assert folded(sent_query(fake, 'Viewer')) == folded(VIEWER)
    assert folded(sent_query(fake, 'PromptActivities')) == folded(T15A)
    assert folded(sent_query(fake, 'Issue')) == folded(T15B)
    assert fake.mutations == []


# R28 items 1 and 6: the moves' read, not checked live (linear I8), and their mutation, which O4 checked live
ISSUE_STATE = """
query IssueState($id: String!) { issue(id: $id) {
  id state { id type } team { id states(filter: {type: {eq: "started"}}) { nodes { id name type position } } } } }
"""
ISSUE_MOVE = """
mutation IssueUpdate($id: String!, $input: IssueUpdateInput!) {
  issueUpdate(id: $id, input: $input) { success }
}
"""


async def test_the_issue_move_sends_its_query(fake: FakeLinear, client: LinearClient) -> None:
    """R28 item 1, D7: the move reads the issue's state and its team's started states, then sets the first started
    state, by its ID, and nothing else; an answer without the state, or a team without a started state, is R26's
    error, as `success: false` is."""
    assert await client.move_to_first_started(ISSUE) is True
    assert folded(sent_query(fake, 'IssueState')) == folded(ISSUE_STATE)
    assert folded(sent_query(fake, 'IssueUpdate')) == folded(ISSUE_MOVE)
    assert fake.mutations == [('IssueUpdate', {'id': ISSUE, 'input': {'stateId': FIRST_STARTED}})]
    assert await client.move_to_first_started(ISSUE) is False  # now in a started state: it stays
    fake.answers['IssueState'] = {'issue': {'id': ISSUE, 'state': None, 'team': None}}
    with pytest.raises(LinearGraphQLError, match="without the issue's state"):
        await client.move_to_first_started(ISSUE)
    fake.answers['IssueState'] = {
        'issue': {
            'id': ISSUE,
            'state': {'id': 's', 'type': 'backlog'},
            'team': {'states': {'nodes': [{'id': 'x', 'type': 'started', 'position': 'first'}, 'y']}},
        }
    }
    with pytest.raises(LinearGraphQLError, match='no started state'):
        await client.move_to_first_started(ISSUE)
    fake.answers['IssueState'] = {
        'issue': {
            'id': ISSUE,
            'state': {'id': 's', 'type': 'triage'},
            'team': {
                'states': {
                    'nodes': [
                        {'id': 'b', 'type': 'started', 'position': 1},
                        {'id': 'a', 'type': 'started', 'position': 1.0},
                    ]
                }
            },
        }
    }
    fake.fail('IssueUpdate', unsuccessful())  # answered before the fake's own check of the target
    with pytest.raises(LinearGraphQLError, match='did not succeed'):
        await client.move_to_first_started(ISSUE)
    assert fake.calls('IssueUpdate')[-1] == {'id': ISSUE, 'input': {'stateId': 'a'}}  # the lowest ID among equals


def issue_state(kind: str, state_id: str, *started: tuple[str, str, float]) -> dict[str, Any]:
    """`IssueState`'s answer: the issue's state, and its team's started states as (ID, name, position)."""
    nodes = [{'id': i, 'name': name, 'type': 'started', 'position': position} for i, name, position in started]
    state = {'id': state_id, 'type': kind}
    return {'issue': {'id': ISSUE, 'state': state, 'team': {'id': 'team-1', 'states': {'nodes': nodes}}}}


async def test_the_move_to_in_review_sends_its_query(fake: FakeLinear, client: LinearClient) -> None:
    """R28 item 6, D29: from Todo and from In Progress, the move reads the issue's state and its team's started
    states, then sets the one named exactly "In Review", by its ID; In Review itself stays. No such state, two, or only
    a near name is R26's error. A started state at or after In Review's position, or not among the team's started
    states, stays, and so does a closed issue, before the team's states are looked at."""
    assert await client.move_to_in_review(ISSUE) is True
    assert folded(sent_query(fake, 'IssueState')) == folded(ISSUE_STATE)
    assert folded(sent_query(fake, 'IssueUpdate')) == folded(ISSUE_MOVE)
    assert await client.move_to_in_review(ISSUE) is False  # now In Review: it stays
    fake.issue_states[ISSUE] = FIRST_STARTED
    assert await client.move_to_in_review(ISSUE) is True
    assert fake.mutations == [('IssueUpdate', {'id': ISSUE, 'input': {'stateId': IN_REVIEW_STATE}})] * 2
    progress = (FIRST_STARTED, 'In Progress', 2.0)
    for names in ([], ['In Review', 'In Review'], ['In review'], ['In Review ']):
        nodes = [progress, *((f'state-{n}', name, 3.0 + n) for n, name in enumerate(names))]
        fake.answers['IssueState'] = issue_state('started', FIRST_STARTED, *nodes)
        with pytest.raises(LinearGraphQLError, match='no single In Review state'):
            await client.move_to_in_review(ISSUE)
    review = (IN_REVIEW_STATE, 'In Review', 3.0)
    for state_id, nodes in (
        ('state-qa', [progress, review, ('state-qa', 'In QA', 4.0)]),
        ('state-waiting', [progress, review, ('state-waiting', 'Waiting', 3.0)]),
        ('state-elsewhere', [progress, review]),
    ):
        fake.answers['IssueState'] = issue_state('started', state_id, *nodes)
        assert await client.move_to_in_review(ISSUE) is False, state_id
    fake.answers['IssueState'] = issue_state('completed', 'state-done', progress)
    assert await client.move_to_in_review(ISSUE) is False
    assert len(fake.mutations) == 2


async def test_the_issue_state_type_read(fake: FakeLinear, client: LinearClient) -> None:
    """R19, D24: the type of the issue's state, by the move's `IssueState` read and nothing else; no mutation. An
    issue Linear doesn't give, and an answer without its state, are R26's errors."""
    assert await client.issue_state_type(ISSUE) == 'unstarted'
    fake.issue_states[ISSUE] = STATE_OF_TYPE['completed']
    assert await client.issue_state_type(ISSUE) == 'completed'
    assert folded(sent_query(fake, 'IssueState')) == folded(ISSUE_STATE)
    assert fake.reads('IssueState') == [{'id': ISSUE}] * 2
    assert fake.mutations == []
    fake.issue_states['issue-gone'] = None
    with pytest.raises(LinearGraphQLError, match='no such issue'):
        await client.issue_state_type('issue-gone')
    fake.answers['IssueState'] = {'issue': {'id': ISSUE, 'state': None, 'team': None}}
    with pytest.raises(LinearGraphQLError, match="without the issue's state"):
        await client.issue_state_type(ISSUE)


# R18b, D22: the session's status, as read with the app's token on Nov 9 2026
SESSION_STATUS = 'query AgentSessionStatus($id: String!) { agentSession(id: $id) { status } }'


async def test_the_session_status_read(fake: FakeLinear, client: LinearClient) -> None:
    """R18b: the named query, the session by its ID, the status string; an answer without a session or
    without a string status is R26's error; R8's errors fail for now, as for every read."""
    fake.session_statuses[SESSION] = 'pending'
    assert await client.session_status(SESSION) == 'pending'
    assert folded(sent_query(fake, 'AgentSessionStatus')) == folded(SESSION_STATUS)
    assert fake.reads('AgentSessionStatus') == [{'id': SESSION}]
    with pytest.raises(LinearGraphQLError, match="without the session's status"):
        await client.session_status('another-session')  # the fake's null `agentSession`
    for data in ({'agentSession': {}}, {'agentSession': {'status': 7}}, {'agentSession': 'pending'}):
        fake.answers['AgentSessionStatus'] = data
        with pytest.raises(LinearGraphQLError, match="without the session's status"):
            await client.session_status(SESSION)
    fake.answers['AgentSessionStatus'] = {'agentSession': {'status': 'complete'}}
    fake.fail('AgentSessionStatus', too_many())
    with pytest.raises(LinearUnavailableError):
        await client.session_status(SESSION)
    fake.fail('AgentSessionStatus', graphql_error('Entity not found: AgentSession', 'INVALID_INPUT'))
    with pytest.raises(LinearGraphQLError, match='Entity not found'):
        await client.session_status(SESSION)
    assert await client.session_status(SESSION) == 'complete'
    assert fake.mutations == []


async def test_prompt_activities_pages_and_parsing(fake: FakeLinear, client: LinearClient) -> None:
    """R35: `$after` in ISO 8601 with its offset, the page's nodes as Linear gives them, and the cursor of the
    next page passed on."""
    after = datetime(2026, 11, 8, 22, 0, tzinfo=timezone(timedelta(hours=1)))
    nodes = [activity_node(SESSION, datetime(2026, 11, 8, 21, minute, tzinfo=UTC)) for minute in (1, 2, 3)]
    fake.answers['PromptActivities'] = prompt_pages(nodes, page_size=2)
    first = await client.prompt_activities(after)
    assert ([n['id'] for n in first.nodes], first.has_next) == ([nodes[2]['id'], nodes[1]['id']], True)
    second = await client.prompt_activities(after, first.end_cursor)
    assert ([n['id'] for n in second.nodes], second.has_next) == ([nodes[0]['id']], False)
    assert fake.reads('PromptActivities') == [
        {'after': '2026-11-08T22:00:00+01:00', 'cursor': None},
        {'after': '2026-11-08T22:00:00+01:00', 'cursor': first.end_cursor},
    ]
    with pytest.raises(ValueError, match='offset'):
        await client.prompt_activities(datetime(2026, 11, 8, 21, 0))


async def test_issue_parses_labels_and_a_null_description(fake: FakeLinear, client: LinearClient) -> None:
    """R22: a label comes back by its own name, not its group's (the group Area's label `Other` is `Other`); a null
    description is empty."""
    node = issue_node(ISSUE, 'ENG-7', title='T', description=None, labels=('Other', 'repo:Gamble'))
    fake.answers['Issue'] = lambda variables: {'issue': node if variables == {'id': ISSUE} else None}
    issue = await client.issue(ISSUE)
    assert issue == LinearIssue(ISSUE, 'ENG-7', 'T', '', node['url'], ('Other', 'repo:Gamble'))


@pytest.mark.parametrize(
    ('operation', 'data'),
    [
        ('Viewer', {'viewer': None}),
        ('Viewer', {'viewer': {'id': ''}}),
        ('PromptActivities', {'agentActivities': None}),
        ('PromptActivities', {'agentActivities': {'nodes': [], 'pageInfo': {'hasNextPage': 'no'}}}),
        ('PromptActivities', {'agentActivities': {'nodes': [], 'pageInfo': {'hasNextPage': True, 'endCursor': None}}}),
        ('Issue', {'issue': None}),
        ('Issue', {'issue': {'id': ISSUE, 'identifier': 'ENG-1', 'title': 'T', 'url': 'u', 'labels': None}}),
        ('Issue', {'issue': issue_node(ISSUE) | {'description': 7}}),
    ],
)
async def test_a_malformed_read_or_a_null_issue_is_r26s_error(
    fake: FakeLinear, client: LinearClient, operation: str, data: dict[str, Any]
) -> None:
    """R26: an answer that lacks what the read needs is Linear's error, which refuses the prompt that needed it."""
    fake.answers[operation] = data
    calls = {
        'Viewer': client.viewer_id,
        'PromptActivities': lambda: client.prompt_activities(datetime(2026, 11, 8, tzinfo=UTC)),
        'Issue': lambda: client.issue(ISSUE),
    }
    with pytest.raises(LinearGraphQLError):
        await calls[operation]()


async def test_the_viewer_is_read_once(fake: FakeLinear, client: LinearClient) -> None:
    """R35: the app's own user, read once and kept in memory."""
    assert await client.viewer_id() == 'app-user'
    assert await client.viewer_id() == 'app-user'
    assert len(fake.reads('Viewer')) == 1


async def test_a_read_that_fails_for_now(fake: FakeLinear, client: LinearClient) -> None:
    """R8: the reads fail for now as the calls do."""
    fake.answers['Issue'] = {'issue': issue_node(ISSUE)}
    fake.fail('Issue', too_many())
    with pytest.raises(LinearUnavailableError):
        await client.issue(ISSUE)
    assert (await client.issue(ISSUE)).identifier == 'ENG-1'


async def test_the_timeout_is_a_constructor_option(fake: FakeLinear) -> None:
    """R7: 5 seconds by default; a test lowers it to show a hung call ends."""
    for timeout, expected in (
        (None, httpx.Timeout(5.0)),
        (0.25, httpx.Timeout(0.25)),
        (httpx.Timeout(1), httpx.Timeout(1)),
    ):
        fields: dict[str, Any] = {} if timeout is None else {'timeout': timeout}
        linear = LinearClient(CLIENT_ID, CLIENT_SECRET, transport=fake.transport(), **fields)
        assert linear.http.timeout == expected
        await linear.close()


def test_the_key_functions() -> None:
    """R25: a prompt's own posts and R28's keys, one function each; an end's time in UTC."""
    message, task = UUID('0a1b2c3d-0000-4000-8000-000000000001'), UUID('9f8e7d6c-0000-4000-8000-000000000002')
    job = UUID('5e6f7a8b-0000-4000-8000-000000000003')
    assert prompt_key('note', 'act-1') == 'note:act-1'
    assert question_key(message) == f'question:{message}'
    assert options_key(message) == f'options:{message}'
    assert started_key(task) == f'started:{task}'
    assert in_review_key(job) == f'in-review:{job}'
    assert comment_key(job) == f'comment:{job}'
    assert line_key(job, 2) == f'line:{job}:2'
    assert mr_key('https://gitlab.example/1') == 'mr:https://gitlab.example/1'
    ended = datetime(2026, 11, 8, 22, 39, 35, 494000, tzinfo=timezone(timedelta(hours=1)))
    assert end_key(task, ended) == f'end:{task}:2026-11-08T21:39:35.494000+00:00'
    assert end_key(task, ended) == end_key(task, ended.astimezone(UTC))
    with pytest.raises(ValueError, match='offset'):
        end_key(task, datetime(2026, 11, 8))


# --- R25: the keyed posts ---


def test_post_id_is_derived_stable_and_v4() -> None:
    """R25: the UUID v5 of the key in the fixed namespace, its version bits set to 4; one key pinned, so a change of
    the namespace or the derivation fails here before it doubles every post after a deploy."""
    key = 'comment:7f3c2a10-0000-4000-8000-000000000001'
    found = post_id(key)
    assert found == UUID('d1c80a05-2e1c-4753-b186-2604a7cc6763')
    assert post_id(key) == found
    assert (found.int >> 76) & 0xF == 4  # the version bits
    assert (found.int >> 62) & 0x3 == 0b10  # the RFC 4122 variant
    assert (found.version, found.variant) == (4, 'specified in RFC 4122')
    v5 = uuid5(NAMESPACE, key)
    assert found.hex == v5.hex[:12] + '4' + v5.hex[13:]
    assert post_id('comment:7f3c2a10-0000-4000-8000-000000000002') != found


async def test_a_recorded_key_posts_nothing(fake: FakeLinear, poster: Poster, record: MemoryLinearRecord) -> None:
    """R25: when the record holds the key, nothing is sent: not even a token is fetched."""
    async with record.transaction() as tx:
        await tx.record_post(post_row('question:q1', SESSION, linear_id=str(post_id('question:q1'))))
    assert await poster.activity('question:q1', SESSION, 'elicitation', BODY) == 'already'
    assert await poster.comment('question:q1', SESSION, ISSUE, BODY) == 'already'
    assert await poster.external_url('question:q1', SESSION, 'MR', 'https://gitlab.example/1') == 'already'
    assert fake.requests == []


async def test_a_post_is_recorded_with_its_id(
    fake: FakeLinear, poster: Poster, record: MemoryLinearRecord, clock: Clock
) -> None:
    """R25: a post that went out is recorded with its key, its session, its task, its ID and its time."""
    assert await poster.activity('question:q2', SESSION, 'elicitation', BODY, task_id=TASK) == 'posted'
    stored = await posted(record, 'question:q2')
    assert stored is not None
    assert (stored.session_id, stored.task_id, stored.linear_id) == (SESSION, TASK, str(post_id('question:q2')))
    assert stored.posted_at <= clock.at
    assert list(fake.activities) == [str(post_id('question:q2'))]
    assert await poster.activity('question:q2', SESSION, 'elicitation', BODY, task_id=TASK) == 'already'
    assert len(fake.mutations) == 1


@pytest.mark.parametrize('kind', ['activity', 'comment'])
async def test_a_repeat_refused_by_id_counts_as_posted(
    fake: FakeLinear, client: LinearClient, clock: Clock, caplog: pytest.LogCaptureFixture, kind: str
) -> None:
    """R25, D16, O1: a post that went out and was never recorded (a crash between Linear's answer and the record) is
    sent again with the same ID; Linear refuses it, and that counts as posted and is recorded."""
    key = f'{kind}:job-7'

    async def post(poster: Poster) -> str:
        if kind == 'activity':
            return await poster.activity(key, SESSION, 'thought', BODY, task_id=TASK)
        return await poster.comment(key, SESSION, ISSUE, BODY, task_id=TASK, tail=TAIL)

    assert await post(Poster(client, MemoryLinearRecord(), now=clock)) == 'posted'
    lost = MemoryLinearRecord()  # the record never got the key
    assert await post(Poster(client, lost, now=clock)) == 'posted'
    held = fake.activities if kind == 'activity' else fake.comments
    assert list(held) == [str(post_id(key))]
    assert len(fake.mutations) == 2
    stored = await posted(lost, key)
    assert stored is not None
    assert (stored.session_id, stored.task_id, stored.linear_id) == (SESSION, TASK, str(post_id(key)))
    assert f'post {key}: Linear holds its ID already, so it counts as posted' in caplog.text


async def test_the_posters_own_clock_is_utc(client: LinearClient, record: MemoryLinearRecord) -> None:
    now = Poster(client, record).now()
    assert now.utcoffset() == timedelta(0)


async def test_two_keys_of_one_prompt_give_two_ids(fake: FakeLinear, poster: Poster) -> None:
    """R25: a prompt's own posts each have a key, `<name>:<activity id>`, and so an ID of their own."""
    activity = str(uuid4())
    keys = [f'received:{activity}', f'note:{activity}']
    for key in keys:
        assert await poster.activity(key, SESSION, 'thought', f'{BODY} {key}') == 'posted'
    assert set(fake.activities) == {str(post_id(key)) for key in keys}
    assert len(fake.activities) == 2


# --- R26: the hold ---


async def test_a_graphql_error_holds_the_key_for_300_seconds(
    fake: FakeLinear, poster: Poster, record: MemoryLinearRecord, clock: Clock
) -> None:
    """R26: R26's error is raised and holds the key for 5 minutes, no less; it is not recorded; once the hold has
    passed, the post goes out and is recorded."""
    assert HOLD_S == 300
    key = 'comment:job-8'
    fake.fail('CommentCreate', graphql_error('Issue is archived', 'ENTITY_NOT_FOUND'))
    with pytest.raises(LinearGraphQLError, match='Issue is archived') as raised:
        await poster.comment(key, SESSION, ISSUE, BODY, task_id=TASK)
    assert_clean(raised.value, fake)
    assert await posted(record, key) is None
    sent = len(fake.mutations)
    assert await poster.comment(key, SESSION, ISSUE, BODY, task_id=TASK) == 'held'
    clock.advance(299.999)
    assert await poster.comment(key, SESSION, ISSUE, BODY, task_id=TASK) == 'held'
    assert len(fake.mutations) == sent
    clock.advance(0.001)
    assert await poster.comment(key, SESSION, ISSUE, BODY, task_id=TASK) == 'posted'
    assert await posted(record, key) is not None
    assert list(fake.comments) == [str(post_id(key))]


async def test_a_held_key_is_held_again_when_it_fails_again(fake: FakeLinear, poster: Poster, clock: Clock) -> None:
    """R26: never given up, tried every 5 minutes."""
    key = 'line:job-9:1'
    fake.fail('AgentActivityCreate', unsuccessful(), times=2)
    for _ in range(2):
        with pytest.raises(LinearGraphQLError):
            await poster.activity(key, SESSION, 'thought', BODY)
        assert await poster.activity(key, SESSION, 'thought', BODY) == 'held'
        clock.advance(HOLD_S)
    assert await poster.activity(key, SESSION, 'thought', BODY) == 'posted'


async def test_a_new_poster_tries_a_held_key_at_once(
    fake: FakeLinear, client: LinearClient, poster: Poster, record: MemoryLinearRecord, clock: Clock
) -> None:
    """R26: the hold is in memory only, so a restart tries the key at once."""
    key = 'question:q3'
    fake.fail('AgentActivityCreate', graphql_error('Agent session not found', 'ENTITY_NOT_FOUND'))
    with pytest.raises(LinearGraphQLError):
        await poster.activity(key, SESSION, 'elicitation', BODY)
    assert await poster.activity(key, SESSION, 'elicitation', BODY) == 'held'
    restarted = Poster(client, record, now=clock)
    assert await restarted.activity(key, SESSION, 'elicitation', BODY) == 'posted'
    assert await posted(record, key) is not None


async def test_another_key_goes_out_while_one_is_held(fake: FakeLinear, poster: Poster) -> None:
    """R26: one bad post can't hide the next one."""
    fake.fail('CommentCreate', graphql_error('Comment body too long', 'INVALID_INPUT'))
    with pytest.raises(LinearGraphQLError):
        await poster.comment('comment:job-10', SESSION, ISSUE, BODY)
    assert await poster.activity('question:q4', SESSION, 'elicitation', BODY) == 'posted'
    assert await poster.comment('comment:job-11', SESSION, ISSUE, BODY) == 'posted'
    assert await poster.comment('comment:job-10', SESSION, ISSUE, BODY) == 'held'


@pytest.mark.parametrize(
    'failure',
    [too_many(), rate_limited(429), rate_limited(200), server_error(502), connect(), read_timeout()],
    ids=['429', 'ratelimited-429', 'ratelimited-200', '502', 'connect', 'read-timeout'],
)
async def test_r8s_error_holds_nothing(
    fake: FakeLinear, poster: Poster, record: MemoryLinearRecord, failure: Failure
) -> None:
    """R8: an error that fails for now, RATELIMITED included, is raised with no hold and no record, so
    the next try goes out at once."""
    key = 'comment:job-12'
    fake.fail('CommentCreate', failure)
    with pytest.raises(LinearUnavailableError) as raised:
        await poster.comment(key, SESSION, ISSUE, BODY)
    assert_clean(raised.value, fake)
    assert await posted(record, key) is None
    assert await poster.comment(key, SESSION, ISSUE, BODY) == 'posted'
    assert await posted(record, key) is not None


@pytest.mark.parametrize(
    'failure',
    [
        graphql_error('Argument Validation Error', 'INPUT_ERROR'),  # INPUT_ERROR with another message
        graphql_error('conflict on insert of Comment', 'INVALID_INPUT'),  # the prefix with another code
        graphql_errors([conflict('Comment')], status=400),  # both under another status
        graphql_errors(
            [
                error_entry('conflict on insert of Comment', 'OTHER'),
                error_entry('Argument Validation Error', 'INPUT_ERROR'),
            ]
        ),  # the prefix and the code on two different errors
    ],
    ids=['input-error-other-message', 'prefix-other-code', 'status-400', 'two-entries'],
)
async def test_r26s_error_is_not_the_ids_answer(
    fake: FakeLinear, poster: Poster, record: MemoryLinearRecord, failure: Failure
) -> None:
    """R25, R26: only both conditions on one error, at HTTP 200, count as posted; anything else is R26's
    error, its key held and not recorded."""
    key = 'comment:job-13'
    fake.fail('CommentCreate', failure)
    with pytest.raises(LinearGraphQLError):
        await poster.comment(key, SESSION, ISSUE, BODY)
    assert await posted(record, key) is None
    assert await poster.comment(key, SESSION, ISSUE, BODY) == 'held'


async def test_an_external_url_repeats_harmlessly(
    fake: FakeLinear, client: LinearClient, poster: Poster, record: MemoryLinearRecord, clock: Clock
) -> None:
    """R25, R28, O1: `agentSessionUpdate` takes no ID and is recorded with none; sent again after a lost record, it
    leaves one link, and a second MR's link keeps the first."""
    first = 'https://gitlab.example/runtime/-/merge_requests/1'
    assert await poster.external_url(f'mr:{first}', SESSION, 'MR', first, task_id=TASK) == 'posted'
    stored = await posted(record, f'mr:{first}')
    assert stored is not None
    assert (stored.linear_id, stored.task_id) == (None, TASK)
    again = Poster(client, MemoryLinearRecord(), now=clock)
    assert await again.external_url(f'mr:{first}', SESSION, 'MR', first, task_id=TASK) == 'posted'
    second = 'https://gitlab.example/runtime/-/merge_requests/2'
    assert await poster.external_url(f'mr:{second}', SESSION, 'MR', second) == 'posted'
    assert fake.external_urls == {SESSION: [{'label': 'MR', 'url': first}, {'label': 'MR', 'url': second}]}


async def test_an_ephemeral_line_has_no_key_no_id_and_no_record(
    fake: FakeLinear, poster: Poster, record: MemoryLinearRecord
) -> None:
    """R25, D17: an ephemeral line goes out with no chosen ID and leaves no record; one that fails is dropped, with no
    hold and no error."""
    assert await poster.ephemeral(SESSION, 'thought', 'implement is running, 12 min') is True
    sent = fake.calls('AgentActivityCreate')[0]['input']
    assert 'id' not in sent
    assert sent['ephemeral'] is True
    assert record.tables.posts == {}
    fake.fail('AgentActivityCreate', graphql_error('Agent session not found', 'ENTITY_NOT_FOUND'))
    assert await poster.ephemeral(SESSION, 'thought', 'implement is running, 22 min') is False
    fake.fail('AgentActivityCreate', connect())
    assert await poster.ephemeral(SESSION, 'thought', 'implement is running, 32 min') is False
    assert await poster.ephemeral(SESSION, 'thought', 'implement is running, 42 min') is True
    assert record.tables.posts == {}
    assert len(fake.activities) == 2


async def test_the_poster_keeps_each_sessions_last_activity(
    fake: FakeLinear, poster: Poster, record: MemoryLinearRecord, clock: Clock
) -> None:
    """R34: the time each session last got an activity the poster sent, keyed or ephemeral; not for a
    comment, an MR link, a held or recorded key, a failure, or Linear's answer that the ID exists. In memory only."""
    assert poster.last_activity(SESSION) is None
    await poster.comment('comment:job-20', SESSION, ISSUE, BODY)
    await poster.external_url('mr:https://gitlab.example/20', SESSION, 'MR', 'https://gitlab.example/20')
    assert poster.last_activity(SESSION) is None
    await poster.activity('line:job-20:1', SESSION, 'thought', 'review job 1: finished')
    keyed = poster.last_activity(SESSION)
    assert keyed is not None
    clock.advance(60)
    fake.fail('AgentActivityCreate', connect())
    assert await poster.ephemeral(SESSION, 'thought', 'review is queued') is False
    assert poster.last_activity(SESSION) == keyed
    fake.fail('AgentActivityCreate', graphql_error('Something broke', 'INTERNAL_ERROR'))
    with pytest.raises(LinearGraphQLError):
        await poster.activity('question:q20', SESSION, 'elicitation', BODY)
    assert await poster.activity('question:q20', SESSION, 'elicitation', BODY) == 'held'
    assert await poster.activity('line:job-20:1', SESSION, 'thought', 'again') == 'already'
    assert poster.last_activity(SESSION) == keyed
    fake.created['AgentActivity'][str(post_id('line:job-21:1'))] = {}  # posted before a crash (R25, O1)
    assert await poster.activity('line:job-21:1', SESSION, 'thought', 'fix job 2: finished') == 'posted'
    assert poster.last_activity(SESSION) == keyed
    assert await poster.ephemeral(SESSION, 'thought', 'review is queued') is True
    ephemeral = poster.last_activity(SESSION)
    assert ephemeral is not None
    assert ephemeral > keyed
    assert poster.last_activity('another-session') is None
    assert Poster(poster.client, record, clock).last_activity(SESSION) is None  # a restart forgets


# --- R27: the cut ---


def test_a_long_text_is_cut_with_the_chat_link_last() -> None:
    """R27: at most 50,000 characters; a longer text is cut with a line that says so and names `srt show <8 hex>`, and
    R29's chat link stays last."""
    assert LIMIT == 50_000
    text = fit('x' * 50_001, task_id=TASK, tail=TAIL)
    assert len(text) == 50_000
    assert text.endswith(TAIL)
    assert text.startswith('x' * 49_000)
    assert '\n\n(Cut to 50,000 characters. The task: `srt show 1a2b3c4d`.)' + TAIL in text
    exact = 'y' * (50_000 - len(TAIL))
    assert fit(exact, task_id=TASK, tail=TAIL) == exact + TAIL
    assert fit('short', task_id=TASK, tail=TAIL) == 'short' + TAIL
    alone = fit('z' * 50_001)
    assert len(alone) == 50_000
    assert alone.endswith('\n\n(Cut to 50,000 characters.)')
    assert 'srt show' not in alone
    wide = fit('é' * 60_000, task_id=TASK)  # characters, not bytes
    assert len(wide) == 50_000
    with pytest.raises(ValueError, match='no room'):
        fit('a' * 10, tail='t' * 50_000)


async def test_the_poster_cuts_every_body(fake: FakeLinear, poster: Poster) -> None:
    """R27: the poster applies the cut to every body it sends, the chat link last."""
    await poster.comment('comment:job-14', SESSION, ISSUE, 'c' * 50_001, task_id=TASK, tail=TAIL)
    await poster.activity('question:q5', SESSION, 'elicitation', 'q' * 60_000, task_id=TASK)
    await poster.ephemeral(SESSION, 'thought', 'e' * 50_001)
    comment = fake.calls('CommentCreate')[0]['input']['body']
    question, line = (variables['input']['content']['body'] for variables in fake.calls('AgentActivityCreate'))
    assert (len(comment), len(question), len(line)) == (50_000, 50_000, 50_000)
    assert comment.endswith(TAIL)
    assert '`srt show 1a2b3c4d`' in comment
    assert '`srt show 1a2b3c4d`' in question
