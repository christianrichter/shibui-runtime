"""RabbitMQ's management API, shared by the API (api R14, R31) and the orchestrator (orchestrator R45): the queues'
depths, and the workers' broker account (contracts R5a), its URL's check and its three `PUT`s."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote
from urllib.parse import unquote
from urllib.parse import urlsplit
from urllib.parse import urlunsplit

import httpx

from shibui_runtime.factory import contracts as c


class ManagementUnavailableError(Exception):
    """The management API doesn't answer, or answers with an error."""


@dataclass(frozen=True)
class QueueInfo:
    name: str
    messages_ready: int
    messages_unacknowledged: int
    consumers: int


def split_credentials(url: str) -> tuple[str, tuple[str, str] | None]:
    """`http://admin:admin@rabbitmq:15672` → the URL without its credentials, and the credentials, percent-decoded as
    AMQP clients decode them."""
    parts = urlsplit(url)
    if '@' in url and '@' not in parts.netloc:  # a `#`, `/` or `?` in the password ended the authority: it'd be quoted
        raise ValueError('a URL with an unencoded character in its credentials')
    auth = (unquote(parts.username), unquote(parts.password or '')) if parts.username else None
    netloc = parts.hostname or ''
    if parts.port:
        netloc += f':{parts.port}'
    return urlunsplit(parts._replace(netloc=netloc)).rstrip('/'), auth


def worker_login(url: str, privileged: Collection[str]) -> tuple[str, str]:
    """api R31, orchestrator R45: `FACTORY_WORKER_AMQP_URL` names a user and a password, and a user other than the
    `privileged` ones, whose rights the `PUT`s would overwrite. Returns the user and the password; otherwise the start
    stops, with a message that names no password."""
    _, credentials = split_credentials(url)
    if credentials is None or not credentials[1]:
        raise SystemExit('FACTORY_WORKER_AMQP_URL names no user and password')
    if credentials[0] in privileged:
        raise SystemExit(f'FACTORY_WORKER_AMQP_URL names the privileged user {credentials[0]}')
    return credentials


class ManagementClient:
    def __init__(self, url: str, *, transport: httpx.AsyncBaseTransport | None = None, timeout_s: float = 5.0) -> None:
        base, auth = split_credentials(url)
        # api D20: no keep-alive, so no call goes out on a connection the server is closing
        limits = httpx.Limits(max_keepalive_connections=0)
        self.client = httpx.AsyncClient(base_url=base, auth=auth, transport=transport, timeout=timeout_s, limits=limits)

    async def _get(self, path: str) -> Any:
        try:
            response = await self.client.get(path)
        except httpx.HTTPError as e:
            raise ManagementUnavailableError(f'the management API does not answer: {e!r}') from e
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise ManagementUnavailableError(f'the management API answered {response.status_code}')
        try:
            return response.json()
        except ValueError as e:
            raise ManagementUnavailableError(f'the management API answered no JSON: {e}') from e

    async def _put(self, path: str, body: dict[str, Any]) -> None:
        try:
            response = await self.client.put(path, json=body)
        except httpx.HTTPError as e:
            raise ManagementUnavailableError(f'the management API does not answer: {e!r}') from e
        if not response.is_success:
            raise ManagementUnavailableError(f'the management API answered {response.status_code} to PUT {path}')

    async def ensure_worker_user(self, user: str, password: str) -> None:
        """Orchestrator R45, contracts R5a: the worker's account on the default vhost, as it should be, whatever was
        there. No tags, so it can't log in to the management API. The topic permissions come first: without any,
        RabbitMQ allows every routing key, while an account without vhost permissions can do nothing."""
        name = quote(user, safe='')
        await self._put(f'/api/users/{name}', {'password': password, 'tags': ''})
        await self._put(
            f'/api/topic-permissions/%2F/{name}',
            {'exchange': c.EVENTS_EXCHANGE, 'write': c.WORKER_TOPIC_WRITE, 'read': c.WORKER_TOPIC_READ},
        )
        await self._put(
            f'/api/permissions/%2F/{name}',
            {'configure': c.WORKER_CONFIGURE, 'write': c.WORKER_WRITE, 'read': c.WORKER_READ},
        )

    async def queue(self, name: str) -> QueueInfo | None:
        """A queue's depths and consumers on the default vhost; None when it doesn't exist."""
        data = await self._get(f'/api/queues/%2F/{quote(name, safe="")}')
        if data is None:
            return None
        return QueueInfo(
            name=name,
            messages_ready=int(data.get('messages_ready') or 0),
            messages_unacknowledged=int(data.get('messages_unacknowledged') or 0),
            consumers=int(data.get('consumers') or 0),
        )

    async def close(self) -> None:
        await self.client.aclose()
