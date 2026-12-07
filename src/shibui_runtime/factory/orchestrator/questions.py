"""The factory's own questions (docs/specs/orchestrator.md R7, R13, R20, R21a, R30, R35), and what code writes into the
router's (R34, D23, D26). The state machine (`core.py`) asks them."""

from __future__ import annotations

import json
from typing import Any

from shibui_runtime.factory.playbooks.render import short
from shibui_runtime.factory.store import JobRow


def started_twice_question(job: JobRow, second_worker: str) -> str:
    """R13's question."""
    return (
        f'Job {short(job.id)} attempt {job.attempt} was started twice, by {job.worker} and {second_worker}, and both '
        'runs write its session. `kubectl --context microk8s -n factory get pod <worker>` shows whether a run still '
        "goes (a worker's name is its pod's name, k8s D11); once both have ended, reply, or cancel the task."
    )


def first_job_question(playbook: str, error: str) -> str:
    """R7's question."""
    return f"The first job of playbook {playbook} couldn't be rendered: {error}."


def _the_job(job: JobRow) -> str:
    what = f'The {job.template} job' if job.template else 'The job'
    return f'{what} {short(job.id)}'


def invalid_spec_question(job: JobRow, error: str, verb: str = 'published') -> str:
    """R21a's question: with D40's `operator` the job couldn't be `started`; with `queue` it couldn't be `published`,
    as before M7."""
    return f"{_the_job(job)} couldn't be {verb}: its stored spec no longer validates: {error}."


def refused_question(job: JobRow, message: str) -> str:
    """R20's question: the cluster refused the job's `FactoryJob`."""
    return f"{_the_job(job)} couldn't be started: the cluster refused its FactoryJob: {message}."


def decision_failed_question(error: str) -> str:
    """R30's question."""
    return f"The router's decision failed: {error}. Reply, or cancel the task."


def broke_twice_question(first: str, second: str) -> str:
    """R35's question."""
    return (
        f"The router's decisions broke the guards twice: 1. {first}. 2. {second}. Reply with what to do, or cancel "
        'the task.'
    )


def approve_line(job: JobRow) -> str:
    """R34's last line, written by code: what an approval counts for, whatever the router wrote."""
    return f'/approve approves {job.template} job {short(job.id)}; /reject rejects it.'


def user_words(value: Any) -> str | None:
    """D23, R34: the newest job's `user_field` value as it stands: a string as it is, a list of strings one per line,
    anything else as JSON; nothing for an empty value (decided while implementing, orchestrator D26)."""
    if value is None or value == '' or value == [] or value == {}:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return '\n'.join(f'- {v}' for v in value)
    return json.dumps(value, ensure_ascii=False, indent=2)
