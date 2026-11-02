"""The TUI's input widget (clients R5, R8), ported as is from the old TUI (945bbc7)."""

from __future__ import annotations

from typing import Any
from typing import ClassVar

from textual.binding import Binding
from textual.binding import BindingType
from textual.message import Message
from textual.widgets import TextArea


class HistoryTextArea(TextArea):
    """Multi-line text area with Ctrl+Enter submit and Ctrl+Up/Down history.

    Enter inserts a newline (default TextArea behavior). Ctrl+Enter (aka
    ctrl+j in most terminals) submits, clears the buffer, and posts a
    :class:`Submitted` message. Soft wrap is on so long lines wrap at the
    widget width instead of scrolling horizontally.
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding('ctrl+j', 'submit', 'Submit', show=False, priority=True),
        Binding('ctrl+enter', 'submit', 'Submit', show=False, priority=True),
        Binding('ctrl+up', 'history_prev', 'History prev', show=False, priority=True),
        Binding('ctrl+down', 'history_next', 'History next', show=False, priority=True),
    ]

    class Submitted(Message):
        """Posted when the user presses Ctrl+Enter."""

        def __init__(self, text_area: HistoryTextArea, value: str) -> None:
            super().__init__()
            self.text_area = text_area
            self.value = value

        @property
        def control(self) -> HistoryTextArea:
            return self.text_area

    def __init__(self, history: list[str], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.cmd_history = history
        self.cmd_history_index = len(history)

    def _cursor_to_end(self) -> None:
        self.move_cursor(self.document.end)

    def action_submit(self) -> None:
        value = self.text
        if not value.strip():
            return
        self.post_message(self.Submitted(self, value))
        self.text = ''
        self.cmd_history_index = len(self.cmd_history)

    def action_history_prev(self) -> None:
        if not self.cmd_history:
            return
        self.cmd_history_index = max(0, self.cmd_history_index - 1)
        self.text = self.cmd_history[self.cmd_history_index]
        self._cursor_to_end()

    def action_history_next(self) -> None:
        if not self.cmd_history:
            return
        self.cmd_history_index = min(len(self.cmd_history), self.cmd_history_index + 1)
        if self.cmd_history_index < len(self.cmd_history):
            self.text = self.cmd_history[self.cmd_history_index]
            self._cursor_to_end()
        else:
            self.text = ''
