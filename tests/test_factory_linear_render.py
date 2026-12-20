"""What a task posts (docs/specs/linear.md A6: R28 and R29), from a timeline as data: `render.plan` is pure, so most of
these build a `TaskView` from the fake API's timeline and look at the posts it lists. Each row of R29's mapping comes
from tests/factory_samples.py's results. The issue's moves (R28 items 1 and 6, D7, D29) run over the client, the
poster and the fake Linear, which takes only a move to the team's first started state or one forward to its In Review
state; and `issueUpdate` is written once in `src/`."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from shibui_runtime.factory.api_models import DecisionDetail
from shibui_runtime.factory.linear.client import GRAPHQL_URL
from shibui_runtime.factory.linear.client import MOVABLE
from shibui_runtime.factory.linear.client import LinearClient
from shibui_runtime.factory.linear.client import LinearGraphQLError
from shibui_runtime.factory.linear.posts import HOLD_S
from shibui_runtime.factory.linear.posts import Poster
from shibui_runtime.factory.linear.posts import comment_key
from shibui_runtime.factory.linear.posts import end_key
from shibui_runtime.factory.linear.posts import in_review_key
from shibui_runtime.factory.linear.posts import line_key
from shibui_runtime.factory.linear.posts import mr_key
from shibui_runtime.factory.linear.posts import options_key
from shibui_runtime.factory.linear.posts import question_key
from shibui_runtime.factory.linear.posts import started_key
from shibui_runtime.factory.linear.record import MemoryLinearRecord
from shibui_runtime.factory.linear.render import APPROVE_IT
from shibui_runtime.factory.linear.render import DONE
from shibui_runtime.factory.linear.render import DONE_LINE
from shibui_runtime.factory.linear.render import FAILED_LINE
from shibui_runtime.factory.linear.render import STOPPED
from shibui_runtime.factory.linear.render import Activity
from shibui_runtime.factory.linear.render import Comment
from shibui_runtime.factory.linear.render import ExternalUrl
from shibui_runtime.factory.linear.render import Move
from shibui_runtime.factory.linear.render import Post
from shibui_runtime.factory.linear.render import comment
from shibui_runtime.factory.linear.render import done_summary
from shibui_runtime.factory.linear.render import job_line
from shibui_runtime.factory.linear.render import plan
from shibui_runtime.factory.linear.timeline import TaskView
from shibui_runtime.factory.testing import T0
from shibui_runtime.factory.testing import Clock
from tests.factory_linear import CLIENT_ID
from tests.factory_linear import CLIENT_SECRET
from tests.factory_linear import FIRST_STARTED
from tests.factory_linear import IN_REVIEW_STATE
from tests.factory_linear import STATE_OF_TYPE
from tests.factory_linear import TEAM_STATES
from tests.factory_linear import FakeLinear
from tests.factory_linear import decision_detail
from tests.factory_linear import decision_view
from tests.factory_linear import job_view
from tests.factory_linear import message_view
from tests.factory_linear import timeline
from tests.factory_samples import disposition
from tests.factory_samples import finding
from tests.factory_samples import fix_result
from tests.factory_samples import review_result
from tests.factory_samples import sample

ROOT = Path(__file__).resolve().parent.parent
TASK = UUID('7a5c0e1f-0000-4000-8000-000000000001')
JOB = UUID('0b1c2d3e-0000-4000-8000-000000000002')
SESSION_URL = 'https://linear.app/acme/agent-session/session-1'
TAIL = f'\n\nReply in the agent chat: {SESSION_URL}'
MR_1 = 'https://gitlab.com/example-org/runtime/-/merge_requests/99'
MR_2 = 'https://gitlab.com/example-org/runtime/-/merge_requests/100'
HEAD = '**{template}** job 0b1c2d3e, task 7a5c0e1f'


def task(state: str = 'running', **fields: Any) -> TaskView:
    return TaskView.model_validate(timeline(TASK, state=state, **fields))


def posts(view: TaskView, *, summary: str | None = None, recorded: frozenset[str] = frozenset()) -> list[Post]:
    return plan(view, session_url=SESSION_URL, summary=summary, recorded=lambda key: key in recorded)


def keys(found: list[Post]) -> list[str]:
    return [post.key for post in found]


def approval(job: dict[str, Any], approved: bool = True, **fields: Any) -> dict[str, Any]:
    return message_view('approval', approves_job_id=job['id'], approved=approved, **fields)


# --- R29: each row of the mapping ---

ROWS: dict[str, str] = {
    'shape': 'Two questions.\n\n## The task\n…',
    'plan': 'The plan.',
    'implement': (
        f'**MR:** [Make srt session pull fail cleanly]({MR_1})\n\n**Checks:**\n- `make check`: exit 0\n\n'
        'Done; the review is next.'
    ),
    'review': (
        '**Counts:** code 1, test 0, docs 0, precision 0, wording 0\n\n**Extraction:** text\n\n'
        '**Reviewed:**\n```\n src/a.py | 2 +-\n```\n\n'
        '**Findings:**\n- `src/a.py:3` (code): an off-by-one. Failure scenario: the last item is lost'
    ),
    'fix': f'**Outcome:** fixed\n\n**Commit:** `{"d" * 40}`\n\n**Checks:**\n- `make check`: exit 0',
    'report': '## The factory report',
    'research': 'It does.\n\n**Sources:**\n- src/a.py:3',
    'ask': 'Because the spec says so.',
    'other': '```json\n{\n  "answer": "heron"\n}\n```',
}


@pytest.mark.parametrize('template', list(ROWS))
def test_each_row_of_the_mapping(template: str) -> None:
    """R29: each template's comment from its sample result: the line naming the template, the job and the task, its
    row's fields in the table's order, empty ones left out; "any other" as a JSON code block. The chat link is the
    post's tail, so R27's cut keeps it last."""
    job = job_view(template, result=sample(template), id=str(JOB))
    view = task('done', jobs=[job], messages=[approval(job)])  # an approval, for shape's and plan's
    [found] = [p for p in posts(view) if isinstance(p, Comment)]
    assert found.key == comment_key(JOB)
    assert found.body == f'{HEAD.format(template=template)}\n\n{ROWS[template]}'
    assert found.tail == TAIL


def test_a_job_without_a_template_takes_the_any_other_row() -> None:
    """R29: a job whose template is null takes the "any other" row."""
    job = job_view('x', result={'answer': 'heron'}, id=str(JOB)) | {'template': None}
    assert comment(task('done'), task('done', jobs=[job]).jobs[0]) == (
        f'**untemplated** job 0b1c2d3e, task 7a5c0e1f\n\n{ROWS["other"]}'
    )


def test_the_rows_lists_and_their_fields() -> None:
    """R29: `fix`'s dispositions and questions, `implement`'s questions, `review`'s suppressed findings and a finding
    without a line."""
    fix = fix_result(
        dispositions=[disposition('reject'), disposition('fix', file='src/b.py', evidence='')],
        questions=['Keep the flag?'],
        commit='',
        checks=[],
    )
    review = review_result(
        'c' * 40,
        [finding(summary='a typo.', kind='wording') | {'line': 0}],
        suppressed=[{'file': 'src/c.py', 'summary': 'an old name', 'matches': 'naming'}],
    )
    implement = sample('implement') | {'questions': ['Which repo?'], 'checks': [], 'handoff': ''}
    view = task('done', jobs=[job_view('fix', result=fix, id=str(JOB))])
    assert comment(view, view.jobs[0]) == (
        f'{HEAD.format(template="fix")}\n\n**Outcome:** fixed\n\n**Dispositions:**\n'
        '- an off-by-one (`src/a.py`): reject. pytest tests/test_a.py::test_last passes on master: the index is valid '
        'by contract\n- an off-by-one (`src/b.py`): fix.\n\n**Questions:**\n- Keep the flag?'
    )
    view = task('done', jobs=[job_view('review', result=review, id=str(JOB))])
    assert comment(view, view.jobs[0]).endswith(
        '**Findings:**\n- `src/a.py` (wording): a typo. Failure scenario: the last item is lost\n\n'
        '**Suppressed:**\n- `src/c.py`: an old name (matches naming)'
    )
    view = task('done', jobs=[job_view('implement', result=implement, id=str(JOB))])
    assert comment(view, view.jobs[0]) == (
        f'{HEAD.format(template="implement")}\n\n**MR:** [Make srt session pull fail cleanly]({MR_1})\n\n'
        '**Questions:**\n- Which repo?'
    )


def test_empty_and_absent_fields_are_left_out() -> None:
    """R29: an implement without an MR, checks, handoff or questions is its first line alone."""
    empty = {'branch': '', 'head': '', 'mr_url': '', 'mr_title': '', 'mr_description': '', 'checks': [], 'handoff': ''}
    view = task('done', jobs=[job_view('implement', result=empty | {'proposals': [], 'questions': []}, id=str(JOB))])
    assert comment(view, view.jobs[0]) == HEAD.format(template='implement')


def test_a_malformed_result_renders_without_raising() -> None:
    """R29: a field of an unexpected type is left out, so no result fails the pass."""
    broken = {
        'counts': 'many',
        'extraction': 3,
        'reviewed': None,
        'findings': ['x', {'file': 4, 'line': 'a'}],
        'suppressed': {},
    }
    view = task('done', jobs=[job_view('review', result=broken, id=str(JOB))])
    assert comment(view, view.jobs[0]) == HEAD.format(template='review')
    view = task('done', jobs=[job_view('fix', result={'checks': [1, {'command': 3}], 'outcome': ['x']}, id=str(JOB))])
    assert comment(view, view.jobs[0]) == HEAD.format(template='fix')
    assert job_line(view.jobs[0]) == 'fix job 0b1c2d3e: finished'


def test_a_long_backtick_run_gets_a_longer_fence() -> None:
    view = task('done', jobs=[job_view('other', result={'a': '````'}, id=str(JOB))])
    assert '`````json\n' in comment(view, view.jobs[0])


# --- R28 item 2: the comments and the lines ---


def test_shape_and_plan_wait_for_their_approval() -> None:
    """R28 item 2, D9: a finished shape or plan job's comment only once an approval, `approved` true and not refused,
    names it; a rejected one never; a shape approved after a rejection once, the approved one."""
    rejected, approved = job_view('shape', result=sample('shape')), job_view('shape', result=sample('shape'))
    plan_job = job_view('plan', result=sample('plan'))
    jobs = [rejected, approved, plan_job]
    none = task('running', jobs=jobs)
    assert [p for p in posts(none) if isinstance(p, Comment)] == []
    messages = [
        approval(rejected, approved=False),
        approval(approved, refused=True),  # refused: it counts for nothing
        approval(plan_job, approved=False),
    ]
    assert [p for p in posts(task('running', jobs=jobs, messages=messages)) if isinstance(p, Comment)] == []
    messages += [approval(approved), approval(plan_job)]
    found = [p.key for p in posts(task('running', jobs=jobs, messages=messages)) if isinstance(p, Comment)]
    assert found == [comment_key(UUID(approved['id'])), comment_key(UUID(plan_job['id']))]


def test_a_failed_or_lost_job_has_a_line_and_no_comment() -> None:
    """R28 item 2: a failed or lost job has no comment (the router's question names it), and its line gives the
    reason."""
    failed = job_view('implement', 'failed', id=str(JOB), failure_reason='timeout', cost_usd=1.5)
    lost = job_view('review', 'lost', attempt=2)
    found = posts(task('waiting', jobs=[failed, lost]))
    assert [p for p in found if isinstance(p, Comment)] == []
    lines = [p for p in found if p.key.startswith('line:')]
    assert [(p.key, p.type, p.body) for p in lines] == [
        (line_key(JOB, 1), 'thought', 'implement job 0b1c2d3e: failed, $1.50, reason timeout'),
        (line_key(UUID(lost['id']), 2), 'thought', f'review job {lost["id"][:8]}: lost'),
    ]


def test_a_finished_job_without_a_result_has_its_line_only() -> None:
    found = posts(task('running', jobs=[job_view('implement', result=None, id=str(JOB))]))
    assert keys(found) == [started_key(TASK), line_key(JOB, 1)]


def test_the_job_lines_text() -> None:
    """R28 item 2, D17; playbooks D35."""
    review = job_view('review', result=sample('review'), id=str(JOB), cost_usd=1.2)
    fix = job_view('fix', result=sample('fix'), cost_usd=0.456)
    view = task('running', jobs=[review, fix, job_view('report', 'running'), job_view('ask', 'queued')])
    assert [p.body for p in posts(view) if p.key.startswith('line:')] == [
        'review job 0b1c2d3e: finished, $1.20, findings code 1, test 0, docs 0, precision 0, wording 0',
        f'fix job {fix["id"][:8]}: finished, $0.46, outcome fixed',
    ]
    untemplated = task(jobs=[job_view('x', id=str(JOB)) | {'template': None}]).jobs[0]
    assert job_line(untemplated) == 'untemplated job 0b1c2d3e: finished'


def test_no_job_line_once_the_current_end_is_recorded() -> None:
    """R28 item 2: a job a cancel didn't reach ends after the task's end: its comment and its MR link go out, its line
    and the end don't."""
    job = job_view('implement', result=sample('implement'), id=str(JOB))
    view = task('cancelled', jobs=[job])
    end = end_key(TASK, view.ended_at or T0)
    assert keys(posts(view)) == [started_key(TASK), comment_key(JOB), line_key(JOB, 1), mr_key(MR_1), end]
    assert keys(posts(view, recorded=frozenset({end}))) == [started_key(TASK), comment_key(JOB), mr_key(MR_1)]


# --- R28 items 3 and 4: the MRs, the question, the options ---


def test_two_mrs_in_a_session_both_kept() -> None:
    """R28 item 3: each finished implement job's MR, an `agentSessionUpdate` that adds it (the fake keeps both: R25,
    O1)."""
    first = job_view('implement', result=sample('implement'))
    second = job_view('implement', result=sample('implement') | {'mr_url': MR_2})
    links = [p for p in posts(task('running', jobs=[first, second])) if isinstance(p, ExternalUrl)]
    assert [(p.key, p.label, p.url) for p in links] == [(mr_key(MR_1), 'MR', MR_1), (mr_key(MR_2), 'MR', MR_2)]


def test_only_the_newest_question_only_while_waiting() -> None:
    """R28 item 4: the newest question, and no older one, which nobody waits on any more; none unless `waiting`."""
    old = message_view('question', T0, text='Which layout?')
    new = message_view('question', T0 + timedelta(hours=1), text='Which name?')
    found = posts(task('waiting', messages=[old, new]))
    assert [(p.key, p.type, p.body) for p in found if isinstance(p, Activity)] == [
        (question_key(UUID(new['id'])), 'elicitation', 'Which name?')
    ]
    for state in ('running', 'done', 'failed', 'cancelled'):
        assert not [p for p in posts(task(state, messages=[old, new])) if p.key.startswith('question:')], state


def test_the_spec_follows_a_shape_approval_question() -> None:
    """R28 item 4: a question that approves a `shape` job carries its spec after a blank line (D9); one that approves
    a `plan` job doesn't."""
    shape = job_view('shape', result=sample('shape'))
    plan_job = job_view('plan', result=sample('plan'))
    asked = message_view('question', text='Approve the spec?', approves_job_id=shape['id'])
    [question, _] = [
        p
        for p in posts(task('waiting', jobs=[shape], messages=[asked]))
        if isinstance(p, Activity) and p.type == 'elicitation'
    ]
    assert question.body == 'Approve the spec?\n\n## The task\n…'
    asked = message_view('question', text='Approve the plan?', approves_job_id=plan_job['id'])
    [question, _] = [
        p
        for p in posts(task('waiting', jobs=[plan_job], messages=[asked]))
        if isinstance(p, Activity) and p.type == 'elicitation'
    ]
    assert question.body == 'Approve the plan?'


def test_the_options_come_after_the_text_and_require_it() -> None:
    """R28 item 4: `options:<Q>`, a second elicitation with the select signal, right after the question's text and
    requiring its key, its options Approve, Reject and Stop (D21), in that order; none for a question that names no
    job."""
    shape = job_view('shape', result=sample('shape'))
    asked = message_view('question', approves_job_id=shape['id'])
    found = posts(task('waiting', jobs=[shape], messages=[asked]))
    question, options = found[-2:]
    assert question.key == question_key(UUID(asked['id']))
    assert (options.key, options.type, options.body, options.signal) == (
        options_key(UUID(asked['id'])),
        'elicitation',
        APPROVE_IT,
        'select',
    )
    assert options.signal_metadata == {
        'options': [
            {'label': 'Approve', 'value': '/approve'},
            {'label': 'Reject', 'value': '/reject'},
            {'label': 'Stop', 'value': '/stop'},
        ]
    }
    assert (question.requires, options.requires) == (None, question.key)
    plain = posts(task('waiting', messages=[message_view('question')]))
    assert not [p for p in plain if p.key.startswith('options:')]


# --- R28 item 5, R29: the ends ---


def end(view: TaskView, summary: str | None = None) -> Post:
    found = posts(view, summary=summary)[-1]
    assert found.key == end_key(TASK, view.ended_at or T0)
    return found


def test_each_end() -> None:
    """R29: `done` a `response` with the summary, its MR and the master line (D19), "Done." without an applied
    `complete`, no MR line without an MR; `cancelled` "Stopped." with the reason of a cancel from outside Linear;
    `failed` an `error` with the newest decision's reason, else the newest failed job's, and the new task line."""
    implement = [job_view('implement', result=sample('implement')), job_view('implement', result={'mr_url': MR_2})]
    done = end(task('done', jobs=implement), 'Fixed the pull.')
    assert (done.type, done.body) == ('response', f'Fixed the pull.\n\nMR: {MR_2}\n\n{DONE_LINE}')
    assert end(task('done')).body == f'{DONE}\n\n{DONE_LINE}'

    from_linear = message_view('cancel', text='Stopped in Linear', source='linear')
    stopped = end(task('cancelled', messages=[from_linear]))
    assert (stopped.type, stopped.body) == ('response', STOPPED)
    from_srt = message_view('cancel', text=' wrong repo ', source='api')
    assert end(task('cancelled', messages=[from_srt, from_linear])).body == f'{STOPPED}\n\nwrong repo'
    assert end(task('cancelled', messages=[message_view('cancel', text='', source='tui')])).body == STOPPED

    decisions = [decision_view('fail', reason='the review lost its findings twice')]
    failed_job = job_view('review', 'failed', failure_reason='timeout')
    failed = end(task('failed', decisions=decisions, jobs=[failed_job]))
    assert (failed.type, failed.body) == ('error', f'the review lost its findings twice\n\n{FAILED_LINE}')
    assert end(task('failed', jobs=[failed_job])).body == f'timeout\n\n{FAILED_LINE}'
    assert end(task('failed')).body == FAILED_LINE


def test_the_end_lines_name_the_seven_days() -> None:
    """R29, D24: the `done` and the `failed` end's lines, as R29 gives them (operator D36's 7 days)."""
    assert DONE_LINE == (
        'For 7 days, while the issue is open, a reply here goes on with this task, on its branch and MR; '
        '`/new <request>` starts a new task from master.'
    )
    assert FAILED_LINE == (
        'For 7 days, while the issue is open, a reply here goes on with this task; `/new <request>` starts a new one.'
    )


def test_done_summary_is_the_newest_applied_complete() -> None:
    """R29: the summary of the newest `complete` with the verdict `ok`."""

    def decisions(*items: dict[str, Any]) -> list[DecisionDetail]:
        return [DecisionDetail.model_validate(item) for item in items]

    found = decisions(
        decision_detail('complete', {'action': 'complete', 'summary': 'the first'}),
        decision_detail('start_job', {'action': 'start_job', 'template': 'fix'}),
        decision_detail('complete', {'action': 'complete', 'summary': 'the second'}),
        decision_detail('complete', {'action': 'complete', 'summary': 'broken'}, verdict='mr: ENG-1 in branch'),
    )
    assert done_summary(found) == 'the second'
    assert done_summary(decisions(decision_detail('start_job', {'action': 'start_job'}))) is None
    assert done_summary([]) is None


def test_a_task_that_ends_twice_has_two_end_keys() -> None:
    """R28 item 5: `end:<task>:<ended_at>`, so a task that ends again after a reply says so again; none while it
    runs again."""
    first = task('done', ended_at=T0)
    again = task('running', ended_at=None)
    second = task('done', ended_at=T0 + timedelta(hours=2))
    assert end(first).key != end(second).key
    assert not [p for p in posts(again) if p.key.startswith('end:')]


def test_the_order_of_the_posts() -> None:
    """R28: the move; per job, oldest first, its comment and its line; the MRs; the question and its options; the
    end once the task ended."""
    shape, plan_job = job_view('shape', result=sample('shape')), job_view('plan', result=sample('plan'))
    implement, review = job_view('implement', result=sample('implement')), job_view('review', result=sample('review'))
    jobs = [shape, plan_job, implement, review]
    asked = message_view('question', T0 + timedelta(hours=3), approves_job_id=None)
    messages = [approval(shape), approval(plan_job), asked]

    def ids(job: dict[str, Any]) -> UUID:
        return UUID(job['id'])

    per_job = [key for job in jobs for key in (comment_key(ids(job)), line_key(ids(job), 1))]
    assert keys(posts(task('waiting', jobs=jobs, messages=messages))) == [
        started_key(TASK),
        *per_job,
        mr_key(MR_1),
        question_key(UUID(asked['id'])),
    ]
    view = task('done', jobs=jobs, messages=messages)
    assert keys(posts(view)) == [started_key(TASK), *per_job, mr_key(MR_1), end_key(TASK, view.ended_at or T0)]


# --- R28 item 1: the issue's move (D7, D19) ---

ISSUE = 'issue-7'
SESSION = 'session-7'


@pytest.fixture
async def mover() -> AsyncIterator[tuple[FakeLinear, Poster, Clock]]:
    fake = FakeLinear()
    client = LinearClient(CLIENT_ID, CLIENT_SECRET, transport=fake.transport())
    clock = Clock()
    yield fake, Poster(client, MemoryLinearRecord(), clock), clock
    await client.close()
    assert fake.wrong_moves == []


@pytest.mark.parametrize('kind', [s['type'] for s in TEAM_STATES if s['id'] != 'state-review'])
async def test_the_issue_move_from_each_state_type(mover: tuple[FakeLinear, Poster, Clock], kind: str) -> None:
    """R28 item 1, D7, D19: from `triage`, `backlog` or `unstarted` to the team's started state with the lowest
    position (not the first listed); `started`, `completed`, `canceled` and `duplicate` stay. The key is recorded
    either way, and a second move sends nothing."""
    fake, poster, _ = mover
    fake.issue_states[ISSUE] = STATE_OF_TYPE[kind]
    key = started_key(TASK)
    assert await poster.move(key, SESSION, ISSUE, task_id=TASK) == 'posted'
    moved = kind in MOVABLE
    assert fake.calls('IssueUpdate') == ([{'id': ISSUE, 'input': {'stateId': FIRST_STARTED}}] if moved else [])
    assert fake.issue_states[ISSUE] == (FIRST_STARTED if moved else STATE_OF_TYPE[kind])
    async with poster.record.transaction() as tx:
        row = await tx.get_post(key)
    assert row is not None
    assert (row.session_id, row.task_id, row.linear_id) == (SESSION, TASK, None)
    requests = len(fake.requests)
    assert await poster.move(key, SESSION, ISSUE, task_id=TASK) == 'already'
    assert len(fake.requests) == requests


async def test_a_team_without_a_started_state_or_no_issue_is_held_and_tried_after_5_minutes(
    mover: tuple[FakeLinear, Poster, Clock],
) -> None:
    """R26: no started state to move to, or an issue Linear doesn't give, is R26's error: held for 5
    minutes, its key unrecorded, never given up; once the team has one, the move goes out."""
    fake, poster, clock = mover
    fake.teams['team-2'] = [s for s in TEAM_STATES if s['type'] != 'started']
    fake.issue_teams[ISSUE] = 'team-2'
    fake.issue_states[ISSUE] = STATE_OF_TYPE['backlog']
    key = started_key(TASK)
    with pytest.raises(LinearGraphQLError, match='no started state'):
        await poster.move(key, SESSION, ISSUE)
    assert await poster.move(key, SESSION, ISSUE) == 'held'
    clock.advance(HOLD_S)
    fake.teams['team-2'].append({'id': 'state-doing', 'name': 'Doing', 'type': 'started', 'position': 9.0})
    assert await poster.move(key, SESSION, ISSUE) == 'posted'
    assert fake.calls('IssueUpdate') == [{'id': ISSUE, 'input': {'stateId': 'state-doing'}}]

    fake.issue_states['issue-gone'] = None
    with pytest.raises(LinearGraphQLError, match='no such issue'):
        await poster.move(started_key(JOB), SESSION, 'issue-gone')


# --- R28 item 6: the issue's move to In Review (D29) ---

FORWARD = ('state-triage', 'state-backlog', 'state-todo', FIRST_STARTED)  # D29: the states the move goes forward from


@pytest.mark.parametrize('state', [s['id'] for s in TEAM_STATES])
async def test_the_move_to_in_review_from_each_state(mover: tuple[FakeLinear, Poster, Clock], state: str) -> None:
    """R28 item 6, D29: from Triage, Backlog, Todo or In Progress to the team's In Review state; In Review, Done,
    Canceled and Duplicate stay. The key is recorded either way, and a second move sends nothing."""
    fake, poster, _ = mover
    fake.issue_states[ISSUE] = state
    key = in_review_key(JOB)
    assert await poster.move(key, SESSION, ISSUE, task_id=TASK, in_review=True) == 'posted'
    moved = state in FORWARD
    assert fake.calls('IssueUpdate') == ([{'id': ISSUE, 'input': {'stateId': IN_REVIEW_STATE}}] if moved else [])
    assert fake.issue_states[ISSUE] == (IN_REVIEW_STATE if moved else state)
    async with poster.record.transaction() as tx:
        row = await tx.get_post(key)
    assert row is not None
    assert (row.session_id, row.task_id, row.linear_id) == (SESSION, TASK, None)
    requests = len(fake.requests)
    assert await poster.move(key, SESSION, ISSUE, task_id=TASK, in_review=True) == 'already'
    assert len(fake.requests) == requests


async def test_no_single_in_review_state_is_held_and_tried_after_5_minutes(
    mover: tuple[FakeLinear, Poster, Clock],
) -> None:
    """R26, D29: a team with no In Review state, or with two, is R26's error: held for 5 minutes, its key unrecorded,
    never given up; once the team has one, the move goes out."""
    fake, poster, clock = mover
    fake.teams['team-2'] = [s for s in TEAM_STATES if s['id'] != IN_REVIEW_STATE]
    fake.issue_teams[ISSUE] = 'team-2'
    fake.issue_states[ISSUE] = FIRST_STARTED
    key = in_review_key(JOB)
    with pytest.raises(LinearGraphQLError, match='no single In Review state'):
        await poster.move(key, SESSION, ISSUE, in_review=True)
    assert await poster.move(key, SESSION, ISSUE, in_review=True) == 'held'
    async with poster.record.transaction() as tx:
        assert await tx.get_post(key) is None
    clock.advance(HOLD_S)
    fake.teams['team-2'].append({'id': 'state-checked', 'name': 'In Review', 'type': 'started', 'position': 2.5})
    assert await poster.move(key, SESSION, ISSUE, in_review=True) == 'posted'
    assert fake.calls('IssueUpdate') == [{'id': ISSUE, 'input': {'stateId': 'state-checked'}}]

    fake.teams['team-2'].append({'id': 'state-again', 'name': 'In Review', 'type': 'started', 'position': 3.5})
    fake.issue_teams['issue-8'], fake.issue_states['issue-8'] = 'team-2', FIRST_STARTED
    with pytest.raises(LinearGraphQLError, match='no single In Review state'):
        await poster.move(in_review_key(TASK), SESSION, 'issue-8', in_review=True)
    assert len(fake.calls('IssueUpdate')) == 1


def report_job(**result: Any) -> dict[str, Any]:
    """A report job, finished with its sample result (`ready` true) and `result`'s fields changed."""
    return job_view('report', result=sample('report') | result)


def in_review_moves(view: TaskView, recorded: frozenset[str] = frozenset()) -> list[str]:
    return [p.key for p in posts(view, recorded=recorded) if isinstance(p, Move) and p.in_review]


def test_the_move_to_in_review_follows_a_ready_report() -> None:
    """R28 item 6, D29: `plan`'s move to In Review over each of the task's states, the newest report's state and
    `ready`, a newer implement, fix or report, its place after the end, and a second stint's key."""
    implement, report = job_view('implement', result=sample('implement')), report_job()
    key = in_review_key(UUID(report['id']))
    for state in ('running', 'waiting'):
        assert in_review_moves(task(state, jobs=[implement, report])) == [], state
    for state in ('done', 'failed', 'cancelled'):
        view = task(state, jobs=[implement, report])
        assert keys(posts(view))[-2:] == [end_key(TASK, view.ended_at or T0), key], state
        assert in_review_moves(view, frozenset({end_key(TASK, view.ended_at or T0)})) == [key], state
    without = job_view('report', result={k: v for k, v in sample('report').items() if k != 'ready'})
    # a failed and a lost report, their results holding `ready` true all the same
    unfinished = [job_view('report', state, result=sample('report')) for state in ('failed', 'lost')]
    for unready in (report_job(ready=False), report_job(ready='true'), without, *unfinished):
        case = unready['state'], unready['result']
        assert in_review_moves(task('done', jobs=[implement, unready])) == [], case
        assert in_review_moves(task('done', jobs=[implement, report, unready])) == [], case
    for after in (job_view('fix', 'failed'), job_view('fix', result=fix_result()), job_view('implement', 'lost')):
        assert in_review_moves(task('done', jobs=[implement, report, after])) == [], after['template']
    fix, second = job_view('fix', result=fix_result()), report_job()
    assert in_review_moves(task('done', jobs=[implement, report, fix, second])) == [in_review_key(UUID(second['id']))]
    assert in_review_moves(task('done', jobs=[implement, report, fix, report_job(ready=False)])) == []


async def test_the_fake_refuses_a_move_to_another_state() -> None:
    """D7, D29: the fake Linear takes only a move to the team's first started state, or one forward to its In Review
    state; any other, a move back to In Review from Done included, is recorded and fails."""
    fake = FakeLinear()
    client = LinearClient(CLIENT_ID, CLIENT_SECRET, transport=fake.transport())
    query = 'mutation IssueUpdate($id: String!, $input: IssueUpdateInput!) { issueUpdate(id: $id, input: $input) { success } }'
    with pytest.raises(AssertionError, match='D7'):
        await client.graphql(query, {'id': ISSUE, 'input': {'stateId': 'state-done'}})
    fake.issue_states[ISSUE] = STATE_OF_TYPE['completed']
    with pytest.raises(AssertionError, match='D29'):
        await client.graphql(query, {'id': ISSUE, 'input': {'stateId': IN_REVIEW_STATE}})
    await client.close()
    assert fake.wrong_moves == [
        {'id': ISSUE, 'input': {'stateId': 'state-done'}},
        {'id': ISSUE, 'input': {'stateId': IN_REVIEW_STATE}},
    ]
    assert [json.loads(r.content)['operationName'] for r in fake.requests if str(r.url) == GRAPHQL_URL] == [
        'IssueUpdate'
    ] * 2


def test_issueupdate_occurs_once_in_src() -> None:
    """A6, D7: the mutation that sets an issue's state is written once in the code, in the client's move, so that no
    other code path can set a state: no method takes one from its caller."""
    found = {
        str(path.relative_to(ROOT)): path.read_text().count('issueUpdate')
        for path in sorted((ROOT / 'src').rglob('*.py'))
        if 'issueUpdate' in path.read_text()
    }
    assert found == {'src/shibui_runtime/factory/linear/client.py': 1}
