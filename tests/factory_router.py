"""A stub `claude` for the router's call (orchestrator A7, A13; clients A5): it records its command line, its
environment, its working directory, its stdin and what its `HOME` holds, and answers with the decision a test set.

The call runs with an environment of five variables (orchestrator R32), so the stub finds its scenario next to itself,
not through a variable. Answers are taken in order; without one left, the stub answers by the trigger as the `job` and
`question` playbooks' prose says (finished: complete; failed or lost: fail; a reply: start_job of the playbook's first
template; else ask_user), so a test that isn't about the router needs no script. Each answer a test sets is taken by
the next call that finds one left."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path
from typing import Any

ROUTER_STUB = r"""
import json, os, signal, subprocess, sys, time
here = os.path.dirname(os.path.abspath(__file__))
ignore_sigint = False

def on_sigint(signum, frame):  # recorded, so a test sees the call's SIGINT (R32); then it ends, unless told not to
    with open(os.path.join(here, 'signals'), 'a') as f:
        f.write('INT\n')
    if not ignore_sigint:
        sys.exit(130)

signal.signal(signal.SIGINT, on_sigint)
scenario = json.load(open(os.path.join(here, 'scenario.json')))
if sys.argv[1:] == ['--version']:
    print(scenario.get('version', '2.1.316 (Claude Code)'))
    sys.exit(0)
stdin = sys.stdin.read()
home = os.environ.get('HOME', '')
record = {
    'argv': sys.argv[1:],
    'env': dict(os.environ),
    'cwd': os.getcwd(),
    'cwd_entries': sorted(os.listdir(os.getcwd())),
    'home_entries': sorted(os.listdir(home)) if home and os.path.isdir(home) else None,
    'home_claude_json': open(os.path.join(home, '.claude.json')).read() if home and os.path.isfile(os.path.join(home, '.claude.json')) else None,
    'stdin': stdin,
}
with open(os.path.join(here, 'calls.jsonl'), 'a') as f:
    f.write(json.dumps(record) + '\n')
used_path = os.path.join(here, 'used')
used = int(open(used_path).read()) if os.path.exists(used_path) else 0
answers = scenario.get('answers', [])
if used < len(answers):  # the answers a test set, each taken once, in order
    answer = answers[used]
    open(used_path, 'w').write(str(used + 1))
else:
    answer = {'rule': True}

def by_rule():
    text = stdin.split('```json\n', 1)[1].rsplit('\n```', 1)[0]
    data = json.loads(text)
    kind = data['trigger']['kind']
    if kind == 'finished':
        return {'action': 'complete', 'reason': 'the job finished', 'summary': 'done'}
    if kind in ('failed', 'lost'):
        return {'action': 'fail', 'reason': 'the job ' + kind}
    if kind == 'reply':
        first = data['playbook']['templates'][0]['name']
        return {'action': 'start_job', 'reason': 'a reply', 'template': first}
    return {'action': 'ask_user', 'reason': 'not by rule', 'question': 'What now?'}

ignore_sigint = bool(answer.get('ignore_sigint'))
if answer.get('child'):  # a process the call started, in its group, holding none of its pipes; its pid in child.pid
    child = subprocess.Popen(
        [sys.executable, '-c', 'import time; time.sleep(30)'],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    open(os.path.join(here, 'child.pid'), 'w').write(str(child.pid))
time.sleep(answer.get('sleep_s', 0))
if 'stderr' in answer:
    sys.stderr.write(answer['stderr'])
if 'raw' in answer:
    sys.stdout.write(answer['raw'])
    sys.exit(answer.get('exit_code', 0))
decision = by_rule() if answer.get('rule') else answer.get('decision')
result = {
    'type': 'result',
    'subtype': answer.get('subtype', 'success'),
    'is_error': answer.get('subtype', 'success') != 'success',
    'total_cost_usd': answer.get('cost', 0.0009),
    'result': answer.get('result', ''),
    'session_id': 'stub',
}
if decision is not None and answer.get('subtype', 'success') == 'success' and not answer.get('no_output'):
    result['structured_output'] = decision
out = [{'type': 'system', 'subtype': 'init'}, result] if answer.get('array') else result
sys.stdout.write(json.dumps(out))
sys.exit(answer.get('exit_code', 0))
"""


class RouterStub:
    """The stub in `<tmp>/router-bin/claude`; `answer()` queues answers, `calls()` reads the records back."""

    def __init__(self, tmp_path: Path) -> None:
        self.dir = tmp_path / 'router-bin'
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / 'claude'
        self.path.write_text(f'#!{sys.executable}\n' + ROUTER_STUB)
        self.path.chmod(self.path.stat().st_mode | stat.S_IEXEC)
        self.onboarding = tmp_path / 'claude.json'
        self.onboarding.write_text('{"hasCompletedOnboarding": true}\n')
        self.scenario: dict[str, Any] = {'answers': []}
        self._save()

    def _save(self) -> None:
        (self.dir / 'scenario.json').write_text(json.dumps(self.scenario))

    @property
    def claude(self) -> str:
        return str(self.path)

    def answer(self, *answers: dict[str, Any]) -> None:
        """Each a `{'decision': {...}}`, or how the call goes wrong (`exit_code`, `sleep_s`, `subtype`, `raw`,
        `no_output`, `array`, `ignore_sigint`, `child`), with `cost`."""
        self.scenario['answers'].extend(answers)
        self._save()

    def decide(self, *decisions: dict[str, Any], cost: float = 0.0009) -> None:
        self.answer(*({'decision': d, 'cost': cost} for d in decisions))

    def signals(self) -> list[str]:
        """The SIGINTs the stub received, one `INT` each (a SIGKILL leaves no trace)."""
        path = self.dir / 'signals'
        return path.read_text().split() if path.exists() else []

    def calls(self) -> list[dict[str, Any]]:
        path = self.dir / 'calls.jsonl'
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines()]

    def inputs(self) -> list[dict[str, Any]]:
        """Each call's input, as the prompt carries it after the frame (orchestrator R25)."""
        return [json.loads(call['stdin'].split('```json\n', 1)[1].rsplit('\n```', 1)[0]) for call in self.calls()]
