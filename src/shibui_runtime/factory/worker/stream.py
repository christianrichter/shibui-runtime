"""Claude Code's stream-json output: lines in, events out (worker R16, R17); ported from the old pipeline (945bbc7)."""

from __future__ import annotations

import json
import logging
from collections import deque
from collections.abc import AsyncIterator
from collections.abc import Awaitable
from collections.abc import Callable
from dataclasses import dataclass
from dataclasses import field
from pathlib import Path
from typing import Any
from uuid import UUID

from shibui_runtime.factory.redact import Redactor

log = logging.getLogger(__name__)

MAX_LINE_BYTES = 10 * 1024 * 1024
STRUCTURED_OUTPUT_TOOL = 'StructuredOutput'
MAX_WARNINGS = 20
CHUNK = 64 * 1024
STREAM_KEEP = 5 * 1024 * 1024  # stream.jsonl keeps its newest lines within this many bytes, as stderr.log (R20)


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


@dataclass(eq=False)
class _LogLine:
    data: bytes
    kept: bool = True  # False once the cut dropped it


@dataclass(eq=False)
class _Piece:
    """One delta of a content block: its line, the line parsed, and the delta's text field."""

    line: _LogLine
    event: dict[str, Any]
    field: str

    @property
    def delta(self) -> dict[str, Any]:
        delta: dict[str, Any] = self.event['event']['delta']
        return delta

    @property
    def text(self) -> str:
        text: str = self.delta[self.field]
        return text


DELTA_TEXT_FIELDS = {'text_delta': 'text', 'thinking_delta': 'thinking', 'input_json_delta': 'partial_json'}


class StreamLog:
    """The artifact stream.jsonl (R20): stdout's lines as read, each one redacted (R19), the newest whole lines within
    STREAM_KEEP bytes. A line dropped unread (OversizedLine) isn't in it; the warnings name it (R16).

    A content block streams its text, thinking or tool input as deltas, one line each, so a token the model writes can
    come in pieces that no single line holds. Each block's delta text is redacted across its lines as well: the
    token's piece in its first line becomes `***`, the other pieces are emptied, and those lines are written anew.
    Both happen before the cut, so a cut never leaves the rest of a token whose start it dropped."""

    def __init__(self, redactor: Redactor, keep: int | None = None) -> None:
        self.redactor = redactor
        # a block's last pieces that hold this many characters are enough to find a token the next delta completes
        self.window = max((len(secret) for secret in redactor.secrets), default=1) - 1
        self.keep = STREAM_KEEP if keep is None else keep
        self.lines: deque[_LogLine] = deque()
        self.size = 0  # the kept lines' bytes, newlines included
        self.blocks: dict[tuple[Any, Any], list[_Piece]] = {}  # (parent_tool_use_id, index) -> its last pieces

    def add(self, line: bytes) -> None:
        line = self.redactor.bytes(line)
        entry = _LogLine(line)
        self.lines.append(entry)
        self.size += len(line) + 1
        if self.redactor.secrets and b'"content_block_' in line:
            self._redact_pieces(entry)
        while self.size > self.keep and self.lines:  # whole lines, after the redaction
            dropped = self.lines.popleft()
            dropped.kept = False
            self.size -= len(dropped.data) + 1

    def _redact_pieces(self, entry: _LogLine) -> None:
        try:
            event = json.loads(entry.data)
        except ValueError:
            return
        inner = event.get('event') if isinstance(event, dict) and event.get('type') == 'stream_event' else None
        if not isinstance(inner, dict):
            return
        key = (event.get('parent_tool_use_id'), inner.get('index'))
        if inner.get('type') in ('content_block_start', 'content_block_stop'):
            self.blocks.pop(key, None)
            return
        delta = inner.get('delta')
        if inner.get('type') != 'content_block_delta' or not isinstance(delta, dict):
            return
        field_name = DELTA_TEXT_FIELDS.get(str(delta.get('type')))
        if field_name is None or not isinstance(delta.get(field_name), str) or not delta[field_name]:
            return  # an empty delta holds no part of a token, and keeping it would let a block's pieces grow
        pieces = self.blocks.setdefault(key, [])
        pieces.append(_Piece(entry, event, field_name))
        for piece in self._mask(pieces):
            data = json.dumps(piece.event, ensure_ascii=False, separators=(',', ':'))
            # a lone surrogate (read from a \ud800 escape) goes back as its escape
            new = data.encode(errors='backslashreplace')
            if piece.line.kept:
                self.size += len(new) - len(piece.line.data)
            piece.line.data = new
        while len(pieces) > 1 and sum(len(piece.text) for piece in pieces[1:]) >= self.window:
            pieces.pop(0)

    def _mask(self, pieces: list[_Piece]) -> list[_Piece]:
        """Replaces each token in the pieces' joined text, left to right; returns the pieces it changed."""
        changed: list[_Piece] = []
        start_at = 0
        while True:
            joined = ''.join(piece.text for piece in pieces)
            hits = [(at, secret) for secret in self.redactor.secrets if (at := joined.find(secret, start_at)) != -1]
            if not hits:
                return changed
            start, secret = min(hits)
            end = start + len(secret)
            offset, first = 0, True
            for piece in pieces:
                text = piece.text
                lo, hi = max(start - offset, 0), min(end - offset, len(text))  # the token's part in this piece
                offset += len(text)
                if lo < hi:
                    piece.delta[piece.field] = text[:lo] + ('***' if first else '') + text[hi:]
                    first = False
                    if piece not in changed:
                        changed.append(piece)
            start_at = start + 3

    def write(self, path: Path) -> None:
        with path.open('wb') as f:
            for line in self.lines:
                f.write(line.data + b'\n')


# emit(kind, fields): publishes one job event; the sink adds the IDs, `attempt` and `seq` (contracts R16), redacts
# every field and cuts the tool previews (D34, contracts R18), so the parser hands it whole texts
Emit = Callable[[str, dict[str, Any]], Awaitable[None]]


@dataclass
class StreamState:
    """What the stream told the worker."""

    init_session_id: UUID | None = None
    session_mismatch: str | None = None  # R17: set when the init event carries an unexpected ID
    result: dict[str, Any] | None = None  # the last `result` event
    own_cost_usd: float | None = None  # R19: the run's own cost, none until a `result` event carries it
    warnings: list[str] = field(default_factory=list)


class StreamParser:
    """Turns stream-json lines into job events (R16) and checks the init event's session ID (R17)."""

    def __init__(
        self,
        emit: Emit,
        expected_session_id: UUID | None,
        source_session_id: UUID | None = None,
        *,
        redactor: Redactor,
    ) -> None:
        """`expected_session_id` is None for a fork without a given ID; then the init event's ID must differ from
        `source_session_id`, since a job never writes to the session it forks (R20). The `redactor` redacts a skipped
        line before it is cut for a warning (R19)."""
        self.emit = emit
        self.redactor = redactor
        self.expected_session_id = expected_session_id
        self.source_session_id = source_session_id
        self.state = StreamState()
        self._line_no = 0
        self._blocks: dict[tuple[str | None, int], str] = {}  # (parent tool use, block index) -> tool name
        self._tool_names: dict[str, str] = {}  # tool use ID -> tool name, each tool use seen

    def _warn(self, text: str) -> None:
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
            self._warn(f'stdout line {self._line_no} skipped, not JSON: {self.redactor.text(text)[:200]}')
            return
        if not isinstance(event, dict):
            self._warn(f'stdout line {self._line_no} skipped, not a JSON object: {self.redactor.text(text)[:200]}')
            return
        await self._handle(event)

    async def _handle(self, event: dict[str, Any]) -> None:
        kind = event.get('type')
        if kind == 'stream_event':
            await self._stream_event(event)
        elif kind == 'assistant':
            await self._assistant(event)
        elif kind == 'user':
            await self._user(event)
        elif kind == 'system' and event.get('subtype') == 'init':
            self._init(event)
        elif kind == 'result':
            log.info('result: subtype=%s is_error=%s', event.get('subtype'), event.get('is_error'))
            self.state.result = event
            self._add_own_cost(event.get('model_usage_since_last_result'))

    def _add_own_cost(self, usage: Any) -> None:
        """R19: each model's `costUSD` since the last `result` event, added to the run's own cost; a `result` event
        without the field adds nothing."""
        if not isinstance(usage, dict):
            return
        costs = [
            float(model['costUSD'])
            for model in usage.values()
            if isinstance(model, dict) and isinstance(model.get('costUSD'), int | float) and model['costUSD'] >= 0
        ]
        self.state.own_cost_usd = (self.state.own_cost_usd or 0.0) + sum(costs)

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
            if tool_use_id:
                if str(tool_use_id) in self._tool_names:
                    continue  # once per tool use ID: assistant messages repeat
                self._tool_names[str(tool_use_id)] = name  # the StructuredOutput tool's too, for its result
            if name == STRUCTURED_OUTPUT_TOOL:
                continue
            # the whole input: the sink redacts it, then cuts it (D34, contracts R18)
            input_json = json.dumps(block.get('input'), ensure_ascii=False)
            await self.emit('tool_use', {'name': name, 'input_preview': input_json})

    async def _user(self, event: dict[str, Any]) -> None:
        """Each `tool_result` block as a `tool_result` event, but the StructuredOutput tool's (R16)."""
        message = event.get('message')
        content = message.get('content') if isinstance(message, dict) else None
        if not isinstance(content, list):
            return
        for block in content:
            if not isinstance(block, dict) or block.get('type') != 'tool_result':
                continue
            name = self._tool_names.get(str(block.get('tool_use_id')), '?')  # `?`: a tool use never seen
            if name == STRUCTURED_OUTPUT_TOOL:
                continue  # its input is the result_delta
            fields = {
                'name': name,
                'is_error': block.get('is_error') is True,
                'preview': result_text(block.get('content')),
            }
            await self.emit('tool_result', fields)


def result_text(content: Any) -> str:
    """A `tool_result` block's text (R16), whole: a string as it is; of a list, its `text` blocks' texts joined by
    newlines, `[image]` for an `image` block, other blocks skipped; anything else ''."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ''
    parts = []
    for item in content:
        if not isinstance(item, dict):
            continue
        if item.get('type') == 'text':
            text = item.get('text')
            parts.append(text if isinstance(text, str) else '')
        elif item.get('type') == 'image':
            parts.append('[image]')
    return '\n'.join(parts)
