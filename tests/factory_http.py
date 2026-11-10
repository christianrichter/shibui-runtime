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
