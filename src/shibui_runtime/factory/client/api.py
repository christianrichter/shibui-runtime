"""The API as the clients see it (clients D6): httpx for the requests and the event streams. M5: every request carries
the API's token, `Authorization: Bearer <FACTORY_API_TOKEN>`, the event streams' included (clients R13, linear R48),
and a 401 is `ApiTokenError`."""

from __future__ import annotations

import json
import os
import re
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import httpx

DEFAULT_URL = 'http://127.0.0.1:8000'
DEFAULT_TIMEOUT = httpx.Timeout(30, read=60)  # srt's and the TUI's (linear R10 leaves them as they are)
EVENTS_READ_TIMEOUT_S = 45.0  # clients D15: a stream silent this long is dropped (three of api R18's comments missed)
RESOLVE_LIMIT = 20  # clients R3: the matches a prefix's lookup asks for; as many back may mean more
_HEX = re.compile(r'^[0-9a-fA-F-]{1,36}$')


class ApiError(Exception):
    """The API refused (clients R4: exit 1), with its reason: an answer from 400 to 499."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(f'{status}: {detail}')
        self.status = status
        self.detail = detail


class ApiUnavailableError(Exception):
    """The API doesn't answer, or answers 500 or above: it is there but fails, without its database for example
    (clients R4: exit 3). Raised as such, the request took no effect: the connection was refused, or the API answered
    500 or above (linear R10)."""


class ApiMayHaveLandedError(ApiUnavailableError):
    """linear R10: the request may have reached the API, which may have acted on it: the connection was made, then the
    request timed out or the connection was lost. A subclass, so `srt` and the TUI, which catch ApiUnavailableError,
    show it and exit as before (clients R4: exit 3); the Linear adapter doesn't repeat such a call."""


TOKEN_REFUSED = 'the API refused the token (FACTORY_API_TOKEN)'  # noqa: S105 (a message; clients R13, linear R48)


class ApiTokenError(ApiUnavailableError):
    """The API answered 401: it refused the token (api R24), before it read or did anything else, so the request took
    no effect. A subclass of ApiUnavailableError, and neither an ApiMayHaveLandedError nor an ApiError, so the Linear
    adapter takes it as a call that fails for now and tries again (linear R48: never a refusal that ends a prompt, and
    a stop's cancel sent again); `srt` and the TUI catch it first and say so (clients R13). Its message is R13's, and
    names the variable, never the token."""

    def __init__(self) -> None:
        super().__init__(TOKEN_REFUSED)


# linear R10: the transport errors raised before the request could reach the API, so it took no effect; every other
# transport error comes after the connection was made, and the request may have landed
_NOT_CONNECTED = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)


class ResolveError(Exception):
    """An ID prefix that matches no task, or several (clients R3)."""


def _detail(response: httpx.Response) -> str:
    try:
        detail = response.json().get('detail', response.text)
    except ValueError:
        return response.text
    if isinstance(detail, list):  # FastAPI's validation errors
        return '; '.join(f'{".".join(str(p) for p in e.get("loc", []))}: {e.get("msg")}' for e in detail)
    return str(detail)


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
        R7, R10: the Linear adapter's 5 seconds); srt and the TUI keep the default."""
        self.url = url or os.environ.get('FACTORY_API_URL') or DEFAULT_URL
        self.source = source
        self.http = httpx.AsyncClient(
            base_url=self.url, transport=transport, timeout=timeout, headers={'Authorization': f'Bearer {token}'}
        )

    async def close(self) -> None:
        await self.http.aclose()

    async def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            response = await self.http.request(method, path, **kwargs)
        except _NOT_CONNECTED as e:
            raise ApiUnavailableError(f'the API at {self.url} does not answer: {e!r}') from e
        except httpx.TransportError as e:  # linear R10: after the connection was made
            raise ApiMayHaveLandedError(f'the API at {self.url} does not answer: {e!r}') from e
        if response.status_code >= 500:
            raise ApiUnavailableError(f'the API answered {response.status_code}: {_detail(response)}')
        if response.status_code == 401:  # clients R13, linear R48: the token, before anything else
            raise ApiTokenError()
        if response.status_code >= 400:
            raise ApiError(response.status_code, _detail(response))
        return response.json()

    async def tasks(self, states: list[str] | None = None, id_prefix: str | None = None, limit: int = 50) -> Any:
        params: list[tuple[str, str | int]] = [('limit', limit)]
        params += [('state', s) for s in states or []]
        if id_prefix:
            params.append(('id_prefix', id_prefix))
        return await self._request('GET', '/tasks', params=params)

    async def task(self, task_id: UUID) -> Any:
        return await self._request('GET', f'/tasks/{task_id}')

    async def submit(self, request: dict[str, Any]) -> UUID:
        """api R4: a playbook (none: the API's default), the repo, the ref and the prompt, or a job template."""
        body = await self._request('POST', '/tasks', json={**request, 'source': self.source})
        return UUID(body['id'])

    async def reply(self, task_id: UUID, text: str) -> UUID:
        body = await self._request('POST', f'/tasks/{task_id}/messages', json={'text': text, 'source': self.source})
        return UUID(body['id'])

    async def approve(self, task_id: UUID, approved: bool, text: str = '') -> UUID:
        body = await self._request(
            'POST', f'/tasks/{task_id}/approvals', json={'approved': approved, 'text': text, 'source': self.source}
        )
        return UUID(body['id'])

    async def cancel(self, task_id: UUID, reason: str | None = None) -> UUID:
        body = await self._request('POST', f'/tasks/{task_id}/cancel', json={'reason': reason, 'source': self.source})
        return UUID(body['id'])

    async def decisions(self, task_id: UUID) -> Any:
        """api R23 (M3): the task's decisions with their inputs and outputs."""
        return await self._request('GET', f'/tasks/{task_id}/decisions')

    async def queues(self) -> Any:
        return await self._request('GET', '/queues')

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
        dropped), or the API answers 500 or above (a follower asks again, clients R2, R6), ApiTokenError when the API
        refuses the token (401, clients R13: a follower doesn't ask again), ApiError when the API refuses otherwise
        (404: no such task)."""
        timeout = httpx.Timeout(30, read=EVENTS_READ_TIMEOUT_S)  # clients D15, taken when the stream opens
        try:
            async with self.http.stream('GET', f'/tasks/{task_id}/events', timeout=timeout) as r:
                if r.status_code >= 500:
                    await r.aread()
                    raise ApiUnavailableError(f'the API answered {r.status_code}: {_detail(r)}')
                if r.status_code == 401:
                    await r.aread()
                    raise ApiTokenError()
                if r.status_code >= 400:
                    await r.aread()
                    raise ApiError(r.status_code, _detail(r))
                async for item in parse_sse(r.aiter_lines()):
                    yield item
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            raise ApiUnavailableError(f'the API at {self.url} does not answer: {e!r}') from e
        except httpx.TransportError as e:
            raise ApiUnavailableError(f'the stream of task {task_id} dropped: {e!r}') from e


def loads(data: str) -> Any:
    return json.loads(data)
