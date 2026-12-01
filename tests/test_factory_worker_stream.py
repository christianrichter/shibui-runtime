"""Worker R16 and R17 at the parser: the lines, the events, the init event's session ID; R19 and R20 at
stream.jsonl."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from shibui_runtime.factory.redact import Redactor
from shibui_runtime.factory.worker.stream import MAX_WARNINGS
from shibui_runtime.factory.worker.stream import OversizedLine
from shibui_runtime.factory.worker.stream import StreamLog
from shibui_runtime.factory.worker.stream import StreamParser
from shibui_runtime.factory.worker.stream import read_lines
from tests.factory_fakes import FIXTURES
from tests.factory_fakes import LONG_TOKEN
from tests.factory_fakes import NO_SECRETS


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


async def test_tool_use_is_sent_once_with_its_whole_input() -> None:
    """R16, D34."""
    collect = Collect()
    parser = StreamParser(collect, None, redactor=NO_SECRETS)
    block = {'type': 'tool_use', 'id': 'toolu_1', 'name': 'Write', 'input': {'content': 'ü' * 5000}}
    await parser.feed(assistant(block))
    await parser.feed(assistant(block))  # the same block again: not a second event
    assert collect.events == [('tool_use', {'name': 'Write', 'input_preview': '{"content": "' + 'ü' * 5000 + '"}'})]


# --- tool results (R16) ---


def user(*blocks: Any, parent: str | None = None) -> bytes:
    return line({'type': 'user', 'message': {'role': 'user', 'content': list(blocks)}, 'parent_tool_use_id': parent})


def tool_result(tool_use_id: str, content: Any, **flags: Any) -> dict[str, Any]:
    return {'tool_use_id': tool_use_id, 'type': 'tool_result', 'content': content, **flags}


def tool_use(tool_use_id: str, name: str = 'Bash') -> dict[str, Any]:
    return {'type': 'tool_use', 'id': tool_use_id, 'name': name, 'input': {}}


async def test_a_tool_result_carries_its_error_flag() -> None:
    """R16."""
    collect = Collect()
    parser = StreamParser(collect, None, redactor=NO_SECRETS)
    await parser.feed(assistant(tool_use('toolu_1'), tool_use('toolu_2', 'Read')))
    await parser.feed(user(tool_result('toolu_1', 'exit 1', is_error=True), tool_result('toolu_2', 'text')))
    assert collect.events[2:] == [
        ('tool_result', {'name': 'Bash', 'is_error': True, 'preview': 'exit 1'}),
        ('tool_result', {'name': 'Read', 'is_error': False, 'preview': 'text'}),
    ]


@pytest.mark.parametrize(
    ('content', 'text'),
    [
        (
            [
                {'type': 'text', 'text': 'first'},
                'not a block',
                {'type': 'image', 'source': {'type': 'base64', 'data': 'iVBOR'}},
                {'type': 'tool_reference', 'name': 'x'},
                {'type': 'text', 'text': 'second\nline'},
            ],
            'first\n[image]\nsecond\nline',
        ),
        ('a string, as it is\n', 'a string, as it is\n'),
        ({'type': 'text', 'text': 'a dict'}, ''),
        (None, ''),
    ],
)
async def test_a_tool_results_text_from_its_content(content: Any, text: str) -> None:
    """R16."""
    collect = Collect()
    parser = StreamParser(collect, None, redactor=NO_SECRETS)
    await parser.feed(assistant(tool_use('toolu_1')))
    await parser.feed(user(tool_result('toolu_1', content)))
    assert collect.events[1] == ('tool_result', {'name': 'Bash', 'is_error': False, 'preview': text})


async def test_a_result_for_an_unknown_tool_use_is_named_question_mark() -> None:
    """R16: the tool use's line skipped as over 10 MB."""
    collect = Collect()
    parser = StreamParser(collect, None, redactor=NO_SECRETS)
    await parser.feed(OversizedLine(11 * 1024 * 1024))
    await parser.feed(user(tool_result('toolu_9', 'out')))
    assert collect.events == [('tool_result', {'name': '?', 'is_error': False, 'preview': 'out'})]


async def test_a_subagents_tool_result_is_published() -> None:
    """R16."""
    collect = Collect()
    parser = StreamParser(collect, None, redactor=NO_SECRETS)
    subagent_use = {'type': 'assistant', 'message': {'content': [tool_use('toolu_5', 'Grep')]}}
    await parser.feed(line({**subagent_use, 'parent_tool_use_id': 'toolu_1'}))
    await parser.feed(user(tool_result('toolu_5', 'match'), parent='toolu_1'))
    assert collect.events == [
        ('tool_use', {'name': 'Grep', 'input_preview': '{}'}),
        ('tool_result', {'name': 'Grep', 'is_error': False, 'preview': 'match'}),
    ]


async def test_the_structured_output_tools_result_is_not_published() -> None:
    """R16."""
    collect = Collect()
    parser = StreamParser(collect, None, redactor=NO_SECRETS)
    await parser.feed(assistant(tool_use('toolu_1', 'StructuredOutput')))
    await parser.feed(user(tool_result('toolu_1', 'Structured output provided successfully')))
    assert collect.events == []


async def test_a_user_message_without_tool_results_publishes_nothing() -> None:
    """R16."""
    collect = Collect()
    parser = StreamParser(collect, None, redactor=NO_SECRETS)
    await parser.feed(assistant(tool_use('toolu_1')))
    await parser.feed(line({'type': 'user', 'message': {'role': 'user', 'content': 'toolu_1 the prompt'}}))
    await parser.feed(line({'type': 'user', 'message': 'not a dict'}))
    await parser.feed(user({'type': 'text', 'text': 'more'}, 'not a block'))
    assert collect.events == [('tool_use', {'name': 'Bash', 'input_preview': '{}'})]


async def test_structured_output_is_a_result_delta_not_a_tool_use() -> None:
    collect = Collect()
    parser = StreamParser(collect, None, redactor=NO_SECRETS)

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
    parser = StreamParser(collect, None, redactor=NO_SECRETS)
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
    parser = StreamParser(Collect(), expected, redactor=NO_SECRETS)
    await parser.feed(line({'type': 'system', 'subtype': 'init', 'session_id': str(expected)}))
    assert (parser.state.init_session_id, parser.state.session_mismatch) == (expected, None)
    parser = StreamParser(Collect(), expected, redactor=NO_SECRETS)
    await parser.feed(line({'type': 'system', 'subtype': 'init', 'session_id': str(other)}))
    assert parser.state.session_mismatch is not None
    parser = StreamParser(Collect(), None, source_session_id=other, redactor=NO_SECRETS)
    await parser.feed(line({'type': 'system', 'subtype': 'init', 'session_id': str(expected)}))
    assert (parser.state.init_session_id, parser.state.session_mismatch) == (expected, None)
    await parser.feed(line({'type': 'system', 'subtype': 'init', 'session_id': str(other)}))  # only the first counts
    assert parser.state.init_session_id == expected
    parser = StreamParser(Collect(), None, redactor=NO_SECRETS)
    await parser.feed(line({'type': 'system', 'subtype': 'init', 'session_id': 'not-a-uuid'}))
    assert parser.state.session_mismatch is not None


@pytest.mark.parametrize('bad', [b'not json', b'[1, 2]', OversizedLine(11 * 1024 * 1024)])
async def test_skipped_lines_are_warnings(bad: bytes | OversizedLine) -> None:
    parser = StreamParser(Collect(), None, redactor=NO_SECRETS)
    await parser.feed(bad)
    assert len(parser.state.warnings) == 1


async def test_warnings_are_capped() -> None:
    parser = StreamParser(Collect(), None, redactor=NO_SECRETS)
    for _ in range(MAX_WARNINGS + 5):
        await parser.feed(b'nope')
    assert len(parser.state.warnings) == MAX_WARNINGS + 1
    assert parser.state.warnings[-1].startswith('more stdout lines skipped')


async def test_the_last_result_counts() -> None:
    parser = StreamParser(Collect(), None, redactor=NO_SECRETS)
    await parser.feed(line({'type': 'result', 'subtype': 'error_during_execution'}))
    await parser.feed(line({'type': 'result', 'subtype': 'success'}))
    assert parser.state.result == {'type': 'result', 'subtype': 'success'}
    assert parser.state.own_cost_usd is None  # R19: no result event carried `model_usage_since_last_result`


async def test_the_own_cost_of_one_result_event() -> None:
    """R19: a real result event (a deployment, Haiku, Claude Code 2.1.316): its one model's `costUSD` since the last
    one."""
    parser = StreamParser(Collect(), None, redactor=NO_SECRETS)
    await parser.feed((FIXTURES / 'result_own_cost.json').read_bytes().strip())
    assert parser.state.own_cost_usd == pytest.approx(0.00369487)


async def test_the_own_cost_sums_every_result_event() -> None:
    """R19 (orchestrator D30): a real run with two result events, the second after a background command: the costs
    since the last event, added, not the second event's cumulative `modelUsage` added to the first's."""
    parser = StreamParser(Collect(), None, redactor=NO_SECRETS)
    for event in (FIXTURES / 'result_own_cost_two_events.jsonl').read_bytes().splitlines():
        await parser.feed(event)
    assert parser.state.own_cost_usd == pytest.approx(0.0005466199999999999 + 0.0005853200000000001)
    assert parser.state.own_cost_usd == pytest.approx(parser.state.result['total_cost_usd'])  # type: ignore[index]


async def test_the_own_cost_counts_each_model() -> None:
    """R19: every model of an event, and a value that isn't a cost left out."""
    parser = StreamParser(Collect(), None, redactor=NO_SECRETS)
    usage = {'a': {'costUSD': 0.5}, 'b': {'costUSD': 0.25}, 'c': {'costUSD': 'x'}, 'd': {}}
    await parser.feed(line({'type': 'result', 'model_usage_since_last_result': usage}))
    await parser.feed(line({'type': 'result', 'subtype': 'success'}))
    assert parser.state.own_cost_usd == pytest.approx(0.75)


async def test_a_skipped_line_is_redacted_before_it_is_cut() -> None:
    """R19: the warning keeps the first 200 characters, which end inside the token."""
    token = LONG_TOKEN
    parser = StreamParser(Collect(), uuid4(), redactor=Redactor((token,)))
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
    log = StreamLog(Redactor((SECRET, 'another-token')))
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
    log = StreamLog(Redactor((SECRET,)), keep=len(middle) + len(last) + 2)
    for line in (first, middle, last):
        log.add(line)
    out = written(log, tmp_path)
    assert len(out) == 2
    assert block_text(out, 1) == ' end'


def test_a_block_keeps_one_character_less_than_the_longest_token(tmp_path: Path) -> None:
    """The longest token's first and last characters come alone, around a piece of all the others: the pieces kept
    before the last one must hold one character less than the longest token, whatever the shorter tokens are."""
    log = StreamLog(Redactor(('another-token', SECRET)))
    for line in (delta(1, 'x g'), delta(1, SECRET[1:-1]), delta(1, SECRET[-1] + ' y')):
        log.add(line)
    assert block_text(written(log, tmp_path), 1) == 'x *** y'


def test_a_new_block_starts_a_new_text(tmp_path: Path) -> None:
    """A token's start at the end of one block and its rest at the start of the next aren't a token."""
    log = StreamLog(Redactor((SECRET,)))
    lines = [delta(1, 'x ghp_abcdefghij'), block_start(1), delta(1, '0123456789 y')]
    for line in lines:
        log.add(line)
    assert written(log, tmp_path) == lines
