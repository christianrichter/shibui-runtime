"""`srt replay` (docs/specs/clients.md D9, R12; orchestrator.md R27): stored decisions made again on the host, with the
playbooks of a checkout, to see before a change goes live whether the router would decide otherwise.

Each stored input keeps its task part, its history, its messages and its trigger; its playbook part (the prose, the
templates, the limits, the approvals) comes from the playbook of the same name in the given directory or the
workspace's (`workspace_playbooks`, none without FACTORY_CONF_DIR; a name in both is refused, naming both, and one in
neither, naming the directories looked in), the task's `left` is computed again from that playbook's limits and the
stint's jobs and cost (orchestrator R41), the task's first prompt is cut as orchestrator R31 cuts it (orchestrator
D31), so a decision stored before that cut shows it too, and orchestrator R31's cap applies as the orchestrator applies
it. The call is the orchestrator's (orchestrator R32), with a temporary `HOME` that holds only the checkout's
`docker/claude.json`, and Claude Code's credential, `CLAUDE_CODE_OAUTH_TOKEN` or `ANTHROPIC_API_KEY`, exactly one of the
two, from the checkout's `.env.docker` (or FACTORY_ENV_FILE), never from the host's environment. It reads nothing from
the store but through the API and writes nothing."""

from __future__ import annotations

import os
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from typing import TextIO
from uuid import UUID

from shibui_runtime.factory.api_client import ApiClient
from shibui_runtime.factory.client.checkout import CHECKOUT
from shibui_runtime.factory.client.show import short
from shibui_runtime.factory.envfile import CLAUDE_CREDENTIALS
from shibui_runtime.factory.envfile import EnvFileError
from shibui_runtime.factory.envfile import claude_credential
from shibui_runtime.factory.envfile import read_env_file
from shibui_runtime.factory.playbooks import Playbook
from shibui_runtime.factory.playbooks import PlaybookError
from shibui_runtime.factory.playbooks import load_playbooks
from shibui_runtime.factory.router.attempt import Call
from shibui_runtime.factory.router.attempt import make_attempt
from shibui_runtime.factory.router.call import MODEL
from shibui_runtime.factory.router.call import RouterCall
from shibui_runtime.factory.router.call import claude_version
from shibui_runtime.factory.router.guards import JobFact
from shibui_runtime.factory.router.guards import Verdict
from shibui_runtime.factory.router.guards import check_template
from shibui_runtime.factory.router.input import cut_prompt
from shibui_runtime.factory.router.input import left
from shibui_runtime.factory.router.input import playbook_part
from shibui_runtime.factory.router.input import router_first

EXIT_CHANGED = 8  # R4


class ReplayError(Exception):
    """What replay needs and can't find: the playbooks, the onboarding file, exactly one of Claude Code's credentials
    (a usage error, exit 2)."""


@dataclass(frozen=True)
class Replayed:
    task: UUID
    call: int
    trigger: str
    stored: tuple[str | None, str | None]  # (action, template)
    new: tuple[str | None, str | None]
    verdict: Verdict
    cost_usd: float | None

    @property
    def changed(self) -> bool:
        return self.stored != self.new


def router_call(checkout: Path = CHECKOUT, env: dict[str, str] | None = None) -> RouterCall:
    """R12: the orchestrator's call on the host: the checkout's onboarding state as the temporary HOME's
    `.claude.json`, Claude Code's credential from FACTORY_ENV_FILE or the checkout's `.env.docker` (exactly one of
    `CLAUDE_CODE_OAUTH_TOKEN` and `ANTHROPIC_API_KEY`, orchestrator R40), and the host's PATH."""
    environ = os.environ if env is None else env
    onboarding = checkout / 'docker' / 'claude.json'
    if not onboarding.is_file():
        raise ReplayError(f'no {onboarding}: srt replay runs from a checkout of runtime (uv tool install --editable)')
    env_file = Path(environ.get('FACTORY_ENV_FILE') or checkout / '.env.docker')
    try:
        credential = claude_credential(read_env_file(env_file, [], CLAUDE_CREDENTIALS), f'the env file {env_file}')
    except EnvFileError as e:
        raise ReplayError(str(e)) from None
    return RouterCall(credential=credential, onboarding=onboarding, path=environ.get('PATH', '/usr/bin:/bin'))


def workspace_playbooks(env: Mapping[str, str] | None = None) -> Path | None:
    """R12: the workspace's playbooks (playbooks R1), `$FACTORY_CONF_DIR/playbooks` when the variable is set and not
    empty, else None, and replay loads the built-in playbooks alone; never the factory's default conf directory,
    `/opt/factory/conf`, which is a pod's."""
    environ = os.environ if env is None else env
    conf = environ.get('FACTORY_CONF_DIR')
    return Path(conf) / 'playbooks' if conf else None


def _of(action: Any, output: Any) -> tuple[str | None, str | None]:
    template = output.get('template') if isinstance(output, dict) and action == 'start_job' else None
    return (action if isinstance(action, str) else None, template if isinstance(template, str) else None)


def _trigger(trigger: dict[str, Any]) -> str:
    kind = str(trigger.get('kind', '?'))
    named = trigger.get('job_id') or trigger.get('message_id')
    return f'{kind} {short(named)}' if named else kind


async def replay_decision(
    stored: dict[str, Any], playbook: Playbook, call: Call, model: str | None, task_id: UUID
) -> Replayed:
    """One stored decision: its input with the playbook part from `playbook`, the task's `left` from its limits and
    the stint's history and cost (R12, orchestrator R41: the whole history and the task's cost for an input without a
    stint's start), its first prompt cut (orchestrator R31, D31), its newest result's `router_fields` first
    (orchestrator D33), then the orchestrator's attempt (`make_attempt`: R31's cap, one still too long a failed call,
    the call and guard 1) with guard 2 against that playbook (the others need the store). The stored decision is not
    changed."""
    data = dict(stored['input'])
    data['playbook'] = playbook_part(playbook)
    history = data.get('history') or []
    task = dict(data.get('task') or {})
    started = task.get('stint_started_at')
    if started:
        since = datetime.fromisoformat(started)
        history = [item for item in history if datetime.fromisoformat(item['created_at']) >= since]
        spent = float(task.get('stint_cost_usd') or 0.0)
    else:
        spent = float(task.get('cost_usd') or 0.0)
    task['left'] = left(playbook, [item.get('template') for item in history], spent)
    data['task'] = task
    if data.get('messages'):
        data['messages'] = cut_prompt(data['messages'])
    items = data.get('history') or []
    if items and 'result' in items[-1]:
        newest = items[-1]
        ordered = router_first(playbook, newest.get('template'), newest['result'])
        data['history'] = [*items[:-1], {**newest, 'result': ordered}]
    facts = [JobFact.of_history(item) for item in data.get('history', [])]
    attempt = await make_attempt(
        data, call, model or MODEL, [lambda decision, cost: check_template(decision, playbook, facts)]
    )
    result, decision = attempt.result, attempt.decision
    new: tuple[str | None, str | None] = (None, None)
    if decision is not None:
        new = (decision.action, decision.template if decision.action == 'start_job' else None)
    elif result.failure is None:  # guard 1 refused the output: the action and template it names, as it is
        output = result.output if isinstance(result.output, dict) else {}
        new = _of(output.get('action'), output)
    return Replayed(
        task=task_id,
        call=int(stored['call']),
        trigger=_trigger(stored.get('trigger') or {}),
        stored=_of(stored.get('action'), stored.get('output')),
        new=new,
        verdict=attempt.verdict,
        cost_usd=result.cost_usd,
    )


def _show(pair: tuple[str | None, str | None]) -> str:
    action, template = pair
    return f'{action or "no decision"}{" " + template if template else ""}'


async def replay(
    api: ApiClient,
    ids: Sequence[str],
    *,
    playbooks_dir: Path,
    workspace_dir: Path | None,
    model: str | None,
    call: Call,
    out: TextIO,
    host_version: str | None = None,
) -> int:
    """R12: each decision's playbook from `playbooks_dir` or the workspace's `workspace_dir`; per decision its task,
    number and trigger, the stored action and template, the new ones, whether they differ, whether the new decision
    passes guards 1 and 2; then the Claude Code versions and the calls' cost. 8 when any differs, else 0. One that stops
    after a decision was replayed says how far it came, and the error goes up."""

    def say(text: str) -> None:
        out.write(text + '\n')
        out.flush()

    books: dict[str, Playbook] = {}
    stored_versions: set[str] = set()
    changed = 0
    cost = 0.0
    count = 0
    try:
        for ident in ids:
            task_id = await api.resolve(ident)
            for stored in await api.decisions(task_id):
                name = stored['playbook']
                if name not in books:
                    try:
                        books.update(load_playbooks(playbooks_dir, [name], workspace=workspace_dir))
                    except PlaybookError as e:
                        raise ReplayError(f'playbook {name}: {e}') from None
                done = await replay_decision(stored, books[name], call, model, task_id)
                count += 1
                cost += done.cost_usd or 0.0
                changed += done.changed
                stored_versions.add(str(stored.get('claude_version')))
                say(
                    f'task {short(task_id)} decision {count} (call {done.call}, {done.trigger}): stored '
                    f'{_show(done.stored)}, now {_show(done.new)}: {"CHANGED" if done.changed else "same"}; '
                    f'guards 1 and 2: {done.verdict.text}'
                )
    except Exception:
        if count:  # R12: the error's own exit code, not 8
            say(f'stopped after {count} decision(s): {changed} changed, the calls cost ${cost:.4f}')
        raise
    host = host_version or await claude_version()
    say(f'Claude Code: the stored decisions by {", ".join(sorted(stored_versions)) or "-"}; the host {host}')
    say(f'{count} decision(s) replayed, {changed} changed, the calls cost ${cost:.4f}')
    return EXIT_CHANGED if changed else 0
