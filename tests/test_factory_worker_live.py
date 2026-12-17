"""Worker A27 at the live log: R42's lines from the blocks the parser hands over (R16), each redacted, then cut (D34),
then escaped; A2's and A18's cases of the blocks."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any
from uuid import uuid4

from shibui_runtime.factory.redact import Redactor
from shibui_runtime.factory.worker.stream import OversizedLine
from shibui_runtime.factory.worker.stream import StreamParser
from tests.factory_fakes import LONG_TOKEN
from tests.factory_fakes import NO_SECRETS

Lines = Callable[[], list[str]]


def line(event: dict[str, Any]) -> bytes:
    return json.dumps(event).encode()


def assistant(*blocks: dict[str, Any], parent: str | None = None) -> bytes:
    return line({'type': 'assistant', 'message': {'content': list(blocks)}, 'parent_tool_use_id': parent})


def user(*blocks: Any, parent: str | None = None) -> bytes:
    return line({'type': 'user', 'message': {'role': 'user', 'content': list(blocks)}, 'parent_tool_use_id': parent})


def tool_use(tool_use_id: str | None, name: str = 'Bash', tool_input: Any = None) -> dict[str, Any]:
    block: dict[str, Any] = {'type': 'tool_use', 'name': name, 'input': {} if tool_input is None else tool_input}
    if tool_use_id is not None:
        block['id'] = tool_use_id
    return block


def tool_result(tool_use_id: str, content: Any, **flags: Any) -> dict[str, Any]:
    return {'tool_use_id': tool_use_id, 'type': 'tool_result', 'content': content, **flags}


def delta(inner: dict[str, Any]) -> bytes:
    event = {'type': 'content_block_delta', 'index': 0, 'delta': inner}
    return line({'type': 'stream_event', 'event': event, 'parent_tool_use_id': None})


async def fed(*lines: bytes | OversizedLine, redactor: Redactor = NO_SECRETS) -> None:
    parser = StreamParser(None, redactor=redactor)
    for item in lines:
        await parser.feed(item)


async def test_each_kind_of_block_gives_its_line(live_lines: Lines) -> None:
    """Worker A27: R42, R16; a tool use never seen (its line skipped as over 10 MB) named `?`."""
    await fed(
        assistant({'type': 'thinking', 'thinking': 'Let me look', 'signature': 'c2ln'}),
        assistant({'type': 'text', 'text': 'Hello'}),
        assistant({'type': 'text', 'text': ' '}),
        assistant(tool_use('toolu_1', 'Bash', {'command': 'ls'}), tool_use('toolu_2', 'Read', {'file_path': 'a'})),
        user(tool_result('toolu_1', 'a.txt'), tool_result('toolu_2', 'missing', is_error=True)),
        OversizedLine(11 * 1024 * 1024),
        user(tool_result('toolu_9', [{'type': 'text', 'text': 'out'}, {'type': 'image', 'source': {}}])),
    )
    assert live_lines() == [
        '[thinking] Let me look',
        '[text] Hello',
        '[text]  ',
        '[tool_use] Bash {"command": "ls"}',
        '[tool_use] Read {"file_path": "a"}',
        '[tool_result] Bash: a.txt',
        '[tool_result] Read error: missing',
        r'[tool_result] ?: out\n[image]',
    ]


async def test_a_tool_use_is_written_once_per_id(live_lines: Lines) -> None:
    """Worker A27: R42."""
    block = tool_use('toolu_1', 'Write', {'content': 'x'})
    await fed(assistant(block), assistant(block), assistant(tool_use(None, 'Glob')), assistant(tool_use(None, 'Glob')))
    assert live_lines() == ['[tool_use] Write {"content": "x"}', '[tool_use] Glob {}', '[tool_use] Glob {}']


async def test_no_line_for_what_r42_leaves_out(live_lines: Lines) -> None:
    """Worker A27: R42, R16."""
    await fed(
        line({'type': 'system', 'subtype': 'init', 'session_id': str(uuid4())}),
        delta({'type': 'text_delta', 'text': 'Hel'}),
        delta({'type': 'thinking_delta', 'thinking': 'hm'}),
        delta({'type': 'input_json_delta', 'partial_json': '{"c'}),
        assistant({'type': 'thinking', 'thinking': '', 'signature': 'c2ln'}),
        assistant({'type': 'text', 'text': ''}),
        assistant({'type': 'text', 'text': 5}, {'type': 'text'}),
        assistant({'type': 'redacted_thinking', 'data': 'c2Vj'}),
        assistant({'type': 'image', 'source': {'type': 'base64', 'data': 'iVBOR'}}),
        assistant(tool_use('toolu_1', 'StructuredOutput', {'code_word': 'heron'})),
        user(tool_result('toolu_1', 'Structured output provided successfully')),
        user({'type': 'text', 'text': 'more'}, 'not a block'),
        line({'type': 'user', 'message': {'role': 'user', 'content': 'the prompt'}}),
        line({'type': 'user', 'message': 'not a dict'}),
        line({'type': 'result', 'subtype': 'success', 'result': 'done'}),
        line({'type': 'rate_limit_event'}),
        assistant({'type': 'text', 'text': 'after'}),
    )
    assert live_lines() == ['[text] after']


async def test_a_subagents_blocks_are_written_as_the_main_threads(live_lines: Lines) -> None:
    """Worker A27: R42."""
    await fed(
        assistant(tool_use('toolu_5', 'Grep', {'pattern': 'x'}), parent='toolu_1'),
        user(tool_result('toolu_5', 'match'), parent='toolu_1'),
        assistant({'type': 'text', 'text': 'found it'}, parent='toolu_1'),
    )
    assert live_lines() == ['[tool_use] Grep {"pattern": "x"}', '[tool_result] Grep: match', '[text] found it']


SECRETS = ('gh-secret', LONG_TOKEN)


async def test_every_kind_is_redacted(live_lines: Lines) -> None:
    """Worker A27: D34, R19, R42."""
    await fed(
        assistant({'type': 'text', 'text': 'a gh-secret b'}),
        assistant({'type': 'thinking', 'thinking': f'{LONG_TOKEN}!'}),
        assistant(tool_use('toolu_1', 'mcp__gh-secret', {'command': f'echo {LONG_TOKEN}'})),
        user(tool_result('toolu_1', f'GITHUB_TOKEN=gh-secret\nX={LONG_TOKEN}')),
        redactor=Redactor(SECRETS),
    )
    assert live_lines() == [
        '[text] a *** b',
        '[thinking] ***!',
        '[tool_use] mcp__*** {"command": "echo ***"}',
        r'[tool_result] mcp__***: GITHUB_TOKEN=***\nX=***',
    ]


async def test_a_secret_across_the_cut_is_redacted_whole(live_lines: Lines) -> None:
    """Worker A27: D34, R42: the token starts at character 1,990, within its length of the cut, so a cut before the
    redaction would keep its first 10 characters."""
    tool_input = {'c': 'x' * 1983 + LONG_TOKEN + 'y' * 100}
    assert json.dumps(tool_input).index(LONG_TOKEN) == 1990
    await fed(
        assistant(tool_use('toolu_1', 'Write', tool_input)),
        user(tool_result('toolu_1', 'x' * 1990 + LONG_TOKEN + 'y' * 100)),
        redactor=Redactor((LONG_TOKEN,)),
    )
    use, result = live_lines()
    assert use == '[tool_use] Write {"c": "' + 'x' * 1983 + '***' + 'y' * 7
    assert result == '[tool_result] Write: ' + 'x' * 1990 + '***' + 'y' * 7
    assert LONG_TOKEN[:5] not in use + result


async def test_tool_previews_are_cut_at_2000_characters(live_lines: Lines) -> None:
    """Worker A27: R42."""
    tool_input = {'content': 'ü' * 5000}
    input_json = json.dumps(tool_input, ensure_ascii=False)
    await fed(
        assistant(tool_use('toolu_1', 'Write', tool_input)),
        user(tool_result('toolu_1', 'ü' * 5000, is_error=True)),
        assistant({'type': 'text', 'text': 't' * 5000}),
        assistant({'type': 'thinking', 'thinking': 'h' * 5000}),
    )
    assert input_json[:2000].startswith('{"content": "üü')
    assert live_lines() == [
        '[tool_use] Write ' + input_json[:2000],
        '[tool_result] Write error: ' + 'ü' * 2000,
        '[text] ' + 't' * 5000,
        '[thinking] ' + 'h' * 5000,
    ]


LS, PS = '\N{LINE SEPARATOR}', '\N{PARAGRAPH SEPARATOR}'
# their escapes, as text: a backslash, `u` and the code point
LS_ESCAPED, PS_ESCAPED = '\\' + 'u2028', '\\' + 'u2029'


async def test_control_characters_are_escaped(live_lines: Lines) -> None:
    """Worker A27: R42."""
    kept = 'é \\ \N{NO-BREAK SPACE} \N{ZERO WIDTH SPACE} "quoted"'
    await fed(
        assistant({'type': 'text', 'text': f'a\tb\nc\rd\x1b[31me\x85f{LS}g{PS}h\x9bi\x00j\x7fk\x9fl\x1fm{kept}'}),
        assistant(tool_use('toolu_1', 'odd\nname', {'s': f'{LS}\x85'})),
        user(tool_result('toolu_1', 'out\x1b[0m\n')),
    )
    lines = live_lines()
    assert lines == [
        r'[text] a\tb\nc\rd\x1b[31me\x85f' + LS_ESCAPED + 'g' + PS_ESCAPED + r'h\x9bi\x00j\x7fk\x9fl\x1fm' + kept,
        r'[tool_use] odd\nname {"s": "' + LS_ESCAPED + r'\x85"}',
        r'[tool_result] odd\nname: out\x1b[0m\n',
    ]
    assert all(each.splitlines() == [each] for each in lines)
