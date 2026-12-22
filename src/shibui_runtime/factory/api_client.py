"""The API as the clients see it (clients D6): httpx for the requests and the event streams. M5: every request carries
the API's token, `Authorization: Bearer <FACTORY_API_TOKEN>`, the event streams' included (clients R13, linear R48),
and a 401 is `ApiTokenError`."""

from __future__ import annotations

import base64
import os
import re
from collections.abc import AsyncIterator
from collections.abc import Sequence
from typing import Any
from urllib.parse import quote
from uuid import UUID

import httpx

DEFAULT_URL = 'http://127.0.0.1:8000'
DEFAULT_TIMEOUT = httpx.Timeout(30, read=60)  # srt's (the Linear adapter's is 5 seconds, linear R7)
FILES_TIMEOUT = httpx.Timeout(600)  # inputs R16: a write with files, which the API answers after its uploads
EVENTS_READ_TIMEOUT_S = 45.0  # clients D15: a stream silent this long is dropped (three of api R18's comments missed)
RESOLVE_LIMIT = 20  # clients R3: the matches a prefix's lookup asks for; as many back may mean more
_HEX = re.compile(r'^[0-9a-fA-F-]{1,36}$')


class ApiError(Exception):
    """The API refused (clients R4: exit 1), with its reason: an answer from 400 to 499. `from_json`: whether `detail`
    is the string `detail` of a JSON body, as the API's own answers give it, rather than a body's raw text or another
    shape (linear D31: the Linear adapter tells the API's own 404 for a task by it)."""

    def __init__(self, status: int, detail: str, *, from_json: bool = False) -> None:
        super().__init__(f'{status}: {detail}')
        self.status = status
        self.detail = detail
        self.from_json = from_json


class ApiUnavailableError(Exception):
    """The API doesn't answer, or answers 500 or above: it is there but fails, without its database for example
    (clients R4: exit 3). Every transport error is one, whether or not the request reached the API: a write whose
    answer was lost may have landed, and the Linear adapter sends it again with the same `request_id`, which the API
    takes once (linear R10, api R25)."""


TOKEN_REFUSED = 'the API refused the token (FACTORY_API_TOKEN)'  # noqa: S105 (a message; clients R13, linear R48)


class ApiTokenError(ApiUnavailableError):
    """The API answered 401: it refused the token (api R24), before it read or did anything else, so the request took
    no effect. A subclass of ApiUnavailableError, and not an ApiError, so the Linear adapter takes it as a call that
    fails for now and tries again (linear R48: never a refusal that ends a prompt, and a stop's cancel sent again);
    `srt` catches it first and says so (clients R13). Its message is R13's, and names the variable, never the token."""

    def __init__(self) -> None:
        super().__init__(TOKEN_REFUSED)


class ResolveError(Exception):
    """An ID prefix that matches no task, or several (clients R3)."""


def _detail(response: httpx.Response) -> tuple[str, bool]:
    """The answer's reason, and whether it is the string `detail` of a JSON object (linear D31); FastAPI's validation
    errors joined; otherwise the body's text, whatever it holds."""
    try:
        body = response.json()
    except ValueError:
        body = None
    detail = body.get('detail') if isinstance(body, dict) else None
    if isinstance(detail, str):
        return detail, True
    if isinstance(detail, list) and all(isinstance(e, dict) for e in detail):  # FastAPI's validation errors
        return '; '.join(f'{".".join(str(p) for p in e.get("loc", []))}: {e.get("msg")}' for e in detail), False
    return response.text, False


async def parse_sse(lines: AsyncIterator[str]) -> AsyncIterator[tuple[str, str]]:
    """(event, data) for each event of a `text/event-stream`; comment lines (the keep-alive) are skipped."""
    event, data = 'message', list[str]()
    async for line in lines:
        if line.startswith(':'):
            continue
        if not line:
            if data:
                yield event, '\n'.join(data)
            event, data = 'message', list[str]()
            continue
        name, _, value = line.partition(':')
        value = value.removeprefix(' ')
        if name == 'event':
            event = value
        elif name == 'data':
            data.append(value)


class ApiClient:
    def __init__(
        self,
        url: str | None = None,
        *,
        token: str,
        source: str = 'api',
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: httpx.Timeout | float | None = DEFAULT_TIMEOUT,
    ) -> None:
        """`token` is the API's (clients R13, D14; linear R48), sent on every request as httpx's default header, which
        httpx's reprs mask, and kept nowhere else. `timeout` is httpx's, every request's but the event stream's (linear
        R7: the Linear adapter's 5 seconds); srt keeps the default."""
        self.url = url or os.environ.get('FACTORY_API_URL') or DEFAULT_URL
        self.source = source
        self.http = httpx.AsyncClient(
            base_url=self.url, transport=transport, timeout=timeout, headers={'Authorization': f'Bearer {token}'}
        )

    async def close(self) -> None:
        await self.http.aclose()

    async def _send(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            response = await self.http.request(method, path, **kwargs)
        except httpx.TransportError as e:
            raise ApiUnavailableError(f'the API at {self.url} does not answer: {e!r}') from e
        if response.status_code >= 500:
            raise ApiUnavailableError(f'the API answered {response.status_code}: {_detail(response)[0]}')
        if response.status_code == 401:  # clients R13, linear R48: the token, before anything else
            raise ApiTokenError()
        if response.status_code >= 400:
            detail, from_json = _detail(response)
            raise ApiError(response.status_code, detail, from_json=from_json)
        return response

    async def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        return (await self._send(method, path, **kwargs)).json()

    async def tasks(
        self,
        states: list[str] | None = None,
        repos: list[str] | None = None,
        id_prefix: str | None = None,
        limit: int = 50,
    ) -> Any:
        params: list[tuple[str, str | int]] = [('limit', limit)]
        params += [('state', s) for s in states or []]
        params += [('repo', r) for r in repos or []]
        if id_prefix:
            params.append(('id_prefix', id_prefix))
        return await self._request('GET', '/tasks', params=params)

    async def task(self, task_id: UUID) -> Any:
        return await self._request('GET', f'/tasks/{task_id}')

    async def _write(
        self, path: str, body: dict[str, Any], request_id: UUID | None, files: Sequence[tuple[str, bytes]] = ()
    ) -> UUID:
        """One of the four writes (api R4, R9 to R11); `request_id` (api R25) sent only when given, so that a write
        sent again with it is a repeat. inputs R1, R16: `files`, each its name and its bytes, sent in base64, and the
        request's timeouts then 10 minutes."""
        if request_id is not None:
            body = body | {'request_id': str(request_id)}
        options: dict[str, Any] = {}
        if files:
            body = body | {'files': [{'name': n, 'content': base64.b64encode(data).decode()} for n, data in files]}
            options['timeout'] = FILES_TIMEOUT
        answer = await self._request('POST', path, json=body, **options)
        return UUID(answer['id'])

    async def submit(
        self, request: dict[str, Any], *, request_id: UUID | None = None, files: Sequence[tuple[str, bytes]] = ()
    ) -> UUID:
        """api R4: a playbook (none: the API's default), the repo, the ref and the prompt, or a job template; inputs
        R16: the files attached."""
        return await self._write('/tasks', {**request, 'source': self.source}, request_id, files)

    async def reply(
        self, task_id: UUID, text: str, *, request_id: UUID | None = None, files: Sequence[tuple[str, bytes]] = ()
    ) -> UUID:
        body = {'text': text, 'source': self.source}
        return await self._write(f'/tasks/{task_id}/messages', body, request_id, files)

    async def approve(self, task_id: UUID, approved: bool, text: str = '', *, request_id: UUID | None = None) -> UUID:
        body = {'approved': approved, 'text': text, 'source': self.source}
        return await self._write(f'/tasks/{task_id}/approvals', body, request_id)

    async def cancel(self, task_id: UUID, reason: str | None = None, *, request_id: UUID | None = None) -> UUID:
        return await self._write(f'/tasks/{task_id}/cancel', {'reason': reason, 'source': self.source}, request_id)

    async def decisions(self, task_id: UUID) -> Any:
        """api R23 (M3): the task's decisions with their inputs and outputs."""
        return await self._request('GET', f'/tasks/{task_id}/decisions')

    async def repos(self) -> Any:
        """api R35 (M12): the repos a task can name, each with its workspace (linear R49)."""
        return await self._request('GET', '/repos')

    async def session_files(self, session_id: UUID) -> Any:
        """api R26 (clients D19): the session's files, each with its path and its size."""
        return await self._request('GET', f'/sessions/{session_id}')

    async def session_file(self, session_id: UUID, path: str) -> bytes:
        """api R26 (clients D19): one file's bytes, `path` as the listing gives it, each of its segments
        percent-encoded."""
        quoted = '/'.join(quote(segment, safe='') for segment in path.split('/'))
        return (await self._send('GET', f'/sessions/{session_id}/files/{quoted}')).content

    async def resolve(self, ident: str) -> UUID:
        """clients R3: a full ID, or a unique prefix of one."""
        try:
            return UUID(ident)
        except ValueError:
            pass
        if not _HEX.match(ident):
            raise ResolveError(f'{ident!r} is not a task ID or a prefix of one')
        matches = await self.tasks(id_prefix=ident.lower(), limit=RESOLVE_LIMIT)
        if len(matches) == 1:
            return UUID(matches[0]['id'])
        if not matches:
            raise ResolveError(f'no task matches {ident!r}')
        names = ', '.join(m['id'] for m in matches)
        count = f'{RESOLVE_LIMIT} or more' if len(matches) >= RESOLVE_LIMIT else str(len(matches))
        raise ResolveError(f'{ident!r} matches {count} tasks: {names}')

    async def events(self, task_id: UUID) -> AsyncIterator[tuple[str, str]]:
        """The task's stream (api R15): (event, data), until the API closes it. Raises ApiUnavailableError when the
        connection fails or drops (clients D15: nothing for EVENTS_READ_TIMEOUT_S, not even a comment, counts as
        dropped), or the API answers 500 or above (a follower asks again, clients R2), ApiTokenError when the API
        refuses the token (401, clients R13: a follower doesn't ask again), ApiError when the API refuses otherwise
        (404: no such task)."""
        timeout = httpx.Timeout(30, read=EVENTS_READ_TIMEOUT_S)  # clients D15, taken when the stream opens
        try:
            async with self.http.stream('GET', f'/tasks/{task_id}/events', timeout=timeout) as r:
                if r.status_code >= 500:
                    await r.aread()
                    raise ApiUnavailableError(f'the API answered {r.status_code}: {_detail(r)[0]}')
                if r.status_code == 401:
                    await r.aread()
                    raise ApiTokenError()
                if r.status_code >= 400:
                    await r.aread()
                    raise ApiError(r.status_code, _detail(r)[0])
                async for item in parse_sse(r.aiter_lines()):
                    yield item
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            raise ApiUnavailableError(f'the API at {self.url} does not answer: {e!r}') from e
        except httpx.TransportError as e:
            raise ApiUnavailableError(f'the stream of task {task_id} dropped: {e!r}') from e
