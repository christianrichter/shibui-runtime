"""The API's token (docs/specs/api.md R24, D16): a plain ASGI middleware ahead of FastAPI's routing.

Every HTTP request but exactly `GET /health` carries `Authorization: Bearer <FACTORY_API_TOKEN>`, read as RFC 7235
reads credentials (`auth-scheme 1*SP token68`, D17): the scheme matched without regard to case, one or more spaces after
it, and white space around the field's value left out (RFC 7230's OWS, which uvicorn strips already but an ASGI
transport may not); the token compared in constant time (`hmac.compare_digest`, on bytes). Without
it, or with another, the answer is 401 with `WWW-Authenticate: Bearer`, before the route is looked up and before the
body is read: neither a 422 nor an unknown task's 404 comes before it, and nothing is stored or published. FastAPI's
own routes (`/docs`, `/redoc`, `/openapi.json`) ask for it too. Scopes that aren't `http` (the lifespan) pass
untouched.

It isn't Starlette's `BaseHTTPMiddleware`, which wraps streaming responses such as the event streams (R15): `send` and
`receive` reach the app as they are. A refused request writes no log line, and neither the token nor the header is
ever logged or put into an answer; the token is held as Starlette's `Secret`, so no repr shows it.
"""

from __future__ import annotations

import hmac

from fastapi.responses import JSONResponse
from starlette.datastructures import Secret
from starlette.types import ASGIApp
from starlette.types import Receive
from starlette.types import Scope
from starlette.types import Send

OPEN = ('GET', '/health')  # R3, R24: open for people and for Compose's health check
REFUSED = 'the API asks for its token'  # names neither the token nor what the request sent
_SCHEME = b'bearer'
_OWS = b' \t'  # RFC 7230's optional white space around a field's value


def _given(scope: Scope) -> bytes | None:
    """The token the request's first `Authorization` header gives under the Bearer scheme, or None. RFC 7235:
    `credentials = auth-scheme [ 1*SP token68 ]`, so any number of spaces may follow the scheme; a token68 holds no
    white space, so stripping what surrounds it changes no token."""
    for name, value in scope.get('headers', ()):
        if name.lower() == b'authorization':
            scheme, _, token = bytes(value).strip(_OWS).partition(b' ')
            return token.lstrip(b' ') if scheme.lower() == _SCHEME else None
    return None


class TokenMiddleware:
    """R24: the token's check, the first thing every HTTP request meets."""

    def __init__(self, app: ASGIApp, token: Secret) -> None:
        self.app = app
        self._token = str(token).encode()

    def __repr__(self) -> str:
        return f'{type(self).__name__}({self.app!r})'

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope['type'] != 'http' or (scope['method'], scope['path']) == OPEN:
            await self.app(scope, receive, send)
            return
        given = _given(scope)
        if given is not None and hmac.compare_digest(given, self._token):
            await self.app(scope, receive, send)
            return
        # `receive` is never called: the body isn't read
        await JSONResponse({'detail': REFUSED}, status_code=401, headers={'WWW-Authenticate': 'Bearer'})(
            scope, receive, send
        )
