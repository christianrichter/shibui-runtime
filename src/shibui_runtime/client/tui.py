"""Textual TUI with split panes for agents, stream, output, and input."""

from __future__ import annotations

import os
import re
import time
from argparse import Namespace
from datetime import UTC
from datetime import datetime
from typing import ClassVar

import aio_pika
from rich.text import Text
from textual import events as textual_events
from textual.app import App
from textual.app import ComposeResult
from textual.suggester import Suggester
from textual.widgets import DataTable
from textual.widgets import Input
from textual.widgets import RichLog

from shibui_runtime.agent import Agent
from shibui_runtime.agent import load_state
from shibui_runtime.agent import save_state
from shibui_runtime.constants import DEFAULT_PASS
from shibui_runtime.constants import DEFAULT_USER
from shibui_runtime.constants import INPUT_QUEUE
from shibui_runtime.constants import OUTPUT_QUEUE
from shibui_runtime.constants import REPOS
from shibui_runtime.constants import STATE_FILE
from shibui_runtime.constants import TEXT_QUEUE
from shibui_runtime.constants import THINKING_QUEUE

HISTORY_FILE = os.path.expanduser('~/.claude_repl_history')
COMMANDS = ['/list', '/repos', '/new ', '/delete ', '/prune ']


def _age_str(created_at: str | None) -> str:
    """Format agent age as a human-readable string."""
    if not created_at:
        return 'unknown'
    try:
        created = datetime.fromisoformat(created_at)
        delta = datetime.now(UTC) - created
        days = delta.days
        if days == 0:
            hours = int(delta.total_seconds() // 3600)
            return f'{hours}h ago' if hours else 'just now'
        return f'{days}d ago'
    except (ValueError, TypeError):
        return 'unknown'


class ReplSuggester(Suggester):
    """Suggest @agents, #repos, and /commands."""

    def __init__(self, app_ref: ClaudeTUI) -> None:
        super().__init__(use_cache=False)
        self.app_ref = app_ref

    async def get_suggestion(self, value: str) -> str | None:
        if not value:
            return None
        # /commands
        if value.startswith('/'):
            for cmd in COMMANDS:
                if cmd.startswith(value) and cmd != value:
                    return cmd
            # /delete @agent completion
            m = re.match(r'^/delete\s+@?([\w-]*)$', value)
            if m:
                partial = m.group(1)
                for name in self.app_ref.agents_by_name:
                    if name.startswith(partial) and name != partial:
                        return f'/delete @{name}'
            return None
        # @agent
        if value.startswith('@'):
            partial = value[1:]
            for name in self.app_ref.agents_by_name:
                if name.startswith(partial) and name != partial:
                    return f'@{name} '
            return None
        # #repo
        if value.startswith('#'):
            partial = value[1:]
            for r in REPOS:
                if r.startswith(partial) and r != partial:
                    return f'#{r} '
            return None
        return None


class HistoryInput(Input):
    """Input widget with Up/Down command history."""

    def __init__(self, history: list[str], **kwargs: object) -> None:
        super().__init__(**kwargs)
        self.history = history
        self.history_index = len(history)

    def _on_key(self, event: textual_events.Key) -> None:
        # ctrl+space (terminal sends NUL = ctrl+@) accepts the completion suggestion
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
        super()._on_key(event)


class ClaudeTUI(App[None]):
    CSS = """
    #agents {
        height: auto;
        max-height: 8;
        border: solid $primary;
    }
    #stream {
        height: 1fr;
        border: solid $secondary;
    }
    #output {
        height: 2fr;
        border: solid $accent;
    }
    RichLog:focus {
        border: solid $success;
    }
    #prompt {
        dock: bottom;
    }
    """
    BINDINGS: ClassVar[list[tuple[str, str, str]]] = [
        ('ctrl+q', 'quit', 'Quit'),
        ('escape', 'focus_input', 'Focus input'),
    ]

    def __init__(self, host: str) -> None:
        super().__init__()
        self.host = host
        self.agents: dict[str, Agent] = {}
        self.agents_by_name: dict[str, Agent] = {}
        self.active_name: str | None = None
        self.amqp_conn: aio_pika.abc.AbstractRobustConnection | None = None
        self.channel: aio_pika.abc.AbstractChannel | None = None
        self.history: list[str] = []
        self.history_index = 0

    def compose(self) -> ComposeResult:
        yield DataTable(id='agents')
        yield RichLog(id='stream', markup=True)
        yield RichLog(id='output', markup=True)
        yield HistoryInput(self.history, id='prompt', placeholder='> ', suggester=ReplSuggester(self))

    async def on_mount(self) -> None:
        # Load agent state
        self.agents, self.agents_by_name = load_state(STATE_FILE)
        if self.agents_by_name:
            latest = max(self.agents_by_name.values(), key=lambda a: a.created_at or '')
            self.active_name = latest.name

        # Set up agents table
        table = self.query_one('#agents', DataTable)
        table.add_columns('', 'Agent', 'Repo', 'Status', 'Age')
        table.show_cursor = False
        table.can_focus = True
        self.refresh_agents_table()

        # Load history (extend in place -- HistoryInput holds a ref to this list)
        try:
            with open(HISTORY_FILE) as f:
                self.history.extend(line.rstrip('\n') for line in f if line.strip())
        except FileNotFoundError:
            pass
        inp = self.query_one('#prompt', HistoryInput)
        inp.history_index = len(self.history)

        # Connect to RabbitMQ
        self.amqp_conn = await aio_pika.connect_robust(f'amqp://{DEFAULT_USER}:{DEFAULT_PASS}@{self.host}/')
        self.channel = await self.amqp_conn.channel()
        await self.channel.declare_queue(INPUT_QUEUE, durable=True)
        output_q = await self.channel.declare_queue(OUTPUT_QUEUE, durable=True)
        text_q = await self.channel.declare_queue(TEXT_QUEUE, durable=True)
        thinking_q = await self.channel.declare_queue(THINKING_QUEUE, durable=True)

        # Start consumers (push-based, no polling)
        await thinking_q.consume(self._on_thinking_msg)
        await text_q.consume(self._on_text_msg)
        await output_q.consume(self._on_output_msg)

        # Welcome
        self.emit_output('Claude TUI (Ctrl+C to quit)')
        self.emit_output('Commands: /list, /repos, /new <msg>, /delete <name>, /prune [days]')
        if self.agents_by_name:
            n = len(self.agents_by_name)
            note = f' Active: @{self.active_name}.' if self.active_name else ''
            self.emit_output(f'Restored {n} agent(s).{note}')
        self.update_prompt()
        self.query_one('#prompt', Input).focus()

    def refresh_agents_table(self) -> None:
        table = self.query_one('#agents', DataTable)
        table.clear()
        for name in sorted(self.agents_by_name):
            a = self.agents_by_name[name]
            status = f'pending {a.pending}' if a.pending else 'idle'
            repo = a.repo or '-'
            age = _age_str(a.created_at)
            marker = '*' if name == self.active_name else ' '
            table.add_row(marker, name, repo, status, age)

    def update_prompt(self) -> None:
        inp = self.query_one('#prompt', Input)
        if self.active_name:
            inp.placeholder = f'[@{self.active_name}]> '
        else:
            inp.placeholder = '> '

    def emit_output(self, msg: str) -> None:
        self.query_one('#output', RichLog).write(msg)

    # -- Queue consumers --

    async def _on_thinking_msg(self, msg: aio_pika.IncomingMessage) -> None:
        async with msg.process():
            chunk = msg.body.decode(errors='replace')
            self.query_one('#stream', RichLog).write(Text(chunk, style='dim'))

    async def _on_text_msg(self, msg: aio_pika.IncomingMessage) -> None:
        async with msg.process():
            chunk = msg.body.decode(errors='replace')
            self.query_one('#stream', RichLog).write(chunk)

    async def _on_output_msg(self, msg: aio_pika.IncomingMessage) -> None:
        async with msg.process():
            cid = msg.correlation_id
            session = (msg.headers or {}).get('session_id')
            text = msg.body.decode(errors='replace')
            received_at = time.time()

            agent = self.agents.get(cid) if cid else None
            if agent:
                agent.messages += 1
                agent.pending = max(agent.pending - 1, 0)
                elapsed = (received_at - agent.sent_at) if agent.sent_at else None
                if session and agent.session_id != session:
                    agent.session_id = session
                    save_state(STATE_FILE, self.agents_by_name)
                tag = agent.name
                self.active_name = tag
            else:
                tag = cid or 'unknown'
                elapsed = None

            elapsed_str = f' ({elapsed:.1f}s)' if elapsed is not None else ''
            out = self.query_one('#output', RichLog)
            out.write(Text(f'\n\u2501\u2501\u2501 {tag} \u2501\u2501\u2501', style='bold'))
            out.write(text)
            if session:
                out.write(f'[session: {session}]')
            out.write(Text(f'\u2501\u2501\u2501 {tag}{elapsed_str} \u2501\u2501\u2501', style='bold'))

            self.refresh_agents_table()
            self.update_prompt()

    # -- Publishing --

    async def publish(self, body: str, correlation_id: str, headers: dict[str, str] | None = None) -> None:
        assert self.channel is not None
        await self.channel.default_exchange.publish(
            aio_pika.Message(
                body=body.encode(),
                correlation_id=correlation_id,
                headers=headers or {},
            ),
            routing_key=INPUT_QUEUE,
        )

    async def spawn_agent(self, repo: str | None = None, prompt: str = '') -> str:
        import coolname

        name = coolname.generate_slug(2)
        agent = Agent(name, repo=repo)
        agent.pending = 1
        agent.sent_at = time.time()
        self.agents[name] = agent
        self.agents_by_name[name] = agent
        self.active_name = name
        save_state(STATE_FILE, self.agents_by_name)
        headers = {'repo': repo} if repo else {}
        await self.publish(prompt, correlation_id=name, headers=headers)
        self.refresh_agents_table()
        self.update_prompt()
        return name

    # -- Command dispatch --

    async def dispatch(self, line: str) -> None:
        if not line:
            return

        if line == '/list':
            if not self.agents_by_name:
                self.emit_output('No agents yet')
            else:
                for name in sorted(self.agents_by_name):
                    a = self.agents_by_name[name]
                    status = f'pending {a.pending}' if a.pending else 'idle'
                    sess = a.session_id[:8] + '...' if a.session_id else 'new'
                    repo = a.repo or '-'
                    age = _age_str(a.created_at)
                    marker = '* ' if name == self.active_name else '  '
                    self.emit_output(
                        f'{marker}{name}: repo={repo}, {a.messages} responses, session {sess}, {status}, created {age}'
                    )
            return

        if line == '/repos':
            for r in REPOS:
                self.emit_output(f'  #{r}')
            return

        m = re.match(r'^/new\s+(.+)', line, re.DOTALL)
        if m:
            name = await self.spawn_agent(prompt=m.group(1))
            self.emit_output(f'[{name}] sent (new agent)')
            return

        m = re.match(r'^/delete\s+@?([\w-]+)$', line)
        if m:
            target = m.group(1)
            if target not in self.agents_by_name:
                self.emit_output(f"No agent '{target}'. Use /list.")
            else:
                del self.agents_by_name[target]
                self.agents.pop(target, None)
                if self.active_name == target:
                    remaining = list(self.agents_by_name.values())
                    if remaining:
                        latest = max(remaining, key=lambda a: a.created_at or '')
                        self.active_name = latest.name
                    else:
                        self.active_name = None
                self.emit_output(f"Deleted '{target}'.")
                save_state(STATE_FILE, self.agents_by_name)
                self.refresh_agents_table()
                self.update_prompt()
            return

        if line.startswith('/prune'):
            parts = line.split()
            try:
                days = int(parts[1]) if len(parts) > 1 else 7
            except ValueError:
                self.emit_output('Usage: /prune [days]')
                return
            now = datetime.now(UTC)
            to_delete = []
            for name, a in self.agents_by_name.items():
                if a.pending:
                    continue
                try:
                    created = datetime.fromisoformat(a.created_at)
                except (ValueError, TypeError):
                    continue
                age_days = (now - created).total_seconds() / 86400
                if age_days >= days:
                    to_delete.append((name, age_days))
            if not to_delete:
                self.emit_output(f'No idle agents older than {days} day(s).')
            else:
                pruned = set()
                for name, age_days in to_delete:
                    self.emit_output(f'  Deleted {name} ({age_days:.1f}d old)')
                    del self.agents_by_name[name]
                    self.agents.pop(name, None)
                    pruned.add(name)
                if self.active_name in pruned:
                    remaining = list(self.agents_by_name.values())
                    if remaining:
                        latest = max(remaining, key=lambda a: a.created_at or '')
                        self.active_name = latest.name
                    else:
                        self.active_name = None
                save_state(STATE_FILE, self.agents_by_name)
                self.refresh_agents_table()
                self.update_prompt()
            return

        # @name message
        m = re.match(r'^@([\w-]+)\s+(.+)', line, re.DOTALL)
        if m:
            target, prompt = m.group(1), m.group(2)
            agent = self.agents_by_name.get(target)
            if not agent:
                self.emit_output(f"No agent '{target}'. Use /list.")
                return
            headers: dict[str, str] = {}
            if agent.session_id:
                headers['session_id'] = agent.session_id
            if agent.repo:
                headers['repo'] = agent.repo
            await self.publish(prompt, correlation_id=target, headers=headers)
            agent.pending += 1
            agent.sent_at = time.time()
            self.active_name = target
            self.emit_output(f'[@{target}] sent')
            self.refresh_agents_table()
            self.update_prompt()
            return

        # #repo message
        repo_match = re.match(r'^#([\w-]+)\s+(.+)', line, re.DOTALL)
        if repo_match and repo_match.group(1) in REPOS:
            repo, prompt = repo_match.group(1), repo_match.group(2)
            name = await self.spawn_agent(repo=repo, prompt=prompt)
            self.emit_output(f'[{name}] sent (repo: {repo})')
            return

        if line.startswith('/'):
            self.emit_output(f'Unknown command: {line}')
            return

        # Plain text -> active agent or new
        if self.active_name and self.active_name in self.agents_by_name:
            agent = self.agents_by_name[self.active_name]
            headers = {}
            if agent.session_id:
                headers['session_id'] = agent.session_id
            if agent.repo:
                headers['repo'] = agent.repo
            await self.publish(line, correlation_id=self.active_name, headers=headers)
            agent.pending += 1
            agent.sent_at = time.time()
            self.emit_output(f'[@{self.active_name}] sent')
            self.refresh_agents_table()
        else:
            name = await self.spawn_agent(prompt=line)
            self.emit_output(f'[{name}] sent (new agent)')

    # -- Input handling --

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        line = event.value.strip()
        event.input.value = ''
        if not line:
            return
        self.history.append(line)
        self.history_index = len(self.history)
        inp = self.query_one('#prompt', HistoryInput)
        inp.history_index = len(self.history)
        await self.dispatch(line)

    def action_focus_input(self) -> None:
        self.query_one('#prompt', Input).focus()

    # -- Cleanup --

    async def on_unmount(self) -> None:
        try:
            with open(HISTORY_FILE, 'w') as f:
                for line in self.history[-1000:]:
                    f.write(line + '\n')
        except OSError:
            pass
        if self.amqp_conn:
            await self.amqp_conn.close()


def tui(args: Namespace) -> None:
    """Launch the Textual TUI."""
    app = ClaudeTUI(host=args.host)
    app.run()
