"""Starting a task from Linear, its pure parts (docs/specs/linear.md A4: R21 to R23): the repo from the labels among
the names `GET /repos` lists (A12, R49), the request without its mention (R23), the task's prompt and its 64 KiB cut
(R23), and the timeline as the adapter reads it."""

from __future__ import annotations

from datetime import UTC
from datetime import datetime
from uuid import UUID

import pytest

from shibui_runtime.factory.linear.client import LinearIssue
from shibui_runtime.factory.linear.start import MAX_PROMPT_BYTES
from shibui_runtime.factory.linear.start import NO_DESCRIPTION
from shibui_runtime.factory.linear.start import NO_MRS
from shibui_runtime.factory.linear.start import NO_REQUEST
from shibui_runtime.factory.linear.start import NO_SPEC
from shibui_runtime.factory.linear.start import first_prompt
from shibui_runtime.factory.linear.start import follow_up_prompt
from shibui_runtime.factory.linear.start import new_task
from shibui_runtime.factory.linear.start import playbook_from_labels
from shibui_runtime.factory.linear.start import repo_from_labels
from shibui_runtime.factory.linear.start import request_of
from shibui_runtime.factory.linear.timeline import TaskView
from tests.factory_linear import job_view
from tests.factory_linear import message_view
from tests.factory_linear import timeline

ISSUE = LinearIssue(
    'issue-1',
    'ENG-12',
    'Fix the sweep',
    'The sweep misses held prompts.',
    'https://linear.app/acme/issue/ENG-12/fix-the-sweep',
    ('repo:alpha',),
)
OLD = UUID('0badc0de-0000-4000-8000-000000000001')
NEWER = UUID('5ca1ab1e-0000-4000-8000-000000000002')
MR_1 = 'https://gitlab.com/example-org/runtime/-/merge_requests/301'
MR_2 = 'https://gitlab.com/example-org/runtime/-/merge_requests/302'


def task(task_id: UUID, state: str = 'done', spec: str | None = None, mrs: tuple[str, ...] = ()) -> TaskView:
    jobs = [job_view('implement', result={'mr_url': url}) for url in mrs]
    jobs.append(job_view('implement', state='failed', result={'mr_url': 'https://x/not-finished'}))
    jobs.append(job_view('review', result={'mr_url': 'https://x/not-implement'}))
    return TaskView.model_validate(timeline(task_id, state=state, spec=spec, jobs=jobs))


# --- R22: the repo from the labels ---

LISTED = ['alpha', 'gamma', 'omega', 'Web-App']  # R49: `GET /repos`'s names, which differ from the fixture's file


@pytest.mark.parametrize(
    ('labels', 'repo'),
    [
        (('repo:alpha',), 'alpha'),
        (('Repo:GAMMA',), 'gamma'),  # in any case
        (('REPO:Omega', 'bug'), 'omega'),
        (('repo:web-app',), 'Web-App'),  # the name as listed
        (('repo:alpha', 'repo:Alpha'), 'alpha'),  # one repo, named twice
        ((), None),  # none
        (('bug', 'Other'), None),
        (('repo:alpha', 'repo:omega'), None),  # two
        (('repo:unknown',), None),  # an unknown name
        (('repo:beta',), None),  # only the fixture's repos.toml holds it
        (('repo:delta', 'repo:omega'), 'omega'),  # the unlisted name names no repo
        (('repo: alpha',), None),
        (('alpha',), None),
    ],
)
def test_the_repo_from_one_label_in_any_case_none_two_and_an_unknown_name(labels: tuple[str, ...], repo: str) -> None:
    """A4, A12, R22, R49."""
    assert repo_from_labels(labels, LISTED) == repo


def test_no_label_names_a_repo_of_an_empty_list() -> None:
    """A12, R22, R49."""
    assert repo_from_labels(['repo:alpha'], []) is None


def test_a_repo_label_in_a_group_matches_by_its_own_name() -> None:
    """A4, R22: a label in a group comes back by its own name, so `repo:alpha` in the group `Repos` is found as
    `repo:alpha`; the group's name is never part of it."""
    assert repo_from_labels(['Other', 'repo:alpha'], LISTED) == 'alpha'


# --- R22a: the playbook from the labels ---


@pytest.mark.parametrize(
    ('labels', 'playbook'),
    [
        ((), 'software-change'),  # none: D3's
        (('bug', 'repo:alpha'), 'software-change'),
        (('playbook:small-change',), 'small-change'),
        (('Playbook:Small-Change', 'repo:alpha'), 'small-change'),  # in any case, sent in lower case
        (('playbook:',), 'software-change'),  # names nothing
        (('playbook:', 'playbook:small-change'), 'small-change'),
        (('playbook:small-change', 'PLAYBOOK:small-change'), 'small-change'),  # one name, twice
        (('playbook:nope',), 'nope'),  # an unknown name: the API refuses it (D32)
        (('playbook:small-change', 'bug', 'playbook:question'), ('playbook:small-change', 'playbook:question')),
        (('playbook:a', 'playbook:', 'Playbook:A', 'playbook:b'), ('playbook:a', 'Playbook:A', 'playbook:b')),
    ],
)
def test_the_playbook_from_the_labels(labels: tuple[str, ...], playbook: str | tuple[str, ...]) -> None:
    """A4, R22a, D32: the one playbook the labels `playbook:<name>` name, in any case; none, the default; two or more,
    the labels that name them, in their order."""
    assert playbook_from_labels(labels) == playbook


# --- R23: the request without its mention ---


@pytest.mark.parametrize(
    ('body', 'request_'),
    [
        ('@factory O4 test: read this comment and say what it asks', 'O4 test: read this comment and say what it asks'),
        ('@Factory\n\n  fix it', 'fix it'),
        ('@FACTORY', ''),
        ('fix it, @factory', 'fix it, @factory'),  # in the middle: kept
        ('please @factory fix it', 'please @factory fix it'),
        ('@factoryfloor fix it', '@factoryfloor fix it'),  # another word
        ("hey, what's up", "hey, what's up"),  # a reply typed in the chat has none
    ],
)
def test_request_of(body: str, request_: str) -> None:
    assert request_of(body) == request_


def test_a_leading_factory_is_stripped_in_a_first_and_a_follow_ups_request_and_kept_in_the_middle() -> None:
    """A4, R23: a leading `@factory`, the app's label as the mention's body starts (O4), is stripped from a first
    task's request and from a follow-up's; one in the middle of the text stays."""
    first = first_prompt(ISSUE, '@factory fix the sweep, then ask @factory for a review')
    assert '\nfix the sweep, then ask @factory for a review\n' in first
    assert '\n@factory fix' not in first
    follow_up = follow_up_prompt(ISSUE, '@Factory  and the held prompts too', [task(OLD)])
    assert '\nand the held prompts too\n' in follow_up
    assert '@Factory' not in follow_up


# --- R23: the task's prompt ---


def test_the_first_tasks_prompt_holds_each_part() -> None:
    """A4, R23: the issue's title, its description, its identifier and URL, and the request."""
    prompt = first_prompt(ISSUE, 'Please fix it.')
    assert prompt.startswith('# ENG-12: Fix the sweep\n')
    for part in (ISSUE.identifier, ISSUE.url, ISSUE.description, 'Please fix it.', '## The request'):
        assert part in prompt
    assert "## The issue's description" in prompt
    empty = first_prompt(LinearIssue('i', 'ENG-1', 'T', '', 'u', ()), '')
    assert NO_REQUEST in empty
    assert NO_DESCRIPTION in empty


def test_the_follow_ups_prompt_with_the_spec_and_the_mrs() -> None:
    """A4, R23 (D24): the request; that it follows task <8 hex>, the issue's newest, with a branch and an MR of its
    own; that task's state; the issue's title and description; the MRs of the issue's tasks; the newest spec."""
    tasks = [
        task(OLD, spec='the old spec', mrs=(MR_1,)),
        task(NEWER, state='cancelled', spec='the newer spec', mrs=(MR_2,)),
    ]
    prompt = follow_up_prompt(ISSUE, 'Now the held prompts.', tasks)
    for part in (
        'Now the held prompts.',
        "It follows task 5ca1ab1e, the issue's newest task, which is cancelled.",
        'a branch and an MR of its own',
        ISSUE.title,
        ISSUE.description,
        ISSUE.url,
        f'- {MR_1}\n- {MR_2}',
        'The spec of task 5ca1ab1e',
        'the newer spec',
    ):
        assert part in prompt, part
    assert 'the old spec' not in prompt
    assert 'not-finished' not in prompt
    assert 'not-implement' not in prompt


def test_after_a_task_with_no_spec_the_issues_newest_spec_and_its_mrs() -> None:
    """A4, R23: a task stopped in its first shape has no spec; the issue's newest task with one gives it."""
    tasks = [task(OLD, spec='the old spec', mrs=(MR_1,)), task(NEWER, state='cancelled')]
    prompt = follow_up_prompt(ISSUE, 'Again.', tasks)
    assert 'It follows task 5ca1ab1e' in prompt
    assert 'The spec of task 0badc0de' in prompt
    assert 'the old spec' in prompt
    assert MR_1 in prompt
    none = follow_up_prompt(ISSUE, 'Again.', [task(NEWER, state='failed')])
    assert NO_SPEC in none
    assert NO_MRS in none


def utf8(text: str) -> int:
    return len(text.encode())


def test_the_64_kib_cut_spec_first_then_the_description_on_character_boundaries() -> None:
    """A4, R23: measured in UTF-8 bytes against 65,536; the earlier spec cut first, then the description, each on a
    character boundary with a line that says so."""
    spec = 'ä' * 40_000  # 80,000 bytes
    prompt = follow_up_prompt(ISSUE, 'Again.', [task(OLD, spec=spec)])
    assert utf8(prompt) <= MAX_PROMPT_BYTES
    assert utf8(prompt) >= MAX_PROMPT_BYTES - 2  # cut on a character, of two bytes
    assert 'The spec is cut here' in prompt
    assert '`srt show 0badc0de`' in prompt
    assert ISSUE.description in prompt  # the spec alone was enough
    assert '�' not in prompt

    description = '€' * 30_000  # 90,000 bytes
    issue = LinearIssue('i', 'ENG-1', 'T', description, 'u', ())
    both = follow_up_prompt(issue, 'Again.', [task(OLD, spec=spec)])
    assert utf8(both) <= MAX_PROMPT_BYTES
    assert 'The spec is cut here' in both
    assert 'The description is cut here' in both
    assert 'ä' not in both  # the spec went first, and wholly
    assert '€' in both
    first = first_prompt(issue, 'Fix.')
    assert utf8(first) <= MAX_PROMPT_BYTES
    assert 'The description is cut here' in first
    assert first.endswith('the whole of it is on the issue.)\n')

    short = first_prompt(ISSUE, 'Fix.')
    assert 'cut here' not in short


def test_a_request_still_above_64_kib_is_sent_as_it_is() -> None:
    """R23: the request isn't cut; the API's 422 refuses it, and R21 answers with an `error` activity."""
    prompt = first_prompt(ISSUE, 'x' * (MAX_PROMPT_BYTES + 10))
    assert utf8(prompt) > MAX_PROMPT_BYTES
    assert 'x' * (MAX_PROMPT_BYTES + 10) in prompt


def test_new_task() -> None:
    """R21: `software-change`, or R22a's playbook, from master, with the issue's identifier; the client adds
    `source`."""
    assert new_task('web-app', 'the prompt', 'ENG-12') == {
        'playbook': 'software-change',
        'repo': 'web-app',
        'ref': 'master',
        'prompt': 'the prompt',
        'linear_issue': 'ENG-12',
    }
    assert new_task('web-app', 'the prompt', 'ENG-12', 'small-change')['playbook'] == 'small-change'


def test_a_timeline_parses_the_fake_apis_taskdetail() -> None:
    """R8: the fields the prompts need, from the API's own shape."""
    ended = datetime(2026, 11, 8, 22, 0, tzinfo=UTC)
    shape = job_view('shape')
    first, newest = message_view('question'), message_view('question', approves_job_id=shape['id'])
    view = TaskView.model_validate(
        timeline(
            OLD,
            state='waiting',
            ended_at=ended,
            spec='s',
            jobs=[shape],
            messages=[first, message_view('reply'), newest],
        )
    )
    assert (view.id, view.state, view.ended_at, view.spec, view.short) == (OLD, 'waiting', ended, 's', '0badc0de')
    question = view.newest_question()
    assert question is not None
    assert (str(question.id), str(question.approves_job_id)) == (newest['id'], shape['id'])
    assert task(OLD, mrs=(MR_1, MR_1, MR_2)).mr_urls() == [MR_1, MR_2]
