"""Claude Code's stream-json output: lines in, events out (worker R16, R17); ported from server/claude.py."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from collections.abc import Awaitable
from collections.abc import Callable
from dataclasses import dataclass
from dataclasses import field
from typing import Any
from uuid import UUID

from shibui_runtime.factory.worker.config import redact

log = logging.getLogger(__name__)

MAX_LINE_BYTES = 10 * 1024 * 1024
TOOL_INPUT_PREVIEW = 2000
STRUCTURED_OUTPUT_TOOL = 'StructuredOutput'
MAX_WARNINGS = 20
CHUNK = 64 * 1024


@dataclass(frozen=True)
class OversizedLine:
    """A stdout line longer than MAX_LINE_BYTES, dropped unread (R16)."""

    size: int


async def read_lines(stream: Any, max_bytes: int = MAX_LINE_BYTES) -> AsyncIterator[bytes | OversizedLine]:
    """The lines of `stream` (an asyncio StreamReader), without their newline. An overlong line is yielded as
    OversizedLine once, however long it is, and isn't kept in memory."""
    buf = bytearray()
    skipped: int | None = None  # bytes of an overlong line dropped so far
    while chunk := await stream.read(CHUNK):
        start = 0
        while (newline := chunk.find(b'\n', start)) != -1:
            part = chunk[start:newline]
            start = newline + 1
            if skipped is not None:
                yield OversizedLine(skipped + len(part))
                skipped = None
            elif len(buf) + len(part) > max_bytes:
                yield OversizedLine(len(buf) + len(part))
                buf.clear()
            else:
                buf += part
                yield bytes(buf)
                buf.clear()
        rest = chunk[start:]
        if skipped is not None:
            skipped += len(rest)
        elif len(buf) + len(rest) > max_bytes:
            skipped = len(buf) + len(rest)
            buf.clear()
        else:
            buf += rest
    if skipped is not None:
        yield OversizedLine(skipped)
    elif buf:
        yield bytes(buf)


# emit(kind, fields): publishes one job event; the sink adds the IDs, `attempt` and `seq` (contracts R16)
Emit = Callable[[str, dict[str, Any]], Awaitable[None]]


@dataclass
class StreamState:
    """What the stream told the worker."""

    init_session_id: UUID | None = None
    session_mismatch: str | None = None  # R17: set when the init event carries an unexpected ID
    result: dict[str, Any] | None = None  # the last `result` event
    warnings: list[str] = field(default_factory=list)
    skipped_lines: int = 0


class StreamParser:
    """Turns stream-json lines into job events (R16) and checks the init event's session ID (R17)."""

    def __init__(
        self,
        emit: Emit,
        expected_session_id: UUID | None,
        source_session_id: UUID | None = None,
        *,
        secrets: tuple[str, ...] = (),
    ) -> None:
        """`expected_session_id` is None for a fork without a given ID; then the init event's ID must differ from
        `source_session_id`, since a job never writes to the session it forks (R20). The `secrets` are redacted from a
        skipped line before it is cut for a warning (R19)."""
        self.emit = emit
        self.secrets = secrets
        self.expected_session_id = expected_session_id
        self.source_session_id = source_session_id
        self.state = StreamState()
        self._line_no = 0
        self._blocks: dict[tuple[str | None, int], str] = {}  # (parent tool use, block index) -> tool name
        self._seen_tool_uses: set[str] = set()

    def _warn(self, text: str) -> None:
        self.state.skipped_lines += 1
        log.warning('%s', text)
        if len(self.state.warnings) < MAX_WARNINGS:
            self.state.warnings.append(text)
        elif len(self.state.warnings) == MAX_WARNINGS:
            self.state.warnings.append('more stdout lines skipped; see the worker log')

    async def feed(self, line: bytes | OversizedLine) -> None:
        self._line_no += 1
        if isinstance(line, OversizedLine):
            self._warn(f'stdout line {self._line_no} skipped: {line.size} bytes, over the 10 MB limit')
            return
        text = line.decode(errors='replace').strip()
        if not text:
            return
        try:
            event = json.loads(text)
        except json.JSONDecodeError:
            self._warn(f'stdout line {self._line_no} skipped, not JSON: {redact(text, self.secrets)[:200]}')
            return
        if not isinstance(event, dict):
            self._warn(f'stdout line {self._line_no} skipped, not a JSON object: {redact(text, self.secrets)[:200]}')
            return
        await self._handle(event)

    async def _handle(self, event: dict[str, Any]) -> None:
        kind = event.get('type')
        if kind == 'stream_event':
            await self._stream_event(event)
        elif kind == 'assistant':
            await self._assistant(event)
        elif kind == 'system' and event.get('subtype') == 'init':
            self._init(event)
        elif kind == 'result':
            log.info('result: subtype=%s is_error=%s', event.get('subtype'), event.get('is_error'))
            self.state.result = event

    def _init(self, event: dict[str, Any]) -> None:
        if self.state.init_session_id is not None or self.state.session_mismatch is not None:
            return  # only the first init counts
        raw = event.get('session_id')
        try:
            session_id = UUID(str(raw))
        except ValueError:
            self.state.session_mismatch = f'the init event carries no valid session ID: {raw!r}'
            return
        self.state.init_session_id = session_id
        log.info('session: %s', session_id)
        if self.expected_session_id is not None and session_id != self.expected_session_id:
            self.state.session_mismatch = (
                f'the init event carries session {session_id}, the job expects {self.expected_session_id}'
            )
        elif session_id == self.source_session_id and self.expected_session_id is None:
            self.state.session_mismatch = f'the fork writes to its source session {session_id}'

    async def _stream_event(self, event: dict[str, Any]) -> None:
        inner = event.get('event') or {}
        parent = event.get('parent_tool_use_id')
        inner_type = inner.get('type')
        if inner_type == 'message_start':
            self._blocks = {k: v for k, v in self._blocks.items() if k[0] != parent}
        elif inner_type == 'content_block_start':
            block = inner.get('content_block') or {}
            if block.get('type') == 'tool_use' and isinstance(inner.get('index'), int):
                self._blocks[(parent, inner['index'])] = str(block.get('name'))
        elif inner_type == 'content_block_delta':
            delta = inner.get('delta') or {}
            delta_type = delta.get('type')
            # an empty delta (Claude Code sends one at the start of a block) carries nothing and isn't published
            if delta_type == 'thinking_delta' and delta.get('thinking'):
                await self.emit('thinking', {'text': str(delta['thinking'])})
            elif delta_type == 'text_delta' and delta.get('text'):
                await self.emit('text', {'text': str(delta['text'])})
            elif delta_type == 'input_json_delta' and delta.get('partial_json'):
                if self._blocks.get((parent, inner.get('index', -1))) == STRUCTURED_OUTPUT_TOOL:
                    await self.emit('result_delta', {'partial_json': str(delta['partial_json'])})

    async def _assistant(self, event: dict[str, Any]) -> None:
        content = (event.get('message') or {}).get('content') or []
        for block in content:
            if not isinstance(block, dict) or block.get('type') != 'tool_use':
                continue
            name = str(block.get('name'))
            tool_use_id = block.get('id')
            if name == STRUCTURED_OUTPUT_TOOL or tool_use_id in self._seen_tool_uses:
                continue
            if tool_use_id:
                self._seen_tool_uses.add(str(tool_use_id))
            preview = json.dumps(block.get('input'), ensure_ascii=False)[:TOOL_INPUT_PREVIEW]
            await self.emit('tool_use', {'name': name, 'input_preview': preview})
