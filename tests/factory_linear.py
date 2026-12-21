"""A fake Linear on httpx's mock transport (linear A5, R25), a fake API (the Linear service's tests), the
webhook's deliveries, and rows of the Linear adapter's record (A9).

`FakeLinear.handler` serves both of Linear's URLs: the token request, checked for its form fields and its Basic auth,
handing out `token-1`, `token-2`, ...; and GraphQL, keyed on `operationName`. It records every mutation, keeps what the
creates made, and enforces their `id`s as Linear does (O1): an ID not in the v4 format is refused, and a second create
with an existing ID gets O1's answer and creates nothing. A second `addedExternalUrls` with one URL leaves one link. It
can be scripted to fail the next calls of an operation (`fail`), and answers other queries from `answers`;
`prompt_pages` answers the sweep's `PromptActivities` as Linear does, the newest first, in pages with a cursor, and
`AgentSessionStatus` (R18b) answers each session's status from `session_statuses`, which a test sets. It holds
the teams' workflow states and each issue's state (R28 items 1 and 6): it answers the moves' `IssueState` from them,
and its `IssueUpdate` takes only a move to the team's first started state (D7) or one forward to its started state
named "In Review" (D29), recording any other in `wrong_moves`. It
serves `uploads.linear.app` too (inputs R20): each URL's answer from `uploads` (`Served`: a status, headers and a
body, whole or streamed), a scripted failure by URL (`fail(url, ...)`), a 401 without a valid token, a 404 for a URL
it doesn't serve; `upload_requests` lists the upload URLs requested.

`FakeApi` holds timelines by task ID, in the API's own `TaskDetail` shape, lists them as `GET /tasks` does, gives a
task's decisions, lists its `repos` as `GET /repos` does (linear R49, api R35; by default the names the API lists before
M12's switch, the fixture workspace's targets, each with no workspace), answers the calls the adapter makes with the
API's rules for a 409 and its refusal of a repo it doesn't list (api R34), records each request with its
body and its timeouts (`timeouts`, inputs R21), and can be scripted to raise httpx's real errors or to answer a 5xx
or a 4xx. As the API does (api R24), it answers 401 to a request without `Authorization: Bearer <token>` (its `token`,
the tests' API_TOKEN unless a test changes it), after recording it, so every adapter test shows that the header is
sent (linear R48, A11). `World` puts the two fakes, the in-memory record and a clock together for the service's tests.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import copy
import hashlib
import hmac
import json
from collections.abc import AsyncIterable
from collections.abc import AsyncIterator
from collections.abc import Callable
from dataclasses import dataclass
from dataclasses import field
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl
from uuid import RFC_4122
from uuid import UUID
from uuid import uuid4

import httpx

from shibui_runtime.factory.api_client import ApiClient
from shibui_runtime.factory.api_models import DecisionDetail
from shibui_runtime.factory.api_models import MessageView
from shibui_runtime.factory.api_models import TaskDetail
from shibui_runtime.factory.api_models import TaskSummary
from shibui_runtime.factory.linear.client import GRAPHQL_URL
from shibui_runtime.factory.linear.client import SCOPE
from shibui_runtime.factory.linear.client import TOKEN_URL
from shibui_runtime.factory.linear.client import LinearClient
from shibui_runtime.factory.linear.record import LinearLinkRow
from shibui_runtime.factory.linear.record import LinearPostRow
from shibui_runtime.factory.linear.record import LinearPromptRow
from shibui_runtime.factory.linear.record import LinearSessionRow
from shibui_runtime.factory.linear.record import MemoryLinearRecord
from shibui_runtime.factory.linear.uploads import UPLOADS
from shibui_runtime.factory.linear.worker import Worker
from shibui_runtime.factory.testing import T0
from shibui_runtime.factory.testing import Clock
from tests.factory_http import API_TOKEN

CLIENT_ID = 'linear-client-id-0f3a'
CLIENT_SECRET = 'linear-client-secret-9b7e5c1d'  # noqa: S105 (a fake)

TOKEN = 'token'  # noqa: S105 (the name `fail` takes for the token request)

# the four mutations the client makes, by operation name: their root field and what they create
MUTATIONS = {
    'AgentActivityCreate': 'agentActivityCreate',
    'CommentCreate': 'commentCreate',
    'AgentSessionUpdate': 'agentSessionUpdate',
    'IssueUpdate': 'issueUpdate',
}
_CREATED = {'AgentActivityCreate': ('AgentActivity', 'agentActivity'), 'CommentCreate': ('Comment', 'comment')}

# R28 item 1, D7: a team's workflow states, of all seven types; its two started states listed out of their positions'
# order, so that the first listed isn't the first started one
TEAM = 'team-1'
FIRST_STARTED = 'state-progress'
IN_REVIEW_STATE = 'state-review'  # R28 item 6, D29: the team's started state named "In Review"
TEAM_STATES: list[dict[str, Any]] = [
    {'id': 'state-triage', 'name': 'Triage', 'type': 'triage', 'position': 0.0},
    {'id': 'state-backlog', 'name': 'Backlog', 'type': 'backlog', 'position': 0.0},
    {'id': 'state-todo', 'name': 'Todo', 'type': 'unstarted', 'position': 1.0},
    {'id': IN_REVIEW_STATE, 'name': 'In Review', 'type': 'started', 'position': 3.0},
    {'id': FIRST_STARTED, 'name': 'In Progress', 'type': 'started', 'position': 2.0},
    {'id': 'state-done', 'name': 'Done', 'type': 'completed', 'position': 4.0},
    {'id': 'state-canceled', 'name': 'Canceled', 'type': 'canceled', 'position': 5.0},
    {'id': 'state-duplicate', 'name': 'Duplicate', 'type': 'duplicate', 'position': 6.0},
]
STATE_OF_TYPE = {s['type']: s['id'] for s in TEAM_STATES}  # a state of each type (of `started`, the first one)
assert STATE_OF_TYPE['started'] == FIRST_STARTED


def is_v4(value: Any) -> bool:
    """A UUID in its canonical text, version 4 and the RFC 4122 variant."""
    if not isinstance(value, str):
        return False
    try:
        found = UUID(value)
    except ValueError:
        return False
    return str(found) == value and found.version == 4 and found.variant == RFC_4122


def error_entry(message: str, code: str | None, type_: str | None = None) -> dict[str, Any]:
    extensions: dict[str, Any] = {}
    if code is not None:
        extensions['code'] = code
    if type_ is not None:
        extensions['type'] = type_
    return {'message': message, 'extensions': extensions}


def conflict(kind: str) -> dict[str, Any]:
    """O1: Linear's answer to a second create with one `id`."""
    return error_entry(f'conflict on insert of {kind}', 'INPUT_ERROR', 'invalid input')


@dataclass
class Failure:
    """One scripted failure: one of httpx's real errors raised, an answer, or a mutation's `success: false`."""

    error: type[httpx.RequestError] | None = None
    status: int = 200
    body: Any = None
    text: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    unsuccessful: bool = False

    def respond(self, request: httpx.Request) -> httpx.Response:
        if self.error is not None:
            raise self.error('scripted', request=request)
        if self.text is not None:
            return httpx.Response(self.status, text=self.text, headers=self.headers)
        if self.body is None:
            return httpx.Response(self.status, headers=self.headers)
        return httpx.Response(self.status, json=self.body, headers=self.headers)


def connect() -> Failure:
    return Failure(error=httpx.ConnectError)


def read_timeout() -> Failure:
    return Failure(error=httpx.ReadTimeout)


def server_error(status: int = 503) -> Failure:
    return Failure(status=status, text='upstream connect error')


def too_many() -> Failure:
    """A 429 with `RATELIMITED` in `errors[].extensions.code` and a `Retry-After`, as Linear's docs describe it."""
    body = {'errors': [error_entry('Rate limit exceeded', 'RATELIMITED')]}
    return Failure(status=429, body=body, headers={'Retry-After': '60'})


def rate_limited(status: int = 200) -> Failure:
    """A `RATELIMITED` GraphQL error at another HTTP status."""
    return Failure(status=status, body={'data': None, 'errors': [error_entry('Rate limit exceeded', 'RATELIMITED')]})


def unauthorized() -> Failure:
    body = {'errors': [error_entry('Authentication required, not authenticated', 'AUTHENTICATION_ERROR')]}
    return Failure(status=401, body=body)


def graphql_error(message: str, code: str | None, status: int = 200) -> Failure:
    return Failure(status=status, body={'data': None, 'errors': [error_entry(message, code)]})


def graphql_errors(entries: list[dict[str, Any]], status: int = 200) -> Failure:
    return Failure(status=status, body={'data': None, 'errors': entries})


def unsuccessful() -> Failure:
    return Failure(unsuccessful=True)


@dataclass
class Served:
    """inputs R20: an upload as `uploads.linear.app` answers it: its body, whole or as a function that streams it, its
    status and its headers."""

    body: bytes | Callable[[], AsyncIterable[bytes]] = b''
    status: int = 200
    headers: dict[str, str] = field(default_factory=dict)


class FakeLinear:
    def __init__(self, client_id: str = CLIENT_ID, client_secret: str = CLIENT_SECRET) -> None:
        self.basic = 'Basic ' + base64.b64encode(f'{client_id}:{client_secret}'.encode()).decode()
        self.tokens: list[str] = []  # every token handed out
        self.valid: set[str] = set()
        self.requests: list[httpx.Request] = []  # every request, the token's included
        self.mutations: list[tuple[str, dict[str, Any]]] = []  # every mutation that reached it: (operation, variables)
        self.created: dict[str, dict[str, dict[str, Any]]] = {'AgentActivity': {}, 'Comment': {}}  # kind: id: input
        self.external_urls: dict[str, list[dict[str, str]]] = {}  # session: its links
        self.answers: dict[str, Any] = {}  # operation: its data, or a function of the variables giving it
        # R18b: each session's status, which a test sets; `AgentSessionStatus` answers a session not named with null
        self.session_statuses: dict[str, str] = {}
        self.answers['AgentSessionStatus'] = self._session_status
        self._failures: dict[str, list[Failure]] = {}
        # R28 item 1: the teams' workflow states, and each issue's team and state (None: Linear gives no such issue);
        # an issue not named is in TEAM's unstarted state
        self.teams: dict[str, list[dict[str, Any]]] = {TEAM: copy.deepcopy(TEAM_STATES)}
        self.issue_teams: dict[str, str] = {}
        self.issue_states: dict[str, str | None] = {}
        # D7, D29: every move to another state than the first started one, or forward to In Review
        self.wrong_moves: list[dict[str, Any]] = []
        self.uploads: dict[str, Served] = {}  # inputs R20: each upload's answer, by URL

    # --- scripting ---

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    def fail(self, operation: str, failure: Failure, times: int = 1) -> None:
        """The next `times` calls of `operation` (an operation name, or `TOKEN`) fail with `failure`."""
        self._failures.setdefault(operation, []).extend([failure] * times)

    def expire_token(self) -> None:
        """The current token stops working, so the next call gets a 401."""
        self.valid.discard(self.tokens[-1])

    def _next_failure(self, operation: str) -> Failure | None:
        queue = self._failures.get(operation)
        return queue.pop(0) if queue else None

    # --- what it holds ---

    @property
    def activities(self) -> dict[str, dict[str, Any]]:
        return self.created['AgentActivity']

    @property
    def comments(self) -> dict[str, dict[str, Any]]:
        return self.created['Comment']

    def calls(self, operation: str) -> list[dict[str, Any]]:
        return [variables for name, variables in self.mutations if name == operation]

    def reads(self, operation: str) -> list[dict[str, Any]]:
        """The variables of every request of a query, failed ones included."""
        found = []
        for request in self.requests:
            if str(request.url) == GRAPHQL_URL:
                payload = json.loads(request.content)
                if payload.get('operationName') == operation:
                    found.append(payload.get('variables') or {})
        return found

    def upload_requests(self) -> list[str]:
        """inputs R20: the URL of every request to `uploads.linear.app`, in order, failed ones included."""
        return [str(request.url) for request in self.requests if str(request.url).startswith(UPLOADS)]

    def posted_bodies(self) -> list[str]:
        """The bodies of every activity and comment sent, whatever the answer."""
        bodies = []
        for _, variables in self.mutations:
            values = variables.get('input', {})
            body = values.get('body', values.get('content', {}).get('body'))
            if isinstance(body, str):
                bodies.append(body)
        return bodies

    # --- the transport ---

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = str(request.url)
        if url == TOKEN_URL:
            return self._token(request)
        if url == GRAPHQL_URL:
            return self._graphql(request)
        if url.startswith(UPLOADS):
            return self._upload(request)
        return httpx.Response(404)

    def _upload(self, request: httpx.Request) -> httpx.Response:
        """inputs R20: an upload's `GET`: a scripted failure first, then a 401 without a valid token, then its answer,
        or a 404 for a URL not served."""
        assert request.method == 'GET'
        failure = self._next_failure(str(request.url))
        if failure is not None:
            return failure.respond(request)
        auth = request.headers.get('authorization', '')
        if not auth.startswith('Bearer ') or auth.removeprefix('Bearer ') not in self.valid:
            return httpx.Response(401)
        served = self.uploads.get(str(request.url))
        if served is None:
            return httpx.Response(404)
        content = served.body() if callable(served.body) else served.body
        return httpx.Response(served.status, headers=served.headers, content=content)

    def _token(self, request: httpx.Request) -> httpx.Response:
        assert request.method == 'POST'
        assert request.headers['content-type'] == 'application/x-www-form-urlencoded'
        assert dict(parse_qsl(request.content.decode())) == {'grant_type': 'client_credentials', 'scope': SCOPE}
        assert request.headers['authorization'] == self.basic
        failure = self._next_failure(TOKEN)
        if failure is not None:
            return failure.respond(request)
        token = f'token-{len(self.tokens) + 1}'
        self.tokens.append(token)
        self.valid.add(token)
        return httpx.Response(200, json={'access_token': token, 'token_type': 'Bearer', 'expires_in': 2591999})

    def _graphql(self, request: httpx.Request) -> httpx.Response:
        assert request.method == 'POST'
        payload = json.loads(request.content)
        operation = payload.get('operationName')
        assert isinstance(operation, str)
        assert operation in payload['query']
        variables = payload.get('variables') or {}
        if operation in MUTATIONS:
            assert MUTATIONS[operation] in payload['query']
            self.mutations.append((operation, variables))
        failure = self._next_failure(operation)
        if failure is not None:
            if failure.unsuccessful:
                return httpx.Response(200, json={'data': {MUTATIONS[operation]: {'success': False}}})
            return failure.respond(request)
        auth = request.headers.get('authorization', '')
        if not auth.startswith('Bearer ') or auth.removeprefix('Bearer ') not in self.valid:
            return unauthorized().respond(request)
        if operation in _CREATED:
            return self._create(operation, variables['input'])
        if operation == 'AgentSessionUpdate':
            return self._session_update(variables)
        if operation == 'IssueUpdate':
            return self._issue_update(variables)
        if operation == 'IssueState' and operation not in self.answers:
            return self._issue_state(variables)
        answer = self.answers.get(operation)
        if answer is None:
            return graphql_error(f'Unknown operation {operation}', 'GRAPHQL_VALIDATION_FAILED', 400).respond(request)
        data = answer(variables) if callable(answer) else answer
        return httpx.Response(200, json={'data': data})

    def _create(self, operation: str, values: dict[str, Any]) -> httpx.Response:
        kind, field_name = _CREATED[operation]
        held = self.created[kind]
        item_id = values.get('id')
        if item_id is None:
            item_id = str(uuid4())
        elif not is_v4(item_id):
            body = {'data': None, 'errors': [error_entry('Argument Validation Error', 'INPUT_ERROR', 'invalid input')]}
            return httpx.Response(200, json=body)
        elif item_id in held:
            return httpx.Response(200, json={'data': None, 'errors': [conflict(kind)]})
        held[item_id] = values
        return httpx.Response(
            200, json={'data': {MUTATIONS[operation]: {'success': True, field_name: {'id': item_id}}}}
        )

    def _session_status(self, variables: dict[str, Any]) -> dict[str, Any]:
        """R18b: `AgentSessionStatus`, from `session_statuses`."""
        status = self.session_statuses.get(variables['id'])
        return {'agentSession': None if status is None else {'status': status}}

    def _session_update(self, variables: dict[str, Any]) -> httpx.Response:
        links = self.external_urls.setdefault(variables['id'], [])
        for added in variables['input'].get('addedExternalUrls', []):
            if all(link['url'] != added['url'] for link in links):
                links.append(added)
        return httpx.Response(200, json={'data': {'agentSessionUpdate': {'success': True}}})

    # --- the issue's state and its moves (R28 items 1 and 6, D7, D29) ---

    def state_of(self, issue_id: str) -> dict[str, Any] | None:
        """The issue's state as Linear holds it: its team's state of that ID."""
        state_id = self.issue_states.get(issue_id, STATE_OF_TYPE['unstarted'])
        if state_id is None:
            return None
        return next(s for s in self.teams[self.issue_teams.get(issue_id, TEAM)] if s['id'] == state_id)

    def first_started(self, issue_id: str) -> str | None:
        started = [s for s in self.teams[self.issue_teams.get(issue_id, TEAM)] if s['type'] == 'started']
        return min(started, key=lambda s: (s['position'], s['id']))['id'] if started else None

    def _issue_state(self, variables: dict[str, Any]) -> httpx.Response:
        """`IssueState`: the issue's state, and its team's states filtered on the type `started`, as the query asks."""
        issue_id = variables['id']
        state = self.state_of(issue_id)
        if state is None:
            return httpx.Response(200, json={'data': {'issue': None}})
        team = self.issue_teams.get(issue_id, TEAM)
        nodes = [
            {'id': s['id'], 'name': s['name'], 'type': s['type'], 'position': s['position']}
            for s in self.teams[team]
            if s['type'] == 'started'
        ]
        issue = {
            'id': issue_id,
            'state': {'id': state['id'], 'type': state['type']},
            'team': {'id': team, 'states': {'nodes': nodes}},
        }
        return httpx.Response(200, json={'data': {'issue': issue}})

    def in_review(self, issue_id: str) -> dict[str, Any] | None:
        """D29: the issue's team's one started state named exactly "In Review"; none without one, or with two."""
        team = self.teams[self.issue_teams.get(issue_id, TEAM)]
        named = [s for s in team if s['type'] == 'started' and s['name'] == 'In Review']
        return named[0] if len(named) == 1 else None

    def _issue_update(self, variables: dict[str, Any]) -> httpx.Response:
        """D7: a move to the team's first started state; D29: a move to its In Review state, only forward, from a state
        of the type `triage`, `backlog` or `unstarted` or a started state of a lower position. Another is recorded in
        `wrong_moves` (which the World's `close` checks, since the pass logs an exception and goes on) and fails
        here."""
        issue_id = variables['id']
        first, review, state = self.first_started(issue_id), self.in_review(issue_id), self.state_of(issue_id)
        forward = (
            review is not None
            and state is not None
            and (
                state['type'] in ('triage', 'backlog', 'unstarted')
                or (state['type'] == 'started' and state['position'] < review['position'])
            )
        )
        allowed = [{'stateId': first}] if first is not None else []
        if forward and review is not None:
            allowed.append({'stateId': review['id']})
        if variables['input'] not in allowed:
            self.wrong_moves.append(variables)
            raise AssertionError(f'D7, D29: a move of {issue_id} to {variables["input"]}, none of {allowed}')
        self.issue_states[issue_id] = variables['input']['stateId']
        return httpx.Response(200, json={'data': {'issueUpdate': {'success': True}}})


# --- rows of the record (linear R38) ---


def session_row(session_id: str | None = None, **fields: Any) -> LinearSessionRow:
    values: dict[str, Any] = {
        'id': session_id or str(uuid4()),
        'issue_id': str(uuid4()),
        'issue_identifier': 'ENG-1',
        'url': 'https://linear.app/acme/issue/ENG-1#agent-session',
        'creator_id': 'owner',
        'recorded_at': T0,
    }
    values.update(fields)
    return LinearSessionRow.model_validate(values)


def prompt_row(session_id: str, at: datetime = T0, **fields: Any) -> LinearPromptRow:
    values: dict[str, Any] = {
        'id': str(uuid4()),
        'created_at': at,
        'user_id': 'owner',
        'body': 'Work on ENG-1',
        'session_id': session_id,
        'session_url': 'https://linear.app/acme/issue/ENG-1#agent-session',
        'session_creator_id': 'owner',
        'issue_id': str(uuid4()),
        'issue_identifier': 'ENG-1',
        'came_by': 'webhook',
        'arrived_at': at,
    }
    values.update(fields)
    return LinearPromptRow.model_validate(values)


def link_row(task_id: UUID, session_id: str, issue_id: str, at: datetime = T0, **fields: Any) -> LinearLinkRow:
    values: dict[str, Any] = {'task_id': task_id, 'session_id': session_id, 'issue_id': issue_id, 'linked_at': at}
    values.update(fields)
    return LinearLinkRow.model_validate(values)


def post_row(key: str, session_id: str, at: datetime = T0, **fields: Any) -> LinearPostRow:
    values: dict[str, Any] = {'key': key, 'session_id': session_id, 'posted_at': at}
    values.update(fields)
    return LinearPostRow.model_validate(values)


# --- Linear's reads (linear R22, R23, R35) ---

OWNER = '11111111-1111-4111-8111-111111111111'  # the fixtures' fake for the owner's user ID, LINEAR_OWNER_ID
ORGANIZATION = '22222222-2222-4222-8222-222222222222'  # the fixtures' fake organizationId
APP_USER = '33333333-3333-4333-8333-333333333333'  # the fixtures' fake appUserId, the viewer of FakeLinear
OAUTH_CLIENT = '44444444444444444444444444444444'  # the fixtures' fake oauthClientId
OTHER_USER = '55555555-5555-4555-8555-555555555555'
OTHER_APP = '66666666-6666-4666-8666-666666666666'


def activity_node(
    session_id: str,
    created_at: datetime,
    *,
    activity_id: str | None = None,
    body: str | None = 'Work on ENG-1',
    signal: str | None = None,
    user: str = OWNER,
    creator: str = OWNER,
    app_user: str = APP_USER,
    url: str | None = None,
    issue: tuple[str, str] | None = ('issue-1', 'ENG-1'),
    **extra: Any,
) -> dict[str, Any]:
    """A node as R35's query returns it (`extra`: fields the query doesn't ask for, such as O5's `queued`)."""
    return {
        'id': activity_id or str(uuid4()),
        'createdAt': created_at.astimezone(UTC).isoformat().replace('+00:00', 'Z'),
        'signal': signal,
        'user': {'id': user},
        'promptAuthor': {'id': user},
        'content': {} if body is None else {'body': body},
        'agentSession': {
            'id': session_id,
            'url': url if url is not None else f'https://linear.app/acme/agent-session/{session_id}',
            'creator': {'id': creator},
            'appUser': {'id': app_user},
            'issue': None if issue is None else {'id': issue[0], 'identifier': issue[1]},
        },
        **extra,
    }


def prompt_pages(nodes: list[dict[str, Any]], page_size: int = 2) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """`answers['PromptActivities']`: the nodes created from `$after` on, the newest first as Linear orders them
    (`orderBy: createdAt`), `page_size` a page, each page's `endCursor` the cursor of the next."""

    def answer(variables: dict[str, Any]) -> dict[str, Any]:
        after = datetime.fromisoformat(variables['after'])
        found = [n for n in nodes if datetime.fromisoformat(n['createdAt']) >= after]
        found.sort(key=lambda n: (n['createdAt'], n['id']), reverse=True)
        start = 0
        if variables.get('cursor') is not None:
            start = int(variables['cursor'].removeprefix('cursor-'))
        page = found[start : start + page_size]
        end = start + len(page)
        info = {'hasNextPage': end < len(found), 'endCursor': f'cursor-{end}' if page else None}
        return {'agentActivities': {'pageInfo': info, 'nodes': page}}

    return answer


def issue_node(
    issue_id: str = 'issue-1',
    identifier: str = 'ENG-1',
    *,
    title: str = 'Fix the thing',
    description: str | None = 'The thing is broken.',
    labels: tuple[str, ...] = ('repo:alpha',),
) -> dict[str, Any]:
    """An issue as R22's query returns it."""
    return {
        'id': issue_id,
        'identifier': identifier,
        'title': title,
        'description': description,
        'url': f'https://linear.app/acme/issue/{identifier}/fix-the-thing',
        'labels': {'nodes': [{'id': str(uuid4()), 'name': name} for name in labels]},
        'team': {'id': 'team-1', 'key': identifier.split('-')[0]},
        'state': {'id': 'state-1', 'name': 'Todo', 'type': 'unstarted'},
    }


# --- the API (the Linear service's tests) ---


def job_view(template: str, state: str = 'finished', result: dict[str, Any] | None = None, **fields: Any) -> dict:
    values: dict[str, Any] = {
        'id': str(uuid4()),
        'kind': 'claude',
        'template': template,
        'params': {},
        'state': state,
        'attempt': 1,
        'session_id': None,
        'reported_session_id': None,
        'resumes_job_id': None,
        'worker': None,
        'claude_version': None,
        'created_at': T0,
        'started_at': None,
        'ended_at': None,
        'result': result,
        'failure_reason': None,
        'failure_detail': None,
        'cost_usd': None,
        'num_turns': None,
        'duration_s': None,
        'warnings': [],
    }
    values.update(fields)
    return values


def message_view(kind: str, at: datetime = T0, approves_job_id: Any = None, **fields: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        'id': str(uuid4()),
        'kind': kind,
        'text': 'Which layout?' if kind == 'question' else 'hello',
        'approved': None,
        'source': 'factory' if kind == 'question' else 'linear',
        'job_id': None,
        'refused': False,
        'created_at': at,
        'taken_at': None,
        'approves_job_id': approves_job_id,
    }
    values.update(fields)
    return values


def timeline(
    task_id: UUID | None = None,
    *,
    state: str = 'running',
    repo: str = 'alpha',
    linear_issue: str | None = 'ENG-1',
    spec: str | None = None,
    ended_at: datetime | None = None,
    jobs: list[dict[str, Any]] | None = None,
    messages: list[dict[str, Any]] | None = None,
    decisions: list[dict[str, Any]] | None = None,
    status_seq: int = 3,
    at: datetime = T0,
) -> dict[str, Any]:
    """A task's timeline, validated by the API's own `TaskDetail` (api R8), as `GET /tasks/{id}` answers it."""
    if ended_at is None and state in ('done', 'failed', 'cancelled'):
        ended_at = at + timedelta(hours=1)
    data = {
        'id': str(task_id or uuid4()),
        'repo': repo,
        'ref': 'master',
        'playbook': 'software-change',
        'linear_issue': linear_issue,
        'state': state,
        'phase': None,
        'question': None,
        'cost_usd': 0.0,
        'status_seq': status_seq,
        'source': 'linear',
        'created_at': at,
        'updated_at': at,
        'ended_at': ended_at,
        'template': None,
        'spec': spec,
        'jobs': jobs or [],
        'messages': messages or [],
        'decisions': decisions or [],
    }
    return TaskDetail.model_validate(data).model_dump(mode='json')


def decision_view(action: str | None = 'start_job', at: datetime = T0, **fields: Any) -> dict[str, Any]:
    """A decision as the timeline gives it (api R8's `DecisionView`)."""
    values: dict[str, Any] = {
        'id': str(uuid4()),
        'trigger': {'kind': 'result'},
        'call': 1,
        'action': action,
        'template': None,
        'reason': 'the next step',
        'verdict': 'ok',
        'job_id': None,
        'message_id': None,
        'playbook': 'software-change',
        'model': 'haiku',
        'claude_version': '2.1.0',
        'cost_usd': 0.01,
        'duration_s': 2.0,
        'created_at': at,
    }
    values.update(fields)
    return values


def decision_detail(
    action: str | None = 'complete', output: dict[str, Any] | None = None, at: datetime = T0, **fields: Any
) -> dict[str, Any]:
    """A decision as `GET /tasks/{id}/decisions` gives it, validated by the API's own `DecisionDetail` (api R23)."""
    values = decision_view(action, at) | {
        'input': {},
        'output': output,
        'failure': None,
        'playbook_version': 'v1',
        'frame_version': 'v1',
    }
    values.update(fields)
    return DecisionDetail.model_validate(values).model_dump(mode='json')


@dataclass
class ApiFailure:
    """One scripted failure of the API: one of httpx's real errors raised, or an answer with a `detail`, or with `text`
    as its plain body (a proxy's 404, linear D31). `lost`: the API acts on the request first, and then its answer is
    lost (linear R10)."""

    error: type[httpx.TransportError] | None = None
    status: int = 503
    detail: str = 'the database does not answer'
    lost: bool = False
    text: str | None = None

    def respond(self, request: httpx.Request) -> httpx.Response:
        if self.error is not None:
            raise self.error('scripted', request=request)
        if self.text is not None:
            return httpx.Response(self.status, text=self.text)
        return httpx.Response(self.status, json={'detail': self.detail})


def api_refused() -> ApiFailure:
    return ApiFailure(error=httpx.ConnectError)


def api_read_timeout() -> ApiFailure:
    return ApiFailure(error=httpx.ReadTimeout)


def api_dropped() -> ApiFailure:
    return ApiFailure(error=httpx.RemoteProtocolError)


def api_lost(error: type[httpx.TransportError] = httpx.ReadTimeout) -> ApiFailure:
    """linear R10: the API took the request, and its answer was lost on the way back."""
    return ApiFailure(error=error, lost=True)


def api_answer(status: int, detail: str) -> ApiFailure:
    return ApiFailure(status=status, detail=detail)


def api_text(status: int, text: str) -> ApiFailure:
    """An answer whose body isn't JSON, such as a proxy's 404 (linear D31)."""
    return ApiFailure(status=status, text=text)


def api_token_refused() -> ApiFailure:
    """api R24: the API's 401, as it answers a token it doesn't take."""
    return ApiFailure(status=401, detail='the API asks for its token')


class FakeApi:
    """The API's endpoints the adapter calls, by operation: `list` (GET /tasks, the timelines as the API's summaries,
    newest first, `limit` honoured), `read` (GET /tasks/{id}), `decisions` (GET /tasks/{id}/decisions, from
    `decisions`), `repos` (GET /repos, `repos` in its order, each with no workspace; a value that isn't a string makes
    an answer that doesn't read), `submit` (POST /tasks), `reply`, `approve` and `cancel`. Each request is recorded as
    (operation, task name or ID, body) before it is answered; `names` gives tasks readable names in `ops()`.
    `after(operation)` runs once a request was answered, as a test's crash right after the API acted. As the API does
    (api R25), a write with a `request_id` it took before gets the first answer, and a reply, an approval or a cancel
    adds its message to the task's timeline, the request's ID its own.

    linear D31, api R29: with `lag` on, the gap until the orchestrator records what the API took. A new task is in
    `runs`: readable from its run, `status_seq` 0, not listed; a taken message is in `held`, off its task's timeline.
    `record(task)` ends the gap for that task: listed, its `status_seq` one up, its held messages on its timeline. A
    task in `gone` answers every call with the API's 404, that text its `detail`, and isn't listed."""

    def __init__(self) -> None:
        self.tasks: dict[UUID, dict[str, Any]] = {}
        self.decisions: dict[UUID, list[dict[str, Any]]] = {}  # a task's decisions as api R23 gives them
        self.repos: list[Any] = ['alpha', 'beta', 'delta', 'gamma']  # api R35's names, before M12's switch
        self.limits: list[int] = []  # each list request's `limit`
        self.names: dict[UUID, str] = {}
        self.requests: list[tuple[str, UUID | None, Any]] = []
        self.down = False
        self.token = API_TOKEN  # api R24: the token it takes; another value makes every request a 401
        self.after: Callable[[str], None] | None = None
        self.order: list[str] | None = None  # shared with the World's Linear, to show what came first
        self.taken: set[str] = set()  # api R25: the request IDs of the writes it took
        self.timeouts: list[tuple[str, dict[str, Any]]] = []  # inputs R21: each request's operation and timeouts
        self.lag = False  # linear D31: what the API takes reaches the record only at `record`
        self.runs: set[UUID] = set()  # api R29: tasks not yet recorded
        self.held: dict[UUID, list[dict[str, Any]]] = {}  # api D26: each task's messages not yet recorded
        self.gone: dict[UUID, str] = {}  # api R29: a refused or deleted run's 404, by task
        self._failures: dict[str, list[ApiFailure]] = {}

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    def fail(self, operation: str, failure: ApiFailure, times: int = 1) -> None:
        self._failures.setdefault(operation, []).extend([failure] * times)

    def add(self, data: dict[str, Any], name: str | None = None) -> UUID:
        task_id = UUID(data['id'])
        self.tasks[task_id] = data
        self.names[task_id] = name or f't{len(self.names) + 1}'
        return task_id

    def record(self, task_id: UUID) -> dict[str, Any]:
        """linear D31: the orchestrator recorded the task and the messages the API took for it: listed, its
        `status_seq` one up, the held messages on its timeline."""
        task = self.tasks[task_id]
        self.runs.discard(task_id)
        task['messages'] = [*task['messages'], *self.held.pop(task_id, [])]
        task['status_seq'] += 1
        return task

    def ops(self) -> list[str]:
        """Each request as `<operation> <task's name>`, or `submit` and `list`."""
        return [f'{op} {self.names.get(task, task)}' if task else op for op, task, _ in self.requests]

    def bodies(self, operation: str) -> list[Any]:
        return [body for op, _, body in self.requests if op == operation]

    def listed(self, limit: int) -> list[dict[str, Any]]:
        """api R7: the tasks as summaries, newest first by `created_at`, then by the order they were added."""
        order = {task_id: n for n, task_id in enumerate(self.tasks)}
        hidden = self.runs | set(self.gone)  # api R29: only the tasks Postgres holds
        recorded = [t for task_id, t in self.tasks.items() if task_id not in hidden]
        tasks = sorted(recorded, key=lambda t: (t['created_at'], order[UUID(t['id'])]), reverse=True)
        return [TaskSummary.model_validate(t).model_dump(mode='json') for t in tasks[:limit]]

    @staticmethod
    def _operation(request: httpx.Request) -> tuple[str, UUID | None]:
        parts = request.url.path.strip('/').split('/')
        if request.method == 'POST' and parts == ['tasks']:
            return 'submit', None
        if request.method == 'GET' and parts == ['tasks']:
            return 'list', None
        if request.method == 'GET' and parts == ['repos']:
            return 'repos', None
        if request.method == 'GET' and len(parts) == 2:
            return 'read', UUID(parts[1])
        if request.method == 'GET' and len(parts) == 3 and parts[2] == 'decisions':
            return 'decisions', UUID(parts[1])
        if request.method == 'POST' and len(parts) == 3:
            names = {'messages': 'reply', 'approvals': 'approve', 'cancel': 'cancel'}
            return names[parts[2]], UUID(parts[1])
        raise AssertionError(f'the adapter calls no {request.method} {request.url.path}')

    def handler(self, request: httpx.Request) -> httpx.Response:
        operation, task_id = self._operation(request)
        body = json.loads(request.content) if request.content else None
        self.requests.append((operation, task_id, body))
        self.timeouts.append((operation, request.extensions['timeout']))
        if self.order is not None:
            self.order.append(f'api {operation}')
        if self.down:
            raise httpx.ConnectError('connection refused', request=request)
        if request.headers.get('authorization') != f'Bearer {self.token}':  # api R24, before anything else
            return httpx.Response(
                401, json={'detail': 'the API asks for its token'}, headers={'WWW-Authenticate': 'Bearer'}
            )
        queue = self._failures.get(operation)
        failure = queue.pop(0) if queue else None
        if failure is not None and not failure.lost:
            return failure.respond(request)
        if operation == 'list':
            self.limits.append(int(request.url.params.get('limit', '50')))
            return httpx.Response(200, json=self.listed(self.limits[-1]))
        if operation == 'repos':  # api R35
            return httpx.Response(200, json={'repos': [{'name': name, 'workspace': None} for name in self.repos]})
        response = self._answer(operation, task_id, body)
        if self.after is not None:
            self.after(operation)
        if failure is not None:  # it acted, and the answer is lost (linear R10)
            return failure.respond(request)
        return response

    def _answer(self, operation: str, task_id: UUID | None, body: Any) -> httpx.Response:
        """api R25: a write whose `request_id` was taken before gets the first answer and changes nothing; a taken
        reply, approval or cancel adds its message, with that ID, to the task's timeline."""
        request_id = body.get('request_id') if isinstance(body, dict) else None
        if operation == 'decisions' and task_id in self.tasks:
            return httpx.Response(200, json=self.decisions.get(task_id, []))
        if operation == 'submit':
            if request_id in self.taken:
                return httpx.Response(201, json={'id': request_id})
            if body['repo'] not in self.repos:  # api R34
                names = ', '.join(sorted(map(str, self.repos))) or 'none'
                detail = f'no workspace has the repo {body["repo"]!r}: recorded: {names}'
                return httpx.Response(422, json={'detail': detail})
            if len(body['prompt'].encode()) > 64 * 1024:
                return httpx.Response(422, json={'detail': 'the prompt is above 64 KiB of UTF-8'})
            created = self.add(
                timeline(
                    UUID(request_id) if request_id else None,
                    repo=body['repo'],
                    linear_issue=body.get('linear_issue'),
                    **({'status_seq': 0} if self.lag else {}),
                )
            )
            if self.lag:
                self.runs.add(created)
            if request_id is not None:
                self.taken.add(request_id)
            return httpx.Response(201, json={'id': str(created)})
        if task_id in self.gone:  # api R29: a refused or deleted run
            return httpx.Response(404, json={'detail': self.gone[task_id]})
        task = self.tasks.get(task_id) if task_id is not None else None
        if task is None:
            return httpx.Response(404, json={'detail': f'no task {task_id}'})
        if operation == 'read':
            return httpx.Response(200, json=task)
        if request_id in self.taken:
            return httpx.Response(202, json={'id': request_id})
        state = task['state']
        if operation == 'reply' and state not in ('done', 'failed', 'waiting'):
            return httpx.Response(409, json={'detail': f'task {task_id} is {state}: a reply waits for its end'})
        if operation == 'approve':
            questions = [m for m in task['messages'] if m['kind'] == 'question']
            if state != 'waiting':
                detail = f'task {task_id} is {state}: an approval answers a question it waits on'
                return httpx.Response(409, json={'detail': detail})
            if not questions or questions[-1]['approves_job_id'] is None:
                detail = f'the question task {task_id} waits on names no job to approve: reply to it instead'
                return httpx.Response(409, json={'detail': detail})
        if operation == 'cancel' and state == 'cancelled':
            return httpx.Response(409, json={'detail': f'task {task_id} is cancelled already'})
        message_id = request_id or str(uuid4())
        kind = {'reply': 'reply', 'approve': 'approval', 'cancel': 'cancel'}[operation]
        text = (body.get('reason') if operation == 'cancel' else body.get('text')) or ''
        message = message_view(
            kind, id=message_id, text=text, approved=body.get('approved'), source=body.get('source', 'api')
        )
        view = MessageView.model_validate(message).model_dump(mode='json')
        if self.lag:  # api D26: a message not yet recorded isn't on the timeline
            self.held.setdefault(UUID(task['id']), []).append(view)
        else:
            task['messages'] = [*task['messages'], view]
        if request_id is not None:
            self.taken.add(request_id)
        return httpx.Response(202, json={'id': message_id})


# --- the webhook's deliveries (linear R4 to R6) ---

FIXTURES = Path(__file__).parent / 'fixtures' / 'factory' / 'linear'
WEBHOOK_SECRET = 'lin_wh_test-3c9e51f0a27b84d6'  # noqa: S105 (the tests' own, never Linear's)
MENTION, HELD_REPLY, STOP = 'created_mention.json', 'prompted_held_reply.json', 'prompted_stop.json'


def ignore(activity_id: str) -> None:
    """The webhook's `released` (R18b) for a test that doesn't follow the released prompts."""


def load_payload(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text())


def sign(body: bytes, secret: str = WEBHOOK_SECRET) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def delivery(payload: dict[str, Any], at: datetime, **fields: Any) -> bytes:
    """The payload as Linear would send it at `at`: its `webhookTimestamp` that time, in milliseconds."""
    sent = copy.deepcopy(payload) | fields
    sent['webhookTimestamp'] = round(at.timestamp() * 1000)
    return json.dumps(sent).encode()


async def deliver(
    client: httpx.AsyncClient,
    body: bytes,
    *,
    signature: str | None = None,
    delivery_id: str | None = None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    """A POST as Linear's: signed, with `Linear-Delivery` and `Linear-Event`."""
    sent = {
        'Content-Type': 'application/json; charset=utf-8',
        'Linear-Signature': sign(body) if signature is None else signature,
        'Linear-Delivery': delivery_id or str(uuid4()),
        'Linear-Event': 'AgentSessionEvent',
    }
    return await client.post('/hooks/linear', content=body, headers=sent | (headers or {}))


# --- a call that hangs (R7) ---


@contextlib.asynccontextmanager
async def hanging_server() -> AsyncIterator[int]:
    """A server on 127.0.0.1:0 that accepts, reads, and never answers; its port."""
    writers: list[asyncio.StreamWriter] = []

    async def hang(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writers.append(writer)
        with contextlib.suppress(ConnectionError):
            while await reader.read(65536):
                pass
        writer.close()

    server = await asyncio.start_server(hang, '127.0.0.1', 0)
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        for writer in writers:
            writer.close()
        server.close()
        await server.wait_closed()


class Redirect(httpx.AsyncBaseTransport):
    """Linear's client's requests sent to 127.0.0.1:<port> through a real transport (a call that hangs, R7)."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.inner = httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        request.url = request.url.copy_with(scheme='http', host='127.0.0.1', port=self.port)
        return await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self.inner.aclose()


# --- the world of the service's tests ---

START = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)  # the adapter's first start: before T0 and before the fixtures
ISSUE = 'issue-1'
SESSION = 'session-1'
OTHER_SESSION = 'session-2'


def session_url(session_id: str) -> str:
    return f'https://linear.app/acme/agent-session/{session_id}'


class World:
    """The in-memory record, a fake Linear, a fake API and a clock that starts at START; workers over them. Its
    helpers write the record directly, so that a test's table can set it up in a lambda."""

    def __init__(self) -> None:
        self.clock = Clock(START)
        self.record = MemoryLinearRecord()
        self.order: list[str] = []
        self.linear = FakeLinear()
        self.linear.answers['Viewer'] = {'viewer': {'id': APP_USER}}
        self.issues: dict[str, dict[str, Any]] = {ISSUE: issue_node()}
        self.linear.answers['Issue'] = lambda variables: {'issue': self.issues.get(variables['id'])}
        self.api = FakeApi()
        self.api.order = self.order
        self._clients: list[LinearClient | ApiClient] = []
        self._prompts = 0
        self._links = 0

    def _linear_handler(self, request: httpx.Request) -> httpx.Response:
        if str(request.url) == GRAPHQL_URL:
            self.order.append(f'linear {json.loads(request.content).get("operationName")}')
        return self.linear.handler(request)

    def linear_client(self, **fields: Any) -> LinearClient:
        client = LinearClient(
            CLIENT_ID, CLIENT_SECRET, **({'transport': httpx.MockTransport(self._linear_handler)} | fields)
        )
        self._clients.append(client)
        return client

    def api_client(self, url: str = 'http://api', **fields: Any) -> ApiClient:
        client = ApiClient(
            url, token=API_TOKEN, source='linear', **({'transport': self.api.transport(), 'timeout': 5.0} | fields)
        )
        self._clients.append(client)
        return client

    def worker(self, **fields: Any) -> Worker:
        values: dict[str, Any] = {
            'linear': self.linear_client(),
            'api': self.api_client(),
            'record': self.record,
            'owner': OWNER,
            'now': self.clock,
            'db_retry_s': 0.0,
        }
        return Worker(**(values | fields))

    async def started(self, **fields: Any) -> Worker:
        worker = self.worker(**fields)
        await worker.start()
        return worker

    async def close(self) -> None:
        """The clients closed; and D7 and D29 held: no move to another state than the team's first started one, or
        forward to its In Review state."""
        for client in self._clients:
            await client.close()
        assert self.linear.wrong_moves == []

    # --- the API's tasks ---

    def update(self, task_id: UUID, **fields: Any) -> dict[str, Any]:
        """The task moved on in the API: its timeline with `fields` changed, its `status_seq` one up unless given. A
        task that ends gets the clock's time as `ended_at` unless given; a running or waiting one has none."""
        data = copy.deepcopy(self.api.tasks[task_id])
        data['status_seq'] = fields.pop('status_seq', data['status_seq'] + 1)
        state = fields.get('state', data['state'])
        if 'ended_at' not in fields:
            if state in ('running', 'waiting'):
                fields['ended_at'] = None
            elif state != data['state']:
                fields['ended_at'] = self.clock.at
        data.update(fields)
        self.api.tasks[task_id] = TaskDetail.model_validate(data).model_dump(mode='json')
        return self.api.tasks[task_id]

    # --- the record, written directly ---

    def session(self, session_id: str = SESSION, **fields: Any) -> LinearSessionRow:
        values: dict[str, Any] = {
            'issue_id': ISSUE,
            'issue_identifier': 'ENG-1',
            'url': session_url(session_id),
            'creator_id': OWNER,
            'recorded_at': START,
        }
        row = session_row(session_id, **(values | fields))
        self.record.tables.sessions[row.id] = row
        return row

    def task(
        self, state: str = 'running', *, session: str = SESSION, issue: str = ISSUE, seen: int = 3, **fields: Any
    ) -> UUID:
        """A task in the API, created a day before START (an ended one ended an hour later), linked to the session
        (its session recorded when it isn't), the link's `seen_seq` `seen`: by default the timeline's `status_seq`."""
        if session not in self.record.tables.sessions:
            self.session(session, issue_id=issue)
        task_id = self.api.add(timeline(state=state, **({'at': START - timedelta(days=1)} | fields)))
        self._links += 1
        link = link_row(task_id, session, issue, at=START + timedelta(minutes=self._links), seen_seq=seen)
        self.record.tables.links[task_id] = link
        return task_id

    def post(self, key: str, at: datetime, session: str = SESSION) -> None:
        self.record.tables.posts[key] = post_row(key, session, at)

    def prompt(self, body: str = 'please go on', *, at: datetime | None = None, **fields: Any) -> LinearPromptRow:
        """A prompt of the owner in SESSION on ISSUE, each a second after the one before from T0, stored."""
        self._prompts += 1
        created = at or T0 + timedelta(seconds=self._prompts)
        values: dict[str, Any] = {
            'body': body,
            'user_id': OWNER,
            'session_creator_id': OWNER,
            'issue_id': ISSUE,
            'session_url': session_url(fields.get('session_id', SESSION)),
        }
        row = prompt_row(fields.pop('session_id', SESSION), created, **(values | fields))
        self.record.tables.prompts[row.id] = row
        return row

    def shorts(self) -> dict[str, str]:
        """Each task's name in `FakeApi.ops()` and its 8 hex digits (store D2)."""
        return {name: str(task_id)[:8] for task_id, name in self.api.names.items()}

    def ended_at(self, task_id: UUID) -> datetime:
        return datetime.fromisoformat(self.api.tasks[task_id]['ended_at'])

    # --- what happened ---

    def stored(self, prompt_id: str) -> LinearPromptRow:
        return self.record.tables.prompts[prompt_id]

    def outcome(self, prompt_id: str) -> str | None:
        return self.stored(prompt_id).outcome

    def activities(self) -> list[dict[str, Any]]:
        return list(self.linear.activities.values())

    def posts(self) -> list[str]:
        """Each activity Linear took, as `<type>: <body>`; `ephemeral ` before an ephemeral one's type, and `[select]`
        after an elicitation with options."""
        lines = []
        for values in self.activities():
            content = values['content']
            kind = ('ephemeral ' if values.get('ephemeral') else '') + content['type']
            kind += '[select]' if values.get('signal') == 'select' else ''
            lines.append(f'{kind}: {content["body"]}')
        return lines
