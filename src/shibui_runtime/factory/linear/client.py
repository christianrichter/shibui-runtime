"""The Linear adapter's client for Linear's GraphQL API (docs/specs/linear.md R24 to R26, D11, D16).

A token comes by client credentials at the first call and again on a 401, one retry; it is kept in memory only (D11,
R24). Every request, the token's included, times out after 5 seconds (R7). One loop calls the client (D18), so it
takes no lock. An answer is sorted into one of three errors, or the call's `data`:

- `LinearUnavailableError`, R8's "fails for now": no answer, a 5xx, a 429, a GraphQL error whose `extensions.code` is
  `RATELIMITED` whatever the HTTP status, a 401 after a new token, a token request that fails;
- `LinearIdConflictError`, R25's answer that the ID exists (`is_id_conflict`), which only the poster catches;
- `LinearGraphQLError`, R26's: every other answer that isn't a success.

It logs that a token was fetched, never its value, and an R26 error as the operation's name, Linear's message and its
code. No secret, token, header, request variables or request body reaches a log or an exception's text (R1).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from typing import Any

import httpx

log = logging.getLogger(__name__)

GRAPHQL_URL = 'https://api.linear.app/graphql'
TOKEN_URL = 'https://api.linear.app/oauth/token'  # noqa: S105 (a URL)
SCOPE = 'read,write,app:assignable,app:mentionable'  # R24
TIMEOUT_S = 5.0  # R7

RATE_LIMITED = 'RATELIMITED'  # R8
ID_CONFLICT_CODE = 'INPUT_ERROR'  # R25, O1: the code of Linear's answer that the ID exists
ID_CONFLICT_PREFIX = 'conflict on insert of'  # R25, O1: the start of its message

_OPERATION = re.compile(r'^\s*(?:query|mutation)\s+([A-Za-z_][A-Za-z0-9_]*)')

_ACTIVITY_CREATE = """
mutation AgentActivityCreate($input: AgentActivityCreateInput!) {
  agentActivityCreate(input: $input) { success agentActivity { id } }
}
"""
_COMMENT_CREATE = """
mutation CommentCreate($input: CommentCreateInput!) {
  commentCreate(input: $input) { success comment { id } }
}
"""
_SESSION_UPDATE = """
mutation AgentSessionUpdate($id: String!, $input: AgentSessionUpdateInput!) {
  agentSessionUpdate(id: $id, input: $input) { success }
}
"""


class LinearUnavailableError(Exception):
    """R8: a call that fails for now, tried again at the next pass."""


class LinearGraphQLError(Exception):
    """R26: Linear answered with an error that is neither R8's nor R25's answer that the ID exists."""

    def __init__(self, message: str, code: str | None = None) -> None:
        super().__init__(f'{message} ({code})' if code else message)
        self.message = message
        self.code = code


class LinearIdConflictError(Exception):
    """R25, O1: Linear refused a create because the ID exists, so the post was made before and counts as posted.
    Neither R8's error nor R26's: only the poster catches it."""

    def __init__(self, operation: str) -> None:
        super().__init__(f'{operation}: Linear holds the ID already')
        self.operation = operation


def _code(error: Any) -> str | None:
    extensions = error.get('extensions') if isinstance(error, dict) else None
    code = extensions.get('code') if isinstance(extensions, dict) else None
    return code if isinstance(code, str) else None


def _message(error: Any) -> str | None:
    message = error.get('message') if isinstance(error, dict) else None
    return message if isinstance(message, str) else None


def is_id_conflict(status: int, errors: Sequence[Any]) -> bool:
    """R25, O1: Linear's answer that the ID exists, HTTP 200 with a GraphQL error whose code is `INPUT_ERROR` and whose
    message starts with `conflict on insert of`, both on one and the same error. `INPUT_ERROR` alone is any invalid
    input: counting it as posted would record a key for a post Linear never made."""
    if status != 200:
        return False
    for error in errors:
        message = _message(error)
        if _code(error) == ID_CONFLICT_CODE and message is not None and message.startswith(ID_CONFLICT_PREFIX):
            return True
    return False


def _rate_limited(errors: Sequence[Any]) -> bool:
    return any(_code(error) == RATE_LIMITED for error in errors)


def operation_name(query: str) -> str:
    """The name of a named query or mutation; the client sends no other (it is `operationName`, and what it logs)."""
    match = _OPERATION.match(query)
    if match is None:
        raise ValueError('a named query or mutation')
    return match.group(1)


def _json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return None


class LinearClient:
    """Constructed with the app's client ID and secret; it reads no environment variable (R1 is the service's)."""

    def __init__(
        self, client_id: str, client_secret: str, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._auth = httpx.BasicAuth(client_id, client_secret)
        self._token: str | None = None
        self.http = httpx.AsyncClient(transport=transport, timeout=httpx.Timeout(TIMEOUT_S))

    async def close(self) -> None:
        await self.http.aclose()

    async def _fetch_token(self) -> str:
        """R24: client credentials, the ID and secret as HTTP Basic auth. `expires_in` is ignored: a 401 fetches a new
        one."""
        data = {'grant_type': 'client_credentials', 'scope': SCOPE}
        try:
            response = await self.http.post(TOKEN_URL, data=data, auth=self._auth)
        except httpx.RequestError as e:
            raise LinearUnavailableError(f'the token request got no answer ({type(e).__name__})') from e
        if response.status_code != 200:
            raise LinearUnavailableError(f'the token request answered {response.status_code}')
        answer = _json(response)
        token = answer.get('access_token') if isinstance(answer, dict) else None
        if not isinstance(token, str) or not token:
            raise LinearUnavailableError('the token request answered without a token')
        self._token = token
        log.info('fetched a Linear token')
        return token

    async def _send(self, operation: str, payload: dict[str, Any]) -> tuple[httpx.Response, list[Any]]:
        token = self._token or await self._fetch_token()
        try:
            response = await self.http.post(GRAPHQL_URL, json=payload, headers={'Authorization': f'Bearer {token}'})
        except httpx.RequestError as e:
            raise LinearUnavailableError(f'{operation}: no answer from Linear ({type(e).__name__})') from e
        answer = _json(response)
        errors = answer.get('errors') if isinstance(answer, dict) else None
        return response, errors if isinstance(errors, list) else []

    def _r26(self, operation: str, message: str, code: str | None) -> LinearGraphQLError:
        log.warning('%s: Linear answered with an error: %s (code %s)', operation, message, code)
        return LinearGraphQLError(message, code)

    async def graphql(self, query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
        """One named query or mutation; its `data`, or one of the module's three errors."""
        operation = operation_name(query)
        payload = {'query': query, 'variables': variables or {}, 'operationName': operation}
        response, errors = await self._send(operation, payload)
        if response.status_code == 401 and not _rate_limited(errors):
            self._token = None  # R24: a new token, one retry
            log.info('%s: Linear answered 401, fetching a new token', operation)
            response, errors = await self._send(operation, payload)
        status = response.status_code
        if _rate_limited(errors):
            raise LinearUnavailableError(f'{operation}: rate-limited by Linear (HTTP {status})')
        if status == 401:
            self._token = None
            raise LinearUnavailableError(f'{operation}: Linear answered 401 after a new token')
        if status == 429 or status >= 500:
            raise LinearUnavailableError(f'{operation}: Linear answered {status}')
        if is_id_conflict(status, errors):
            raise LinearIdConflictError(operation)
        if errors:
            first = errors[0]
            raise self._r26(operation, _message(first) or f'HTTP {status}', _code(first))
        if status != 200:
            answer = _json(response)
            message = _message(answer) if isinstance(answer, dict) else None
            raise self._r26(operation, message or f'HTTP {status}', None)
        answer = _json(response)
        data = answer.get('data') if isinstance(answer, dict) else None
        if not isinstance(data, dict):
            raise self._r26(operation, 'an answer without data', None)
        return data

    async def _mutate(self, query: str, variables: dict[str, Any], field: str) -> dict[str, Any]:
        data = await self.graphql(query, variables)
        payload = data.get(field)
        if not isinstance(payload, dict) or payload.get('success') is not True:
            raise self._r26(operation_name(query), f'{field} did not succeed', None)
        return payload

    async def create_activity(
        self,
        id: str | None,
        session_id: str,
        type: str,
        body: str,
        ephemeral: bool = False,
        signal: str | None = None,
        signal_metadata: dict[str, Any] | None = None,
    ) -> str | None:
        """R25: `agentActivityCreate`; `id`, `ephemeral`, `signal` and `signalMetadata` sent only when given, so an
        ephemeral line has no `id`. The activity's ID as Linear answers it."""
        values: dict[str, Any] = {'agentSessionId': session_id, 'content': {'type': type, 'body': body}}
        if id is not None:
            values['id'] = id
        if ephemeral:
            values['ephemeral'] = True
        if signal is not None:
            values['signal'] = signal
        if signal_metadata is not None:
            values['signalMetadata'] = signal_metadata
        payload = await self._mutate(_ACTIVITY_CREATE, {'input': values}, 'agentActivityCreate')
        activity = payload.get('agentActivity')
        found = activity.get('id') if isinstance(activity, dict) else None
        return found if isinstance(found, str) else None

    async def create_comment(self, id: str, issue_id: str, body: str) -> str | None:
        """R28's comment (D9): `commentCreate` on the issue, with no session and no parent."""
        values = {'id': id, 'issueId': issue_id, 'body': body}
        payload = await self._mutate(_COMMENT_CREATE, {'input': values}, 'commentCreate')
        comment = payload.get('comment')
        found = comment.get('id') if isinstance(comment, dict) else None
        return found if isinstance(found, str) else None

    async def add_external_url(self, session_id: str, label: str, url: str) -> None:
        """R28's MR link: `agentSessionUpdate` with `addedExternalUrls`, which repeats harmlessly (O1)."""
        variables = {'id': session_id, 'input': {'addedExternalUrls': [{'label': label, 'url': url}]}}
        await self._mutate(_SESSION_UPDATE, variables, 'agentSessionUpdate')
