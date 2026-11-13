"""Serving an ASGI app with uvicorn on 127.0.0.1:0 in the test's process, and reading server-sent events: httpx's ASGI
transport returns a response only after the app has finished, and an event stream doesn't (api's acceptance)."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from typing import Any

import uvicorn

# The tests' own token (api R24, clients R13, linear R48): 43 characters, above R24's 32, and never a real one
API_TOKEN = 'test-token-' + 'x' * 32
AUTH = {'Authorization': f'Bearer {API_TOKEN}'}


@contextlib.asynccontextmanager
async def serve(app: Any) -> AsyncIterator[str]:
    config = uvicorn.Config(app, host='127.0.0.1', port=0, log_level='warning', lifespan='off')
    config.timeout_graceful_shutdown = 1
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    while not server.started:
        if task.done():
            task.result()
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield f'http://127.0.0.1:{port}'
    finally:
        server.should_exit = True
        await task


class SilentStream:
    """An ASGI event stream for clients D15 (A8), served with `serve`: the first request gets `first` (None: not even
    the headers) and then nothing until the client goes away; every later one gets `then`, and its stream ends.
    `requests` counts them."""

    def __init__(self, first: bytes | None, then: bytes) -> None:
        self.first = first
        self.then = then
        self.requests = 0

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        assert scope['type'] == 'http'
        self.requests += 1
        start = {'type': 'http.response.start', 'status': 200, 'headers': [(b'content-type', b'text/event-stream')]}
        if self.requests > 1:
            await send(start)
            await send({'type': 'http.response.body', 'body': self.then})
            return
        if self.first is not None:
            await send(start)
            await send({'type': 'http.response.body', 'body': self.first, 'more_body': True})
        while (await receive())['type'] != 'http.disconnect':
            pass


class Events:
    """The events of one stream, as (event, data); comment lines are kept as ('', comment) when asked for."""

    def __init__(self, lines: AsyncIterator[str], *, comments: bool = False) -> None:
        self.lines = lines
        self.comments = comments

    async def next(self, timeout_s: float = 5.0) -> tuple[str, str]:
        return await asyncio.wait_for(self._next(), timeout_s)

    async def _next(self) -> tuple[str, str]:
        event, data = 'message', []
        async for line in self.lines:
            if line.startswith(':'):
                if self.comments:
                    return '', line[1:].strip()
                continue
            if not line:
                if data:
                    return event, '\n'.join(data)
                continue
            name, _, value = line.partition(':')
            value = value.removeprefix(' ')
            if name == 'event':
                event = value
            elif name == 'data':
                data.append(value)
        raise EOFError('the stream ended')
