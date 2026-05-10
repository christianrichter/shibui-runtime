"""CLI entry point for the srt command."""

from __future__ import annotations

import argparse

from shibui_runtime.client.pipeline import pipeline
from shibui_runtime.client.pipeline import show
from shibui_runtime.client.tui import tui


def main() -> None:
    """Parse arguments and dispatch to the appropriate subcommand."""
    parser = argparse.ArgumentParser(description='Shibui Runtime CLI')
    parser.add_argument('--host', default='localhost', help='RabbitMQ host (default: localhost)')
    sub = parser.add_subparsers(dest='cmd', required=True)

    sub.add_parser('tui', help='Interactive TUI for pipeline task monitoring and submission')

    p = sub.add_parser('pipeline', help='Submit a task to a pipeline workflow')
    p.add_argument('message', help='Task description')
    p.add_argument('--repo', help='Target repository')
    p.add_argument('--workflow', default='plan-implement-review', help='Workflow name (default: plan-implement-review)')
    p.add_argument('--max-iterations', type=int, default=3, help='Max rework iterations (default: 3)')
    p.add_argument('--tag', action='append', default=[], help='Tag for the task (repeatable)')

    p_show = sub.add_parser('show', help='Show stage results for a pipeline task')
    p_show.add_argument('task_id', help='Task ID or unique prefix')
    p_show.add_argument('--stage', help='Only show results for this stage (e.g. plan)')

    args = parser.parse_args()
    if args.cmd == 'tui':
        tui(args)
    elif args.cmd == 'pipeline':
        pipeline(args)
    elif args.cmd == 'show':
        show(args)
