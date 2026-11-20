"""A request's body is at most 28 MiB (docs/specs/inputs.md R3, D7): 20 MiB of files in base64 and the JSON around
them. A plain ASGI middleware, right inside the token's (api R24), so a 401 still comes before any body is read.

A `Content-Length` above the limit is answered 413 before the body is read: `receive` is never called. Any other
request's body, one without a `Content-Length` or longer than it said, is counted as it arrives: once the count passes
the limit, while no response has started, reading the body raises Starlette's `HTTPException(413)`, which FastAPI's
body read raises again and the app's exception handling answers. It isn't Starlette's `BaseHTTPMiddleware`, which wraps
streaming responses such as the event streams (api R15): they pass as they are.
"""

from __future__ import annotations

from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp
from starlette.types import Message
from starlette.types import Receive
from starlette.types import Scope
from starlette.types import Send

MAX_BODY_BYTES = 28 * 1024 * 1024  # inputs R3, D7
TOO_LARGE = 'the request body is above 28 MiB (inputs R3)'


def _content_length(scope: Scope) -> int | None:
    """The request's first `Content-Length`, or None without one or for one that isn't a number (the server's to
    refuse)."""
    for name, value in scope.get('headers', ()):
        if name.lower() == b'content-length':
            try:
                return int(value)
            except ValueError:
                return None
    return None


class BodyLimitMiddleware:
    """inputs R3: 413 for a body above `limit`, by its `Content-Length` or as it is counted."""

    def __init__(self, app: ASGIApp, limit: int = MAX_BODY_BYTES) -> None:
        self.app = app
        self.limit = limit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope['type'] != 'http':
            await self.app(scope, receive, send)
            return
        declared = _content_length(scope)
        if declared is not None and declared > self.limit:
            # `receive` is never called: the body isn't read
            await JSONResponse({'detail': TOO_LARGE}, status_code=413)(scope, receive, send)
            return
        counted = 0
        started = False

        async def counting_receive() -> Message:
            nonlocal counted
            message = await receive()
            if message['type'] == 'http.request':
                counted += len(message.get('body', b''))
                if counted > self.limit and not started:
                    raise HTTPException(413, TOO_LARGE)
            return message

        async def watching_send(message: Message) -> None:
            nonlocal started
            if message['type'] == 'http.response.start':
                started = True
            await send(message)

        await self.app(scope, counting_receive, watching_send)
