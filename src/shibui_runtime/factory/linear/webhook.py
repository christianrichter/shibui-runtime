"""The Linear adapter's endpoint (docs/specs/linear.md R3 to R6, D1, D18): a FastAPI app, built from the record, a wake
callback and a clock. It only stores and answers: Linear counts a delivery as failed after 5 seconds, and any answer
but 200 as failed too, so nothing calls Linear or the API before the answer.

`POST /hooks/linear` reads the raw body through the stream, at most 1 MiB (413 above, by its `Content-Length` before
reading), then checks, in this order (R4): the signature, the hex HMAC-SHA256 of the raw bytes keyed with
LINEAR_WEBHOOK_SECRET as Linear shows it, compared in constant time (401, nothing parsed); the body, a JSON object
whose `webhookTimestamp` (milliseconds) is within 60 seconds of now (400). Then R5's events are answered 200 and
nothing else, and R6's prompt is stored, keyed by its activity's ID, nothing done on a conflict, and the worker woken.

Every header but the signature is ignored and never logged: `Linear-Delivery` (R6: a repeat is told by the activity's
ID), `Linear-Event`, and Funnel's `Tailscale-Funnel-Request` and `X-Forwarded-*`. No body, secret or user ID reaches a
log (R1): a prompt is named by its activity's ID, a payload that lacks a field by the field's name.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
from collections.abc import Callable
from datetime import datetime
from typing import Any

from fastapi import FastAPI
from fastapi import Request
from fastapi.responses import JSONResponse
from fastapi.responses import Response

from shibui_runtime.factory.linear.record import LinearPromptRow
from shibui_runtime.factory.linear.record import LinearRecord
from shibui_runtime.factory.store.postgres import is_db_failure

log = logging.getLogger(__name__)

PATH = '/hooks/linear'
MAX_BODY = 1024 * 1024  # R4: 1 MiB
MAX_SKEW_MS = 60_000  # R4: webhookTimestamp within 60 seconds of now
HEALTH_TIMEOUT_S = 5.0
EVENT_TYPE = 'AgentSessionEvent'  # R5
ACTIONS = ('created', 'prompted')  # R5, R6


def _answer(status: int, detail: str) -> JSONResponse:
    return JSONResponse({'detail': detail}, status_code=status)


def _get(node: Any, path: str) -> Any:
    for name in path.split('.'):
        node = node.get(name) if isinstance(node, dict) else None
    return node


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def prompt_of(payload: dict[str, Any], now: datetime) -> tuple[LinearPromptRow | None, list[str]]:
    """R6: the prompt from `agentActivity` and `agentSession`, or the fields that are missing or of the wrong
    type. `createdAt` is when the prompt was written, also for one Linear held and released later (its `sentAt`, which
    is ignored, as are the session's `status` and `queued`); the session's URL and its issue may be null."""
    required = ('agentActivity.id', 'agentActivity.userId', 'agentSession.id', 'agentSession.creatorId')
    values = {path: _get(payload, path) for path in required}
    missing = [path for path, value in values.items() if not isinstance(value, str) or not value]
    created_at = _parse_time(_get(payload, 'agentActivity.createdAt'))
    if created_at is None:
        missing.append('agentActivity.createdAt')
    optional = ('agentActivity.signal', 'agentActivity.content.body', 'agentSession.url')
    texts = {path: _get(payload, path) for path in optional}
    missing += [path for path, value in texts.items() if value is not None and not isinstance(value, str)]
    issue = _get(payload, 'agentSession.issue')
    issue_id, identifier = _get(issue, 'id'), _get(issue, 'identifier')
    if issue is not None and (not isinstance(issue_id, str) or not isinstance(identifier, str)):
        missing.append('agentSession.issue')
    if missing or created_at is None:
        return None, missing
    row = LinearPromptRow(
        id=values['agentActivity.id'],
        created_at=created_at,
        user_id=values['agentActivity.userId'],
        signal=texts['agentActivity.signal'],
        body=texts['agentActivity.content.body'] or '',
        session_id=values['agentSession.id'],
        session_url=texts['agentSession.url'],
        session_creator_id=values['agentSession.creatorId'],
        issue_id=issue_id if issue is not None else None,
        issue_identifier=identifier if issue is not None else None,
        came_by='webhook',
        arrived_at=now,
    )
    return row, []


def signed(secret: str, body: bytes, signature: str) -> bool:
    """R4: the hex HMAC-SHA256 of the raw body, keyed with the secret as Linear shows it, `lin_wh_` included,
    compared in constant time."""
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest().encode()
    return hmac.compare_digest(expected, signature.encode('latin-1', errors='replace'))


def create_app(record: LinearRecord, wake: Callable[[], None], now: Callable[[], datetime], secret: str) -> FastAPI:
    app = FastAPI(title="The factory's Linear adapter")

    @app.get('/health')
    async def health() -> JSONResponse:
        """R3: Postgres alone; Linear's and the API's state are logged by the worker, not reported here, since the
        webhook is answered while either is away."""
        try:
            await asyncio.wait_for(record.ping(), HEALTH_TIMEOUT_S)
        except Exception as e:
            log.warning('health: the database does not answer: %r', e)
            return JSONResponse({'status': 'unavailable', 'down': ['postgres']}, status_code=503)
        return JSONResponse({'status': 'ok', 'down': []})

    @app.post(PATH)
    async def hook(request: Request) -> Response:
        """R4 to R6."""
        length = request.headers.get('content-length')
        if length is not None and (not length.isdigit() or int(length) > MAX_BODY):
            return _answer(413, 'the body is above 1 MiB')
        body = bytearray()
        async for chunk in request.stream():
            body += chunk
            if len(body) > MAX_BODY:
                return _answer(413, 'the body is above 1 MiB')
        raw = bytes(body)
        if not signed(secret, raw, request.headers.get('linear-signature', '')):
            log.warning('webhook: a delivery without a valid signature (401)')
            return _answer(401, 'the signature does not match')
        try:
            payload = json.loads(raw)
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            return _answer(400, 'the body is not a JSON object')
        at = now()
        timestamp = payload.get('webhookTimestamp')
        if isinstance(timestamp, bool) or not isinstance(timestamp, int | float):
            return _answer(400, 'webhookTimestamp is missing')
        if abs(at.timestamp() * 1000 - timestamp) > MAX_SKEW_MS:
            log.warning('webhook: a delivery %.0f s from now (400)', (timestamp - at.timestamp() * 1000) / 1000)
            return _answer(400, 'webhookTimestamp is not within 60 seconds of now')
        kind, action = payload.get('type'), payload.get('action')
        if kind != EVENT_TYPE or action not in ACTIONS:  # R5
            log.info('webhook: %.40s %.40s, nothing to do', kind, action)
            return Response(status_code=200)
        row, missing = prompt_of(payload, at)
        if row is None:  # R6: answered 200, so that Linear counts no failure; the sweep finds the prompt
            log.warning('webhook: a %s event without %s, nothing stored', action, ', '.join(missing))
            return Response(status_code=200)
        try:
            async with record.transaction() as tx:
                stored = await tx.insert_prompt(row)
        except Exception as e:
            if not is_db_failure(e):
                raise
            log.error('webhook: the database failed, prompt %s not stored (503): %r', row.id, e)
            return _answer(503, 'the database does not answer')
        if stored:
            log.info('webhook: prompt %s stored (%s)', row.id, action)
            wake()
        else:
            log.info('webhook: prompt %s is stored already', row.id)
        return Response(status_code=200)

    return app
