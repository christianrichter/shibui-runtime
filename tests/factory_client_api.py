"""The API as `srt` and the TUI see it (docs/specs/clients.md, Acceptance): one fake on httpx's mock transport, which
both suites use, and the event streams to a served socket for D15's tests (A8).

`FakeApi` answers the endpoints the clients call. Like the API, it answers 401 to a request without
`Authorization: Bearer <token>` (api R24), after recording it, so every test shows that the clients send it (clients
R13); then it parses each of the four writes' bodies with the API's own request model (`api_models`), answering a body
that fails it with 422 and FastAPI's validation errors, as the API does, and recording it in `refused_bodies`, which
the `fake_api` fixture (tests/conftest.py) checks at teardown: a request shape the API would refuse fails the test even
where a client turns the refusal into a notice. Only then does a scripted refusal (`refuse`) apply. Its answers are
built through the API's response models, so they keep the API's shape.

- `tasks`: GET /tasks, with `id_prefix`, `state` and `limit` honoured.
- `details`: GET /tasks/{id} by task ID: an answer, or a list of successive answers whose last one repeats; 404 for
  another task.
- `decisions`: GET /tasks/{id}/decisions by task ID (none for a task without them); `queues`: GET /queues.
- `sessions`: a session's files by session ID, each path's bytes: GET /sessions/{id} lists them in the dict's order
  (api R26), GET /sessions/{id}/files/{path} answers one; 404 for another session or another path.
- `events`: GET /tasks/{id}/events by task ID: a script, or a list of scripts for successive connections whose last
  one repeats; 404 for a task without one. A script is a body (bytes or str); a callable that returns an async
  iterator of bytes, built afresh per connection (a body held open); an exception, raised as the connection opens; a
  (body, exception) pair, the body and then the exception, mid-stream; or a status, answered with an error.
- The writes: `POST /tasks` answers `created`; the other three answer the IDs of `message_ids` in turn, then fresh
  ones, each recorded in `answered`.
- `refuse`: a (method, path) answered with a status and its detail; `down`: every connection refused.
- `requests` records each request reaching the API as (method, path with its query, JSON body), `authorizations` its
  `Authorization` header.
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from collections.abc import Callable
from typing import Any
from uuid import UUID
from uuid import uuid4

import httpx
from pydantic import BaseModel
from pydantic import ValidationError

from shibui_runtime.factory.api_models import DecisionDetail
from shibui_runtime.factory.api_models import NewApproval
from shibui_runtime.factory.api_models import NewCancel
from shibui_runtime.factory.api_models import NewMessage
from shibui_runtime.factory.api_models import NewTask
from shibui_runtime.factory.api_models import Queues
from shibui_runtime.factory.api_models import SessionFile
from shibui_runtime.factory.api_models import TaskDetail
from shibui_runtime.factory.api_models import TaskSummary
from tests.factory_http import API_TOKEN

CREATED = UUID('eeeeeeee-0000-4000-8000-000000000005')  # the ID `POST /tasks` answers unless a test sets another
_TASK_PATH = re.compile(r'/tasks/([0-9a-fA-F-]{36})(?:/(\w+))?')
_SESSION_PATH = re.compile(r'/sessions/([0-9a-fA-F-]{36})(?:/files/(.*))?')
_WRITES: dict[str | None, type[BaseModel]] = {  # api R4, R9 to R11: the request model of each write
    None: NewTask,
    'messages': NewMessage,
    'approvals': NewApproval,
    'cancel': NewCancel,
}

type Body = bytes | str
type Script = Body | Callable[[], AsyncIterator[bytes]] | BaseException | int | tuple[Body, BaseException]


def sse(*items: tuple[str, Any]) -> bytes:
    """A `text/event-stream` body, with a keep-alive comment first (api R18). A `state` given as a dict goes through
    `TaskDetail`, so it keeps the API's shape; a model is written as its JSON; a str is written as it is (a broken
    `state`, an `overflow`); anything else as JSON."""
    parts = [': keep-alive\n\n']
    for name, data in items:
        if isinstance(data, BaseModel):
            text = data.model_dump_json()
        elif name == 'state' and isinstance(data, dict):
            text = TaskDetail.model_validate(data).model_dump_json()
        elif isinstance(data, str):
            text = data
        else:
            text = json.dumps(data)
        parts.append(f'event: {name}\ndata: {text}\n\n')
    return ''.join(parts).encode()


def _dumped(model: type[BaseModel], value: Any) -> Any:
    return model.model_validate(value).model_dump(mode='json')


def _next[T](answers: T | list[T]) -> T:
    """A list's first item, kept when it is the last one; anything else as it is."""
    if not isinstance(answers, list):
        return answers
    return answers.pop(0) if len(answers) > 1 else answers[0]


class FakeApi:
    """The API's endpoints the clients use (the module's docstring); call it as httpx's mock transport's handler."""

    def __init__(self) -> None:
        self.token = API_TOKEN
        self.tasks: list[dict[str, Any]] = []
        self.details: dict[UUID, dict[str, Any] | list[dict[str, Any]]] = {}
        self.decisions: dict[UUID, list[dict[str, Any]]] = {}
        self.queues: dict[str, Any] = {'queues': []}
        self.events: dict[UUID, Script | list[Script]] = {}
        self.sessions: dict[UUID, dict[str, bytes]] = {}
        self.created = CREATED
        self.message_ids: list[UUID] = []
        self.answered: list[str] = []
        self.refuse: dict[tuple[str, str], tuple[int, str]] = {}
        self.down = False
        self.requests: list[tuple[str, str, Any]] = []
        self.authorizations: list[str | None] = []
        self.refused_bodies: list[tuple[str, str, Any, list[dict[str, Any]]]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError('connection refused', request=request)
        method, path = request.method, request.url.path
        body = json.loads(request.content) if request.content else None
        query = request.url.query.decode()
        self.requests.append((method, path + (f'?{query}' if query else ''), body))
        self.authorizations.append(request.headers.get('authorization'))
        if request.headers.get('authorization') != f'Bearer {self.token}':  # api R24
            return httpx.Response(
                401, json={'detail': 'the API asks for its token'}, headers={'WWW-Authenticate': 'Bearer'}
            )
        if method == 'POST' and (errors := self._invalid(path, body)) is not None:
            self.refused_bodies.append((method, path, body, errors))
            return httpx.Response(422, json={'detail': errors})
        if (method, path) in self.refuse:
            status, detail = self.refuse[method, path]
            return httpx.Response(status, json={'detail': detail})
        if path == '/queues':
            return httpx.Response(200, json=_dumped(Queues, self.queues))
        if (session := _SESSION_PATH.fullmatch(path)) is not None:
            return self._session(UUID(session.group(1)), session.group(2))
        if path == '/tasks':
            if method == 'POST':
                return httpx.Response(201, json={'id': str(self.created)})
            return httpx.Response(200, json=self._listed(request.url.params))
        match = _TASK_PATH.fullmatch(path)
        if match is None:
            return httpx.Response(404, json={'detail': 'not found'})
        task_id, sub = UUID(match.group(1)), match.group(2)
        if method == 'POST':
            self.answered.append(str(self.message_ids.pop(0) if self.message_ids else uuid4()))
            return httpx.Response(202, json={'id': self.answered[-1]})
        if sub == 'events':
            return self._stream(task_id)
        if sub == 'decisions':
            return httpx.Response(200, json=[_dumped(DecisionDetail, d) for d in self.decisions.get(task_id, [])])
        if task_id not in self.details:
            return httpx.Response(404, json={'detail': 'no such task'})
        return httpx.Response(200, json=_dumped(TaskDetail, _next(self.details[task_id])))

    def _invalid(self, path: str, body: Any) -> list[dict[str, Any]] | None:
        """The validation errors of a write's body, in FastAPI's shape, or None when its model takes it."""
        if path == '/tasks':
            model = _WRITES[None]
        elif (match := _TASK_PATH.fullmatch(path)) and match.group(2) in _WRITES:
            model = _WRITES[match.group(2)]
        else:
            return None
        try:
            model.model_validate(body)
        except ValidationError as e:
            return [{**error, 'loc': ['body', *error['loc']]} for error in e.errors(include_url=False)]
        return None

    def _listed(self, params: httpx.QueryParams) -> list[Any]:
        prefix = params.get('id_prefix')
        states = params.get_list('state')
        found = [
            task
            for task in self.tasks
            if (not prefix or str(task['id']).startswith(prefix)) and (not states or task['state'] in states)
        ]
        return [_dumped(TaskSummary, task) for task in found[: int(params.get('limit', 50))]]

    def _session(self, session_id: UUID, path: str | None) -> httpx.Response:
        files = self.sessions.get(session_id)
        if files is None:
            return httpx.Response(404, json={'detail': 'no such session'})
        if path is None:
            listing = [_dumped(SessionFile, {'path': name, 'bytes': len(data)}) for name, data in files.items()]
            return httpx.Response(200, json=listing)
        if path not in files:
            return httpx.Response(404, json={'detail': 'no such file'})
        return httpx.Response(200, content=files[path], headers={'content-type': 'application/octet-stream'})

    def _stream(self, task_id: UUID) -> httpx.Response:
        if task_id not in self.events:
            return httpx.Response(404, json={'detail': 'no such task'})
        script = _next(self.events[task_id])
        if isinstance(script, BaseException):  # the connection fails as it opens
            raise script
        if isinstance(script, int):
            return httpx.Response(script, json={'detail': 'the database does not answer'})
        headers = {'content-type': 'text/event-stream'}
        if isinstance(script, tuple):  # a body, then the connection drops mid-stream
            text, error = script

            async def dropping() -> AsyncIterator[bytes]:
                yield text.encode() if isinstance(text, str) else text
                raise error

            return httpx.Response(200, content=dropping(), headers=headers)
        if callable(script):  # a body held open, built for this connection
            return httpx.Response(200, content=script(), headers=headers)
        return httpx.Response(200, content=script.encode() if isinstance(script, str) else script, headers=headers)

    def posted(self) -> list[tuple[str, Any]]:
        """Each write's path and body, in order."""
        return [(path, body) for method, path, body in self.requests if method == 'POST']

    def sent(self, method: str, path: str) -> list[Any]:
        """The bodies of the requests with this method and path (without its query)."""
        return [body for m, target, body in self.requests if m == method and target.split('?')[0] == path]

    def check(self) -> None:
        """The `fake_api` fixture's teardown: no write's body failed its request model."""
        assert not self.refused_bodies, f'bodies the API would refuse with 422: {self.refused_bodies}'


class StreamsOnASocket(httpx.AsyncBaseTransport):
    """The event streams to a served app's socket (clients D15, A8: httpx's mock transport enforces no timeout), every
    other request to the fake API on httpx's mock transport."""

    def __init__(self, fake: FakeApi) -> None:
        self.socket = httpx.AsyncHTTPTransport()
        self.mock = httpx.MockTransport(fake)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith('/events'):
            return await self.socket.handle_async_request(request)
        return await self.mock.handle_async_request(request)

    async def aclose(self) -> None:
        await self.socket.aclose()
