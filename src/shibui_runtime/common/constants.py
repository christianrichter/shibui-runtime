"""Shared constants for queue names, AMQP defaults, and configuration."""

import os

THINKING_QUEUE = 'claude.thinking'
TEXT_QUEUE = 'claude.text'

DEFAULT_AMQP_URL = 'amqp://admin:admin@rabbitmq/'
DEFAULT_HOST = 'localhost'
DEFAULT_USER = 'admin'
DEFAULT_PASS = 'admin'  # noqa: S105

REPOS = ['shibuihq', 'gamble', 'gamble2sql', 'runtime']

STATE_FILE = os.path.expanduser('~/.claude_repl_agents.json')

# Pipeline
AGENT_EXCHANGE = 'agent.exchange'
RESULTS_QUEUE = 'results.queue'
FAILURES_QUEUE = 'failures.queue'
RK_COMPLETE = 'task.complete'
RK_FAILED = 'task.failed'
RK_RESPONSE_WILDCARD = 'task.*.response'
DEFAULT_MAX_ITERATIONS = 3

# Progress / TUI state
PROGRESS_QUEUE = 'pipeline.progress'

# Database
DATABASE_URL = os.environ.get('DATABASE_URL', 'postgresql://shibui:shibui@localhost:5433/shibui_runtime')
