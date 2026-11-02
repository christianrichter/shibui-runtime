"""RabbitMQ's management API, shared by the API (api R14) and the starter (starter R2)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import quote
from urllib.parse import urlsplit
from urllib.parse import urlunsplit

import httpx


class ManagementUnavailableError(Exception):
    """The management API doesn't answer, or answers with an error."""


@dataclass(frozen=True)
class QueueInfo:
    name: str
    messages_ready: int
    messages_unacknowledged: int
    consumers: int


def split_credentials(url: str) -> tuple[str, tuple[str, str] | None]:
    """`http://admin:admin@rabbitmq:15672` → the URL without its credentials, and the credentials."""
    parts = urlsplit(url)
    auth = (parts.username or '', parts.password or '') if parts.username else None
    netloc = parts.hostname or ''
    if parts.port:
        netloc += f':{parts.port}'
    return urlunsplit(parts._replace(netloc=netloc)).rstrip('/'), auth


class ManagementClient:
    def __init__(self, url: str, *, transport: httpx.AsyncBaseTransport | None = None, timeout_s: float = 5.0) -> None:
        base, auth = split_credentials(url)
        self.client = httpx.AsyncClient(base_url=base, auth=auth, transport=transport, timeout=timeout_s)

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

    async def bindings(self, queue: str) -> list[dict[str, Any]]:
        """The queue's bindings (api I4); empty when it doesn't exist."""
        data = await self._get(f'/api/queues/%2F/{quote(queue, safe="")}/bindings')
        return list(data or [])

    async def close(self) -> None:
        await self.client.aclose()
