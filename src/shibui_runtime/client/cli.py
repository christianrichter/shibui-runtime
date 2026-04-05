"""CLI entry point for the srt command."""

from __future__ import annotations

import argparse


def main() -> None:
    """Parse arguments and dispatch to the appropriate subcommand."""
    parser = argparse.ArgumentParser(description='Claude RabbitMQ client')
    parser.add_argument('--host', default='localhost', help='RabbitMQ host (default: localhost)')
    sub = parser.add_subparsers(dest='cmd', required=True)

    s = sub.add_parser('send', help='Send a prompt')
    s.add_argument('message', help='Prompt text')
    s.add_argument('--session', help='Session ID for multi-turn conversation')

    sub.add_parser('read', help='Read the next output message')
    sub.add_parser('repl', help='Interactive multiplexed REPL')
    sub.add_parser('stream', help='Stream claude.text queue to stdout (run in a separate tmux pane)')
    sub.add_parser('tui', help='Interactive TUI with split panes (agents, stream, output, input)')

    p = sub.add_parser('pipeline', help='Submit a task to the plan-implement-review pipeline')
    p.add_argument('message', help='Task description')
    p.add_argument('--repo', help='Target repository')
    p.add_argument('--workflow', default='plan-implement-review', help='Workflow name (default: plan-implement-review)')
    p.add_argument('--max-iterations', type=int, default=3, help='Max rework iterations (default: 3)')

    args = parser.parse_args()
    if args.cmd == 'send':
        from shibui_runtime.client.send import send

        send(args)
    elif args.cmd == 'read':
        from shibui_runtime.client.read import read

        read(args)
    elif args.cmd == 'repl':
        from shibui_runtime.client.repl import repl

        repl(args)
    elif args.cmd == 'stream':
        from shibui_runtime.client.stream import stream

        stream(args)
    elif args.cmd == 'tui':
        from shibui_runtime.client.tui import tui

        tui(args)
    elif args.cmd == 'pipeline':
        from shibui_runtime.client.pipeline import pipeline

        pipeline(args)
