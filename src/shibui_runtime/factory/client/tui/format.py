"""The TUI's display helpers (clients R8), ported from the old TUI's `format.py` (945bbc7) without its workflows and
stages: the state icons, a task's age, a result's top-level fields, a text as Markdown (D13), and the panes' writers.
Each writer takes a duck-typed log (only `.write()` is called), so they are tested without Textual's widget tree."""

from __future__ import annotations

import json
import re
import textwrap
from datetime import UTC
from datetime import datetime
from typing import Any

from rich.markdown import Markdown
from rich.rule import Rule
from rich.text import Text

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.client.follow import short
from shibui_runtime.factory.client.follow import show_entries
from shibui_runtime.factory.client.follow import state_lines
from shibui_runtime.factory.client.follow import tool_result_line

# One per task state (contracts' TaskState); `waiting` takes the old `awaiting` icon.
STATUS_ICONS = {
    'running': '>>>',
    'waiting': '<--',
    'done': ' OK',
    'failed': ' XX',
    'cancelled': ' --',
}
SHORT_FIELD = 100  # a one-line string field up to this length is written after its name, a longer one as Markdown
DELTA_STYLES = {'thinking': 'dim', 'text': '', 'result_delta': 'cyan'}


def icon(state: str) -> str:
    return STATUS_ICONS.get(state, '  ?')


def age_str(created_at: str | datetime | None) -> str:
    """A task's age (clients R5): `just now`, then minutes (adapted: the factory's tasks last minutes), hours, days.
    A timestamp without a zone is taken as UTC."""
    if not created_at:
        return 'unknown'
    try:
        created = created_at if isinstance(created_at, datetime) else datetime.fromisoformat(created_at)
        if created.tzinfo is None:
            created = created.replace(tzinfo=UTC)
        seconds = (datetime.now(UTC) - created).total_seconds()
    except (ValueError, TypeError):
        return 'unknown'
    if seconds < 60:
        return 'just now'
    if seconds < 3600:
        return f'{int(seconds // 60)}m ago'
    if seconds < 86400:
        return f'{int(seconds // 3600)}h ago'
    return f'{int(seconds // 86400)}d ago'


def cost_str(cost: float | None) -> str:
    return f'${cost:.4f}' if cost is not None else '-'


def one_line(text: str | None, width: int = 80) -> str:
    """A question in the table: on one line, cut at `width`."""
    if not text:
        return ''
    flat = ' '.join(text.split())
    return flat if len(flat) <= width else flat[: width - 3] + '...'


def markdown(text: str) -> Markdown:
    """A message's or a result field's text as Markdown (clients R5, D13). The lines of fenced and indented code blocks,
    as the parser Rich renders with finds them (in a blockquote or a list item too; a fence never closed runs to the
    end), are kept as they are. Every other line has `<` escaped as `\\<` outside its code spans, since Rich drops
    inline HTML, so `<name>` keeps its brackets (a `<` the author escaped stays as it is); and a line followed by a
    non-blank line ends with two spaces, a hard break, so plain lines stay lines. A backslash that ends such a line
    (a shell command's continuation) gets three, so it shows: on its own it would be CommonMark's hard break and
    vanish, and an escape (`\\\\`) would show as two backslashes in a code span that goes on to the next line."""
    lines = text.splitlines()
    escaped = [_escape_angles(line) for line in lines]
    # Parsed with `<` escaped, as Rich parses what this returns: an HTML block (a line that starts with `<div>`)
    # would otherwise hide a fence that follows it.
    code = _code_lines('\n'.join(escaped))
    out: list[str] = []
    for i, line in enumerate(lines):
        if i in code:
            out.append(line)
            continue
        line = escaped[i]
        if line.strip() and i + 1 < len(lines) and lines[i + 1].strip():
            # A backslash that escapes nothing ends the line: a third space keeps it a literal backslash before the
            # break (an escape would show as a second backslash in a code span that goes on to the next line).
            line += '   ' if (len(line) - len(line.rstrip('\\'))) % 2 else '  '
        out.append(line)
    return Markdown('\n'.join(out))


def _code_lines(text: str) -> set[int]:
    """The lines of `text`'s fenced and indented code blocks, as Rich's Markdown parses it (markdown-it's `fence` and
    `code_block` tokens, each with its lines' range)."""
    return {
        i
        for token in Markdown(text).parsed
        if token.type in ('fence', 'code_block') and token.map
        for i in range(token.map[0], token.map[1])
    }


def _escape_angles(line: str) -> str:
    """Each `<` as `\\<`, but in the line's code spans and where a backslash escapes it already, read from the left as
    CommonMark reads a line: a backslash takes the next character with it (so an escaped backtick opens no code span),
    and a backtick run is a code span, kept as it is, when a run as long closes it in the line."""
    out: list[str] = []
    i = 0
    while i < len(line):
        char = line[i]
        if char == '\\':
            out.append(line[i : i + 2])  # an escape, kept as it is
            i += 2
        elif char == '`':
            run = len(line) - len(line[i:].lstrip('`')) - i
            close = re.compile(f'(?<!`){"`" * run}(?!`)').search(line, i + run)
            end = close.end() if close else i + run  # a run that nothing closes is plain backticks
            out.append(line[i:end])
            i = end
        else:
            out.append('\\<' if char == '<' else char)
            i += 1
    return ''.join(out)


def write_result(log: Any, result: Any) -> None:
    """clients R5: a result's top-level fields one by one: a short one-line string, a number, a boolean or null after
    its name; a longer string as Markdown, through `markdown` (the question playbook's `answer`, clients D5; the spec,
    D13); a list of plain values as bullets; anything else as indented JSON."""
    if not isinstance(result, dict):
        log.write(Text(json.dumps(result, indent=2)))
        return
    if not result:
        log.write(Text('(an empty result)', style='dim'))
        return
    for name, value in result.items():
        if isinstance(value, str) and '\n' not in value and len(value) <= SHORT_FIELD:
            log.write(Text.assemble((f'{name}: ', 'bold'), value))
        elif isinstance(value, str):
            log.write(Text(f'{name}:', style='bold'))
            log.write(markdown(value))
        elif isinstance(value, list) and value and not any(isinstance(v, dict | list) for v in value):
            log.write(Text(f'{name}:', style='bold'))
            for item in value:
                log.write(Text(f'  - {item if isinstance(item, str) else json.dumps(item)}'))
        elif isinstance(value, dict | list) and value:
            log.write(Text(f'{name}:', style='bold'))
            log.write(Text(textwrap.indent(json.dumps(value, indent=2), '  ')))
        else:
            log.write(Text.assemble((f'{name}: ', 'bold'), json.dumps(value)))


def write_detail(log: Any, task: dict[str, Any]) -> None:
    """The detail pane (clients R5, D13): the timeline as `srt show` gives it (follow.show_entries), but without the
    spec under the header, which a job's result shows: the header's lines (the first bold), the job and decision lines
    as `srt show` prints them, and each message after a dim, full-width rule, its header line, then its text as
    Markdown (`markdown`; none for a message without text). Then each job's result after a rule: its `result of job`
    line and its fields one by one (write_result), in place of `srt show`'s indented JSON."""
    jobs = task.get('jobs') or []
    for entry in show_entries({**task, 'jobs': [{**job, 'result': None} for job in jobs]}):
        if entry.kind == 'spec':
            continue
        if entry.kind == 'message':
            _rule(log)
            log.write(Text(entry.header))
            if entry.text.strip():
                log.write(markdown(entry.text))
            continue
        for i, line in enumerate(entry.lines):
            log.write(Text(line, style='bold' if entry.kind == 'header' and i == 0 else ''))
    for job in jobs:
        if job.get('result') is not None:
            _rule(log)
            log.write(Text(f'result of job {short(job["id"])} attempt {job["attempt"]}:', style='bold underline'))
            write_result(log, job['result'])


def _rule(log: Any) -> None:
    """D13: a dim rule without a title; `expand`, as RichLog measures a Rule 1 column wide and would draw it at its
    `min_width` (78), not across the pane. RichLog renders it once, at the pane's width when the detail is written and
    no narrower than that `min_width`, as it renders every line."""
    log.write(Rule(style='dim'), expand=True)


def queues_str(queues: dict[str, Any]) -> str:
    """The footer (clients R5): GET /queues (api R14) on one line."""
    parts = []
    for queue in queues.get('queues', []):
        name = str(queue['name']).removeprefix('factory.')
        if not queue.get('exists', True):
            parts.append(f'{name} missing')
            continue
        consumers = queue['consumers']
        parts.append(
            f'{name} {queue["messages_ready"]} ready, {queue["messages_unacknowledged"]} unacked, '
            f'{consumers} consumer{"" if consumers == 1 else "s"}'
        )
    return ' | '.join(parts)


class StreamWriter:
    """The stream pane (clients R6), as `srt follow` prints a stream (follow.Printer): a `state` as its summary, the
    deltas inline, every other event on its own line. A log takes whole lines, so a run of deltas is held until its
    line ends: at a newline, at `width` characters (cut at a space), or at the next event of another kind."""

    def __init__(self, log: Any, width: int = 160) -> None:
        self.log = log
        self.width = width
        self._kind: str | None = None  # the kind of delta being written inline
        self._pending = ''

    def line(self, text: str | Text) -> None:
        self.flush()
        self.log.write(text if isinstance(text, Text) else Text(text))

    def flush(self) -> None:
        if self._kind is not None and self._pending:
            self._write(self._pending)
        self._kind = None
        self._pending = ''

    def delta(self, kind: str, text: str) -> None:
        if kind != self._kind:
            self.flush()
            self._kind = kind
            self._pending = f'[{kind}] '
        self._pending += text
        while '\n' in self._pending:
            head, self._pending = self._pending.split('\n', 1)
            self._write(head)
        while len(self._pending) > self.width:
            cut = self._pending.rfind(' ', 0, self.width)
            if cut <= 0:
                cut = self.width
            self._write(self._pending[:cut])
            self._pending = self._pending[cut:].lstrip(' ')

    def _write(self, text: str) -> None:
        self.log.write(Text(text, style=DELTA_STYLES.get(self._kind or '', '')))

    def state(self, state: dict[str, Any]) -> None:
        for line in state_lines(state):
            self.line(Text(line, style='bold'))

    def event(self, event: Any) -> None:
        if isinstance(event, c.ThinkingDelta | c.TextDelta):
            self.delta(event.kind, event.text)
        elif isinstance(event, c.ResultDelta):
            self.delta(event.kind, event.partial_json)
        elif isinstance(event, c.ToolUse):
            self.line(Text(f'[tool_use #{event.seq}] {event.name} {event.input_preview[:300]}', style='magenta'))
        elif isinstance(event, c.ToolResult):
            self.line(Text(tool_result_line(event), style='red' if event.is_error else 'dim'))  # D16
        elif isinstance(event, c.JobStatus):
            self.line(
                Text(
                    f'[job_status #{event.seq}] job {short(event.job_id)} attempt {event.attempt}: {event.state}',
                    style='bold blue',
                )
            )
        elif isinstance(event, c.TaskStatus):
            text = f'[task_status #{event.seq}] {event.state}'
            if event.question:
                text += f': {event.question}'
            self.line(Text(text, style='bold green'))
        else:
            self.line(f'[{event.kind} #{event.seq}]')
