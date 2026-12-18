"""The router package (docs/specs/orchestrator.md R24, R25, R31, R32, R33, R36, R40): the decision's model and schema,
the frame, the input and its cap, the call with a stub `claude`, the guards and the env file. The orchestrator's use of
them is in test_factory_orchestrator.py."""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import json
import os
import re
import tempfile
import time
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.envfile import EnvFileError
from shibui_runtime.factory.envfile import parse_env
from shibui_runtime.factory.envfile import read_env_file
from shibui_runtime.factory.playbooks import Playbook
from shibui_runtime.factory.playbooks import load_playbooks
from shibui_runtime.factory.playbooks.render import RenderedJob
from shibui_runtime.factory.playbooks.render import budget
from shibui_runtime.factory.router.attempt import make_attempt
from shibui_runtime.factory.router.call import SETTINGS
from shibui_runtime.factory.router.call import CallResult
from shibui_runtime.factory.router.call import RouterCall
from shibui_runtime.factory.router.call import claude_version
from shibui_runtime.factory.router.call import command
from shibui_runtime.factory.router.call import result_of
from shibui_runtime.factory.router.decision import DECISION_SCHEMA_JSON
from shibui_runtime.factory.router.decision import Decision
from shibui_runtime.factory.router.decision import decision_schema
from shibui_runtime.factory.router.decision import parse_decision
from shibui_runtime.factory.router.guards import JobFact
from shibui_runtime.factory.router.guards import Verdict
from shibui_runtime.factory.router.guards import check_approval
from shibui_runtime.factory.router.guards import check_limit
from shibui_runtime.factory.router.guards import check_mr
from shibui_runtime.factory.router.guards import check_template
from shibui_runtime.factory.router.guards import mr_verdict
from shibui_runtime.factory.router.guards import mr_violations
from shibui_runtime.factory.router.input import FRAME_PATH
from shibui_runtime.factory.router.input import INPUT_CAP
from shibui_runtime.factory.router.input import PROMPT_CUT
from shibui_runtime.factory.router.input import TOO_LONG
from shibui_runtime.factory.router.input import build_input
from shibui_runtime.factory.router.input import cut_note
from shibui_runtime.factory.router.input import cut_prompt
from shibui_runtime.factory.router.input import frame_version
from shibui_runtime.factory.router.input import playbook_part
from shibui_runtime.factory.router.input import prompt
from shibui_runtime.factory.router.input import router_first
from shibui_runtime.factory.router.input import serialize
from shibui_runtime.factory.router.input import shrink
from shibui_runtime.factory.router.input import stint_jobs
from shibui_runtime.factory.router.input import with_broken
from shibui_runtime.factory.store import InputRow
from shibui_runtime.factory.store import Trigger
from shibui_runtime.factory.testing import Clock
from shibui_runtime.factory.testing import job_row
from shibui_runtime.factory.testing import message_row
from shibui_runtime.factory.testing import task_row
from tests.factory_fakes import ended
from tests.factory_fakes import kill_if_alive
from tests.factory_router import RouterStub

ROOT = Path(__file__).resolve().parents[1]
TOKEN = 'oauth-secret-ABCDEFGH'  # noqa: S105 (a fake)


@pytest.fixture(scope='module')
def books() -> dict[str, Playbook]:
    return load_playbooks(ROOT / 'playbooks')


# --- R24: the decision ---


def test_the_decision_schema_is_the_models() -> None:
    schema = decision_schema()
    assert json.loads(DECISION_SCHEMA_JSON) == schema
    assert schema['type'] == 'object'
    assert schema['required'] == ['action', 'reason']
    assert schema['additionalProperties'] is False
    assert schema['properties']['action']['enum'] == ['start_job', 'ask_user', 'complete', 'fail']
    assert set(schema['properties']) == {
        'action', 'reason', 'template', 'params', 'source_job', 'notes', 'question', 'approve_job', 'summary',
    }  # fmt: skip
    assert all(prop.get('description') for prop in schema['properties'].values())  # they reach the model
    assert schema['description'].startswith('The next step of the task')  # the docstring reaches it too
    assert not re.search(r'\bR\d+\b', DECISION_SCHEMA_JSON)  # so no requirement numbers


@pytest.mark.parametrize(
    ('output', 'problem'),
    [
        ({'action': 'start_job', 'reason': 'r', 'template': 'plan'}, None),
        ({'action': 'ask_user', 'reason': 'r', 'question': 'q?', 'approve_job': str(uuid4())}, None),
        ({'action': 'complete', 'reason': 'r', 'summary': 's'}, None),
        ({'action': 'fail', 'reason': 'r', 'template': 'ignored'}, None),  # another action's field is ignored
        ({'action': 'start_job', 'reason': 'r'}, 'start_job needs `template`'),
        ({'action': 'ask_user', 'reason': 'r', 'question': '  '}, 'ask_user needs `question`'),
        ({'action': 'complete', 'reason': 'r'}, 'complete needs `summary`'),
        ({'action': 'fail', 'reason': ''}, 'reason'),
        ({'action': 'retry', 'reason': 'r'}, 'action'),
        ({'action': 'fail', 'reason': 'r', 'extra': 1}, 'extra'),
        ({'action': 'start_job', 'reason': 'r', 'template': 'ask', 'source_job': 'abc'}, 'source_job'),
        (['not', 'an', 'object'], 'the decision does not validate'),
    ],
)
def test_a_decision_validates_as_r24_says(output: Any, problem: str | None) -> None:
    decision, error = parse_decision(output)
    if problem is None:
        assert decision is not None
        assert error is None
    else:
        assert decision is None
        assert error is not None
        assert problem in error


# --- R25: the frame ---


def test_the_prompt_is_the_frame_then_the_input_as_json() -> None:
    data = {'trigger': {'kind': 'reply', 'text': 'go ­on ✓'}}
    text = prompt(data)
    assert text.startswith(FRAME_PATH.read_text().rstrip())
    assert json.loads(text.split('```json\n', 1)[1].rsplit('\n```', 1)[0]) == data
    assert frame_version() == hashlib.sha256(FRAME_PATH.read_bytes()).hexdigest()
    frame = FRAME_PATH.read_text()
    said_words = ('start_job', 'ask_user', 'complete', 'fail', '`notes`', 'prose', '`params`', 'broken')
    for said in (*said_words, 'new stint'):  # R25, orchestrator R41
        assert said in frame


# --- R31: the input and its cap ---


def software_change(books: dict[str, Playbook]) -> tuple[Any, list[Any], list[Any]]:
    clock = Clock()
    task = task_row(clock(), playbook='software-change', template=None, cost_usd=1.5)
    shape = job_row(
        task.id,
        clock(),
        template='shape',
        state='finished',
        reported_session_id=uuid4(),
        result={'reply': 'R', 'spec': 'S', 'open_questions': [], 'ready': True},
    )
    plan = job_row(
        task.id,
        clock(),
        template='plan',
        state='failed',
        failure_reason='max_turns',
        failure_detail='the turns ran out',
        cost_usd=0.4,
    )
    messages = [
        message_row(task.id, clock(), kind='prompt', text='Make srt session pull fail cleanly.'),
        message_row(task.id, clock(), kind='reply', text='refused one', refused=True),
        message_row(task.id, clock(), kind='question', text='Approve?', source='factory', approves_job_id=shape.id),
        message_row(task.id, clock(), kind='approval', text='go', approved=True, approves_job_id=shape.id),
    ]
    return task, [shape, plan], messages


def test_the_input_holds_what_r31_names(books: dict[str, Playbook]) -> None:
    book = books['software-change']
    task, jobs, messages = software_change(books)
    trigger = Trigger.model_validate({'kind': 'result', 'job_id': str(jobs[1].id), 'attempt': 1})
    data = build_input(book, task=task, jobs=jobs, messages=messages, decisions=[], trigger=trigger, mr_guard=None)
    assert data['playbook']['name'] == 'software-change'
    assert data['playbook']['version'] == book.version
    assert data['playbook']['prose'] == book.prose
    assert [t['name'] for t in data['playbook']['templates']] == book.allowed
    ask = next(t for t in data['playbook']['templates'] if t['name'] == 'ask')
    assert (ask['session'], ask['params']['required']) == ('fork', ['question'])
    limits = book.front.limits
    assert data['playbook']['limits']['per_template'] == limits.per_template
    assert {'before': 'implement', 'after': 'plan'} in data['playbook']['approvals']
    assert limits.max_jobs is not None
    assert limits.max_cost_usd is not None
    left = {**limits.per_template, 'shape': limits.per_template['shape'] - 1, 'plan': limits.per_template['plan'] - 1}
    assert data['task']['left'] == {
        'jobs': limits.max_jobs - 2,
        'cost_usd': limits.max_cost_usd - 1.5,  # the stint's limit less the task's $1.5
        'per_template': left,
    }
    # R41: the first stint, from the task's start, its cost the task's
    assert (data['task']['stint_started_at'], data['task']['stint_cost_usd'], data['task']['cost_usd']) == (
        None,
        1.5,
        1.5,
    )
    assert data['task']['spec'] == 'Make srt session pull fail cleanly.'  # D5: the first message until a spec
    older, newest = data['history']
    assert older['result'] == {'ready': True, 'open_questions': []}  # router_fields only (D14)
    assert newest['result'] is None  # the newest's whole result; a failed job has none
    assert (newest['failure_reason'], newest['reported_session']) == ('max_turns', False)
    assert [m['text'] for m in data['messages']] == ['Make srt session pull fail cleanly.', 'Approve?', 'go']
    assert data['messages'][1]['approves_job_id'] == str(jobs[0].id)
    for message in data['messages']:  # R31, D27; a short prompt has no `cut` (D31); inputs R11
        assert set(message) == {'kind', 'text', 'source', 'approved', 'approves_job_id', 'created_at', 'inputs'}
    assert data['trigger'] == {
        'kind': 'failed',
        'job_id': str(jobs[1].id),
        'template': 'plan',
        'attempt': 1,
        'failure_reason': 'max_turns',
        'failure_detail': 'the turns ran out',
    }
    approval = messages[-1]
    by_approval = build_input(
        book,
        task=task,
        jobs=jobs,
        messages=messages,
        decisions=[],
        trigger=Trigger.model_validate({'kind': 'approval', 'message_id': str(approval.id)}),
        mr_guard=None,
    )
    assert by_approval['trigger'] == {'kind': 'approval', 'text': 'go', 'approves_job_id': str(jobs[0].id)}


def test_a_templates_session_mode(books: dict[str, Playbook]) -> None:
    """R31, D27: each template's session mode, a resume naming its templates (playbooks R3, D18)."""
    sessions = {t['name']: t['session'] for t in playbook_part(books['software-change'])['templates']}
    assert sessions['plan'] == 'resume (plan)'
    assert sessions['shape'] == 'resume (shape)'
    assert (sessions['implement'], sessions['fix']) == ('resume (plan)', 'resume (implement, fix)')
    assert (sessions['ask'], sessions['report']) == ('fork', 'new')


def test_an_earlier_decision_carries_its_trigger_and_its_job(books: dict[str, Playbook]) -> None:
    """orchestrator D27 (!70's review): after a research or an ask, the router finds the trigger that led to it."""
    from tests.factory_rows import decision_row

    book = books['software-change']
    task, jobs, messages = software_change(books)
    reply = message_row(task.id, Clock()(), kind='reply', text='r' * 300)
    research = job_row(task.id, Clock()(), template='research', state='finished', result={'answer': 'A', 'sources': []})
    row = decision_row(
        task.id,
        trigger=Trigger.model_validate({'kind': 'reply', 'message_id': str(reply.id)}),
        action='start_job',
        reason='rule 9: research first',
        output={'action': 'start_job', 'reason': 'rule 9: research first', 'template': 'research'},
        job_id=research.id,
    )
    data = build_input(
        book,
        task=task,
        jobs=[*jobs, research],
        messages=[*messages, reply],
        decisions=[row],
        trigger=Trigger.model_validate({'kind': 'result', 'job_id': str(research.id), 'attempt': 1}),
        mr_guard=None,
    )
    assert data['decisions'] == [
        {
            'action': 'start_job',
            'template': 'research',
            'reason': 'rule 9: research first',
            'verdict': 'ok',
            'trigger': {'kind': 'reply', 'text': 'r' * 200, 'source': 'api'},
            'job_id': str(research.id),
        }
    ]


MESSAGE_KEYS = {'kind', 'text', 'source', 'approved', 'approves_job_id', 'created_at', 'inputs'}  # inputs R11


def prompted(books: dict[str, Playbook], prompt_text: str, spec: str | None, reply: str = 'r') -> dict[str, Any]:
    """An input whose task's first message is `prompt_text`, with `spec` as the task's spec and a reply after it."""
    clock = Clock()
    task = task_row(clock(), playbook='software-change', template=None, spec=spec)
    messages = [
        message_row(task.id, clock(), kind='prompt', text=prompt_text),
        message_row(task.id, clock(), kind='reply', text=reply),
    ]
    trigger = Trigger.model_validate({'kind': 'reply', 'message_id': str(messages[-1].id)})
    return build_input(
        books['software-change'], task=task, jobs=[], messages=messages, decisions=[], trigger=trigger, mr_guard=None
    )


def test_a_long_prompt_is_cut_with_a_note(books: dict[str, Playbook]) -> None:
    """R31, D31: the task's first prompt shows its first 2,000 characters, with `cut` naming its length and the spec;
    the spec and the replies stay whole. Before a spec exists, the spec is the whole prompt (playbooks D5)."""
    long = ''.join(chr(ord('a') + i % 26) for i in range(5_000))
    data = prompted(books, long, 's' * 30_000, reply='x' * 3_000)
    first, reply = data['messages']
    assert first['text'] == long[:PROMPT_CUT] == long[:2_000]
    assert first['cut'] == "the first 2,000 of 5,000 characters; the task's spec (task.spec) holds the task"
    assert set(first) == MESSAGE_KEYS | {'cut'}
    assert (reply['text'], set(reply)) == ('x' * 3_000, MESSAGE_KEYS)
    assert data['task']['spec'] == 's' * 30_000
    unshaped = prompted(books, long, None)
    assert unshaped['task']['spec'] == long  # D5: the first message, whole
    assert unshaped['messages'][0]['text'] == long[:2_000]
    assert cut_note(13_738) == "the first 2,000 of 13,738 characters; the task's spec (task.spec) holds the task"


@pytest.mark.parametrize('length', [10, 2_000])
def test_a_short_prompt_is_unchanged(books: dict[str, Playbook], length: int) -> None:
    """D31: a prompt of 2,000 characters or fewer is as it stands, without `cut`."""
    first = prompted(books, 'p' * length, 'S')['messages'][0]
    assert (first['text'], set(first)) == ('p' * length, MESSAGE_KEYS)


def test_the_prompts_cut_is_idempotent() -> None:
    """D31: a message that has `cut` already is left as it is (`srt replay` cuts stored inputs again, clients R12);
    only the first prompt is cut, and the list given is not changed."""
    messages = [
        {'kind': 'reply', 'text': 'r' * 3_000},
        {'kind': 'prompt', 'text': 'p' * 3_000},
        {'kind': 'prompt', 'text': 'q' * 3_000},
    ]
    before = [dict(m) for m in messages]
    once = cut_prompt(messages)
    assert messages == before
    assert [len(m['text']) for m in once] == [3_000, 2_000, 3_000]
    assert ['cut' in m for m in once] == [False, True, False]
    assert cut_prompt(once) == once
    marked = [{'kind': 'prompt', 'text': 'p' * 3_000, 'cut': 'a note'}]
    assert cut_prompt(marked) == marked
    assert cut_prompt([]) == []


def test_r31s_message_step_keeps_the_cut() -> None:
    """D31: R31's 500-character step cuts the prompt's text, not its note."""
    data = big_input(results=1_000, messages=6_000, decisions=3_000, newest=40_000)
    data['messages'] = cut_prompt([{'kind': 'prompt', 'text': 'p' * 13_738}, *data['messages']])
    note = data['messages'][0]['cut']
    sent, failure = shrink(data)
    assert failure is None
    assert 'the messages, cut to their first 500 characters, oldest first' in sent['shrunk']
    assert len(sent['messages'][0]['text']) == 500
    assert sent['messages'][0]['cut'] == note


def test_a_task_like_9605a937s_input_is_about_11_700_characters_shorter(books: dict[str, Playbook]) -> None:
    """D31: 9605a937's largest input held its 13,738-character prompt and its 18,072-character spec, both whole; cut,
    the prompt saves its last 11,738 characters less the note."""
    data = prompted(books, 'p' * 13_738, 's' * 18_072)
    whole = copy.deepcopy(data)
    whole['messages'][0]['text'] = 'p' * 13_738
    del whole['messages'][0]['cut']
    saving = len(serialize(whole)) - len(serialize(data))
    note = cut_note(13_738)
    assert 11_738 - len(note) - 20 < saving < 11_738
    assert len(data['task']['spec']) == 18_072


def big_input(results: int = 0, messages: int = 0, decisions: int = 0, newest: int = 0) -> dict[str, Any]:
    history = [{'id': str(i), 'result': {'answer': 'r' * results}} for i in range(10)]
    history[-1]['result'] = {'answer': 'n' * newest, 'list': ['x' * newest]}
    return {
        'task': {'spec': 's' * 30_000},
        'history': history,
        'messages': [{'kind': 'reply', 'text': 'm' * messages} for _ in range(10)],
        'decisions': [{'reason': 'd' * decisions} for _ in range(10)],
        'trigger': {'kind': 'reply', 'text': 't' * 3_000},
    }


def test_an_input_below_the_cap_is_sent_as_it_is() -> None:
    data = big_input()
    sent, failure = shrink(data)
    assert (sent, failure) == (data, None)
    assert 'shrunk' not in sent


def test_the_cap_shrinks_the_older_results_first_oldest_first() -> None:
    sent, failure = shrink(big_input(results=8_000))
    assert failure is None
    assert len(serialize(sent)) <= INPUT_CAP
    assert sent['shrunk'] == ["the older jobs' result fields, oldest first"]
    kept = [i for i, job in enumerate(sent['history'][:-1]) if 'result' in job]
    assert kept
    assert kept == list(range(kept[0], 9))  # the oldest went first
    assert 'result' in sent['history'][-1]
    assert sent['messages'] == big_input()['messages']


def test_the_cap_steps_in_r31s_order() -> None:
    data = big_input(results=1_000, messages=6_000, decisions=3_000, newest=40_000)
    sent, failure = shrink(data)
    assert failure is None
    assert len(serialize(sent)) <= INPUT_CAP
    assert sent['shrunk'] == [
        "the older jobs' result fields, oldest first",
        'the messages, cut to their first 500 characters, oldest first',
        'the earlier decisions, oldest first',
        "the newest result's strings, cut to their first 2,000 characters",
    ]
    assert all(len(m['text']) == 500 for m in sent['messages'])
    assert sent['decisions'] == []
    assert sent['history'][-1]['result'] == {'answer': 'n' * 2_000, 'list': ['x' * 2_000]}
    assert len(sent['task']['spec']) == 30_000  # not reached


def test_the_cap_cuts_the_spec_the_trigger_and_the_newest_result_last() -> None:
    data = big_input()
    data['task']['spec'] = 's' * 90_000
    data['trigger']['text'] = 't' * 60_000
    data['history'][-1]['result'] = {f'k{i}': 'v' * 1_900 for i in range(50)}  # no string above 2,000
    sent, failure = shrink(data)
    assert failure is None
    assert sent['shrunk'] == [
        "the older jobs' result fields, oldest first",
        'the earlier decisions, oldest first',
        "the task's spec, cut to its first 20,000 characters",
        "the trigger's text, cut to its first 2,000 characters",
        'the newest result, as JSON, cut to its first 20,000 characters',
    ]
    assert len(sent['task']['spec']) == 20_000
    assert len(sent['trigger']['text']) == 2_000
    assert isinstance(sent['history'][-1]['result'], str)
    assert len(sent['history'][-1]['result']) == 20_000


def newest_input(book: Playbook, template: str, result: dict[str, Any] | None) -> dict[str, Any]:
    """An input whose one job, of `template`, finished with `result`, which is the trigger."""
    clock = Clock()
    task = task_row(clock(), playbook=book.name, template=None)
    job = job_row(task.id, clock(), template=template, state='finished', result=result)
    trigger = Trigger.model_validate({'kind': 'result', 'job_id': str(job.id), 'attempt': 1})
    return build_input(book, task=task, jobs=[job], messages=[], decisions=[], trigger=trigger, mr_guard=None)


# the stored results, each in jsonb's key order: the shortest key first
PLAN = {'steps': [{'what': 'w'}], 'summary': 's' * 14_081, 'questions': ['Which one?']}
SHAPE = {'spec': 'S', 'ready': False, 'reply': 'R', 'open_questions': ['Which one?']}
IMPLEMENT = {
    'head': 'h' * 40, 'branch': 'factory/abcd1234', 'checks': [{'command': 'make check', 'exit_code': 0}],
    'mr_url': 'https://gitlab.com/mr/1', 'handoff': 'done', 'mr_title': 'Fix it', 'proposals': [],
    'questions': ['Which one?'], 'mr_description': 'Body.',
}  # fmt: skip


@pytest.mark.parametrize(
    ('template', 'stored', 'first'),
    [
        ('plan', PLAN, ['questions', 'steps', 'summary']),
        ('shape', SHAPE, ['ready', 'open_questions', 'spec', 'reply']),
        (
            'implement',
            IMPLEMENT,
            ['mr_url', 'head', 'checks', 'questions', 'branch', 'handoff', 'mr_title', 'proposals', 'mr_description'],
        ),
    ],
)
def test_the_newest_result_shows_its_router_fields_first(
    books: dict[str, Playbook], template: str, stored: dict[str, Any], first: list[str]
) -> None:
    """orchestrator D33."""
    book = books['software-change']
    before = list(stored)
    result = newest_input(book, template, stored)['history'][-1]['result']
    assert list(result) == first
    assert result == stored  # the values as they were
    ordered = router_first(book, template, stored)
    assert list(ordered) == first
    assert list(stored) == before  # the argument as it was
    assert list(router_first(book, template, ordered)) == first  # idempotent


def test_a_plans_questions_come_before_its_summary_in_the_sent_input(books: dict[str, Playbook]) -> None:
    """orchestrator D33."""
    text = serialize(newest_input(books['software-change'], 'plan', PLAN))
    assert text.index('"questions": ') < text.index('"steps": ') < text.index('"summary": ')


def test_a_router_field_the_result_lacks_is_skipped(books: dict[str, Playbook]) -> None:
    """orchestrator D33."""
    stored = {'head': 'h' * 40, 'branch': 'factory/abcd1234', 'mr_url': 'https://gitlab.com/mr/1', 'questions': []}
    result = newest_input(books['software-change'], 'implement', stored)['history'][-1]['result']
    assert list(result) == ['mr_url', 'head', 'questions', 'branch']
    assert result == stored


def test_a_newest_result_without_router_fields_to_put_first_is_unchanged(books: dict[str, Playbook]) -> None:
    """orchestrator D33."""
    book = books['software-change']
    plan = book.templates['plan']
    no_fields = plan.front.model_copy(update={'router_fields': []})
    bare = dataclasses.replace(book, templates={**book.templates, 'plan': dataclasses.replace(plan, front=no_fields)})
    stored = list(PLAN)
    assert list(newest_input(bare, 'plan', PLAN)['history'][-1]['result']) == stored
    assert list(newest_input(book, 'deploy', PLAN)['history'][-1]['result']) == stored
    assert newest_input(book, 'plan', None)['history'][-1]['result'] is None
    for template, result in (('plan', None), ('plan', '{"steps": []}'), ('deploy', PLAN)):
        assert router_first(book, template, result) is result
    assert router_first(bare, 'plan', PLAN) is PLAN


def test_the_newest_result_cut_as_json_starts_with_its_router_fields(books: dict[str, Playbook]) -> None:
    """orchestrator D33."""
    stored = {'steps': [{'what': 'w' * 1_900} for _ in range(60)], 'summary': 's' * 14_081, 'questions': ['Q?']}
    sent, failure = shrink(newest_input(books['software-change'], 'plan', stored))
    assert failure is None
    assert sent['shrunk'][-1] == 'the newest result, as JSON, cut to its first 20,000 characters'
    assert sent['history'][-1]['result'].startswith('{"questions": ["Q?"], "steps": ')


def input_row(message: Any, name: str, size: int) -> InputRow:
    return InputRow(
        task_id=message.task_id, message_id=message.id, name=name, key=c.input_key(message.task_id, message.id, name),
        sha256='c' * 64, bytes=size, created_at=message.created_at,
    )  # fmt: skip


def test_each_message_and_a_reply_trigger_carry_their_inputs(books: dict[str, Playbook]) -> None:
    """inputs A3, R11."""
    from tests.factory_rows import decision_row

    book = books['software-change']
    task, jobs, messages = software_change(books)
    reply = message_row(task.id, Clock()(), kind='reply', text='See the log.')
    messages = [*messages, reply]
    prompt, refused = messages[0], messages[1]
    rows = [input_row(prompt, 'z.png', 9), input_row(prompt, 'a.pdf', 3), input_row(refused, 'r.txt', 1)]
    rows.append(input_row(reply, 'run.log', 12))
    reply_trigger = Trigger.model_validate({'kind': 'reply', 'message_id': str(reply.id)})
    earlier = decision_row(task.id, trigger=reply_trigger, action='ask_user', reason='rule 3')
    data = build_input(
        book, task=task, jobs=jobs, messages=messages, decisions=[earlier], trigger=reply_trigger, mr_guard=None,
        inputs=rows,
    )  # fmt: skip
    assert [m['inputs'] for m in data['messages']] == [
        [{'name': 'a.pdf', 'bytes': 3}, {'name': 'z.png', 'bytes': 9}],
        [],
        [],
        [{'name': 'run.log', 'bytes': 12}],
    ]
    assert data['trigger'] == {
        'kind': 'reply', 'text': 'See the log.', 'source': 'api', 'inputs': [{'name': 'run.log', 'bytes': 12}],
    }  # fmt: skip
    assert 'inputs' not in data['decisions'][0]['trigger']
    approval = Trigger.model_validate({'kind': 'approval', 'message_id': str(messages[3].id)})
    by_approval = build_input(
        book, task=task, jobs=jobs, messages=messages, decisions=[], trigger=approval, mr_guard=None, inputs=rows
    )
    assert 'inputs' not in by_approval['trigger']


def test_the_cutting_steps_keep_the_inputs(books: dict[str, Playbook]) -> None:
    """inputs A3, R11 (orchestrator R31)."""
    data = big_input(results=1_000, messages=6_000, decisions=3_000, newest=40_000)
    files = [{'name': 'a.png', 'bytes': 7}]
    for message in data['messages']:
        message['inputs'] = files
    data['trigger']['inputs'] = files
    data['task']['spec'] = 's' * 90_000
    data['trigger']['text'] = 't' * 60_000
    sent, failure = shrink(data)
    assert failure is None
    assert len(sent['shrunk']) >= 5
    assert all(message['inputs'] == files for message in sent['messages'])
    assert sent['trigger']['inputs'] == files


def test_an_input_that_cannot_be_shrunk_enough_is_a_failed_call() -> None:
    data = big_input()
    data['playbook'] = {'prose': 'p' * (INPUT_CAP + 1)}  # nothing of R31 cuts the playbook
    sent, failure = shrink(data)
    assert failure == TOO_LONG == 'the input is above 100,000 characters'
    assert sent['shrunk']


def test_the_second_input_adds_the_first_decision_and_shrinks_as_a_whole() -> None:
    """R35: the first decision and its verdict are added, and R31's steps apply to that input as a whole."""
    first = {'action': 'start_job', 'reason': 'r', 'template': 'forbidden'}
    data = big_input(results=6_000)
    assert len(serialize(data)) < INPUT_CAP  # the first input fits ...
    second = with_broken(data, first, None, "template: 'forbidden' is not a template")
    second['broken']['decision']['notes'] = 'n' * 50_000  # ... and the second doesn't
    assert second['broken']['instruction'] == (
        "Your decision broke a guard: template: 'forbidden' is not a template. Decide again."
    )
    sent, failure = shrink(second)
    assert failure is None
    assert sent['shrunk'] == ["the older jobs' result fields, oldest first"]
    assert len(serialize(sent)) <= INPUT_CAP
    assert with_broken(data, None, 'stopped after 60 s', 'call: stopped after 60 s')['broken']['decision'] == {
        'failure': 'stopped after 60 s'
    }


# --- R32: the call, through a stub `claude` ---


@pytest.fixture
def stub(tmp_path: Path) -> RouterStub:
    return RouterStub(tmp_path)


def call_of(stub: RouterStub, **kw: Any) -> RouterCall:
    values: dict[str, Any] = {
        'credential': ('CLAUDE_CODE_OAUTH_TOKEN', TOKEN),
        'onboarding': stub.onboarding,
        'claude': stub.claude,
    }
    values.update(kw)
    return RouterCall(**values)


async def test_the_calls_command_line_and_environment_exactly(stub: RouterStub, tmp_path: Path) -> None:
    """A13: R32's flags, the prompt on stdin, an empty working directory, a temporary HOME holding only the onboarding
    state, and five variables; both directories removed afterwards."""
    stub.decide({'action': 'complete', 'reason': 'r', 'summary': 's'}, cost=0.0012)
    result = await call_of(stub, path='/usr/bin:/bin')('the prompt', 'claude-haiku-5-5')
    assert (result.output, result.failure, result.cost_usd) == (
        {'action': 'complete', 'reason': 'r', 'summary': 's'},
        None,
        0.0012,
    )
    [record] = stub.calls()
    assert record['argv'] == command('claude-haiku-5-5')[1:]
    assert record['argv'] == [
        '-p',
        '--model',
        'claude-haiku-5-5',
        '--tools',
        '',
        '--json-schema',
        DECISION_SCHEMA_JSON,
        '--no-session-persistence',
        '--strict-mcp-config',
        '--output-format',
        'json',
        '--settings',
        '{"disableAllHooks": true, "env": {"CLAUDE_CODE_EFFORT_LEVEL": "low"}}',
        '--effort',
        'low',
    ]
    assert json.loads(SETTINGS) == {'disableAllHooks': True, 'env': {'CLAUDE_CODE_EFFORT_LEVEL': 'low'}}
    assert record['stdin'] == 'the prompt'
    env = record['env']
    assert set(env) - {'PWD', 'SHLVL', '_', 'LC_CTYPE'} == {
        'HOME',
        'PATH',
        'CLAUDE_CODE_OAUTH_TOKEN',
        'CLAUDE_CODE_DISABLE_AUTO_MEMORY',
        'DISABLE_AUTOUPDATER',
    }
    assert (env['PATH'], env['CLAUDE_CODE_OAUTH_TOKEN']) == ('/usr/bin:/bin', TOKEN)
    assert (env['CLAUDE_CODE_DISABLE_AUTO_MEMORY'], env['DISABLE_AUTOUPDATER']) == ('1', '1')
    assert record['home_entries'] == ['.claude.json']
    assert record['home_claude_json'] == stub.onboarding.read_text()
    assert record['cwd_entries'] == []
    assert record['cwd'] != env['HOME']
    assert not Path(record['cwd']).exists()
    assert not Path(env['HOME']).exists()


async def test_an_array_output_gives_its_last_element(stub: RouterStub) -> None:
    stub.answer({'decision': {'action': 'fail', 'reason': 'r'}, 'array': True, 'cost': 0.002})
    result = await call_of(stub)('p', 'm')
    assert (result.output, result.cost_usd) == ({'action': 'fail', 'reason': 'r'}, 0.002)
    assert result_of('[{"type": "system"}, {"type": "result", "structured_output": 1}]') == {
        'type': 'result',
        'structured_output': 1,
    }
    assert result_of('[]') is None
    assert result_of('not json') is None


@pytest.mark.parametrize(
    ('answer', 'failure'),
    [
        ({'exit_code': 2, 'raw': '', 'stderr': f'boom with {TOKEN}'}, 'claude exited 2: boom with ***'),
        ({'raw': 'no json here'}, 'no result message in the output: no json here'),
        ({'raw': '{"type": "system"}'}, 'no result message in the output'),
        ({'subtype': 'error_max_turns', 'result': 'the turns ran out'}, 'the call ended error_max_turns'),
        ({'decision': {'action': 'fail'}, 'no_output': True, 'result': 'I could not'}, 'no structured_output: I could'),
    ],
)
async def test_a_failed_call(stub: RouterStub, answer: dict[str, Any], failure: str) -> None:
    """R32: an exit other than 0, no result, a subtype other than `success`, no `structured_output`: the call failed,
    and the token never reaches its detail."""
    stub.answer(answer)
    result = await call_of(stub)('p', 'm')
    assert result.output is None
    assert result.failure is not None
    assert result.failure.startswith(failure)
    assert TOKEN not in result.failure


KEY = 'sk-ant-secret-ABCDEFGH'  # a fake API key


async def test_the_calls_environment_with_the_api_key(stub: RouterStub) -> None:
    """R32, R40: the API key given."""
    stub.decide({'action': 'fail', 'reason': 'r'})
    result = await call_of(stub, credential=('ANTHROPIC_API_KEY', KEY), path='/usr/bin:/bin')('p', 'claude-haiku-5-5')
    assert result.failure is None
    [record] = stub.calls()
    env = record['env']
    assert set(env) - {'PWD', 'SHLVL', '_', 'LC_CTYPE'} == {
        'HOME',
        'PATH',
        'ANTHROPIC_API_KEY',
        'CLAUDE_CODE_DISABLE_AUTO_MEMORY',
        'DISABLE_AUTOUPDATER',
    }
    assert (env['PATH'], env['ANTHROPIC_API_KEY']) == ('/usr/bin:/bin', KEY)


@pytest.mark.parametrize(
    ('answer', 'failure'),
    [
        ({'exit_code': 2, 'raw': '', 'stderr': f'boom with {KEY}'}, 'claude exited 2: boom with ***'),
        ({'subtype': 'error_during_execution', 'result': f'refused {KEY}'}, 'the call ended error_during_execution: '),
    ],
)
async def test_a_failed_call_redacts_the_api_key(stub: RouterStub, answer: dict[str, Any], failure: str) -> None:
    """R32, R40: the API key given, in a failed call's stderr and in its result."""
    stub.answer(answer)
    result = await call_of(stub, credential=('ANTHROPIC_API_KEY', KEY))('p', 'm')
    assert result.failure is not None
    assert result.failure.startswith(failure)
    assert '***' in result.failure
    assert KEY not in result.failure


async def test_a_call_past_its_time_is_stopped(stub: RouterStub) -> None:
    """R32: SIGINT at the timeout, SIGKILL 5 seconds later (here 1 and 2), only if the call is still there; a failed
    call either way."""
    stub.answer({'sleep_s': 30, 'decision': {'action': 'fail', 'reason': 'r'}})
    started = time.monotonic()
    result = await call_of(stub, timeout_s=1, stop_grace_s=2)('p', 'm')
    took = time.monotonic() - started
    assert result.failure == 'stopped after 1 s'
    assert stub.signals() == ['INT']  # the SIGINT first
    assert took < 3  # and the call ended at it, before the SIGKILL was due
    stub.answer({'sleep_s': 30, 'ignore_sigint': True, 'decision': {'action': 'fail', 'reason': 'r'}})
    started = time.monotonic()
    result = await call_of(stub, timeout_s=1, stop_grace_s=2)('p', 'm')
    took = time.monotonic() - started
    assert result.failure == 'stopped after 1 s'
    assert stub.signals() == ['INT', 'INT']
    assert 3 <= took < 8  # the SIGKILL only after the grace


async def test_the_sigkill_after_the_grace_ends_what_the_call_started(stub: RouterStub) -> None:
    """R32: a call that ignores its SIGINT is killed with its process group, so a process it started ends too, even
    one that holds none of its pipes."""
    stub.answer({'sleep_s': 30, 'ignore_sigint': True, 'child': True, 'decision': {'action': 'fail', 'reason': 'r'}})
    pid_file = stub.dir / 'child.pid'
    try:
        result = await call_of(stub, timeout_s=1, stop_grace_s=1)('p', 'm')
        assert result.failure == 'stopped after 1 s'
        assert ended(int(pid_file.read_text()))
    finally:
        kill_if_alive(pid_file)


async def test_a_call_that_cannot_start_is_a_failed_call(stub: RouterStub, tmp_path: Path) -> None:
    result = await call_of(stub, claude=str(tmp_path / 'missing'))('p', 'm')
    assert result.failure is not None
    assert result.failure.startswith('the call could not run')


def failing_mkdtemp(root: Path, failing: int, made: list[Path]) -> Any:
    """`tempfile.mkdtemp` as `TemporaryDirectory` calls it, making its folders under `root`, the `failing`th failing
    with ENOSPC; `made` holds the folders it made."""

    def mkdtemp(suffix: str | None, prefix: str, parent: str | None) -> str:
        if len(made) + 1 == failing:
            raise OSError(28, 'No space left on device')
        made.append(root / f'{prefix}{len(made)}')
        made[-1].mkdir()
        return str(made[-1])

    return mkdtemp


@pytest.mark.parametrize('failing', [1, 2], ids=['cwd', 'home'])
async def test_a_call_whose_temporary_folder_cannot_be_made_is_a_failed_call(
    stub: RouterStub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: int
) -> None:
    """R32: a temporary folder that can't be made, the working directory or `HOME`, fails the call as any other
    `OSError` does, before `claude` runs, and a folder made before it is removed."""
    root = tmp_path / 'tmp'
    root.mkdir()
    made: list[Path] = []
    stub.decide({'action': 'fail', 'reason': 'r'})
    monkeypatch.setattr(tempfile, 'mkdtemp', failing_mkdtemp(root, failing, made))
    result = await call_of(stub)('p', 'm')
    monkeypatch.undo()
    assert (result.output, result.failure) == (None, 'the call could not run: [Errno 28] No space left on device')
    assert stub.calls() == []
    assert len(made) == failing - 1
    assert list(root.iterdir()) == []


async def test_claude_version(stub: RouterStub, tmp_path: Path) -> None:
    assert await claude_version(stub.claude) == '2.1.316'
    assert await claude_version(str(tmp_path / 'missing')) == 'unknown'


# --- R33: the guards ---


def facts(*jobs: tuple[str, str, bool]) -> list[JobFact]:
    return [JobFact(uuid4(), template, state, reported) for template, state, reported in jobs]


def test_guard_2_the_template(books: dict[str, Playbook]) -> None:
    book = books['software-change']
    jobs = facts(('shape', 'finished', True), ('plan', 'failed', False), ('plan', 'finished', True))
    start = Decision(action='start_job', reason='r', template='plan')
    assert check_template(start, book, jobs).ok
    assert check_template(start.model_copy(update={'template': 'deploy'}), book, jobs).text.startswith(
        "template: 'deploy' is not a template of playbook software-change"
    )
    research = Decision(action='start_job', reason='r', template='research', params={})
    assert "'question' is a required property" in check_template(research, book, jobs).text
    ask = Decision(action='start_job', reason='r', template='ask', params={'question': 'why?'})
    assert check_template(ask, book, jobs).text == 'template: ask forks a session: source_job is missing'
    assert check_template(ask.model_copy(update={'source_job': jobs[0].id}), book, jobs).ok
    no_session = check_template(ask.model_copy(update={'source_job': jobs[1].id}), book, jobs)
    assert 'reported no session' in no_session.text
    stranger = check_template(ask.model_copy(update={'source_job': uuid4()}), book, jobs)
    assert 'is not a job of the task' in stranger.text
    running = facts(('shape', 'running', True))
    assert 'is running' in check_template(ask.model_copy(update={'source_job': running[0].id}), book, running).text


def test_guard_2_an_approve_job(books: dict[str, Playbook]) -> None:
    book = books['software-change']
    jobs = facts(('shape', 'finished', True), ('shape', 'finished', True), ('implement', 'finished', True))
    ask = Decision(action='ask_user', reason='r', question='ok?', approve_job=jobs[1].id)
    assert check_template(ask, book, jobs).ok
    assert (
        'not the newest shape job'
        in check_template(ask.model_copy(update={'approve_job': jobs[0].id}), book, jobs).text
    )
    implement = check_template(ask.model_copy(update={'approve_job': jobs[2].id}), book, jobs)
    assert 'only a job of plan, shape is approved' in implement.text
    failed = facts(('plan', 'failed', True))
    assert (
        'is failed, not finished'
        in check_template(ask.model_copy(update={'approve_job': failed[0].id}), book, failed).text
    )
    assert check_template(ask.model_copy(update={'approve_job': None}), book, jobs).ok  # a question that approves none


def test_guard_3_the_limits(books: dict[str, Playbook]) -> None:
    book = books['test-flow']  # 6 jobs, $1
    clock = Clock()
    task = task_row(clock(), playbook='test-flow', template=None)
    rows = [job_row(task.id, clock(), template='count', state='finished') for _ in range(5)]
    start = Decision(action='start_job', reason='r', template='confirm')
    assert check_limit(start, book, rows, 0.5).ok
    assert check_limit(start, book, rows, 1.0).text == 'limit: the stint cost $1.00, the limit is $1.00'
    rows.append(job_row(task.id, clock(), template='count', state='finished'))
    assert check_limit(start, book, rows, 0.5).text == 'limit: the stint has 6 jobs, the limit is 6'
    review = books['software-change']
    reviews = [job_row(task.id, clock(), template='review', state='finished') for _ in range(5)]
    assert check_limit(start.model_copy(update={'template': 'review'}), review, reviews, 0).text == (
        'limit: the stint has 5 review jobs, the limit is 5'
    )
    assert check_limit(Decision(action='ask_user', reason='r', question='q'), book, rows, 9).ok


def at_a_limit(limit: str) -> tuple[Any, list[Any], Decision, str]:
    """A software-change task at one of its limits (playbooks D8, D13): 5 review jobs, 40 jobs, or $100; the decision
    that the limit refuses, and the verdict."""
    clock = Clock()
    task = task_row(clock(), playbook='software-change', template=None, cost_usd=100.0 if limit == 'cost' else 20.0)
    templates = {
        'review': ['review'] * 5,
        'jobs': ['shape'] * 20 + ['research', 'ask'] * 5 + ['review', 'fix'] * 5,
        'cost': ['review'],
    }[limit]
    jobs = [job_row(task.id, clock(), template=t, state='finished') for t in templates]
    start = Decision(action='start_job', reason='r', template='plan' if limit == 'jobs' else 'review')
    verdict = {
        'review': 'limit: the stint has 5 review jobs, the limit is 5',
        'jobs': 'limit: the stint has 40 jobs, the limit is 40',
        'cost': 'limit: the stint cost $100.00, the limit is $100.00',
    }[limit]
    return task, jobs, start, verdict


@pytest.mark.parametrize('limit', ['review', 'jobs', 'cost'])
def test_guard_3_and_left_count_the_stint(books: dict[str, Playbook], limit: str) -> None:
    """R33.3, R31, R41 (orchestrator A14): software-change at each limit, in its first stint and in a later one."""
    book = books['software-change']
    task, jobs, start, verdict = at_a_limit(limit)

    def guard(task: Any) -> str:
        return check_limit(start, book, stint_jobs(jobs, task.stint_started_at), task.stint_cost_usd).text

    assert guard(task) == verdict
    started = jobs[-1].created_at + timedelta(seconds=1)
    later_task = task.model_copy(update={'stint_started_at': started, 'stint_base_cost_usd': task.cost_usd})
    assert guard(later_task) == 'ok'
    trigger = Trigger.model_validate({'kind': 'reply', 'message_id': str(uuid4())})
    data = build_input(book, task=later_task, jobs=jobs, messages=[], decisions=[], trigger=trigger, mr_guard=None)
    limits = book.front.limits
    assert data['task']['left'] == {
        'jobs': limits.max_jobs,
        'cost_usd': limits.max_cost_usd,
        'per_template': dict(limits.per_template),
    }
    assert len(data['history']) == len(jobs)  # the router still sees the whole history (R31)
    assert data['task']['stint_started_at'] == started.isoformat()


def test_the_stints_cost_counts_from_its_start(books: dict[str, Playbook]) -> None:
    """R41, R37, R31, playbooks R8 (orchestrator A14): a base of $100, the task at $100.5, and a job created at the
    stint's start."""
    book = books['software-change']
    clock = Clock()
    task = task_row(clock(), playbook='software-change', template=None, cost_usd=100.5)
    old = job_row(task.id, clock(), template='review', state='finished', cost_usd=100.0)
    started = clock()
    task = task.model_copy(update={'stint_started_at': started, 'stint_base_cost_usd': 100.0})
    new = job_row(task.id, started, template='fix', state='finished', cost_usd=0.5)  # R41: at its start, the stint's
    start = Decision(action='start_job', reason='r', template='review')
    assert check_limit(start, book, stint_jobs([old, new], task.stint_started_at), task.stint_cost_usd).ok
    trigger = Trigger.model_validate({'kind': 'result', 'job_id': str(new.id), 'attempt': 1})
    data = build_input(book, task=task, jobs=[old, new], messages=[], decisions=[], trigger=trigger, mr_guard=None)
    assert (data['task']['cost_usd'], data['task']['stint_cost_usd']) == (100.5, 0.5)
    limits = book.front.limits
    assert limits.max_jobs is not None
    assert limits.max_cost_usd is not None
    assert data['task']['left']['cost_usd'] == limits.max_cost_usd - 0.5
    assert data['task']['left']['jobs'] == limits.max_jobs - 1  # the stint's one job
    assert data['task']['left']['per_template']['review'] == limits.per_template['review']  # the earlier stint's
    assert budget(None, book, task) == pytest.approx(limits.max_cost_usd - 0.5)


def test_guard_4_the_approvals(books: dict[str, Playbook]) -> None:
    book = books['software-change']
    clock = Clock()
    task = task_row(clock(), playbook='software-change', template=None)
    shape = job_row(task.id, clock(), template='shape', state='finished')
    plan = job_row(task.id, clock(), template='plan', state='finished')
    jobs = [shape, plan]
    taken = clock()

    def answer(job_id: Any, approved: bool, taken_at: Any = taken, **kw: Any) -> Any:
        return message_row(
            task.id, clock(), kind='approval', approved=approved, approves_job_id=job_id, taken_at=taken_at, **kw
        )

    implement = Decision(action='start_job', reason='r', template='implement')
    assert check_approval(implement, book, jobs, []).text.endswith(f'{str(plan.id)[:8]}: the user has not approved it')
    assert check_approval(implement, book, jobs, [answer(plan.id, True)]).ok
    verdict = check_approval(implement, book, jobs, [answer(plan.id, True), answer(plan.id, False)])
    assert (verdict.guard, verdict.approval_after) == ('approval', 'plan')
    assert verdict.text.endswith('rejected it')
    assert not check_approval(implement, book, jobs, [answer(shape.id, True)]).ok  # an earlier job's
    assert not check_approval(implement, book, jobs, [answer(None, True)]).ok  # of no job
    assert not check_approval(implement, book, jobs, [answer(plan.id, True, refused=True)]).ok
    assert not check_approval(implement, book, jobs, [answer(plan.id, True, taken_at=None)]).ok  # never taken
    later = job_row(task.id, clock(), template='plan', state='failed')
    verdict = check_approval(implement, book, [*jobs, later], [answer(plan.id, True)])
    assert verdict.text.endswith('which is failed')  # the newest plan failed
    plan_decision = Decision(action='start_job', reason='r', template='plan')
    assert check_approval(plan_decision, book, [], []).text == (
        'approval: plan needs an approved shape job: there is none'
    )
    assert check_approval(Decision(action='fail', reason='r'), book, [], []).ok


def test_guard_4_follows_the_playbooks_approval_rules(books: dict[str, Playbook], tmp_path: Path) -> None:
    """playbooks D23: a copy of software-change without `{before: implement, after: plan}` starts an implement after
    a finished plan nobody approved; software-change's own approvals refuse it, as guard 4 always did."""
    import shutil

    folder = tmp_path / 'software-change'
    shutil.copytree(ROOT / 'playbooks' / 'software-change', folder)
    playbook_md = folder / 'playbook.md'
    rule = '  - {before: implement, after: plan}\n'
    assert rule in playbook_md.read_text()
    playbook_md.write_text(playbook_md.read_text().replace(rule, ''))
    variant = load_playbooks(tmp_path)['software-change']
    assert [(a.before, a.after) for a in variant.front.approvals] == [('plan', 'shape'), ('fix', 'plan')]
    clock = Clock()
    task = task_row(clock(), playbook='software-change', template=None)
    jobs = [
        job_row(task.id, clock(), template='shape', state='finished'),
        job_row(task.id, clock(), template='plan', state='finished'),
    ]
    implement = Decision(action='start_job', reason='r', template='implement')
    assert check_approval(implement, variant, jobs, []).ok
    own = check_approval(implement, books['software-change'], jobs, [])
    assert (own.guard, own.approval_after) == ('approval', 'plan')
    fix = check_approval(implement.model_copy(update={'template': 'fix'}), variant, jobs, [])
    assert (fix.guard, fix.approval_after) == ('approval', 'plan')  # the rules that stand still hold


@pytest.mark.parametrize('text', ['ENG-12', 'eng-12-fix', 'fix_eng-12', 'eng-12_fix', 'Fix (Eng-7) now'])
def test_the_mr_guard_finds_a_linear_issue(text: str) -> None:
    """R36, A12: in each of the `mr_fields`, in any case, `_` no word boundary."""
    for field in ('branch', 'mr_title', 'mr_description'):
        result = {'branch': 'factory/abcd1234', 'mr_title': 'Fix it', 'mr_description': 'Body.', field: text}
        found = mr_violations(result, ['branch', 'mr_title', 'mr_description'], ['ENG'])
        assert len(found) == 1
        assert found[0].startswith(f'{field} names ')


@pytest.mark.parametrize('text', ['UTF-8', 'SHA-256', 'XENG-12', 'ENG-', 'ENGINE-12', 'eng12'])
def test_the_mr_guard_passes_other_words(text: str) -> None:
    assert mr_violations({'mr_title': text}, ['mr_title'], ['ENG']) == []


def test_the_mr_guard_reads_every_key_and_nested_strings_but_the_tasks_own() -> None:
    assert mr_violations({'mr_title': ['a', {'b': 'OPS-3'}]}, ['mr_title'], ['ENG', 'OPS']) == ['mr_title names OPS-3']
    assert mr_violations({'mr_title': 'ENG-5 and ENG-6'}, ['mr_title'], ['ENG'], own_issue='eng-5') == [
        'mr_title names ENG-6'
    ]
    assert mr_violations({'other': 'ENG-5'}, ['mr_title'], ['ENG']) == []


def test_the_mr_verdict_is_on_the_newest_result_with_mr_fields(books: dict[str, Playbook]) -> None:
    book = books['software-change']
    clock = Clock()
    task = task_row(clock(), playbook='software-change', template=None)
    result = {'branch': 'factory/x', 'mr_title': 'Fix ENG-9', 'mr_description': 'd'}
    implement = job_row(task.id, clock(), template='implement', state='finished', result=result)
    review = job_row(task.id, clock(), template='review', state='finished', result={})
    verdict = mr_verdict(book, [implement, review], ['ENG'])
    assert verdict == {
        'job_id': str(implement.id),
        'template': 'implement',
        'verdict': 'violation',
        'violations': ['mr_title names ENG-9'],
    }
    fixed = job_row(task.id, clock(), template='fix', state='finished', result={**result, 'mr_title': 'Fix it'})
    failed = job_row(task.id, clock(), template='fix', state='failed')
    assert mr_verdict(book, [implement, review, fixed, failed], ['ENG'])['verdict'] == 'ok'  # type: ignore[index]
    assert mr_verdict(book, [review], ['ENG']) is None
    complete = Decision(action='complete', reason='r', summary='s')
    assert check_mr(complete, verdict).text == f'mr: job {str(implement.id)[:8]} (implement): mr_title names ENG-9'
    assert check_mr(complete, None).ok
    assert check_mr(Decision(action='ask_user', reason='r', question='q'), verdict).ok


# --- R40: the env file ---


def test_the_env_files_format(tmp_path: Path) -> None:
    text = (
        '# a comment\n\nGITHUB_TOKEN=gh-1\nexport CLAUDE_CODE_OAUTH_TOKEN="oa \\"2\\""\nX_KEY=\'lit $x\'\n'
        'PLAIN=value # a comment\nEMPTY=\nnot a line\n'
        # R40: a quoted value ends at its closing quote; a comment after it is passed over
        'QUOTED="tok" # a note\nSINGLE=\'lit # in\'  # a note\n'
    )
    assert parse_env(text) == {
        'GITHUB_TOKEN': 'gh-1',
        'CLAUDE_CODE_OAUTH_TOKEN': 'oa "2"',
        'X_KEY': 'lit $x',
        'PLAIN': 'value',
        'EMPTY': '',
        'QUOTED': 'tok',
        'SINGLE': 'lit # in',
    }
    path = tmp_path / '.env.docker'
    path.write_text(text)
    assert read_env_file(path, ['CLAUDE_CODE_OAUTH_TOKEN']) == {'CLAUDE_CODE_OAUTH_TOKEN': 'oa "2"'}
    assert read_env_file(path, ['CLAUDE_CODE_OAUTH_TOKEN'], ['GITHUB_TOKEN', 'MISSING']) == {
        'CLAUDE_CODE_OAUTH_TOKEN': 'oa "2"',
        'GITHUB_TOKEN': 'gh-1',
    }
    with pytest.raises(EnvFileError, match='has no EMPTY, MISSING') as raised:
        read_env_file(path, ['EMPTY', 'MISSING', 'GITHUB_TOKEN'])
    assert 'gh-1' not in str(raised.value)
    with pytest.raises(EnvFileError, match='cannot be read'):
        read_env_file(tmp_path / 'nothing', ['X'])


def test_the_router_names_no_contract_change() -> None:
    """The router's call needs nothing of the contracts but what M3's D7 to D9 added (orchestrator Stops)."""
    assert c.CONTRACT_VERSION == 1
    assert os.path.exists(FRAME_PATH)


# --- the attempt (R31 to R33, R35): one function for the orchestrator and `srt replay` ---


class FakeCall:
    """The router's call: records each prompt and model, and answers `output` at `cost`."""

    def __init__(self, output: Any = None, failure: str | None = None, cost: float = 0.25) -> None:
        self.result = CallResult(output, failure, cost, 1.0)
        self.calls: list[tuple[str, str]] = []

    async def __call__(self, prompt_text: str, model: str) -> CallResult:
        self.calls.append((prompt_text, model))
        return self.result


COMPLETE = {'action': 'complete', 'reason': 'the rule', 'summary': 'Done.'}


async def test_an_input_too_long_is_a_failed_call_never_made() -> None:
    """R31: an input still too long after the cap's steps is a failed call; the call isn't made, and no check runs."""
    call = FakeCall(COMPLETE)
    attempt = await make_attempt({'trigger': {'text': 'x'}, 'big': 'y' * 200_000}, call, 'm', [never])
    assert (call.calls, attempt.verdict.text, attempt.result.cost_usd) == ([], f'call: {TOO_LONG}', None)


def never(decision: Decision, cost: float) -> Verdict:
    raise AssertionError('a check ran')


async def test_a_failed_call_and_an_output_that_doesnt_validate_are_guard_1s() -> None:
    """R32, R33.1: the call's failure, or a decision that doesn't validate, is the verdict; no check runs."""
    failed = await make_attempt({}, FakeCall(failure='claude exited 2'), 'm', [never])
    assert (failed.verdict.text, failed.decision) == ('call: claude exited 2', None)
    broken = await make_attempt({}, FakeCall({'action': 'start_job', 'reason': 'r'}), 'm', [never])
    assert (broken.verdict.guard, broken.decision, broken.result.output) == (
        'call',
        None,
        {'action': 'start_job', 'reason': 'r'},
    )


async def test_the_checks_run_in_order_and_the_first_that_fails_is_the_verdict() -> None:
    """R33: the call's prompt is the frame and the input sent, with the given model; each check gets the decision and
    the call's cost (guard 3 counts it); the first failing verdict wins, and those after it don't run."""
    call = FakeCall(COMPLETE, cost=0.25)
    seen: list[tuple[str, float]] = []

    def passing(decision: Decision, cost: float) -> Verdict:
        seen.append((decision.action, cost))
        return Verdict()

    attempt = await make_attempt(
        {'task': {}}, call, 'claude-haiku-5-5', [passing, lambda d, c: Verdict('limit', 'x'), never]
    )
    assert call.calls == [(prompt(attempt.sent), 'claude-haiku-5-5')]
    assert (seen, attempt.verdict.text, attempt.decision is not None) == ([('complete', 0.25)], 'limit: x', True)
    ok = await make_attempt({}, call, 'm', [passing])
    assert (ok.verdict.ok, ok.rendered) == (True, None)


async def test_a_rendered_job_passes_and_is_kept() -> None:
    """R33.5, R34: the render check passes with the job it rendered, which the attempt keeps; a later check still
    runs, and when it fails the attempt keeps no job."""
    job = RenderedJob(None, 'plan', 'plan', {}, uuid4(), None)  # type: ignore[arg-type]
    call = FakeCall(COMPLETE)
    ok = await make_attempt({}, call, 'm', [lambda d, c: job, lambda d, c: Verdict()])
    assert (ok.verdict.ok, ok.rendered) == (True, job)
    refused = await make_attempt({}, call, 'm', [lambda d, c: job, lambda d, c: Verdict('mr', 'x')])
    assert (refused.verdict.text, refused.rendered) == ('mr: x', None)
