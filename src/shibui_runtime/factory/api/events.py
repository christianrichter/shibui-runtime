"""The API's event stream (api R15, R16, R18, R20, R30, D33): a followed task's status events come from Postgres alone,
read by each stream itself (`app.py`) at most `STATUS_POLL_S` apart; `status_item` makes one row an event to send."""

from __future__ import annotations

import json
import logging
from typing import Any

from fastapi.sse import ServerSentEvent
from pydantic import TypeAdapter
from pydantic import ValidationError

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.store import StatusEventRow

log = logging.getLogger(__name__)

STATUS_POLL_S = 1.0  # R30: a followed task's rows, and the run of a task not yet recorded, read at least this often
EVENTS: TypeAdapter[Any] = TypeAdapter(c.Event)


def status_item(row: StatusEventRow) -> ServerSentEvent | None:
    """R30, R20: a row of `status_events` as R15 sends an event, its kind and its event as JSON, unchanged, once
    validated against the contracts' `Event`; None, logged, for one that isn't valid."""
    try:
        event = EVENTS.validate_python(row.event)
    except ValidationError as e:
        log.warning('status event %d of task %s is invalid and dropped: %s', row.seq, row.task_id, e.errors()[0]['msg'])
        return None
    return ServerSentEvent(event=event.kind, raw_data=json.dumps(row.event, separators=(',', ':'), ensure_ascii=False))
