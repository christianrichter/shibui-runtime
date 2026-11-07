"""A fake Linear on httpx's mock transport (linear A5, decision 14), and rows of the Linear adapter's record (A9).

`FakeLinear.handler` serves both of Linear's URLs: the token request, checked for its form fields and its Basic auth,
handing out `token-1`, `token-2`, ...; and GraphQL, keyed on `operationName`. It records every mutation, keeps what the
creates made, and enforces their `id`s as Linear does (O1): an ID not in the v4 format is refused, and a second create
with an existing ID gets O1's answer and creates nothing. A second `addedExternalUrls` with one URL leaves one link. It
can be scripted to fail the next calls of an operation (`fail`), and answers other queries from `answers`.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from dataclasses import field
from datetime import datetime
from typing import Any
from urllib.parse import parse_qsl
from uuid import RFC_4122
from uuid import UUID
from uuid import uuid4

import httpx

from shibui_runtime.factory.linear.client import GRAPHQL_URL
from shibui_runtime.factory.linear.client import SCOPE
from shibui_runtime.factory.linear.client import TOKEN_URL
from shibui_runtime.factory.linear.record import LinearLinkRow
from shibui_runtime.factory.linear.record import LinearPostRow
from shibui_runtime.factory.linear.record import LinearPromptRow
from shibui_runtime.factory.linear.record import LinearSessionRow
from tests.factory_rows import T0

CLIENT_ID = 'linear-client-id-0f3a'
CLIENT_SECRET = 'linear-client-secret-9b7e5c1d'  # noqa: S105 (a fake)

TOKEN = 'token'  # noqa: S105 (the name `fail` takes for the token request)

# the three mutations the client makes, by operation name: their root field and what they create
MUTATIONS = {
    'AgentActivityCreate': 'agentActivityCreate',
    'CommentCreate': 'commentCreate',
    'AgentSessionUpdate': 'agentSessionUpdate',
}
_CREATED = {'AgentActivityCreate': ('AgentActivity', 'agentActivity'), 'CommentCreate': ('Comment', 'comment')}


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
        self._failures: dict[str, list[Failure]] = {}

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
        return httpx.Response(404)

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

    def _session_update(self, variables: dict[str, Any]) -> httpx.Response:
        links = self.external_urls.setdefault(variables['id'], [])
        for added in variables['input'].get('addedExternalUrls', []):
            if all(link['url'] != added['url'] for link in links):
                links.append(added)
        return httpx.Response(200, json={'data': {'agentSessionUpdate': {'success': True}}})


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
