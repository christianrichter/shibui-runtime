"""Interactive multiplexed REPL with agent management."""

from __future__ import annotations

import os
import re
import threading
import time
from argparse import Namespace
from datetime import UTC
from datetime import datetime

import coolname
import pika
from prompt_toolkit import PromptSession
from prompt_toolkit.completion import Completer
from prompt_toolkit.completion import Completion
from prompt_toolkit.history import FileHistory
from prompt_toolkit.patch_stdout import patch_stdout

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


def ensure_channel(host: str, state: dict[str, object]) -> pika.channel.Channel:
    """Get or create a pika channel, reconnecting if needed."""
    if state.get('ch') is not None:
        try:
            state['ch'].connection.process_data_events(time_limit=0)  # type: ignore[union-attr]
            return state['ch']  # type: ignore[return-value]
        except Exception:  # noqa: S110
            pass
    conn = pika.BlockingConnection(
        pika.ConnectionParameters(host, heartbeat=600, credentials=pika.PlainCredentials(DEFAULT_USER, DEFAULT_PASS))
    )
    ch = conn.channel()
    ch.queue_declare(queue=INPUT_QUEUE, durable=True)
    ch.queue_declare(queue=OUTPUT_QUEUE, durable=True)
    ch.queue_declare(queue=TEXT_QUEUE, durable=True)
    ch.queue_declare(queue=THINKING_QUEUE, durable=True)
    state['ch'] = ch
    return ch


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


def _spawn_agent(
    host: str,
    pub: dict[str, object],
    agents: dict[str, Agent],
    agents_by_name: dict[str, Agent],
    active: dict[str, str | None],
    lock: threading.Lock,
    repo: str | None = None,
    prompt: str = '',
) -> str:
    """Create a new agent and send its first prompt."""
    name = coolname.generate_slug(2)
    agent = Agent(name, repo=repo)
    agent.pending = 1
    with lock:
        agents[name] = agent
        agents_by_name[name] = agent
        active['name'] = name
        agent.sent_at = time.time()
        save_state(STATE_FILE, agents_by_name)
    headers = {'repo': repo} if repo else {}
    ensure_channel(host, pub).basic_publish(
        exchange='',
        routing_key=INPUT_QUEUE,
        body=prompt,
        properties=pika.BasicProperties(
            correlation_id=name,
            headers=headers,
        ),
    )
    return name


class ReplCompleter(Completer):
    """Tab-completion for @agents, #repos, and /commands."""

    def __init__(self, agents_by_name: dict[str, Agent], lock: threading.Lock) -> None:
        self.agents_by_name = agents_by_name
        self.lock = lock

    def get_completions(self, document, complete_event):  # type: ignore[no-untyped-def]  # noqa: ANN001, ANN201
        text = document.text_before_cursor

        m = re.match(r'^/delete\s+@?([\w-]*)$', text)
        if m:
            partial = m.group(1)
            with self.lock:
                for name in self.agents_by_name:
                    if name.startswith(partial):
                        yield Completion(name, start_position=-len(partial))
            return

        m = re.match(r'^@([\w-]*)$', text)
        if m:
            partial = m.group(1)
            with self.lock:
                for name in self.agents_by_name:
                    if name.startswith(partial):
                        yield Completion(name, start_position=-len(partial))
            return

        m = re.match(r'^#(\w*)$', text)
        if m:
            partial = m.group(1)
            for r in REPOS:
                if r.startswith(partial):
                    yield Completion(r, start_position=-len(partial))
            return

        for cmd in ['/list', '/repos', '/new', '/delete', '/prune']:
            if cmd.startswith(text):
                yield Completion(cmd, start_position=-len(text))


def response_consumer(
    host: str,
    agents: dict[str, Agent],
    agents_by_name: dict[str, Agent],
    lock: threading.Lock,
    stop: threading.Event,
    state_file: str,
    active: dict[str, str | None],
) -> None:
    """Background thread: consume claude.output and print responses."""
    conn = pika.BlockingConnection(
        pika.ConnectionParameters(host, credentials=pika.PlainCredentials(DEFAULT_USER, DEFAULT_PASS))
    )
    ch = conn.channel()
    ch.queue_declare(queue=OUTPUT_QUEUE, durable=True)

    while not stop.is_set():
        _method, props, body = ch.basic_get(queue=OUTPUT_QUEUE, auto_ack=True)
        if body is None:
            for _ in range(10):
                if stop.is_set():
                    break
                time.sleep(0.1)
            continue

        cid = props.correlation_id
        session = (props.headers or {}).get('session_id')
        text = body.decode(errors='replace')
        received_at = time.time()

        with lock:
            agent = agents.get(cid) if cid else None
            if agent:
                agent.messages += 1
                agent.pending = max(agent.pending - 1, 0)
                elapsed = (received_at - agent.sent_at) if agent.sent_at is not None else None
                session_changed = False
                if session and agent.session_id != session:
                    agent.session_id = session
                    session_changed = True
                tag = agent.name
                active['name'] = tag
                if session_changed:
                    save_state(state_file, agents_by_name)
            else:
                tag = cid or 'unknown'
                elapsed = None

        elapsed_str = f' ({elapsed:.1f}s)' if elapsed is not None else ''
        print(f'\n\u2501\u2501\u2501 {tag} \u2501\u2501\u2501')
        print(text)
        if session:
            print(f'[session: {session}]')
        print(f'\u2501\u2501\u2501 {tag}{elapsed_str} \u2501\u2501\u2501')

    conn.close()


def dispatch_command(
    line: str,
    host: str,
    pub: dict[str, object],
    agents: dict[str, Agent],
    agents_by_name: dict[str, Agent],
    active: dict[str, str | None],
    lock: threading.Lock,
    emit: object,
) -> None:
    """Process a REPL command. emit(msg) prints output."""
    if not line:
        return

    # /list
    if line == '/list':
        with lock:
            if not agents_by_name:
                emit('No agents yet')  # type: ignore[operator]
            else:
                for name in sorted(agents_by_name):
                    a = agents_by_name[name]
                    status = f'pending {a.pending}' if a.pending else 'idle'
                    sess = a.session_id[:8] + '...' if a.session_id else 'new'
                    repo = a.repo or '-'
                    age = _age_str(a.created_at)
                    marker = '* ' if name == active.get('name') else '  '
                    emit(
                        f'{marker}{name}: repo={repo}, {a.messages} responses, session {sess}, {status}, created {age}'
                    )  # type: ignore[operator]
        return

    # /repos
    if line == '/repos':
        for r in REPOS:
            emit(f'  #{r}')  # type: ignore[operator]
        return

    # /new <message>
    m = re.match(r'^/new\s+(.+)', line, re.DOTALL)
    if m:
        prompt = m.group(1)
        name = _spawn_agent(host, pub, agents, agents_by_name, active, lock, prompt=prompt)
        emit(f'[{name}] sent (new agent)')  # type: ignore[operator]
        return

    # /delete @?<name>
    m = re.match(r'^/delete\s+@?([\w-]+)$', line)
    if m:
        target = m.group(1)
        with lock:
            if target not in agents_by_name:
                emit(f"No agent '{target}'. Use /list to see agents.")  # type: ignore[operator]
            else:
                del agents_by_name[target]
                agents.pop(target, None)
                if active.get('name') == target:
                    remaining = list(agents_by_name.values())
                    if remaining:
                        latest = max(remaining, key=lambda a: a.created_at or '')
                        active['name'] = latest.name
                        emit(f"Deleted agent '{target}'. Active: @{active['name']}.")  # type: ignore[operator]
                    else:
                        active['name'] = None
                        emit(f"Deleted agent '{target}'.")  # type: ignore[operator]
                else:
                    emit(f"Deleted agent '{target}'.")  # type: ignore[operator]
                save_state(STATE_FILE, agents_by_name)
        return

    # /prune [days]
    if line.startswith('/prune'):
        parts = line.split()
        try:
            days = int(parts[1]) if len(parts) > 1 else 7
        except ValueError:
            emit('Usage: /prune [days]')  # type: ignore[operator]
            return
        now = datetime.now(UTC)
        with lock:
            to_delete = []
            for name, a in agents_by_name.items():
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
                emit(f'No idle agents older than {days} day(s).')  # type: ignore[operator]
            else:
                emit(f'Deleting {len(to_delete)} agent(s):')  # type: ignore[operator]
                pruned_names = set()
                for name, age_days in to_delete:
                    emit(f'  {name} ({age_days:.1f} days old)')  # type: ignore[operator]
                    del agents_by_name[name]
                    agents.pop(name, None)
                    pruned_names.add(name)
                if active.get('name') in pruned_names:
                    remaining = list(agents_by_name.values())
                    if remaining:
                        latest = max(remaining, key=lambda a: a.created_at or '')
                        active['name'] = latest.name
                        emit(f'Active set to @{active["name"]}.')  # type: ignore[operator]
                    else:
                        active['name'] = None
                save_state(STATE_FILE, agents_by_name)
        return

    # @name <message>
    m = re.match(r'^@([\w-]+)\s+(.+)', line, re.DOTALL)
    if m:
        target = m.group(1)
        prompt = m.group(2)
        with lock:
            agent = agents_by_name.get(target)
        if not agent:
            emit(f"No agent '{target}'. Use /list to see agents.")  # type: ignore[operator]
            return
        headers: dict[str, str] = {}
        if agent.session_id:
            headers['session_id'] = agent.session_id
        if agent.repo:
            headers['repo'] = agent.repo
        ensure_channel(host, pub).basic_publish(
            exchange='',
            routing_key=INPUT_QUEUE,
            body=prompt,
            properties=pika.BasicProperties(
                correlation_id=target,
                headers=headers,
            ),
        )
        with lock:
            agent.pending += 1
            agent.sent_at = time.time()
            active['name'] = target
        emit(f'[@{target}] sent')  # type: ignore[operator]
        return

    # #repo <message>
    repo_match = re.match(r'^#([\w-]+)\s+(.+)', line, re.DOTALL)
    if repo_match and repo_match.group(1) in REPOS:
        repo = repo_match.group(1)
        prompt = repo_match.group(2)
        name = _spawn_agent(host, pub, agents, agents_by_name, active, lock, repo=repo, prompt=prompt)
        emit(f'[{name}] sent (repo: {repo})')  # type: ignore[operator]
        return

    # Unknown command
    if line.startswith('/'):
        emit(f'Unknown command: {line}')  # type: ignore[operator]
        return

    # Plain text -> route to active agent or spawn new
    with lock:
        current_active = active.get('name')
        active_agent = agents_by_name.get(current_active) if current_active else None
        if current_active and not active_agent:
            active['name'] = None
            active_agent = None

    if active_agent:
        headers = {}
        if active_agent.session_id:
            headers['session_id'] = active_agent.session_id
        if active_agent.repo:
            headers['repo'] = active_agent.repo
        ensure_channel(host, pub).basic_publish(
            exchange='',
            routing_key=INPUT_QUEUE,
            body=line,
            properties=pika.BasicProperties(
                correlation_id=active_agent.name,
                headers=headers,
            ),
        )
        with lock:
            active_agent.pending += 1
            active_agent.sent_at = time.time()
        emit(f'[@{active_agent.name}] sent')  # type: ignore[operator]
    else:
        name = _spawn_agent(host, pub, agents, agents_by_name, active, lock, prompt=line)
        emit(f'[{name}] sent (new agent)')  # type: ignore[operator]


def repl(args: Namespace) -> None:
    """Run the interactive multiplexed REPL."""
    agents, agents_by_name = load_state(STATE_FILE)
    restored = len(agents_by_name)

    lock = threading.Lock()
    stop = threading.Event()

    active: dict[str, str | None] = {'name': None}
    if agents_by_name:
        latest = max(agents_by_name.values(), key=lambda a: a.created_at or '')
        active['name'] = latest.name

    pub: dict[str, object] = {'ch': None}
    ensure_channel(args.host, pub)

    print('Claude REPL (multiplexed, Ctrl+C to quit)')
    print('Commands: /list, /repos, /new <msg>, /delete <name>, /prune [days]')
    print(f'Repos: #{"  #".join(REPOS)} (prefix to spawn agent in that dir)')
    print('Plain text goes to the active agent. Use /new or #repo to start a new one.')
    if restored:
        active_note = f' Active: @{active["name"]}.' if active['name'] else ''
        print(f'Restored {restored} agent(s) from previous session.{active_note}')

    history = FileHistory(os.path.expanduser('~/.claude_repl_history'))
    completer = ReplCompleter(agents_by_name, lock)
    session = PromptSession(history=history, completer=completer)

    # Start consumer thread
    output_thread = threading.Thread(
        target=response_consumer,
        args=(args.host, agents, agents_by_name, lock, stop, STATE_FILE, active),
        daemon=True,
    )
    output_thread.start()

    def emit(msg: str) -> None:
        print(msg)

    try:
        with patch_stdout():
            while True:
                name = active.get('name')
                prompt_str = f'[@{name}]> ' if name else '> '
                try:
                    line = session.prompt(prompt_str).strip()
                except EOFError:
                    break
                if not line:
                    continue
                dispatch_command(line, args.host, pub, agents, agents_by_name, active, lock, emit)
    except KeyboardInterrupt:
        print()

    stop.set()
    output_thread.join(timeout=2)
    if pub.get('ch'):
        try:
            pub['ch'].connection.close()  # type: ignore[union-attr]
        except Exception:  # noqa: S110
            pass
