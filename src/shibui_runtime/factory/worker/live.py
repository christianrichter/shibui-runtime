"""The live lines (M11, worker R42, D52): one line of the worker's log per block of the run, which the parser (R16) hands
over whole. Each text of a block is redacted with R19's secrets, then a tool's input and result are cut (D34), then the
control characters and the line and paragraph separators are escaped, so each line is one physical line. A line is
written as its block is read, in the task that reads Claude Code's stdout, not queued: the worker's own lines after the
run come after every live line (D53)."""

from __future__ import annotations

import logging

from shibui_runtime.factory.redact import Redactor

log = logging.getLogger(__name__)

PREVIEW_CHARS = 2000  # R42, D34: a tool's input and result, cut after the redaction; text and thinking stay whole
# R42: each control character, and U+2028 and U+2029, as Python's repr writes that one character (`\t`, `\x1b`)
ESCAPES = {cp: repr(chr(cp))[1:-1] for cp in (*range(0x20), *range(0x7F, 0xA0), 0x2028, 0x2029)}


class LiveLog:
    """R42's lines, each one redacted with the worker's `redactor` (R19, D34) and written at INFO."""

    def __init__(self, redactor: Redactor) -> None:
        self.redactor = redactor

    def text(self, kind: str, text: str) -> None:
        """An `assistant` event's `text` or `thinking` block: `[<kind>] <text>`, never cut."""
        self._write(f'[{kind}] {self.redactor.text(text)}')

    def tool_use(self, name: str, input_json: str) -> None:
        """`[tool_use] <name> <input as JSON>`, the input cut after its redaction."""
        self._write(f'[tool_use] {self.redactor.text(name)} {self.redactor.text(input_json)[:PREVIEW_CHARS]}')

    def tool_result(self, name: str, is_error: bool, text: str) -> None:
        """`[tool_result] <name>: <text>`, or `<name> error: <text>`, the text cut after its redaction."""
        error = ' error' if is_error else ''
        self._write(f'[tool_result] {self.redactor.text(name)}{error}: {self.redactor.text(text)[:PREVIEW_CHARS]}')

    def _write(self, line: str) -> None:
        log.info('%s', line.translate(ESCAPES))
