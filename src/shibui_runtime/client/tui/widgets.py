"""Custom Textual input widgets for the TUI."""

from __future__ import annotations

from typing import TYPE_CHECKING
from typing import Any

from textual import events as textual_events
from textual.suggester import Suggester
from textual.widgets import Input

from shibui_runtime.client.tui.format import COMMANDS
from shibui_runtime.common.constants import REPOS

if TYPE_CHECKING:
    from shibui_runtime.client.tui.app import PipelineTUI


class TuiSuggester(Suggester):
    """Suggest /commands and #repos."""

    def __init__(self, app_ref: PipelineTUI) -> None:
        super().__init__(use_cache=False)
        self.app_ref = app_ref

    async def get_suggestion(self, value: str) -> str | None:
        if not value:
            return None
        if value.startswith('/'):
            for cmd in COMMANDS:
                if cmd.startswith(value) and cmd != value:
                    return cmd
            return None
        if value.startswith('#'):
            partial = value[1:]
            for r in REPOS:
                if r.startswith(partial) and r != partial:
                    return f'#{r} '
            return None
        return None


class HistoryInput(Input):
    """Input widget with Up/Down command history."""

    def __init__(self, history: list[str], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.history = history
        self.history_index = len(history)

    async def _on_key(self, event: textual_events.Key) -> None:
        if event.key == 'ctrl+@' and self._suggestion:
            self.value = self._suggestion
            self.cursor_position = len(self.value)
            event.stop()
            return
        if event.key == 'up' and self.history:
            self.history_index = max(0, self.history_index - 1)
            self.value = self.history[self.history_index]
            self.cursor_position = len(self.value)
            event.stop()
            return
        if event.key == 'down':
            self.history_index = min(len(self.history), self.history_index + 1)
            self.value = self.history[self.history_index] if self.history_index < len(self.history) else ''
            self.cursor_position = len(self.value)
            event.stop()
            return
        await super()._on_key(event)
