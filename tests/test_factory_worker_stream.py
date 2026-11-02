"""Worker R16 and R17 at the parser: the lines, the events, the init event's session ID; R19 and R20 at
stream.jsonl."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from shibui_runtime.factory.worker.stream import MAX_WARNINGS
from shibui_runtime.factory.worker.stream import OversizedLine
from shibui_runtime.factory.worker.stream import StreamLog
from shibui_runtime.factory.worker.stream import StreamParser
from shibui_runtime.factory.worker.stream import read_lines
from tests.factory_fakes import LONG_TOKEN


def reader(data: bytes) -> asyncio.StreamReader:
    stream = asyncio.StreamReader()
    stream.feed_data(data)
    stream.feed_eof()
    return stream


async def lines_of(data: bytes, max_bytes: int) -> list[bytes | OversizedLine]:
    return [line async for line in read_lines(reader(data), max_bytes)]


async def test_lines_and_overlong_lines() -> None:
    assert await lines_of(b'a\nbb\n\nccc', 10) == [b'a', b'bb', b'', b'ccc']
    assert await lines_of(b'short\n' + b'x' * 25 + b'\nafter\n', 10) == [b'short', OversizedLine(25), b'after']
    assert await lines_of(b'y' * 11, 10) == [OversizedLine(11)]


async def test_an_overlong_line_across_many_chunks_is_one_line() -> None:
    data = b'{"a": 1}\n' + b'z' * (200 * 1024) + b'\n{"b": 2}\n'
    assert await lines_of(data, 1024) == [b'{"a": 1}', OversizedLine(200 * 1024), b'{"b": 2}']


class Collect:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    async def __call__(self, kind: str, fields: dict[str, Any]) -> None:
        self.events.append((kind, fields))


def line(event: dict[str, Any]) -> bytes:
    return json.dumps(event).encode()


def assistant(*blocks: dict[str, Any]) -> bytes:
    return line({'type': 'assistant', 'message': {'content': list(blocks)}, 'parent_tool_use_id': None})


async def test_tool_use_input_is_cut_at_2000_characters_and_sent_once() -> None:
    collect = Collect()
    parser = StreamParser(collect, None)
    block = {'type': 'tool_use', 'id': 'toolu_1', 'name': 'Write', 'input': {'content': 'ü' * 5000}}
    await parser.feed(assistant(block))
    await parser.feed(assistant(block))  # the same block again: not a second event
    assert len(collect.events) == 1
    kind, fields = collect.events[0]
    assert (kind, fields['name'], len(fields['input_preview'])) == ('tool_use', 'Write', 2000)
    assert fields['input_preview'].startswith('{"content": "üü')


async def test_structured_output_is_a_result_delta_not_a_tool_use() -> None:
    collect = Collect()
    parser = StreamParser(collect, None)

    def stream(inner: dict[str, Any], parent: str | None = None) -> bytes:
        return line({'type': 'stream_event', 'event': inner, 'parent_tool_use_id': parent})

    await parser.feed(stream({'type': 'message_start', 'message': {}}))
    await parser.feed(
        stream({'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'tool_use', 'name': 'Bash'}})
    )
    await parser.feed(
        stream(
            {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'input_json_delta', 'partial_json': '{"c'}}
        )
    )
    await parser.feed(
        stream(
            {
                'type': 'content_block_start',
                'index': 1,
                'content_block': {'type': 'tool_use', 'name': 'StructuredOutput'},
            }
        )
    )
    await parser.feed(
        stream({'type': 'content_block_delta', 'index': 1, 'delta': {'type': 'input_json_delta', 'partial_json': ''}})
    )
    await parser.feed(
        stream(
            {'type': 'content_block_delta', 'index': 1, 'delta': {'type': 'input_json_delta', 'partial_json': '{"v'}}
        )
    )
    # a subagent's block 1 is a different block
    await parser.feed(
        stream(
            {'type': 'content_block_delta', 'index': 1, 'delta': {'type': 'input_json_delta', 'partial_json': 'x'}},
            'toolu_9',
        )
    )
    await parser.feed(assistant({'type': 'tool_use', 'id': 't2', 'name': 'StructuredOutput', 'input': {'v': 1}}))
    assert collect.events == [('result_delta', {'partial_json': '{"v'})]


async def test_empty_deltas_are_not_published() -> None:
    collect = Collect()
    parser = StreamParser(collect, None)
    for delta in (
        {'type': 'thinking_delta', 'thinking': ''},
        {'type': 'text_delta', 'text': ''},
        {'type': 'signature_delta', 'signature': 'x'},
    ):
        await parser.feed(
            line({'type': 'stream_event', 'event': {'type': 'content_block_delta', 'index': 0, 'delta': delta}})
        )
    assert collect.events == []


async def test_init_session_checks() -> None:
    expected, other = uuid4(), uuid4()
    parser = StreamParser(Collect(), expected)
    await parser.feed(line({'type': 'system', 'subtype': 'init', 'session_id': str(expected)}))
    assert (parser.state.init_session_id, parser.state.session_mismatch) == (expected, None)
    parser = StreamParser(Collect(), expected)
    await parser.feed(line({'type': 'system', 'subtype': 'init', 'session_id': str(other)}))
    assert parser.state.session_mismatch is not None
    parser = StreamParser(Collect(), None, source_session_id=other)
    await parser.feed(line({'type': 'system', 'subtype': 'init', 'session_id': str(expected)}))
    assert (parser.state.init_session_id, parser.state.session_mismatch) == (expected, None)
    await parser.feed(line({'type': 'system', 'subtype': 'init', 'session_id': str(other)}))  # only the first counts
    assert parser.state.init_session_id == expected
    parser = StreamParser(Collect(), None)
    await parser.feed(line({'type': 'system', 'subtype': 'init', 'session_id': 'not-a-uuid'}))
    assert parser.state.session_mismatch is not None


@pytest.mark.parametrize('bad', [b'not json', b'[1, 2]', OversizedLine(11 * 1024 * 1024)])
async def test_skipped_lines_are_warnings(bad: bytes | OversizedLine) -> None:
    parser = StreamParser(Collect(), None)
    await parser.feed(bad)
    assert parser.state.skipped_lines == 1
    assert len(parser.state.warnings) == 1


async def test_warnings_are_capped() -> None:
    parser = StreamParser(Collect(), None)
    for _ in range(MAX_WARNINGS + 5):
        await parser.feed(b'nope')
    assert parser.state.skipped_lines == MAX_WARNINGS + 5
    assert len(parser.state.warnings) == MAX_WARNINGS + 1
    assert parser.state.warnings[-1].startswith('more stdout lines skipped')


async def test_the_last_result_counts() -> None:
    parser = StreamParser(Collect(), None)
    await parser.feed(line({'type': 'result', 'subtype': 'error_during_execution'}))
    await parser.feed(line({'type': 'result', 'subtype': 'success'}))
    assert parser.state.result == {'type': 'result', 'subtype': 'success'}


async def test_a_skipped_line_is_redacted_before_it_is_cut() -> None:
    """R19: the warning keeps the first 200 characters, which end inside the token."""
    token = LONG_TOKEN
    parser = StreamParser(Collect(), uuid4(), secrets=(token,))
    await parser.feed(b'z' * 185 + token.encode())
    assert parser.state.warnings == [f'stdout line 1 skipped, not JSON: {"z" * 185}***']


# --- stream.jsonl: a token in a content block's deltas (R19, R20) ---

SECRET = 'ghp_abcdefghij0123456789'  # noqa: S105 (a fake)
DELTA_FIELDS = {'text_delta': 'text', 'thinking_delta': 'thinking', 'input_json_delta': 'partial_json'}


def stream_event(inner: dict[str, Any], parent: str | None = None) -> bytes:
    event = {'type': 'stream_event', 'event': inner, 'session_id': 's', 'parent_tool_use_id': parent}
    return json.dumps(event, separators=(',', ':')).encode()


def delta(index: int, text: str, kind: str = 'text_delta', parent: str | None = None) -> bytes:
    inner = {'type': 'content_block_delta', 'index': index, 'delta': {'type': kind, DELTA_FIELDS[kind]: text}}
    return stream_event(inner, parent)


def block_start(index: int) -> bytes:
    return stream_event({'type': 'content_block_start', 'index': index, 'content_block': {'type': 'text', 'text': ''}})


def written(log: StreamLog, tmp_path: Path) -> list[bytes]:
    path = tmp_path / 'stream.jsonl'
    log.write(path)
    lines = path.read_bytes().splitlines()
    assert log.size == sum(len(line) + 1 for line in lines)
    return lines


def block_text(lines: list[bytes], index: int, parent: str | None = None) -> str:
    """The joined delta text of one block, as a reader of stream.jsonl would rebuild it."""
    text = ''
    for line in lines:
        event = json.loads(line)
        inner = event['event']
        if inner['type'] == 'content_block_delta' and (inner['index'], event['parent_tool_use_id']) == (index, parent):
            text += inner['delta'][DELTA_FIELDS[inner['delta']['type']]]
    return text


@pytest.mark.parametrize('kind', list(DELTA_FIELDS))
def test_a_token_in_pieces_over_a_blocks_deltas_is_redacted(tmp_path: Path, kind: str) -> None:
    """The model writes a token, streamed in three pieces; the other blocks' deltas and lines stay as read."""
    log = StreamLog((SECRET, 'another-token'))
    lines = [
        block_start(1),
        delta(1, 'git clone https://x-access-token:ghp_abc', kind),
        delta(1, 'defghij0123', kind, parent='toolu_1'),  # a subagent's block with the same index, in between
        delta(0, 'ghp_abc'),  # another block, in between
        delta(1, 'defghij0123', kind),
        delta(1, '456789@github.com/x and on', kind),
    ]
    for line in lines:
        log.add(line)
    out = written(log, tmp_path)
    assert block_text(out, 1) == 'git clone https://x-access-token:***@github.com/x and on'
    pieces = [json.loads(line)['event']['delta'][DELTA_FIELDS[kind]] for line in out[4:6]]
    assert pieces == ['', '@github.com/x and on']
    assert (out[0], out[2], out[3]) == (lines[0], lines[2], lines[3])
    assert [i for i, line in enumerate(out) if b'defghij' in line or b'456789' in line] == [2]


def test_the_cut_keeps_no_rest_of_a_token_whose_start_it_dropped(tmp_path: Path) -> None:
    """The first piece's line is cut before the last piece arrives: the pieces still kept are emptied."""
    first, middle, last = delta(1, 'a long first piece, ghp_abcdefg'), delta(1, 'hij012345'), delta(1, '6789 end')
    log = StreamLog((SECRET,), keep=len(middle) + len(last) + 2)
    for line in (first, middle, last):
        log.add(line)
    out = written(log, tmp_path)
    assert len(out) == 2
    assert block_text(out, 1) == ' end'


def test_a_block_keeps_one_character_less_than_the_longest_token(tmp_path: Path) -> None:
    """The longest token's first and last characters come alone, around a piece of all the others: the pieces kept
    before the last one must hold one character less than the longest token, whatever the shorter tokens are."""
    log = StreamLog(('another-token', SECRET))
    for line in (delta(1, 'x g'), delta(1, SECRET[1:-1]), delta(1, SECRET[-1] + ' y')):
        log.add(line)
    assert block_text(written(log, tmp_path), 1) == 'x *** y'


def test_a_new_block_starts_a_new_text(tmp_path: Path) -> None:
    """A token's start at the end of one block and its rest at the start of the next aren't a token."""
    log = StreamLog((SECRET,))
    lines = [delta(1, 'x ghp_abcdefghij'), block_start(1), delta(1, '0123456789 y')]
    for line in lines:
        log.add(line)
    assert written(log, tmp_path) == lines
