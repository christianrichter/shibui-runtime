"""Worker R16 and R17 at the parser: the lines, the events, the init event's session ID."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from uuid import uuid4

import pytest

from shibui_runtime.factory.worker.stream import MAX_WARNINGS
from shibui_runtime.factory.worker.stream import OversizedLine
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
