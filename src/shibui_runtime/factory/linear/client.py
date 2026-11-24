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

Its reads are the queries Christian checked live (R22, R23, R35, R18b): the app's own user (`viewer_id`), a page of
prompts (`prompt_activities`), an issue (`issue`) and a session's status (`session_status`). An answer that lacks what
a read needs is R26's error, as Linear's own GraphQL errors are.

The issue's two moves share one read and one mutation. `move_to_first_started` (R28 item 1, D7, D19) reads the issue's
state and its team's workflow states of the type `started` (`IssueState`), and moves the issue to the one with the
lowest `position` only from a state of the type `triage`, `backlog` or `unstarted`. `move_to_in_review` (R28 item 6,
D29) moves it, by the same read, to its team's started state named exactly `In Review`, and only forward: from those
three types, or from a started state of a lower `position`. No method takes a state from its caller, and the mutation
that sets an issue's state is written once in the code, for both. O4 checked that mutation live, not `IssueState`:
linear I8 checks it. R19's read of the issue's state type (D24, `issue_state_type`) is the same `IssueState` read.

`download` is an upload's download (docs/specs/inputs.md R20, R22): `GET` on `uploads.linear.app` alone, with the
token, a 401 fetching a new one once (R24); no redirect is followed. It sorts the answer as `graphql` does, into R8's
`LinearUnavailableError` (no answer, a 5xx, a 429, a 401 after a new token) or, for any other status but 200,
inputs R22's `UploadRefusedError`; a 200's body is read as it streams, up to a cap.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from typing import Literal

import httpx

from shibui_runtime.factory.linear.uploads import UPLOADS
from shibui_runtime.factory.linear.uploads import disposition_name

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

# The reads, as Christian checked them live with the app's client-credentials token (Nov 6 and Nov 8 2026), each
# given a name, since the client sends named operations only; nothing else in them changes. `viewer { id }` is the one
# not checked live (linear I6 checks it).
_VIEWER = 'query Viewer { viewer { id } }'
# R35: the sweep. `orderBy: createdAt` returns the newest first; a prompt Linear holds (O5) is in it
_PROMPT_ACTIVITIES = """
query PromptActivities($after: DateTimeOrDuration!, $cursor: String) {
  agentActivities(first: 50, after: $cursor, filter: {type: {eq: "prompt"}, createdAt: {gte: $after}}, orderBy: createdAt) {
    pageInfo { hasNextPage endCursor }
    nodes { id createdAt signal user { id } promptAuthor { id }
      content { ... on AgentActivityPromptContent { body } }
      agentSession { id url creator { id } appUser { id } issue { id identifier } } } } }
"""
# R22, R23: the issue, by its UUID; `team` and `state` are for the issue's move (D7, R28), not read here
_ISSUE = """
query Issue($id: String!) { issue(id: $id) {
  id identifier title description url
  labels { nodes { id name } } team { id key } state { id name type } } }
"""
# R18b, D22: a session's status, read with the app's token (Nov 9 2026): a session a released prompt reopened reads
# `pending`
_SESSION_STATUS = 'query AgentSessionStatus($id: String!) { agentSession(id: $id) { status } }'
# R28 items 1 and 6, D7, D29: the issue's state and its team's started states, for the moves; not checked live (linear
# I8)
_ISSUE_STATE = """
query IssueState($id: String!) { issue(id: $id) {
  id state { id type } team { id states(filter: {type: {eq: "started"}}) { nodes { id name type position } } } } }
"""
# R28 items 1 and 6, D7, D29: the one mutation that sets an issue's state, as O4 checked it, for both moves; its
# field's name is written once here
_MOVE_FIELD = 'issueUpdate'
_ISSUE_MOVE = f"""
mutation IssueUpdate($id: String!, $input: IssueUpdateInput!) {{
  {_MOVE_FIELD}(id: $id, input: $input) {{ success }}
}}
"""
MOVABLE = ('triage', 'backlog', 'unstarted')  # R28 item 1, D19: the state types the move starts from
STARTED = 'started'  # R28 item 1, D7: the type of the state it moves to
IN_REVIEW = 'In Review'  # R28 item 6, D29: the name of the started state the second move goes to, exactly

ActivityType = Literal['thought', 'elicitation', 'response', 'error']  # R25: the activities the adapter posts


class LinearUnavailableError(Exception):
    """R8: a call that fails for now, tried again at the next pass."""


class LinearGraphQLError(Exception):
    """R26: Linear answered with an error that is neither R8's nor R25's answer that the ID exists."""

    def __init__(self, message: str, code: str | None = None) -> None:
        super().__init__(f'{message} ({code})' if code else message)
        self.message = message
        self.code = code


class UploadRefusedError(Exception):
    """inputs R22: an upload's download answered with a status that refuses its prompt: any but 200 that isn't a
    401, a 429 or a 5xx, a 3xx included, since no redirect is followed."""

    def __init__(self, status: int) -> None:
        super().__init__(f'an upload: Linear answered {status}')
        self.status = status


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


@dataclass(frozen=True)
class PromptPage:
    """A page of R35's `agentActivities`: its nodes as Linear gives them (the sweep maps them to R6's rows), whether
    another page follows, and the cursor that reads it."""

    nodes: list[dict[str, Any]]
    has_next: bool
    end_cursor: str | None


@dataclass(frozen=True)
class LinearIssue:
    """R22, R23: the issue as Linear holds it now. `labels` are the labels' own names, not their groups' (a label
    `Other` in the group `Area` comes back as `Other`); a null description is empty."""

    id: str
    identifier: str
    title: str
    description: str
    url: str
    labels: tuple[str, ...]


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _started_states(issue: dict[str, Any]) -> list[tuple[float, str, str | None]]:
    """R28 items 1 and 6: the issue's team's started states in `IssueState`'s answer, as (position, ID, name); a node
    without an ID or a numeric position is passed over."""
    team = issue.get('team')
    states = team.get('states') if isinstance(team, dict) else None
    nodes = states.get('nodes') if isinstance(states, dict) else None
    found: list[tuple[float, str, str | None]] = []
    for node in nodes if isinstance(nodes, list) else []:
        if not isinstance(node, dict) or node.get('type') != STARTED:
            continue
        state_id, position = _text(node.get('id')), node.get('position')
        if state_id and isinstance(position, int | float) and not isinstance(position, bool):
            found.append((float(position), state_id, _text(node.get('name'))))
    return found


class LinearClient:
    """Constructed with the app's client ID and secret; it reads no environment variable (R1 is the service's)."""

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: httpx.Timeout | float = TIMEOUT_S,
    ) -> None:
        """`timeout` is every request's (R7: 5 seconds); a test lowers it to show a hung call ends."""
        self._auth = httpx.BasicAuth(client_id, client_secret)
        self._token: str | None = None
        self._viewer: str | None = None
        self.http = httpx.AsyncClient(
            transport=transport, timeout=timeout if isinstance(timeout, httpx.Timeout) else httpx.Timeout(timeout)
        )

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
        type: ActivityType,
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

    # --- the reads (R22, R23, R35) ---

    async def viewer_id(self) -> str:
        """R35: the app's own user, whose sessions count; read once and kept in memory."""
        if self._viewer is None:
            data = await self.graphql(_VIEWER)
            viewer = data.get('viewer')
            found = _text(viewer.get('id')) if isinstance(viewer, dict) else None
            if not found:
                raise self._r26('Viewer', 'an answer without the viewer', None)
            self._viewer = found
        return self._viewer

    async def prompt_activities(self, after: datetime, cursor: str | None = None) -> PromptPage:
        """R35: a page of the prompts created from `after` on, the newest first; `cursor` is the previous page's
        `end_cursor`. `after` goes in ISO 8601 with its offset."""
        if after.tzinfo is None:
            raise ValueError('after: a time with its offset')
        data = await self.graphql(_PROMPT_ACTIVITIES, {'after': after.isoformat(), 'cursor': cursor})
        found = data.get('agentActivities')
        info = found.get('pageInfo') if isinstance(found, dict) else None
        nodes = found.get('nodes') if isinstance(found, dict) else None
        has_next = info.get('hasNextPage') if isinstance(info, dict) else None
        end_cursor = info.get('endCursor') if isinstance(info, dict) else None
        if (
            not isinstance(nodes, list)
            or not isinstance(has_next, bool)
            or (end_cursor is not None and not isinstance(end_cursor, str))
            or (has_next and not end_cursor)
        ):
            raise self._r26('PromptActivities', 'an answer without its page', None)
        return PromptPage([n for n in nodes if isinstance(n, dict)], has_next, end_cursor)

    async def issue(self, issue_id: str) -> LinearIssue:
        """R22, R23: the issue by its UUID, read when a task starts; an issue Linear doesn't give is R26's error."""
        data = await self.graphql(_ISSUE, {'id': issue_id})
        issue = data.get('issue')
        if not isinstance(issue, dict):
            raise self._r26('Issue', 'no such issue', None)
        labels = issue.get('labels')
        nodes = labels.get('nodes') if isinstance(labels, dict) else None
        names = [_text(n.get('name')) if isinstance(n, dict) else None for n in nodes or []]
        fields = [_text(issue.get(name)) for name in ('id', 'identifier', 'title', 'url')]
        description = issue.get('description')
        if (
            not isinstance(nodes, list)
            or any(name is None for name in names)
            or any(field is None for field in fields)
            or (description is not None and not isinstance(description, str))
        ):
            raise self._r26('Issue', "an answer without the issue's fields", None)
        id_, identifier, title, url = (field or '' for field in fields)
        return LinearIssue(id_, identifier, title, description or '', url, tuple(name or '' for name in names))

    async def session_status(self, session_id: str) -> str:
        """R18b (D22): the agent session's status as Linear holds it now (`pending`, `active`, `awaitingInput`,
        `complete`, ...); a session Linear doesn't give, or an answer without a status, is R26's error."""
        data = await self.graphql(_SESSION_STATUS, {'id': session_id})
        session = data.get('agentSession')
        status = _text(session.get('status')) if isinstance(session, dict) else None
        if status is None:
            raise self._r26('AgentSessionStatus', "an answer without the session's status", None)
        return status

    # --- an upload's download (inputs R20, R22) ---

    async def _get(self, url: str, cap: int) -> tuple[int, bytes, str | None]:
        """One `GET` with the token: its status, and for a 200 its body's first `cap` bytes and the file name of its
        `Content-Disposition`; any other answer's body is not read. No answer, the body's included, is R8's."""
        token = self._token or await self._fetch_token()
        try:
            async with self.http.stream('GET', url, headers={'Authorization': f'Bearer {token}'}) as response:
                if response.status_code != 200:
                    return response.status_code, b'', None
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) >= cap:
                        break
                return 200, bytes(body[:cap]), disposition_name(response.headers.get('content-disposition'))
        except httpx.RequestError as e:
            raise LinearUnavailableError(f'an upload: no answer from Linear ({type(e).__name__})') from e

    async def download(self, url: str, cap: int) -> tuple[bytes, str | None]:
        """inputs R20: an upload's body, read to at most `cap` bytes and stopped there, and the file name its answer
        gives. A URL on any other host than `uploads.linear.app` is refused before any request, so that the token
        goes to no other host. A 401 fetches a new token once (R24); no answer, a 5xx, a 429 or a 401 after the new
        token fail for now (R8); any other status but 200 raises `UploadRefusedError` (inputs R22)."""
        if not url.startswith(UPLOADS):
            raise ValueError('a download from another host than uploads.linear.app')
        status, body, name = await self._get(url, cap)
        if status == 401:
            self._token = None  # R24: a new token, one retry
            log.info('an upload: Linear answered 401, fetching a new token')
            status, body, name = await self._get(url, cap)
        if status == 401:
            self._token = None
            raise LinearUnavailableError('an upload: Linear answered 401 after a new token')
        if status == 429 or status >= 500:
            raise LinearUnavailableError(f'an upload: Linear answered {status}')
        if status != 200:
            raise UploadRefusedError(status)
        return body, name

    # --- the issue's state and its moves (R28 items 1 and 6, D7, D19, D29; R19, D24) ---

    async def _issue_state(self, issue_id: str) -> tuple[str, dict[str, Any]]:
        """D7's read, `IssueState`: the type of the issue's state, read from Linear now, and the issue as answered. An
        issue Linear doesn't give, and an answer without its state, are R26's errors."""
        data = await self.graphql(_ISSUE_STATE, {'id': issue_id})
        issue = data.get('issue')
        if not isinstance(issue, dict):
            raise self._r26('IssueState', 'no such issue', None)
        state = issue.get('state')
        kind = _text(state.get('type')) if isinstance(state, dict) else None
        if not kind:
            raise self._r26('IssueState', "an answer without the issue's state", None)
        return kind, issue

    async def issue_state_type(self, issue_id: str) -> str:
        """R19 (D24): the type of the issue's state, read from Linear now with the move's read (D7)."""
        kind, _ = await self._issue_state(issue_id)
        return kind

    async def move_to_first_started(self, issue_id: str) -> bool:
        """R28 item 1 (D7, D19): when the issue's state, read from Linear now, is of the type `triage`, `backlog` or
        `unstarted`, the issue moves to the workflow state of the type `started` with the lowest `position` in its
        team (the lowest ID first among equals); a state of any other type stays. Whether it moved. An issue Linear
        doesn't give, an answer without its state, and a team with no started state to move to are R26's errors."""
        kind, issue = await self._issue_state(issue_id)
        if kind not in MOVABLE:
            return False
        started = [(position, state_id) for position, state_id, _ in _started_states(issue)]
        if not started:
            raise self._r26('IssueState', "the issue's team has no started state", None)
        _, first = min(started)
        await self._mutate(_ISSUE_MOVE, {'id': issue_id, 'input': {'stateId': first}}, _MOVE_FIELD)
        log.info("moved issue %s to its team's first started state", issue_id)
        return True

    async def move_to_in_review(self, issue_id: str) -> bool:
        """R28 item 6 (D29): the issue moves to its team's started state named exactly `In Review` when its state, read
        from Linear now, is of the type `triage`, `backlog` or `unstarted`, or is one of its team's started states with
        a lower `position` than In Review's. Any other state stays: In Review itself, a started state at or after it,
        and a state of the type `completed`, `canceled` or `duplicate`, told apart before the team's states are looked
        at. Whether it moved. An issue Linear doesn't give, an answer without its state, and a team with no single In
        Review state are R26's errors."""
        kind, issue = await self._issue_state(issue_id)
        if kind not in MOVABLE and kind != STARTED:
            return False
        started = _started_states(issue)
        named = [(position, state_id) for position, state_id, name in started if name == IN_REVIEW]
        if len(named) != 1:
            raise self._r26('IssueState', "the issue's team has no single In Review state", None)
        [(target_position, target)] = named
        if kind == STARTED:
            state = issue.get('state')
            current = _text(state.get('id')) if isinstance(state, dict) else None
            if not any(state_id == current and position < target_position for position, state_id, _ in started):
                return False
        await self._mutate(_ISSUE_MOVE, {'id': issue_id, 'input': {'stateId': target}}, _MOVE_FIELD)
        log.info("moved issue %s to its team's In Review state", issue_id)
        return True
