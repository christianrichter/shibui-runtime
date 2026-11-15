"""The playbooks (docs/specs/playbooks.md A1 to A8): every playbook in `playbooks/` loads, each check of R5 refuses a
playbook built in a temporary directory, rendering (R7 to R9) gives the job specs software-change's loop needs, with
the repo's MCP servers (D43), and the version (R6) follows the files."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from jsonschema import Draft202012Validator

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.playbooks import NOTES_HEADING
from shibui_runtime.factory.playbooks import Playbook
from shibui_runtime.factory.playbooks import PlaybookError
from shibui_runtime.factory.playbooks import RenderedJob
from shibui_runtime.factory.playbooks import RenderError
from shibui_runtime.factory.playbooks import Resume
from shibui_runtime.factory.playbooks import load_playbook
from shibui_runtime.factory.playbooks import load_playbooks
from shibui_runtime.factory.playbooks import render_job
from shibui_runtime.factory.playbooks.load import version_of
from shibui_runtime.factory.repos import REPO_URLS
from shibui_runtime.factory.repos import ForgeError
from shibui_runtime.factory.repos import forge
from shibui_runtime.factory.router.guards import issue_pattern
from shibui_runtime.factory.store import JobRow
from shibui_runtime.factory.store import MessageRow
from shibui_runtime.factory.store import TaskRow
from tests.factory_prompts import MR_CASES
from tests.factory_prompts import prompt_cases
from tests.factory_prompts import router_prompt
from tests.factory_rows import TEMPLATE
from tests.factory_rows import Clock
from tests.factory_rows import job_row
from tests.factory_rows import message_row
from tests.factory_rows import task_row
from tests.factory_samples import KINDS
from tests.factory_samples import disposition
from tests.factory_samples import finding
from tests.factory_samples import fix_result
from tests.factory_samples import review_result
from tests.factory_samples import sample
from tests.test_factory_worker_repo import commit
from tests.test_factory_worker_repo import git
from tests.test_factory_worker_repo import repo_tables

PLAYBOOKS = Path(__file__).resolve().parents[1] / 'playbooks'
SRC = Path(__file__).resolve().parents[1] / 'src'
SHA = 'a' * 40


@pytest.fixture(scope='module')
def books() -> dict[str, Playbook]:
    return load_playbooks(PLAYBOOKS)


# --- a task's history, as the store holds it ---


class History:
    """A task of a playbook, its messages and its jobs, oldest first; `render` renders a template for its next job."""

    def __init__(self, playbook: Playbook, **task_fields: Any) -> None:
        self.playbook = playbook
        self.clock = Clock()
        fields: dict[str, Any] = {'playbook': playbook.name, 'template': None}
        fields.update(task_fields)
        self.task: TaskRow = task_row(self.clock(), **fields)
        self.messages: list[MessageRow] = [
            message_row(self.task.id, self.clock(), kind='prompt', text='Make `srt session pull` fail cleanly.')
        ]
        self.jobs: list[JobRow] = []

    def say(self, kind: str = 'reply', text: str = 'Go on.', **fields: Any) -> MessageRow:
        message = message_row(self.task.id, self.clock(), kind=kind, text=text, **fields)
        self.messages.append(message)
        return message

    def add(
        self,
        template: str,
        state: str = 'finished',
        result: dict[str, Any] | None = None,
        *,
        reported: bool = True,
        **fields: Any,
    ) -> JobRow:
        session = fields.pop('session_id', uuid4())
        if state == 'finished' and result is None:
            result = sample(template)
        job = job_row(
            self.task.id,
            self.clock(),
            template=template,
            state=state,
            result=result if state == 'finished' else None,
            session_id=session,
            reported_session_id=session if reported else None,
            ended_at=self.clock() if state in ('finished', 'failed', 'lost') else None,
            **fields,
        )
        self.jobs.append(job)
        return job

    def render(self, template: str, **kw: Any) -> RenderedJob:
        return render_job(
            self.playbook,
            template,
            task=self.task,
            messages=self.messages,
            jobs=self.jobs,
            created_at=self.clock(),
            **kw,
        )


def sc(books: dict[str, Playbook], **task_fields: Any) -> History:
    return History(books['software-change'], spec='## The task\nMake srt session pull fail cleanly.', **task_fields)


# --- A1: every playbook loads; each check of R5 refuses, naming its file ---


def test_every_playbook_in_the_folder_loads(books: dict[str, Playbook]) -> None:
    assert sorted(books) == ['job', 'question', 'software-change', 'test-flow', 'test-guards']
    for book in books.values():
        assert book.front.first in book.allowed
        assert book.prose.strip()
        assert re.fullmatch(r'[0-9a-f]{64}', book.version)
    assert len({b.version for b in books.values()}) == len(books)


def write_playbook(root: Path, name: str = 'tiny', **files: str) -> Path:
    """A valid two-template playbook in `root`, its files replaced or added by `files` (an empty text leaves one out)."""
    folder = root / name
    folder.mkdir(parents=True)
    base = {
        'playbook.md': '---\ndescription: tiny\nfirst: one\ntemplates: [one, two]\nlimits: {max_jobs: 3, max_cost_usd: 1}\n'
        'approvals: [{before: two, after: one}]\n---\nStart one, then two.\n',
        'one.md': '---\ndescription: one\nphase: one\nsession: new\nretry: fresh\nlimits: {timeout_s: 60}\n'
        'router_fields: [n]\n---\nCount {{ task.repo }}.\n',
        'one.schema.json': json.dumps({'type': 'object', 'properties': {'n': {'type': 'integer'}}, 'required': ['n']}),
        'two.md': '---\ndescription: two\nphase: two\nsession: {resume: [one]}\nretry: none\nlimits: {timeout_s: 60}\n'
        '---\nConfirm.\n',
        'two.schema.json': json.dumps({'type': 'object', 'properties': {'ok': {'type': 'boolean'}}}),
    }
    base.update(files)
    for file, text in base.items():
        if text:
            (folder / file).write_text(text)
    return folder


def front(text: str, **changes: str) -> str:
    """The front matter of `text` with lines replaced (`key: value`) or added."""
    head, body = text.split('\n---\n', 1)
    lines = head.removeprefix('---\n').splitlines()
    for key, value in changes.items():
        lines = [line for line in lines if not line.startswith(f'{key}:')]
        if value:
            lines.append(f'{key}: {value}')
    return '---\n' + '\n'.join(lines) + '\n---\n' + body


def test_the_tiny_playbook_loads(tmp_path: Path) -> None:
    book = load_playbook(write_playbook(tmp_path))
    assert book.allowed == ['one', 'two']
    assert book.templates['one'].params == {'type': 'object', 'properties': {}, 'additionalProperties': False}


def _tiny(tmp_path: Path) -> dict[str, str]:
    folder = write_playbook(tmp_path / 'src')
    return {p.name: p.read_text() for p in folder.iterdir()}


REFUSALS: list[tuple[str, str, Any]] = [
    # (the file named, the check, how the files change)
    ('playbook.md', 'colour: not a field it takes', lambda f: {'playbook.md': front(f['playbook.md'], colour='blue')}),
    ('playbook.md', 'max_jobs', lambda f: {'playbook.md': front(f['playbook.md'], limits="{max_jobs: '3'}")}),
    ('playbook.md', 'task_template', lambda f: {'playbook.md': front(f['playbook.md'], task_template='yes please')}),
    ('one.md', 'colour: not a field it takes', lambda f: {'one.md': front(f['one.md'], colour='blue')}),
    ('one.md', 'retry', lambda f: {'one.md': front(f['one.md'], retry='twice')}),
    ('one.md', 'session', lambda f: {'one.md': front(f['one.md'], session='{fork: any}')}),
    # R5 (D18): `on` a list of R3's triggers, not empty, none twice, only inside `resume`
    (
        'two.md',
        "session.Resume.on.0: Input should be 'reply', 'approval', 'rejection', 'result' or 'lost'",
        lambda f: {'two.md': front(f['two.md'], session='{resume: [one], on: [maybe]}')},
    ),
    (
        'two.md',
        'session.Resume.on: List should have at least 1 item',
        lambda f: {'two.md': front(f['two.md'], session='{resume: [one], on: []}')},
    ),
    (  # playbooks A1, R5: `on` a list, not one trigger
        'two.md',
        'session.Resume.on: Input should be a valid list',
        lambda f: {'two.md': front(f['two.md'], session='{resume: [one], on: reply}')},
    ),
    (
        'two.md',
        '`on` names reply twice',
        lambda f: {'two.md': front(f['two.md'], session='{resume: [one], on: [reply, lost, reply]}')},
    ),
    (
        'two.md',
        'session.Fork.on: not a field it takes',
        lambda f: {'two.md': front(f['two.md'], session='{fork: chosen, on: [reply]}')},
    ),
    (
        'playbook.md',
        'which is not a template in the folder',
        lambda f: {'playbook.md': front(f['playbook.md'], first='zero')},
    ),
    (
        'playbook.md',
        'which is not a template in the folder',
        lambda f: {'playbook.md': front(f['playbook.md'], templates='[one, two, six]')},
    ),
    (
        'playbook.md',
        'not among `templates`',
        lambda f: {'playbook.md': front(f['playbook.md'], first='two', templates='[one]', approvals='[]')},
    ),
    (
        'playbook.md',
        '`per_template`',
        lambda f: {'playbook.md': front(f['playbook.md'], limits='{per_template: {six: 1}}')},
    ),
    (
        'playbook.md',
        '`approvals`',
        lambda f: {'playbook.md': front(f['playbook.md'], approvals='[{before: two, after: six}]')},
    ),
    ('two.md', '`session.resume`', lambda f: {'two.md': front(f['two.md'], session='{resume: [six]}')}),
    (
        'one.md',
        "`session.resume` names 'two', not among `templates`",
        lambda f: {
            'playbook.md': front(f['playbook.md'], templates='[one]', approvals='[]'),
            'one.md': front(f['one.md'], session='{resume: [two]}'),
        },
    ),
    (
        'playbook.md',
        "`per_template` names 'two', which is not among `templates`",
        lambda f: {
            'playbook.md': front(f['playbook.md'], templates='[one]', approvals='[]', limits='{per_template: {two: 1}}')
        },
    ),
    (
        'playbook.md',
        "`approvals` names 'two', which is not among `templates`",
        lambda f: {'playbook.md': front(f['playbook.md'], templates='[one]', approvals='[{before: one, after: two}]')},
    ),
    (
        'playbook.md',
        'names a template twice',
        lambda f: {'playbook.md': front(f['playbook.md'], templates='[one, two, one]')},
    ),
    (
        'playbook.md',
        '`limits.per_template` must be positive',
        lambda f: {'playbook.md': front(f['playbook.md'], limits='{per_template: {one: 0}}')},
    ),
    ('one.schema.json', 'not valid JSON', lambda f: {'one.schema.json': '{"type": "object",'}),
    ('one.schema.json', 'not a valid JSON Schema', lambda f: {'one.schema.json': '{"type": 5}'}),
    ('one.schema.json', 'does not describe an object', lambda f: {'one.schema.json': '{"type": "string"}'}),
    ('one.md', '`params`', lambda f: {'one.md': front(f['one.md'], params='{type: array}')}),
    ('one.md', '`params` is not a valid JSON Schema', lambda f: {'one.md': front(f['one.md'], params='{type: 5}')}),
    ('one.md', 'properties', lambda f: {'one.md': front(f['one.md'], router_fields='[n, m]')}),
    ('one.md', 'properties', lambda f: {'one.md': front(f['one.md'], user_field='reply')}),
    ('one.md', 'properties', lambda f: {'one.md': front(f['one.md'], mr_fields='[mr_title]')}),
    ('one.md', 'properties', lambda f: {'one.md': front(f['one.md'], spec_field='spec')}),
    ('one.md', 'does not compile as Jinja2', lambda f: {'one.md': f['one.md'] + '{% if task %}\n'}),
    ('one.md', 'does not compile as Jinja2', lambda f: {'one.md': front(f['one.md'], ref="'{{ task.ref '")}),
    ('one.md', '`tools`', lambda f: {'one.md': front(f['one.md'], tools='{permission_mode: bypassPermissions}')}),
    (
        'one.md',
        'fields the contracts do not know',
        lambda f: {'one.md': front(f['one.md'], tools='{disalowed_tools: [Bash]}')},
    ),
    ('one.md', '`limits`', lambda f: {'one.md': front(f['one.md'], limits='{timeout_s: 0}')}),
    (
        'one.md',
        '`limits`: fields the contracts do not know: max_turn',
        lambda f: {'one.md': front(f['one.md'], limits='{timeout_s: 60, max_turn: 5}')},
    ),
    (
        'one.md',
        'timeout_s: Input should be less than or equal to 10800',
        lambda f: {'one.md': front(f['one.md'], limits='{timeout_s: 10801}')},
    ),
    ('one.md', '`limits` is missing', lambda f: {'one.md': front(f['one.md'], limits='')}),
    ('one.md', 'no front matter', lambda f: {'one.md': 'Count.\n'}),
    ('two.schema.json', 'missing', lambda f: {'two.schema.json': ''}),
    ('NOTES.txt', 'neither', lambda f: {'NOTES.txt': 'a stray file'}),
]


@pytest.mark.parametrize(('file', 'check', 'change'), REFUSALS, ids=[f'{r[0]}:{r[1]}' for r in REFUSALS])
def test_each_check_refuses_naming_its_file(tmp_path: Path, file: str, check: str, change: Any) -> None:
    folder = write_playbook(tmp_path, **change(_tiny(tmp_path)))
    with pytest.raises(PlaybookError) as raised:
        load_playbook(folder)
    assert raised.value.path.name == file
    assert check in str(raised.value)
    assert str(raised.value).startswith(str(folder / file))


def test_a_resume_names_its_triggers(tmp_path: Path) -> None:
    """R3 (D18): `on` lists the triggers a resume resumes on; without it, every trigger."""
    files = _tiny(tmp_path)
    folder = write_playbook(
        tmp_path, **{'two.md': front(files['two.md'], session='{resume: [one], on: [reply, rejection]}')}
    )
    session_ = load_playbook(folder).templates['two'].front.session
    assert isinstance(session_, Resume)
    assert (session_.resume, session_.on) == (['one'], ['reply', 'rejection'])
    plain = load_playbook(write_playbook(tmp_path / 'plain')).templates['two'].front.session
    assert isinstance(plain, Resume)
    assert plain.on is None


def test_the_front_matters_booleans_are_true_and_false_only(tmp_path: Path, books: dict[str, Playbook]) -> None:
    """R3 (D18): YAML 1.2's booleans, so `on` stays a key and `no` a string; `true` is still a boolean."""
    files = _tiny(tmp_path)
    folder = write_playbook(tmp_path, **{'one.md': front(files['one.md'], description='no')})
    assert load_playbook(folder).templates['one'].front.description == 'no'
    assert books['job'].front.task_template is True
    session_ = books['software-change'].templates['plan'].front.session
    assert isinstance(session_, Resume)
    assert session_.on == ['reply']


def test_a_playbook_name_is_checked(tmp_path: Path) -> None:
    with pytest.raises(PlaybookError, match='lower case'):
        load_playbook(write_playbook(tmp_path, name='Tiny'))


def test_load_playbooks_named_ones_and_a_missing_one(tmp_path: Path) -> None:
    write_playbook(tmp_path, name='tiny')
    write_playbook(tmp_path, name='other')
    assert list(load_playbooks(tmp_path, ['tiny'])) == ['tiny']
    assert sorted(load_playbooks(tmp_path)) == ['other', 'tiny']
    with pytest.raises(PlaybookError, match='no such playbook'):
        load_playbooks(tmp_path, ['gone'])
    with pytest.raises(PlaybookError, match='does not exist'):
        load_playbooks(tmp_path / 'nowhere')


# --- A6: task_template (R4, R5) ---


def test_the_job_playbook_loads_without_a_schema(books: dict[str, Playbook]) -> None:
    book = books['job']
    assert book.front.task_template is True
    assert list(book.templates) == ['job']
    assert book.templates['job'].schema is None
    assert not (PLAYBOOKS / 'job' / 'job.schema.json').exists()


def task_template_files(tmp_path: Path) -> Path:
    folder = tmp_path / 'tt'
    shutil.copytree(PLAYBOOKS / 'job', folder)
    return folder


def test_a_task_template_playbook_refuses_a_second_template(tmp_path: Path) -> None:
    folder = task_template_files(tmp_path)
    (folder / 'other.md').write_text((folder / 'job.md').read_text())
    with pytest.raises(PlaybookError, match='exactly one template'):
        load_playbook(folder)


def test_a_task_template_playbook_refuses_a_schema_file(tmp_path: Path) -> None:
    folder = task_template_files(tmp_path)
    (folder / 'job.schema.json').write_text('{"type": "object"}')
    with pytest.raises(PlaybookError) as raised:
        load_playbook(folder)
    assert raised.value.path.name == 'job.schema.json'


@pytest.mark.parametrize('field', ['router_fields: [answer]', 'model: claude-haiku-5-5', 'limits: {timeout_s: 60}'])
def test_a_task_template_playbook_refuses_what_the_task_carries(tmp_path: Path, field: str) -> None:
    folder = task_template_files(tmp_path)
    key, value = field.split(': ', 1)
    (folder / 'job.md').write_text(front((folder / 'job.md').read_text(), **{key: value}))
    with pytest.raises(PlaybookError, match=rf'takes these from the task \(R4\).*{key}'):
        load_playbook(folder)


def job_task(books: dict[str, Playbook], **template: Any) -> History:
    history = History(books['job'], template={**TEMPLATE, **template})
    history.messages[0] = history.messages[0].model_copy(update={'text': TEMPLATE['prompt']})
    return history


def test_the_job_playbooks_fields_come_from_the_tasks_template(books: dict[str, Playbook]) -> None:
    """A2, R4: ref, model, effort, tools, limits, the result schema and the prompt are the template's."""
    history = job_task(books, ref='feature', limits={'timeout_s': 900, 'max_turns': 9, 'max_budget_usd': 2.5})
    job = history.render('job')
    spec = job.spec
    assert (spec.repo, spec.ref, spec.model, spec.effort) == ('runtime', 'feature', 'haiku', 'medium')
    assert spec.result_schema == TEMPLATE['result_schema']
    assert spec.tools == c.ToolPolicy(disallowed_tools=('Edit', 'Write', 'NotebookEdit'))
    assert (spec.limits.timeout_s, spec.limits.max_turns, spec.limits.max_budget_usd) == (900, 9, 2.5)
    assert spec.prompt == TEMPLATE['prompt']
    assert spec.session.mode == 'new'
    assert (job.template, job.phase, spec.pool, spec.attempt) == ('job', 'job', 'default', 1)


def test_a_later_job_of_the_job_playbook_takes_the_newest_reply_unrendered(books: dict[str, Playbook]) -> None:
    history = job_task(books)
    first = history.add('job', result={'answer': 'heron'})
    history.say('reply', 'An older reply.')
    history.say('reply', 'Use {{ task.id }} and {% raw %} as they stand.')
    history.say('reply', 'A refused reply.', refused=True)
    job = history.render('job', notes='Keep it short.')
    assert job.spec.prompt == (
        f'Use {{{{ task.id }}}} and {{% raw %}} as they stand.\n\n{NOTES_HEADING}\n\nKeep it short.\n'
    )
    assert job.spec.session == c.SessionSpec(mode='resume', source_session_id=first.reported_session_id)
    assert job.resumes_job_id == first.id


def test_a_later_job_of_the_job_playbook_without_a_reply_is_refused(books: dict[str, Playbook]) -> None:
    history = job_task(books)
    history.add('job', 'failed', failure_reason='setup', reported=False)
    with pytest.raises(RenderError, match='takes its prompt from a reply'):
        history.render('job')


# --- A2: rendering (R7, R8) ---


def context_playbook(tmp_path: Path, prompt: str, **template_front: str) -> Playbook:
    one = front(
        '---\ndescription: one\nphase: count\nsession: new\nretry: fresh\nlimits: {timeout_s: 60}\n---\n' + prompt,
        **template_front,
    )
    return load_playbook(write_playbook(tmp_path, **{'one.md': one}))


def test_the_context_holds_r7s_fields(tmp_path: Path) -> None:
    prompt = (
        '{{ task | tojson }}\n{{ messages | tojson }}\n{{ jobs | tojson }}\n{{ latest | tojson }}\n'
        '{{ finished | tojson }}\n{{ job | tojson }}\n{{ params | tojson }}'
    )
    book = context_playbook(tmp_path, prompt)
    history = History(book, spec=None, phase='one', ref='feature')
    older = history.add('one', result={'n': 1})
    newer = history.add('one', 'failed', failure_reason='timeout', failure_detail='stopped', reported=False)
    history.say('question', 'Sure?', source='factory')
    history.say('approval', 'Yes.', approved=True)
    history.say('reply', 'refused', refused=True)
    job_id = uuid4()
    rendered = history.render('one', job_id=job_id)
    task, messages, jobs, latest, finished, job, params = (
        json.loads(line) for line in rendered.spec.prompt.splitlines()
    )  # type: ignore[union-attr]
    assert task == {
        'id': str(history.task.id),
        'short': str(history.task.id)[:8],
        'repo': 'runtime',
        'ref': 'feature',
        'playbook': 'tiny',
        'spec': 'Make `srt session pull` fail cleanly.',  # D5: the first message until a spec_field sets one
        'phase': 'one',
        'forge': 'gitlab',
        'linear_issue': None,  # D34, linear R41: a task without one
    }
    assert [(m['kind'], m['text'], m['source'], m['approved']) for m in messages] == [
        ('prompt', 'Make `srt session pull` fail cleanly.', 'api', None),
        ('question', 'Sure?', 'factory', None),
        ('approval', 'Yes.', 'api', True),
    ]  # the refused reply isn't the task's (D16)
    assert set(messages[0]) == {'kind', 'text', 'source', 'approved', 'created_at'}
    assert [j['id'] for j in jobs] == [str(older.id), str(newer.id)]
    assert set(jobs[0]) == {
        'id', 'template', 'state', 'attempt', 'result', 'failure_reason', 'failure_detail', 'session_id',
        'reported_session_id', 'cost_usd', 'created_at', 'ended_at',
    }  # fmt: skip
    assert (jobs[1]['state'], jobs[1]['failure_reason'], jobs[1]['reported_session_id']) == ('failed', 'timeout', None)
    assert latest == {'one': jobs[1], 'two': None}
    assert finished == {'one': jobs[0], 'two': None}  # `finished` passes over a failed job
    assert job == {
        'id': str(job_id),
        'session_id': str(rendered.session_id),
        'project_dir': c.project_dir_name('/home/richter/work/shibui/runtime'),
    }
    assert params == {}


def test_the_context_gives_the_tasks_linear_issue(tmp_path: Path) -> None:
    """D34, linear R41: `task.linear_issue` is the task's issue, and none without one, so a template tests it under
    StrictUndefined without an error."""
    book = context_playbook(
        tmp_path, '{% if task.linear_issue %}Closes {{ task.linear_issue }}{% else %}none{% endif %}'
    )
    assert History(book, linear_issue='GAM-7').render('one').spec.prompt == 'Closes GAM-7'
    assert History(book).render('one').spec.prompt == 'none'


BITBUCKET = 'https://bitbucket.org/stock2market/runtime.git'  # a host that is no forge the factory knows


def test_the_forge_follows_the_host_of_the_repos_url(monkeypatch: pytest.MonkeyPatch) -> None:
    """D32: `github` or `gitlab`, by the host of the repo's URL in REPO_URLS; an unknown repo or host raises, and
    nothing defaults to GitLab."""
    by_host = {'github.com': 'github', 'gitlab.com': 'gitlab'}
    expected = {name: by_host[urlsplit(table['url']).hostname or ''] for name, table in repo_tables().items()}
    assert {repo: forge(repo) for repo in REPO_URLS} == expected
    with pytest.raises(ForgeError, match="unknown repo 'elsewhere'"):
        forge('elsewhere')
    monkeypatch.setitem(REPO_URLS, 'runtime', BITBUCKET)
    with pytest.raises(ForgeError, match=re.escape("repo 'runtime' is on 'bitbucket.org'")):
        forge('runtime')


def test_a_render_for_an_unknown_forge_is_refused(
    books: dict[str, Playbook], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D32, R7: `task.forge` in the context; a repo or a host without a forge is a RenderError naming the repo, the
    decision's verdict, not an unhandled exception."""
    book = context_playbook(tmp_path, '{{ task.forge }}')
    assert History(book, repo='shibuihq').render('one').spec.prompt == 'github'
    assert History(book, repo='gamble').render('one').spec.prompt == 'gitlab'
    with pytest.raises(RenderError, match="the forge of repo 'elsewhere': unknown repo"):
        sc(books, repo='elsewhere').render('shape')
    monkeypatch.setitem(REPO_URLS, 'runtime', BITBUCKET)
    with pytest.raises(RenderError, match=r"the forge of repo 'runtime': .*'bitbucket\.org'"):
        sc(books).render('implement')


def test_a_message_is_inserted_as_it_stands(tmp_path: Path) -> None:
    book = context_playbook(tmp_path, '{{ (messages | last).text }}')
    history = History(book)
    history.say('reply', '{{ task.id }} {% for x in y %}')
    assert history.render('one').spec.prompt == '{{ task.id }} {% for x in y %}'


@pytest.mark.parametrize(
    ('prompt', 'error'),
    [
        ('{{ nothing }}', 'an undefined variable'),
        ('{{ task.missing }}', 'an undefined variable'),
        ("{{ ''.__class__ }}", 'the sandbox refused'),
        ('{{ task.repo.__class__.__mro__ }}', 'the sandbox refused'),
        ('{{ 1 // 0 }}', 'ZeroDivisionError'),
    ],
)
def test_a_rendering_error_is_refused(tmp_path: Path, prompt: str, error: str) -> None:
    history = History(context_playbook(tmp_path, prompt))
    with pytest.raises(RenderError, match=error):
        history.render('one')


def test_the_notes_section_comes_last(tmp_path: Path) -> None:
    history = History(context_playbook(tmp_path, 'Count the files.\n\n'))
    assert history.render('one', notes='  Only the top level.  ').spec.prompt == (
        f'Count the files.\n\n{NOTES_HEADING}\n\nOnly the top level.\n'
    )
    assert history.render('one', notes='   ').spec.prompt == 'Count the files.\n\n'


def test_max_budget_usd_is_the_smaller_one(tmp_path: Path) -> None:
    """R8 (orchestrator R37, R41): playbook `x` ($1), with a template's budget and without, in a first stint and a
    later one."""
    book = context_playbook(tmp_path, 'x', limits='{timeout_s: 60, max_budget_usd: 0.5}')
    assert History(book).render('one').spec.limits.max_budget_usd == 0.5
    assert History(book, cost_usd=0.75).render('one').spec.limits.max_budget_usd == pytest.approx(0.25)
    unbudgeted = context_playbook(tmp_path / 'b', 'x')
    assert History(unbudgeted, cost_usd=0.1).render('one').spec.limits.max_budget_usd == pytest.approx(0.9)
    with pytest.raises(RenderError, match='nothing is left'):
        History(book, cost_usd=1.0).render('one')
    # orchestrator R41: what is left of the stint's, the task's cost less its stint's base
    assert History(book, cost_usd=1.25, stint_base_cost_usd=1.0).render('one').spec.limits.max_budget_usd == 0.5
    stint = History(unbudgeted, cost_usd=1.75, stint_base_cost_usd=1.0).render('one')
    assert stint.spec.limits.max_budget_usd == pytest.approx(0.25)
    with pytest.raises(RenderError, match="nothing is left of the stint's budget"):
        History(book, cost_usd=2.0, stint_base_cost_usd=1.0).render('one')


def test_the_job_spec_carries_the_pin_and_the_templates_fields(tmp_path: Path) -> None:
    book = context_playbook(
        tmp_path,
        'x',
        model='claude-haiku-5-5',
        effort='low',
        tools="{disallowed_tools: [Edit], allowed_tools: ['Bash(ls *)'], credentials: false}",
        ref="'release-{{ task.short }}'",
    )
    pin = {'commit': SHA, 'path': 'rules/SHARED.md'}
    history = History(book, workspace=pin)
    spec = history.render('one').spec
    assert spec.workspace == c.Workspace(commit=SHA, path='rules/SHARED.md')
    assert (spec.model, spec.effort, spec.ref) == ('claude-haiku-5-5', 'low', f'release-{str(history.task.id)[:8]}')
    assert spec.tools == c.ToolPolicy(disallowed_tools=('Edit',), allowed_tools=('Bash(ls *)',), credentials=False)
    assert spec.result_schema == book.templates['one'].schema
    assert History(book).render('one').spec.workspace is None


# --- A8: the repo's MCP servers (D43, R8; worker R34, D31) ---


def test_a_data_repos_job_gets_its_mcp_servers_after_the_templates(books: dict[str, Playbook]) -> None:
    """A8, D43, R8: a gamble2sql job, of a playbook template and of the `job` playbook's task template."""
    history = sc(books, repo='gamble2sql')
    history.add('shape')
    history.add('plan')
    own = books['software-change'].templates['implement'].tools
    assert own is not None
    assert history.render('implement').spec.tools == own.model_copy(
        update={'allowed_tools': ('Bash', 'mcp__shibui-finance'), 'mcp_servers': ('shibui-finance',)}
    )
    tools = {'allowed_tools': ['Read'], 'disallowed_tools': ['Edit'], 'mcp_servers': ['other']}
    job = History(books['job'], repo='gamble2sql', template={**TEMPLATE, 'repo': 'gamble2sql', 'tools': tools})
    assert job.render('job').spec.tools == c.ToolPolicy(
        allowed_tools=('Read', 'mcp__shibui-finance'),
        disallowed_tools=('Edit',),
        mcp_servers=('other', 'shibui-finance'),
    )


@pytest.mark.parametrize('repo', ['runtime', 'gamble-infra', 'shibui-workflow', 'caddy-jsonrpc-matcher'])
def test_a_job_of_a_repo_without_servers_keeps_its_templates_tools(books: dict[str, Playbook], repo: str) -> None:
    """A8, D43: a repo without `mcp_servers` (worker R34), of a playbook template and of a task template."""
    history = sc(books, repo=repo)
    history.add('shape')
    history.add('plan')
    assert history.render('implement').spec.tools == books['software-change'].templates['implement'].tools
    tools = {'allowed_tools': ['Read'], 'mcp_servers': ['shibui-finance']}
    job = History(books['job'], repo=repo, template={**TEMPLATE, 'repo': repo, 'tools': tools})
    assert job.render('job').spec.tools == c.ToolPolicy(allowed_tools=('Read',), mcp_servers=('shibui-finance',))


def test_a_template_that_names_the_server_gets_it_once(books: dict[str, Playbook], tmp_path: Path) -> None:
    """A8, D43: a playbook template that names the server and allows its rule, and a task template that names only
    the server, each rendered for gamble2sql."""
    book = context_playbook(
        tmp_path, 'x', tools="{mcp_servers: [shibui-finance], allowed_tools: ['mcp__shibui-finance', Bash]}"
    )
    assert History(book, repo='gamble2sql').render('one').spec.tools == c.ToolPolicy(
        allowed_tools=('mcp__shibui-finance', 'Bash'), mcp_servers=('shibui-finance',)
    )
    tools = {'allowed_tools': ['Read'], 'mcp_servers': ['shibui-finance']}
    job = History(books['job'], repo='gamble2sql', template={**TEMPLATE, 'repo': 'gamble2sql', 'tools': tools})
    assert job.render('job').spec.tools == c.ToolPolicy(
        allowed_tools=('Read', 'mcp__shibui-finance'), mcp_servers=('shibui-finance',)
    )


def test_a_ref_that_renders_invalid_is_refused(tmp_path: Path) -> None:
    book = context_playbook(tmp_path, 'x', ref="'--upload-pack=x'")
    with pytest.raises(RenderError, match='does not validate'):
        History(book).render('one')


def test_a_spec_above_one_mib_is_refused(books: dict[str, Playbook]) -> None:
    history = job_task(books, prompt='x' * (1024 * 1024))
    with pytest.raises(RenderError, match='above 1048576'):
        history.render('job')


def test_params_are_checked_and_in_the_context(books: dict[str, Playbook]) -> None:
    history = sc(books)
    history.add('shape')
    job = history.render('research', params={'question': 'Does boto3 raise NoCredentialsError?'})
    assert 'Does boto3 raise NoCredentialsError?' in job.spec.prompt  # type: ignore[operator]
    assert job.params == {'question': 'Does boto3 raise NoCredentialsError?'}
    with pytest.raises(RenderError, match='params of research'):
        history.render('research', params={})
    with pytest.raises(RenderError, match='params of plan'):
        history.render('plan', params={'question': 'x'})
    with pytest.raises(RenderError, match='no template'):
        history.render('deploy')


# --- A3: sessions (R9) ---


def test_a_first_shape_is_new_and_a_later_one_resumes_the_newest_shape(books: dict[str, Playbook]) -> None:
    history = sc(books)
    first = history.render('shape')
    assert first.spec.session.mode == 'new'
    assert first.session_id == first.spec.session.session_id
    assert first.resumes_job_id is None
    older = history.add('shape')
    newer = history.add('shape')
    history.say('reply', 'Use exit code 9.')
    later = history.render('shape')
    assert later.spec.session == c.SessionSpec(mode='resume', source_session_id=newer.reported_session_id)
    assert (later.resumes_job_id, later.session_id) == (newer.id, newer.reported_session_id)
    assert older.id != later.resumes_job_id


def test_implement_resumes_the_plans_session(books: dict[str, Playbook]) -> None:
    history = sc(books)
    history.add('shape')
    plan = history.add('plan')
    job = history.render('implement')
    assert job.spec.session == c.SessionSpec(mode='resume', source_session_id=plan.reported_session_id)
    assert job.resumes_job_id == plan.id


def test_fix_resumes_the_implementation_then_the_newest_fix(books: dict[str, Playbook]) -> None:
    history = sc(books)
    implement = history.add('implement')
    review = history.add('review')
    assert history.render('fix').spec.session.source_session_id == implement.reported_session_id
    fix = history.add('fix', result=fix_result(str(review.id)))
    history.add('review')
    assert history.render('fix').spec.session.source_session_id == fix.reported_session_id


def test_a_session_found_missing_is_passed_over(books: dict[str, Playbook]) -> None:
    """R9, orchestrator R8: a later job that failed with `session_restore` on a session makes it count as missing."""
    history = sc(books)
    older = history.add('shape')
    newer = history.add('shape')
    history.add(
        'shape', 'failed', failure_reason='session_restore', reported=False, session_id=newer.reported_session_id
    )
    job = history.render('shape')
    assert job.spec.session.source_session_id == older.reported_session_id
    history.add(
        'shape', 'failed', failure_reason='session_restore', reported=False, session_id=older.reported_session_id
    )
    assert history.render('shape').spec.session.mode == 'new'


@pytest.mark.parametrize('state', ['finished', 'failed'])
def test_ask_forks_the_chosen_ended_job(books: dict[str, Playbook], state: str) -> None:
    history = sc(books)
    source = history.add('implement', state, failure_reason=None if state == 'finished' else 'max_turns')
    job = history.render('ask', params={'question': 'Why exit code 9?'}, source_job=source.id)
    session = job.spec.session
    assert (session.mode, session.source_session_id) == ('fork', source.reported_session_id)
    assert session.session_id not in (None, source.reported_session_id)
    assert (job.resumes_job_id, job.session_id) == (source.id, session.session_id)


def test_a_fork_needs_an_ended_job_that_reported_a_session(books: dict[str, Playbook]) -> None:
    history = sc(books)
    running = history.add('implement', 'running')
    silent = history.add('plan', 'failed', failure_reason='setup', reported=False)
    question = {'question': 'Why?'}
    for source, error in ((None, 'no source_job'), (uuid4(), 'not a job of the task'), (running.id, 'running')):
        with pytest.raises(RenderError, match=error):
            history.render('ask', params=question, source_job=source)
    with pytest.raises(RenderError, match='no session'):
        history.render('ask', params=question, source_job=silent.id)


def planned(books: dict[str, Playbook]) -> tuple[History, JobRow]:
    """A software-change task whose spec is approved and whose plan finished and asked a question."""
    history = sc(books)
    shape = history.add('shape')
    history.say('approval', 'Go.', approved=True, approves_job_id=shape.id)
    plan = history.add('plan')
    history.say('question', 'Two questions.', source='factory')
    return history, plan


def test_plan_after_a_reply_resumes_the_newest_plans_session(books: dict[str, Playbook]) -> None:
    """R9 (D18): plan's `on: [reply]`."""
    history, older = planned(books)
    newest = history.add('plan')
    history.say('reply', 'Use exit code 9.')
    job = history.render('plan', trigger='reply')
    assert job.spec.session == c.SessionSpec(mode='resume', source_session_id=newest.reported_session_id)
    assert (job.resumes_job_id, job.session_id) == (newest.id, newest.reported_session_id)
    assert job.resumes_job_id != older.id


@pytest.mark.parametrize('trigger', ['approval', 'rejection', 'result', 'lost', None])
def test_plan_gets_a_new_session_on_every_other_trigger(books: dict[str, Playbook], trigger: Any) -> None:
    """R9 (D18): after the shape's approval, a rejection, a result (a research a reply led to) and a loss, and as a
    task's first job (no trigger), plan starts a new session, though a plan reported one."""
    history, plan = planned(books)
    job = history.render('plan', trigger=trigger)
    assert (job.spec.session.mode, job.resumes_job_id) == ('new', None)
    assert job.session_id == job.spec.session.session_id != plan.reported_session_id
    first = sc(books)
    first.say('approval', 'Go.', approved=True)
    assert first.render('plan', trigger=trigger).spec.session.mode == 'new'


def test_a_reply_while_no_plan_reported_a_session_gives_a_new_one(books: dict[str, Playbook]) -> None:
    history = sc(books)
    history.add('shape')
    history.add('plan', 'failed', failure_reason='setup', reported=False)
    history.say('reply', 'Try again.')
    job = history.render('plan', trigger='reply')
    assert (job.spec.session.mode, job.resumes_job_id) == ('new', None)


def test_a_reply_after_a_rejected_plan_resumes_the_newer_plans_session(books: dict[str, Playbook]) -> None:
    """D18: the rejection's plan started a session of its own, and a later reply resumes that one."""
    history, rejected = planned(books)
    history.say('approval', 'Smaller steps.', approved=False, approves_job_id=rejected.id)
    newer = history.add('plan')
    history.say('question', 'Which step first?', source='factory')
    history.say('reply', 'The error first.')
    job = history.render('plan', trigger='reply')
    assert (job.resumes_job_id, job.session_id) == (newer.id, newer.reported_session_id)
    assert job.session_id != rejected.reported_session_id


def test_a_reply_to_a_failed_plans_question_resumes_its_session(books: dict[str, Playbook]) -> None:
    history, _plan = planned(books)
    failed = history.add('plan', 'failed', failure_reason='max_turns')
    history.say('question', 'The plan failed (max_turns). Again?', source='factory')
    history.say('reply', 'Yes, finish it.')
    job = history.render('plan', trigger='reply')
    assert (job.resumes_job_id, job.session_id) == (failed.id, failed.reported_session_id)


def test_after_a_second_reply_plan_3_resumes_plan_2s_session(books: dict[str, Playbook]) -> None:
    """D18: a resumed job writes to the session it resumes, so plan 3 resumes plan 2's, which holds plan 1."""
    history, plan_1 = planned(books)
    history.say('reply', 'Use exit code 9.')
    plan_2 = history.add('plan', session_id=history.render('plan', trigger='reply').session_id)
    assert plan_2.reported_session_id == plan_1.reported_session_id
    history.say('question', 'And the other one?', source='factory')
    history.say('reply', 'Exit code 10.')
    plan_3 = history.render('plan', trigger='reply')
    assert (plan_3.resumes_job_id, plan_3.session_id) == (plan_2.id, plan_1.reported_session_id)


@pytest.mark.parametrize('trigger', ['reply', 'approval', 'rejection', 'result', 'lost', None])
def test_shape_implement_and_fix_resume_on_every_trigger(books: dict[str, Playbook], trigger: Any) -> None:
    """D18: only plan names `on`; shape (a rejection of the spec included), implement and fix resume as before."""
    history = sc(books)
    shape = history.add('shape')
    plan = history.add('plan')
    assert history.render('shape', trigger=trigger).resumes_job_id == shape.id
    assert history.render('implement', trigger=trigger).resumes_job_id == plan.id
    implement = history.add('implement')
    history.add('review')
    assert history.render('fix', trigger=trigger).resumes_job_id == implement.id


# --- R11 to R14: question, job, test-flow and test-guards ---


def session(template: Any) -> Any:
    """A template's session mode as its front matter writes it."""
    mode = template.front.session
    return mode if isinstance(mode, str) else mode.model_dump(exclude_none=True)


def properties(template: Any) -> dict[str, Any]:
    """A template's result fields and their types, and its required ones."""
    schema = template.schema
    return {'types': {k: v['type'] for k, v in schema['properties'].items()}, 'required': sorted(schema['required'])}


def test_r11_to_r14s_playbooks(books: dict[str, Playbook]) -> None:
    question, job, flow, guards = (books[n] for n in ('question', 'job', 'test-flow', 'test-guards'))
    limits = {n: (b.front.limits.max_jobs, b.front.limits.max_cost_usd) for n, b in books.items()}
    assert (limits['question'], limits['job'], limits['test-flow'], limits['test-guards']) == (
        (20, 10),
        (20, 60),
        (6, 1),
        (4, 1),
    )

    # R11
    answer = question.templates['answer']
    assert (question.front.first, question.allowed, question.front.approvals) == ('answer', ['answer'], [])
    assert (session(answer), answer.front.retry) == ({'resume': ['answer']}, 'fresh')
    assert (answer.front.model, answer.front.effort, answer.front.user_field) == (
        'claude-sonnet-5-5',
        'medium',
        'answer',
    )
    assert answer.tools == c.ToolPolicy(disallowed_tools=('Edit', 'Write', 'NotebookEdit'))
    assert answer.limits == c.Limits(timeout_s=1800, max_turns=50)
    assert properties(answer) == {'types': {'answer': 'string'}, 'required': ['answer']}

    # R12
    assert (job.front.task_template, job.allowed) == (True, ['job'])
    assert (session(job.templates['job']), job.templates['job'].front.retry) == ({'resume': ['job']}, 'none')

    # R13, R14: Haiku, read-only (R16's)
    for book in (flow, guards):
        for t in book.templates.values():
            assert (t.front.model, t.tools) == ('claude-haiku-5-5', READ_ONLY), t.name
    assert (flow.front.first, flow.allowed) == ('count', ['count', 'confirm'])
    assert [(a.before, a.after) for a in flow.front.approvals] == [('confirm', 'count')]
    assert (flow.templates['count'].front.retry, flow.templates['confirm'].front.retry) == ('fresh', 'none')
    assert properties(flow.templates['count']) == {
        'types': {'files': 'integer', 'names': 'array'},
        'required': ['files', 'names'],
    }
    assert flow.templates['count'].schema['properties']['names']['items'] == {'type': 'string'}  # type: ignore[index]
    assert properties(flow.templates['confirm']) == {'types': {'ok': 'boolean'}, 'required': ['ok']}
    assert (guards.front.first, guards.allowed, guards.front.approvals) == ('step', ['step', 'mr'], [])
    assert properties(guards.templates['step']) == {'types': {'done': 'boolean'}, 'required': ['done']}
    mr = guards.templates['mr']
    assert properties(mr) == {'types': {'mr_title': 'string'}, 'required': ['mr_title']}
    assert (mr.params['properties']['title']['type'], mr.params['required'], mr.front.mr_fields) == (
        'string',
        ['title'],
        ['mr_title'],
    )


def test_r11_to_r14s_prompts(books: dict[str, Playbook]) -> None:
    question = History(books['question'])
    assert question.render('answer').spec.prompt == 'Make `srt session pull` fail cleanly.\n'
    question.add('answer')
    question.say('reply', 'And {{ the orchestrator }}?')
    assert question.render('answer').spec.prompt == 'And {{ the orchestrator }}?\n'

    flow = History(books['test-flow'])
    flow.add('count', result={'files': 2, 'names': ['a.md', 'b.md']})
    assert 'counted 2 files directly in `docs/specs/` of this repo: a.md, b.md.' in (
        flow.render('confirm').spec.prompt or ''
    )
    guards = History(books['test-guards'])
    guards.add('step')
    assert (guards.render('mr', params={'title': 'Fix GAM-1'}).spec.prompt or '').endswith('\n\nFix GAM-1\n')


STINTS = (
    "The limits count per stint: the first stint starts with the task, and Christian's reply to a task that ended, or "
    'to a question asked at a limit, starts a new stint with fresh limits (`task.left`). Every `ask_user` of this rule '
    'sets `at_limit: true`.'
)
TOTAL_COST = "and the task's total cost, `task.cost_usd`, across all its stints"


def test_the_reply_rules_follow_the_tasks_phase(books: dict[str, Playbook]) -> None:
    """R18: a reply goes to shape until a plan exists, to plan until an implement exists, then to rule 5, so a reply to
    a failed shape's or plan's question never starts an implement; a rejection of the spec re-shapes; an approval
    passes its text on, and one whose start didn't happen leads on after a later reply, unless the reply asks for a
    change; an approval or a rejection always names a job (orchestrator D15: the factory refuses one that names none);
    a request to end the task completes it with an MR and starts no job without one, and so does a rejection's text
    asking it; a re-sent approval passes both texts, and every implement gets the plan approval's; rule 5 completes
    after a posted report and reaches the report at review's limit, before its fix fallback; only implement reports an
    `mr_url`; the caps cover the stint's limits and every template's, and ask for the approval at shape's and plan's
    (D42: the stints, `at_limit`, and the summary's total cost); research and ask come before any rule's start, and the
    rules apply again after them."""
    book = books['software-change']
    flat = ' '.join(book.prose.split())
    intro = flat.split('## 1.', 1)[0]
    assert (
        'An approval or a rejection always answers a question that named a job (yours, with `approve_job`, or the '
        "factory's after two broken decisions) and approves or rejects that job: the factory refuses one to a question "
        'that names none, so a yes or a no to such a question reaches you as a reply.'
    ) in intro
    assert 'approves no job' not in flat
    assert (
        "After rule 1 and before rule 2: a reply, or a rejection's text, that asks to end the task: `complete`, with a "
        'summary for the MR, once an `implement` job has reported an `mr_url`; before that, start no job: `ask_user` '
        'instead, saying that a cancel ends the task.'
    ) in intro
    assert (
        '`research` and `ask` (rule 9) may come before the `start_job` of any rule: when carrying out the rule that '
        "fits needs information nobody in the history has, or knowledge of an earlier job's work, start one of them "
        'first. After a `research` or `ask` job finished, apply the rules again to the trigger that led to it, with '
        'its `answer` in the notes of the job you then start, or in your question.'
    ) in intro
    rule9 = flat.split('## 9.', 1)[1]
    for template in ('research', 'ask'):
        before = '- Before the `start_job` of any rule, when carrying it out needs [^-]*'
        assert re.search(rf'{before}`start_job {template}`', rule9), template
    assert '- After either finished: the rules again, as the introduction says.' in rule9
    rule2 = flat.split('## 2.', 1)[1].split('## 3.', 1)[0]
    assert "or a rejection of the spec: `start_job shape`, with a rejection's text as notes." in rule2
    for newest, then, change in (
        ('shape', 'plan', 'spec: then `start_job shape`'),
        ('plan', 'implement', 'plan: then'),
    ):
        rule = (
            f"After an approval of the newest `{newest}` job: `start_job {then}`, with the approval's text as notes "
            f'when it has one. The same after a later reply while the newest `{newest}` job is still the one he '
            f"approved and no `{then}` job has been started (the {then} the approval should have led to didn't start), "
            "with the approval's text and the reply as notes, unless the reply asks to change the"
        )
        assert rule in flat
        assert f'unless the reply asks to change the {change}' in flat
        assert flat.index(rule) < flat.index(f'After any other reply while no `{then}` job has been started')
    assert '## 5. After a reply once an `implement` job has been started' in book.prose
    rule5 = flat.split('## 5.', 1)[1].split('## 6.', 1)[0]
    order = [
        "- When no `implement` job has reported an `mr_url` yet (the branch or its MR doesn't exist): `start_job "
        "implement`, with the reply and the text of Christian's approval of the plan, when it has one, as notes",
        "- Otherwise, when the task's newest job is a `report` that `posted` its note and the reply asks for no more "
        'work: `complete`',
        '- Otherwise, when the reply asks for a review',
        "isn't `lost` and review's limit isn't reached; `start_job report` otherwise",
        '- Otherwise: `start_job fix`',
    ]
    assert [rule5.index(part) for part in order] == sorted(rule5.index(part) for part in order)
    assert "or to a failed job's" not in flat
    caps = flat.split('## 7. The caps', 1)[1].split('## 8.', 1)[0]
    assert caps.startswith(' Before every `start_job` of any rule here')
    limits = book.front.limits
    assert (
        f"- When the stint's jobs in all or its cost have reached the playbook's limits ({limits.max_jobs} jobs, "
        f'${limits.max_cost_usd:g} per stint), no job can start: `ask_user` instead, naming the limit and what remains '
        'open.'
    ) in caps
    assert "- When the stint's jobs of that template have reached its limit" in caps
    for template, limit in limits.per_template.items():
        assert re.search(rf'(?<![\w-]){template} {limit}(?!\d)', caps), template
    assert "At shape's or plan's limit, when the newest job of that template finished, Christian hasn't" in caps
    assert STINTS in caps  # D42, orchestrator R41
    assert "task's" not in caps  # every limit is the stint's
    done = flat.split('## 8. Done', 1)[1].split('## 9.', 1)[0]
    assert TOTAL_COST in done  # D42: the summary names the total, whatever the stints


APPROVAL_CONDITIONS = {
    '2': (
        'After a `shape` job finished: when it is `ready` and has no `open_questions`, and an approval rule '
        '(`playbook.approvals`) names `shape` as its `after`, `ask_user` whether Christian approves the spec (say that '
        "`/go` approves it and a reply changes it), with that `shape` job's ID as `approve_job`; when it is `ready` "
        'and has no `open_questions` but no approval rule names `shape` as its `after`, `start_job plan`; otherwise '
        '`ask_user` with what it asks (its `reply` follows your question).'
    ),
    '3': (
        'After a `plan` job finished: with `questions`, `ask_user` them; without, when an approval rule '
        '(`playbook.approvals`) names `plan` as its `after`, `ask_user` whether Christian approves the plan, with that '
        "`plan` job's ID as `approve_job`, and when none does, `start_job implement`."
    ),
    '7': (
        "At shape's or plan's limit, when the newest job of that template finished, Christian hasn't approved it, and "
        'an approval rule names that template as its `after`, ask whether he approves it instead, with its ID as '
        '`approve_job`, since no new one can start; without such a rule, ask what remains, as for the other templates.'
    ),
}


def test_the_approvals_decide_when_the_router_asks_for_one(books: dict[str, Playbook]) -> None:
    """R18 (D23): rules 2, 3 and 7 ask for an approval only when an approval rule of the front matter names the
    template as its `after`; without one, rules 2 and 3 start the next phase and rule 7 asks what remains."""
    flat_prose = ' '.join(books['software-change'].prose.split())
    for rule, sentence in APPROVAL_CONDITIONS.items():
        following = str(int(rule) + 1)
        section = flat_prose.split(f'## {rule}.', 1)[1].split(f'## {following}.', 1)[0]
        assert sentence in section, rule
        assert flat_prose.count(sentence) == 1, rule
    assert 'without, `ask_user` whether Christian approves the plan' not in flat_prose  # the unconditional ask


ONLY_ASKS = (
    "After rule 1 and before rule 2, once the paragraph above doesn't fit: a reply that only asks a question and asks "
    'for no change'
)
SETTLED = 'a reply that only asks a question was settled above, before rule 2'


def test_a_reply_that_only_asks_is_answered_before_rule_2(books: dict[str, Playbook]) -> None:
    """R18 (D26): a reply that only asks a question is answered from the input, or through an `ask` job, and the gate
    is kept: the same `approve_job` again; a reply that mixes a question with a change follows the rules; rules 2, 3
    and 5 point back to it, and rule 3 still starts a plan after any other reply."""
    flat_prose = ' '.join(books['software-change'].prose.split())
    assert flat_prose.count(ONLY_ASKS) == 1
    end_task = flat_prose.index("After rule 1 and before rule 2: a reply, or a rejection's text, that asks to end")
    start = flat_prose.index(ONLY_ASKS)
    assert end_task < start < flat_prose.index('## 1.') < flat_prose.index('## 2.')
    paragraph = flat_prose[start:].split('`research` and `ask` (rule 9)', 1)[0]
    for part in (
        "A rejection's or an approval's text, a reply that asks for a change or mixes a question with a change, and an "
        "answer to a job's questions that also asks something follow the rules below as before",
        "when the task's newest `question` message names a job (`approves_job_id`), every `ask_user` of this paragraph "
        'names that same job as `approve_job`, so `/approve` and `/reject` still answer it; otherwise it names none.',
        '- When the input holds the answer: `ask_user`, with the answer as your `question`, taken only from the input',
        "- When the input doesn't hold the answer: `start_job ask`, with the question as `params.question` and as "
        '`source_job` the job the question is about',
        "when there is none, `ask_user`, saying that the input doesn't hold the answer.",
        "At ask's limit or the stint's limits (rule 7): `ask_user`, saying so, with `at_limit` as rule 7 says.",
        'no second `ask` for the same question',
    ):
        assert part in paragraph, part
    for rule, following in (('2', '3'), ('3', '4'), ('5', '6')):
        section = flat_prose.split(f'## {rule}.', 1)[1].split(f'## {following}.', 1)[0]
        assert section.count(SETTLED) == 1, rule
    rule3 = flat_prose.split('## 3.', 1)[1].split('## 4.', 1)[0]
    assert 'before rule 2), or a rejection of a plan: `start_job plan`, with its text as notes.' in rule3


def test_no_playbook_names_a_linear_issue() -> None:
    """Orchestrator R36's pattern (`GAM`, the factory's key) finds nothing in the playbooks, so a job that repeats its
    prompt's rule in an MR's text doesn't trip the MR guard."""
    for path in sorted(PLAYBOOKS.rglob('*')):
        if path.is_file():
            assert not re.search(r'(?<![A-Za-z0-9])GAM-\d+(?!\d)', path.read_text(), re.IGNORECASE), path


# --- A4: software-change ---

RESULT_FIELDS = {
    'shape': ['reply', 'spec', 'open_questions', 'ready'],
    'plan': ['summary', 'steps', 'questions'],
    'implement': [
        'branch', 'head', 'mr_url', 'mr_title', 'mr_description', 'checks', 'handoff', 'proposals', 'questions',
    ],
    'review': ['base', 'head', 'reviewed', 'extraction', 'mutations', 'findings', 'counts', 'suppressed'],
    'fix': [
        'review', 'dispositions', 'commit', 'head', 'branch', 'mr_title', 'mr_description', 'checks', 'outcome',
        'questions',
    ],
    'research': ['answer', 'sources'],
    'ask': ['answer'],
    'report': ['posted', 'note', 'pipeline'],
}  # fmt: skip


@pytest.mark.parametrize('template', sorted(RESULT_FIELDS))
def test_each_schema_takes_a_sample_and_refuses_one_without_a_required_field(
    books: dict[str, Playbook], template: str
) -> None:
    schema = books['software-change'].templates[template].schema
    assert schema is not None
    assert set(RESULT_FIELDS[template]) <= set(schema['required'])
    validator = Draft202012Validator(schema)
    assert list(validator.iter_errors(sample(template))) == []
    for name in RESULT_FIELDS[template]:
        broken = {k: v for k, v in sample(template).items() if k != name}
        assert list(validator.iter_errors(broken)), f'{template} without {name}'


def test_r16s_nested_required_fields(books: dict[str, Playbook]) -> None:
    """R16, D35 to D37, A4."""
    schemas = {t: books['software-change'].templates[t].schema for t in RESULT_FIELDS}
    items = {
        ('plan', 'steps'): {'files', 'tests', 'proof'},
        ('implement', 'checks'): {'command', 'exit_code'},
        ('review', 'mutations'): {'file', 'line', 'change', 'command', 'caught'},
        ('review', 'findings'): {'file', 'line', 'kind', 'summary', 'failure_scenario'},
        ('review', 'suppressed'): {'file', 'summary', 'matches'},
        ('fix', 'dispositions'): {'finding', 'file', 'kind', 'disposition', 'evidence'},
    }
    for (template, name), required in items.items():
        assert required <= set(schemas[template]['properties'][name]['items']['required']), (template, name)  # type: ignore[index]
    review = schemas['review']['properties']  # type: ignore[index]
    assert review['extraction']['enum'] == ['text', 'transcript', 'clean', 'lost']
    assert review['mutations']['items']['properties']['caught']['type'] == 'boolean'
    assert review['findings']['items']['properties']['kind']['enum'] == list(KINDS)
    assert review['counts']['required'] == list(KINDS)
    assert list(review['counts']['properties']) == list(KINDS)
    fix = schemas['fix']['properties']  # type: ignore[index]
    assert fix['dispositions']['items']['properties']['kind']['enum'] == list(KINDS)
    assert fix['dispositions']['items']['properties']['disposition']['enum'] == ['fix', 'reject', 'leave', 'ask']
    assert fix['outcome']['enum'] == ['ask', 'nothing_to_fix', 'prose_only', 'fixed']
    validator = Draft202012Validator(schemas['review'])  # type: ignore[arg-type]
    broken = sample('review')
    del broken['mutations'][0]['caught']
    assert list(validator.iter_errors(broken))


READ_ONLY = c.ToolPolicy(
    disallowed_tools=('Edit', 'Write', 'NotebookEdit'),
    allowed_tools=('Bash(git log *)', 'Bash(git show *)', 'Bash(git diff *)', 'Bash(ls *)'),
)
SHAPE_PLAN = c.ToolPolicy(  # read-only plus (D24, D28), without tokens (D27)
    credentials=False,
    disallowed_tools=('Edit', 'Write', 'NotebookEdit'),
    allowed_tools=(
        'Read', 'Grep', 'Glob', 'Bash(git log *)', 'Bash(git show *)', 'Bash(git diff *)', 'Bash(git grep *)',
        'Bash(ls *)', 'Bash(grep *)', 'Bash(head *)', 'Bash(tail *)', 'Bash(wc *)',
    ),
)  # fmt: skip
FULL = c.ToolPolicy(
    permission_mode='acceptEdits',
    allowed_tools=('Bash',),
    disallowed_tools=(
        'Bash(*glab mr merge*)', 'Bash(*glab mr approve*)', 'Bash(*glab api*merge*)', 'Bash(*glab api*approv*)',
        'Bash(*gh pr merge*)', 'Bash(*gh pr review*)', 'Bash(*gh api*)', 'Bash(*git push*--force*)',
        'Bash(*git push*-f *)', 'Bash(*git push*+*)', 'Bash(*git push*master*)', 'Bash(*git push*main*)',
    ),
)  # fmt: skip
REVIEW = c.ToolPolicy(
    credentials=False,
    allowed_tools=('Bash', 'Read', 'Grep', 'Glob', 'Skill', 'Task', 'Agent'),
    disallowed_tools=(
        'Edit', 'Write', 'NotebookEdit', 'Bash(*git*push*)', 'Bash(*git*commit*)', 'Bash(*glab mr note*)',
        'Bash(*glab mr update*)', 'Bash(*glab mr approve*)', 'Bash(*glab mr merge*)', 'Bash(*glab api*)',
        'Bash(*gh *)', 'Bash(*curl*)', 'Bash(*wget*)',
    ),
)  # fmt: skip
NONE = c.ToolPolicy(
    disallowed_tools=(
        'Bash', 'Edit', 'Write', 'NotebookEdit', 'Read', 'Grep', 'Glob', 'WebSearch', 'WebFetch', 'Task', 'Agent',
        'Skill',
    )
)  # fmt: skip
R16 = {
    # template: (phase, session, retry, model, effort, tools, timeout_s, max_turns)
    'shape': ('shape', {'resume': ['shape']}, 'resume', 'claude-opus-5-5', 'high', SHAPE_PLAN, 3600, 100),
    'plan': ('plan', {'resume': ['plan'], 'on': ['reply']}, 'fresh', 'claude-opus-5-5', 'xhigh', SHAPE_PLAN, 3600, 150),
    'implement': ('implement', {'resume': ['plan']}, 'resume', 'claude-opus-5-5', 'xhigh', FULL, 10800, 400),
    'review': ('review', 'new', 'fresh', 'claude-opus-5-5', 'high', REVIEW, 3600, 100),  # D31
    'fix': ('review', {'resume': ['implement', 'fix']}, 'resume', 'claude-opus-5-5', 'xhigh', FULL, 10800, 400),
    'research': (
        'research', 'new', 'fresh', 'claude-sonnet-5-5', 'medium',
        READ_ONLY.model_copy(update={'allowed_tools': (*READ_ONLY.allowed_tools, 'WebSearch', 'WebFetch')}), 1800, 100,
    ),
    'ask': ('ask', {'fork': 'chosen'}, 'none', 'claude-sonnet-5-5', 'medium', NONE, 900, 20),
    'report': (
        'report', 'new', 'fresh', 'claude-haiku-5-5', 'low',
        c.ToolPolicy(  # D30: Edit and Write left the deny list, since a deny rule wins over an allow rule
            allowed_tools=(
                'Read', 'Edit(local_state/**)', 'Bash(glab mr note *)', 'Bash(glab ci get *)', 'Bash(gh pr comment *)',
                'Bash(gh pr view *)',
            ),
            disallowed_tools=('NotebookEdit',),
        ),
        600, 20,
    ),
}  # fmt: skip


@pytest.mark.parametrize('template', sorted(R16))
def test_r16s_templates_exactly(books: dict[str, Playbook], template: str) -> None:
    t = books['software-change'].templates[template]
    phase, mode, retry, model, effort, tools, timeout_s, max_turns = R16[template]
    assert (t.front.phase, session(t), t.front.retry, t.front.model, t.front.effort) == (
        phase,
        mode,
        retry,
        model,
        effort,
    )
    assert t.tools == tools
    assert t.limits == c.Limits(timeout_s=timeout_s, max_turns=max_turns)
    # D27: shape, plan and review run without tokens; implement, fix and report keep theirs to push and post, and
    # research and ask keep the default
    assert t.tools.credentials is (template not in ('shape', 'plan', 'review')), template


def test_an_allowed_git_grep_runs_the_program_its_pager_option_names(tmp_path: Path) -> None:
    """D28: `git grep -O<cmd>` (`--open-files-in-pager`) runs `<cmd>`, and so do a bundled `-nO<cmd>` and an
    abbreviated `--open=<cmd>`, so a deny list naming `-O` wouldn't hold; Christian kept `Bash(git grep *)` for shape
    and plan with no deny entry (Nov 5 2026), which R16's exact tools keep."""
    repo = tmp_path / 'repo'
    repo.mkdir()
    git(repo, 'init', '-q', '-b', 'master')
    commit(repo, 'found.txt')
    for option in ('-O', '-nO', '--open='):
        marker = tmp_path / f'ran-{option.strip("-=")}'
        git(repo, 'grep', f'{option}touch {marker}', '-e', 'found')
        assert marker.exists(), option
    assert 'Bash(git grep *)' in SHAPE_PLAN.allowed_tools
    assert not [rule for rule in SHAPE_PLAN.disallowed_tools if 'git' in rule]


def test_r15_and_r16s_front_matter(books: dict[str, Playbook]) -> None:
    book = books['software-change']
    front_ = book.front
    assert front_.first == 'shape'
    assert front_.templates == ['shape', 'plan', 'implement', 'review', 'fix', 'research', 'ask', 'report']
    assert (front_.limits.max_jobs, front_.limits.max_cost_usd) == (40, 100)
    assert front_.limits.per_template == {
        'review': 5, 'fix': 5, 'plan': 3, 'implement': 2, 'shape': 20, 'research': 5, 'ask': 5, 'report': 2,
    }  # fmt: skip
    assert [(a.before, a.after) for a in front_.approvals] == [
        ('plan', 'shape'),
        ('implement', 'plan'),
        ('fix', 'plan'),
    ]
    fields = {
        name: (t.front.router_fields, t.front.user_field, t.front.mr_fields, t.front.spec_field)
        for name, t in book.templates.items()
    }
    assert fields == {
        'shape': (['ready', 'open_questions'], 'reply', [], 'spec'),
        'plan': (['questions'], 'summary', [], None),
        'implement': (
            ['mr_url', 'head', 'checks', 'questions'],
            'questions',
            ['branch', 'mr_title', 'mr_description'],
            None,
        ),
        'review': (['counts', 'extraction', 'head'], None, [], None),
        'fix': (
            ['review', 'outcome', 'commit', 'questions'],
            'questions',
            ['branch', 'mr_title', 'mr_description'],
            None,
        ),
        'research': (['answer'], None, [], None),
        'ask': (['answer'], 'answer', [], None),
        'report': (['posted'], None, [], None),
    }
    question = {'type': 'object', 'properties': {'question': {'type': 'string'}}, 'required': ['question']}
    for name, t in book.templates.items():
        if name in ('research', 'ask'):
            assert t.params['properties'].keys() == question['properties'].keys()
            assert t.params['required'] == ['question']
        else:
            assert t.params['properties'] == {}


def test_review_fix_and_report_run_at_the_mrs_branch(books: dict[str, Playbook]) -> None:
    history = sc(books, ref='master')
    history.add('shape')
    history.add('plan')
    history.add('implement')
    review = history.add('review')
    history.add('fix', 'failed', failure_reason='timeout')
    history.add('review', 'failed', failure_reason='claude_error', reported=False)
    branch = f'factory/{str(history.task.id)[:8]}'
    for template in ('review', 'fix', 'report'):
        assert history.render(template).spec.ref == branch, template
    for template in ('shape', 'plan', 'implement'):
        assert history.render(template).spec.ref == 'master', template
    assert f'git checkout -B {branch} origin/{branch}' in history.render('fix').spec.prompt  # type: ignore[operator]
    assert f'The review job {review.id}' in history.render('fix').spec.prompt  # type: ignore[operator]


def review_base(history: History) -> str:
    prompt = re.sub(r'\s+', ' ', history.render('review').spec.prompt or '')
    match = re.search(r'git reset --soft (\$\(git merge-base \S+ HEAD\)|[0-9a-f]{40})', prompt)
    assert match, prompt
    return match.group(1)


MERGE_BASE = '$(git merge-base origin/master HEAD)'


def test_the_review_base_in_round_1_is_the_merge_base(books: dict[str, Playbook]) -> None:
    history = sc(books)
    history.add('implement')
    assert review_base(history) == MERGE_BASE


def test_the_review_base_after_a_sorted_round_is_its_reviews_head(books: dict[str, Playbook]) -> None:
    """A4: R1, F1, R2 gives R2 R1's head; R1, F1, R2 `lost`, F2, R3 gives R3 R1's head."""
    history = sc(books)
    history.add('implement')
    r1 = history.add('review', result=review_result('1' * 40))
    history.add('fix', result=fix_result(str(r1.id), [disposition('fix')]))
    assert review_base(history) == '1' * 40
    history.add('review', result=review_result('2' * 40, [], extraction='lost'))
    assert review_base(history) == '1' * 40  # a review after a lost one: the same base again
    history.add('fix', result=fix_result(''))
    assert review_base(history) == '1' * 40


def test_a_review_after_a_failed_fix_gets_the_same_base_again(books: dict[str, Playbook]) -> None:
    history = sc(books)
    history.add('implement')
    history.add('review', result=review_result('1' * 40))
    history.add('fix', 'failed', failure_reason='timeout')
    assert review_base(history) == MERGE_BASE


def test_the_review_prompt_follows_r17(books: dict[str, Playbook]) -> None:
    history = sc(books)
    history.add('implement')
    job = history.render('review')
    prompt = job.spec.prompt
    assert prompt is not None
    order = [
        'git rev-parse HEAD',
        'git reset --soft',
        'git diff --cached --stat',
        'built-in skill named exactly `code-review`',
        "`high -- Review only this round's changes: the staged diff (git diff --cached). The commits up to HEAD were "
        'reviewed in earlier rounds: read them for context only, and report nothing outside the staged diff. Report '
        'every finding in your final reply as plain text, one per line: file:line, summary, failure scenario.`',
        '"type":"tool_use","id":"[^"]+","name":"(StructuredOutput|ReportFindings)"',
        f'/home/richter/.claude/projects/{c.project_dir_name("/home/richter/work/shibui/runtime")}',
        '*/subagents/*.jsonl',
        '## Not findings',
    ]
    flat = re.sub(r'\s+', ' ', prompt)
    positions = [flat.find(re.sub(r'\s+', ' ', text)) for text in order]
    assert -1 not in positions, [t for t, p in zip(order, positions, strict=True) if p == -1]
    assert positions == sorted(positions)
    for extraction in ('`text`', '`transcript`', '`clean`', '`lost`'):
        assert extraction in flat
    assert job.spec.tools.credentials is False


def review_level(history: History) -> str:
    """The level the review's step 2 passes to the `code-review` skill (R17 (2), D31)."""
    prompt = re.sub(r'\s+', ' ', history.render('review').spec.prompt or '')
    levels = re.findall(r"`(\w+) -- Review only this round's changes: ", prompt)
    assert len(levels) == 1, prompt
    return levels[0]


def test_a_review_of_fix_commits_runs_the_skill_at_medium(books: dict[str, Playbook]) -> None:
    """D31, R17 (2): a round whose base is an earlier review's head reviews only fix commits, at `medium`; the rest of
    the arguments stays word for word."""
    history = sc(books)
    history.add('implement')
    r1 = history.add('review', result=review_result('1' * 40))
    history.add('fix', result=fix_result(str(r1.id), [disposition('fix')]))
    flat = re.sub(r'\s+', ' ', history.render('review').spec.prompt or '')
    assert (
        "`medium -- Review only this round's changes: the staged diff (git diff --cached). The commits up to HEAD were "
        'reviewed in earlier rounds: read them for context only, and report nothing outside the staged diff. Report '
        'every finding in your final reply as plain text, one per line: file:line, summary, failure scenario.`'
    ) in flat
    assert '`high -- Review only' not in flat
    assert review_base(history) == '1' * 40


def test_the_skills_level_follows_the_reviews_base(books: dict[str, Playbook]) -> None:
    """D31: `high` with the merge-base (the whole MR), `medium` with an earlier review's head (fix commits); a review
    repeated after a `lost` or a `clean` review, or after a failed fix, keeps its round's base and level."""
    history = sc(books)
    history.add('implement')
    assert (review_base(history), review_level(history)) == (MERGE_BASE, 'high')
    history.add('review', result=review_result('1' * 40, [], extraction='lost'))
    assert (review_base(history), review_level(history)) == (MERGE_BASE, 'high')
    history.add('review', result=review_result('2' * 40, []))  # clean
    assert (review_base(history), review_level(history)) == (MERGE_BASE, 'high')
    r3 = history.add('review', result=review_result('3' * 40))
    history.add('fix', 'failed', failure_reason='timeout')
    assert (review_base(history), review_level(history)) == (MERGE_BASE, 'high')
    history.add('fix', result=fix_result(str(r3.id), [disposition('fix')]))
    assert (review_base(history), review_level(history)) == ('3' * 40, 'medium')
    history.add('review', result=review_result('4' * 40, [], extraction='lost'))
    assert (review_base(history), review_level(history)) == ('3' * 40, 'medium')


def review_steps(prompt: str) -> dict[int, str]:
    """The review's numbered steps before "Not findings", each flattened (an indented list stays in its step)."""
    parts = re.split(r'\n(\d+)\. ', prompt.split('## Not findings', 1)[0])
    return {int(n): flat(text) for n, text in zip(parts[1::2], parts[2::2], strict=True)}


# D37: the test-gap step's sentences, in order
TEST_GAPS = (
    'When `extraction` is `lost`, skip this step: `mutations` is empty, and the review returns no findings.',
    "for each behaviour this round's staged diff changes, name a change to the code that the tests wouldn't catch: a "
    'changed operator or constant, a dropped branch or call, `strip(_OWS)` made a plain `strip()`.',
    'A round that changes no behaviour (docs or tests only) names none.',
    'Mutate no file whose path holds `commit` or `push`: its restore below would match the deny rule '
    '`Bash(*git*commit*)` or `Bash(*git*push*)` and be refused, and the file would stay mutated.',
    'Run at most 3 of them, where a run is cheap, one at a time:',
    '- apply it with Bash;',
    "- run only the tests that cover it: the repo's test command narrowed to those files (for runtime "
    '`uv run pytest <files>`);',
    "- restore the file with `git checkout -- <file>` (step 1's reset left git's index at the branch's head);",
    '- check that `git diff --stat` prints nothing, before the next mutation and before you return.',
    'Record each one you ran in `mutations`: its file, its line, the change, the command, and whether a test that '
    'covers the change failed (`caught`).',
    'A mutation that survives (the tests pass) is a finding of the kind `test` at the mutated line: its summary names '
    'the change and the tests run, its failure scenario what a later change could break unnoticed.',
    'A mutation the tests catch (a test that covers the change fails) is no finding, whatever was skipped beside it.',
    'A run in which no test that covers the change failed while some of them were skipped (a test that needs a '
    "service skips without it, and pytest still exits 0; pytest's verbose output names each skipped test, for runtime "
    '`uv run pytest -vv <files>`, since its pytest options hold `-q`) proves nothing: leave it out of `mutations`, and '
    "take it as a gap you don't run.",
    "A gap you don't run (no cheap run: its tests need a service, which the tests then skip, or are too slow) is a "
    'finding only when no test reaches the changed line, as a search of the tests with the Grep tool shows, and its '
    'summary says it was not run.',
)
# D35: the five kinds, defined in the sort, in the schemas' order
KIND_LINES = (
    "- `code`: the code does something wrong, or something the spec doesn't ask for;",
    '- `test`: a test is missing or wrong, or a change to the code would pass every test (step 4);',
    "- `docs`: a text (a spec, CLAUDE.md, a README, a docstring, a comment, the MR's description) disagrees with the "
    'code or the record, or states something false;',
    '- `precision`: a text is true but could be said more exactly;',
    '- `wording`: how a text reads (a typo, grammar, phrasing), its meaning unchanged.',
)


@pytest.mark.parametrize('later', [False, True])
def test_the_review_defines_the_kinds_and_looks_for_test_gaps(books: dict[str, Playbook], later: bool) -> None:
    """R16, R17 (review), D35, D37, D41, A4."""
    history = sc(books)
    history.add('implement')
    if later:
        r1 = history.add('review', result=review_result('1' * 40))
        history.add('fix', result=fix_result(str(r1.id), [disposition('fix')]))
    assert review_level(history) == ('medium' if later else 'high')
    job = history.render('review')
    prompt = job.spec.prompt or ''
    whole = flat(prompt)
    steps = review_steps(prompt)
    assert list(steps) == [1, 2, 3, 4, 5, 6, 7]
    for sentence in TEST_GAPS:
        assert (steps[4].count(sentence), whole.count(sentence)) == (1, 1), sentence
    places = [steps[4].index(s) for s in TEST_GAPS]
    assert places == sorted(places)
    assert "Take its findings from the skill's result" in steps[3]
    assert 'mutation' not in steps[3]
    assert steps[6].startswith("Sort each finding, the skill's, step 4's and step 5's:")
    assert 'as the skill, step 4 or step 5 gave them' in steps[6]
    for line in KIND_LINES:
        assert (steps[6].count(line), whole.count(line)) == (1, 1), line
    places = [steps[6].index(line) for line in KIND_LINES]
    assert places == sorted(places)
    assert steps[6].index(KIND_LINES[-1]) < steps[6].index('Count the findings per kind in `counts`.')
    assert steps[7].startswith('Return your structured output.')
    intro = flat(prompt.split('\n1. ', 1)[0])
    assert (
        'you change no file but the mutations of step 4, each undone before the next, and you commit nothing and push '
        "nothing. Work through every step below; don't end your turn before step 7."
    ) in intro
    assert 'you change no file, commit nothing' not in whole
    assert '`docs` or `wording`' not in whole
    assert job.spec.tools == REVIEW
    assert (job.spec.model, job.spec.effort) == ('claude-opus-5-5', 'high')
    assert (job.spec.limits.timeout_s, job.spec.limits.max_turns) == (3600, 100)


# D41: step 4's rule for code no spec requires, the over-building step (5), and the hardening item of "Not findings"
UNREQUIRED_SURVIVOR = (
    "A mutation that survives in code that the task's spec, the repo's specs and its CLAUDE.md don't require is a "
    'finding of the kind `code`, not `test`, its summary "remove the code: …".'
)
OVER_BUILDING_STEP = (
    "Look for over-building. When `extraction` is `lost`, skip this step. Otherwise read this round's staged diff "
    "against the task's spec, below, and report as findings of the kind `code`: - a materially simpler design that "
    "meets the spec, the summary naming it; - code that guards against a case, or does something, that the task's "
    'spec, the repo\'s specs and its CLAUDE.md don\'t require, the summary saying "remove" or "narrow". A round that '
    'changes no behaviour reports none.'
)
HARDENING = (
    "- Hardening beyond what the spec requires: a guard, a check or a fallback against a case that the task's spec, "
    "the repo's specs and its CLAUDE.md don't ask to handle. This item never covers a defect that makes the change "
    'itself leak a secret, lose data or break existing behaviour.'
)


@pytest.mark.parametrize('later', [False, True])
def test_the_review_looks_for_over_building(books: dict[str, Playbook], later: bool) -> None:
    """D41, A4."""
    history = sc(books)
    history.add('implement')
    if later:
        r1 = history.add('review', result=review_result('1' * 40))
        history.add('fix', result=fix_result(str(r1.id), [disposition('fix')]))
    prompt = history.render('review').spec.prompt or ''
    whole = flat(prompt)
    steps = review_steps(prompt)
    assert (steps[4].count(UNREQUIRED_SURVIVOR), whole.count(UNREQUIRED_SURVIVOR)) == (1, 1)
    assert steps[4].index(TEST_GAPS[10]) < steps[4].index(UNREQUIRED_SURVIVOR) < steps[4].index(TEST_GAPS[11])
    assert (steps[5], whole.count(OVER_BUILDING_STEP)) == (OVER_BUILDING_STEP, 1)
    not_findings = flat(prompt.split('## Not findings', 1)[1])
    assert not_findings.startswith(f" - The decisions in the task's spec, below. {HARDENING} ")
    assert whole.count(HARDENING) == 1


def test_the_review_writes_not_findings_from_finished_jobs_only(books: dict[str, Playbook]) -> None:
    history = sc(books)
    history.add('implement')
    r1 = history.add(
        'review',
        result=review_result(
            '1' * 40, suppressed=[{'file': 'src/b.py', 'summary': 'a broad except', 'matches': 'decision 2'}]
        ),
    )
    dispositions = [
        disposition('reject', finding='an off-by-one'),
        disposition('leave', file='src/c.py', finding='a rename', evidence='a follow-up: rename later'),
        disposition('fix', file='src/d.py', finding='a missing test'),
    ]
    history.add('fix', result=fix_result(str(r1.id), dispositions))
    history.add('fix', 'failed', failure_reason='timeout')
    history.add('review', 'failed', failure_reason='claude_error')
    prompt = history.render('review').spec.prompt
    assert prompt is not None
    not_findings = prompt.split('## Not findings', 1)[1].split('## The task', 1)[0]
    assert 'The decisions in the task' in not_findings
    assert '`src/a.py`: an off-by-one (rejected in an earlier round, with this evidence: pytest' in not_findings
    assert '`src/c.py`: a rename (left as a follow-up in an earlier round)' in not_findings
    assert '`src/b.py`: a broad except (suppressed in an earlier round: decision 2)' in not_findings
    assert 'src/d.py' not in not_findings
    assert '## The task' in prompt.split('## Not findings', 1)[1]


def fix_review(history: History) -> str | None:
    """The review a fix's prompt names (R16), or None without one."""
    prompt = history.render('fix').spec.prompt
    assert prompt is not None
    named = re.search(r'Set `review` to `([0-9a-f-]{36})`', prompt)
    if named is None:
        assert '## No review this round' in prompt
        assert 'Set `review` to an empty string' in prompt
        return None
    assert f'The review job {named.group(1)}' in prompt
    return named.group(1)


def test_a_fixs_review(books: dict[str, Playbook]) -> None:
    """R16 (a fix's review), A4."""
    history = sc(books)
    history.add('implement')
    assert fix_review(history) is None  # the MR guard's remedy
    r1 = history.add('review')
    assert fix_review(history) == str(r1.id)
    history.add('fix', 'failed', failure_reason='timeout')
    assert fix_review(history) == str(r1.id)
    history.add('fix', result=fix_result(str(r1.id), [disposition('ask')], outcome='ask'))
    history.say('reply', 'Keep the exit code.')
    assert fix_review(history) is None  # after an `ask` round
    history.add('review', result=review_result('2' * 40, [], extraction='lost'))
    assert fix_review(history) is None
    history.add('review', result=review_result('3' * 40, []))
    assert fix_review(history) is None  # clean
    suppressed = [{'file': 'src/a.py', 'summary': 'an off-by-one', 'matches': 'rejected'}]
    history.add('review', result=review_result('4' * 40, [], suppressed=suppressed, extraction='text'))
    assert fix_review(history) is None  # every finding suppressed
    r5 = history.add('review', result=review_result('5' * 40))
    assert fix_review(history) == str(r5.id)


def test_a_fix_after_a_failed_implement_takes_the_tasks_review(books: dict[str, Playbook]) -> None:
    history = sc(books)
    history.add('implement', 'failed', failure_reason='max_turns')
    r1 = history.add('review')
    assert fix_review(history) == str(r1.id)


def expected_outcome(result: dict[str, Any]) -> str:
    """R16's order: the first that fits."""
    if not result['review']:
        return 'fixed' if result['commit'] else 'nothing_to_fix'
    sorted_fix = [d for d in result['dispositions'] if d['disposition'] == 'fix']
    if any(d['disposition'] == 'ask' for d in result['dispositions']):
        return 'ask'
    if not sorted_fix:
        return 'nothing_to_fix'
    if all(d['kind'] in ('wording', 'precision') for d in sorted_fix):
        return 'prose_only'
    return 'fixed'


OUTCOME_ORDER = (
    'the first that fits, in this order: 1. `ask`: a finding is sorted `ask`; 2. `nothing_to_fix`: no finding is '
    'sorted `fix`; 3. `prose_only`: every finding sorted `fix` is of the kind `wording` or `precision`; 4. `fixed`: '
    'otherwise.'
)


def test_r16s_outcome_order(books: dict[str, Playbook]) -> None:
    """R16's order, D36, A4."""
    review = str(uuid4())
    wording, precision = disposition('fix', kind='wording'), disposition('fix', kind='precision')
    cases = [
        ([disposition('ask'), disposition('reject')], 'ask'),
        ([disposition('ask'), wording], 'ask'),
        ([disposition('ask'), precision], 'ask'),
        ([wording], 'prose_only'),
        ([precision], 'prose_only'),
        ([wording, precision], 'prose_only'),
        ([precision, disposition('reject'), disposition('leave')], 'prose_only'),
        ([precision, disposition('fix', kind='docs')], 'fixed'),
        ([wording, precision, disposition('fix', kind='test')], 'fixed'),
        ([disposition('reject')], 'nothing_to_fix'),
    ]
    validator = Draft202012Validator(books['software-change'].templates['fix'].schema)  # type: ignore[arg-type]
    for dispositions, outcome in cases:
        result = fix_result(review, dispositions, outcome=outcome)
        assert list(validator.iter_errors(result)) == [], dispositions
        assert expected_outcome(result) == outcome, dispositions
    assert expected_outcome(fix_result('', [], commit='')) == 'nothing_to_fix'
    assert expected_outcome(fix_result('', [])) == 'fixed'
    history = sc(books)
    history.add('implement')
    history.add('review')
    prompt = flat(history.render('fix').spec.prompt)
    assert prompt.count(OUTCOME_ORDER) == 1
    assert 'wording_only' not in prompt
    assert 'A fix without a review: `fixed` when it pushed a commit, `nothing_to_fix` otherwise.' in prompt


# the fix bullet's sentences after D22's on `wording` (D36, D37), and the kind rule after the four sorts (D35)
PRECISION_SORT = (
    'A finding of the kind `precision` that holds is `fix`, not `leave`: make the text exact, and change nothing else.'
)
MUTATION_SORT = (
    'A `test` finding of a mutation that survived is `fix` when the behaviour it leaves untested is one that the '
    "task's spec, a requirement or acceptance item of the repo's specs, or this MR's own change states: add the test "
    "that kills the mutation, and give the mutation's run before and after it in `evidence`; otherwise it is `leave`, "
    'a test that could be stronger;'
)
KIND_RULE = (
    "Each disposition's `kind` is the review's, with one exception: when your reproduction shows that a `precision` "
    'or `wording` finding is a contradiction (its text disagrees with the code or the record, or states something '
    'false), give it the kind `docs` and say so in `evidence`. Never lower a kind.'
)


def test_the_fix_sorts_precision_and_surviving_mutations_and_keeps_the_kind(books: dict[str, Playbook]) -> None:
    """D35, D36, D37, R17 (fix)."""
    history = sc(books)
    history.add('implement')
    history.add('review')
    prompt = flat(history.render('fix').spec.prompt)
    sorts = prompt.split('Reproduce every finding first', 1)[1].split('Set `review` to', 1)[0]
    fix = sorts.split('- `fix`: ', 1)[1].split('- `reject`: ', 1)[0]
    wording = 'not where it could read better.'
    for sentence in (PRECISION_SORT, MUTATION_SORT):
        assert (fix.count(sentence), prompt.count(sentence)) == (1, 1), sentence
    assert fix.index(wording) < fix.index(PRECISION_SORT) < fix.index(MUTATION_SORT)
    assert fix.rstrip().endswith(MUTATION_SORT)
    after = sorts.split('- `ask`: ', 1)[1]
    assert (after.count(KIND_RULE), prompt.count(KIND_RULE)) == (1, 1)
    schema = books['software-change'].templates['fix'].schema
    kind = schema['properties']['dispositions']['items']['properties']['kind']  # type: ignore[index]
    assert 'raised to docs only' in kind['description']
    assert 'never lowered' in kind['description']


def test_the_fix_fixes_only_what_breaks_something_written_down(books: dict[str, Playbook]) -> None:
    """D22: every finding reproduced first; `fix` only for what breaks something written down, `leave` for the rest."""
    history = sc(books)
    history.add('implement')
    history.add('review')
    prompt = flat(history.render('fix').spec.prompt)
    sorts = prompt.split('Reproduce every finding first', 1)[1].split('Set `review` to', 1)[0]
    assert sorts.startswith(' (a test, a command and its output, the line that shows it), then sort it, each one of:')
    parts = re.split(r'- `(fix|reject|leave|ask)`: ', sorts)
    assert parts[1::2] == ['fix', 'reject', 'leave', 'ask']  # each once, in this order
    fix, reject, leave, ask = parts[2::2]  # each bullet's own text, up to the next one
    assert fix.startswith(
        "it holds, and it breaks something written down: the task's spec or its decisions, a requirement, decision or "
        "acceptance item of the repo's specs, the repo's CLAUDE.md, a check, what this MR's own change says it does"
    )
    assert 'or a text that disagrees with the code or the record (a spec line, a comment, a docstring)' in fix
    assert 'Give the reproduction and what you changed in `evidence`' in fix
    assert (
        'A finding of the kind `wording` is `fix` only where the text says something false or contradicts the spec, '
        'not where it could read better'
    ) in fix
    assert reject.startswith("it doesn't hold; give the evidence in `evidence`")
    assert leave.startswith(
        'it holds, but it breaks nothing written down: an edge case on a path no requirement names, a refactor, a '
        "cleanup, a text that could read better, a test that could be stronger, or a suggestion outside this MR's spec"
    )
    assert "A `leave` alone doesn't keep the review loop going" in leave
    assert ask.startswith('only Christian can decide it')
    schema = books['software-change'].templates['fix'].schema
    evidence = schema['properties']['dispositions']['items']['properties']['evidence']  # type: ignore[index]
    assert evidence['description'].startswith('fix: the reproduction and what changed;')


OVER_BUILDING_ITEM = (
    "the workspace file's rule *Build the least that meets the spec* (code that does something the spec doesn't ask "
    'for),'
)
OVER_BUILDING_SORT = (
    "A finding that the code does something the spec doesn't ask for, or that a simpler design meets the spec, is "
    '`fix` when it holds: remove or narrow the code, and add nothing. It is `ask` instead when the removal would leave '
    'the spec unmet, or when the simpler design departs from the design of the plan Christian approved: say what he '
    'must decide in `evidence` and in `questions`.'
)


def test_the_fix_removes_over_building_or_asks(books: dict[str, Playbook]) -> None:
    """D41: the workspace file's rule in D22's list, and the sort of over-building, each once in the `fix` bullet."""
    history = sc(books)
    history.add('implement')
    history.add('review')
    prompt = flat(history.render('fix').spec.prompt)
    fix = prompt.split('Reproduce every finding first', 1)[1].split('- `fix`: ', 1)[1].split('- `reject`: ', 1)[0]
    for text in (OVER_BUILDING_ITEM, OVER_BUILDING_SORT):
        assert (fix.count(text), prompt.count(text)) == (1, 1), text
    assert fix.index('says it does') < fix.index(OVER_BUILDING_ITEM) < fix.index('or a text that disagrees')


# D40: the previous round's section, the rule's sentences in order
PREVIOUS_ROUND = '## The previous round'
CHURN_RULE = (
    "A `code` or `test` finding of this review on code that round added or changed for the same concern isn't patched "
    'again.',
    'Either simplify: sort it `fix`, remove or narrow the mechanism while the spec stays met, and say in `evidence` '
    'what you removed and which finding above it concerns.',
    'Or sort it `ask`, and name the simpler alternative in `evidence` and in `questions`.',
    'Findings of the kinds `docs`, `precision` and `wording` are outside this rule.',
)


@pytest.mark.parametrize('repo', ['runtime', 'shibuihq'])
def test_a_second_fix_round_shows_the_churn_rule(books: dict[str, Playbook], repo: str) -> None:
    """D40: the previous round's findings sorted `fix`, and the rule, once, after the review's sorts; a first round
    and a fix without a review render neither."""
    cases = prompt_cases(books, repo)
    prompt = cases['software-change/fix-second-round']
    assert prompt.count(PREVIOUS_ROUND) == 1
    assert prompt.index('Set `review` to') < prompt.index(PREVIOUS_ROUND) < prompt.index('## The steps')
    section = prompt.split(PREVIOUS_ROUND, 1)[1].split('## The steps', 1)[0]
    assert section.startswith(
        "\n\nThe previous round's fix sorted these findings `fix` and changed the code for them:\n\n"
        '- `src/a.py` (code): an off-by-one\n- `tests/test_a.py` (test): a missing test\n\n'
    )
    places = [flat(section).index(s) for s in CHURN_RULE]
    assert places == sorted(places)
    for sentence in CHURN_RULE:
        assert flat(prompt).count(sentence) == 1, sentence
    assert '`src/b.py`' not in prompt  # rejected
    assert '`src/c.py`' not in prompt  # left
    for name in ('fix-review-new', 'fix-review-resumed', 'fix-no-review-new', 'fix-no-review-resumed'):
        other = cases[f'software-change/{name}']
        assert PREVIOUS_ROUND not in other, name
        assert CHURN_RULE[0] not in flat(other), name


def test_the_previous_round_is_the_newest_fix_with_a_review_that_fixed_something(books: dict[str, Playbook]) -> None:
    """playbooks D40."""
    history = sc(books)
    history.add('implement')
    r1 = history.add('review', result=review_result('1' * 40))
    history.add('fix', result=fix_result(str(r1.id), [disposition('reject')]))
    r2 = history.add('review', result=review_result('2' * 40))
    assert PREVIOUS_ROUND not in (history.render('fix').spec.prompt or '')
    history.add('fix', result=fix_result(str(r2.id), [disposition('fix', file='src/d.py')]))
    no_review = history.render('fix').spec.prompt or ''
    assert '## No review this round' in no_review
    assert PREVIOUS_ROUND not in no_review
    history.add('fix', result=fix_result(''))  # the MR guard's fix, finished without a review
    r3 = history.add('review', result=review_result('3' * 40))
    assert '- `src/d.py` (code): an off-by-one' in (history.render('fix').spec.prompt or '')
    history.add('fix', result=fix_result(str(r3.id), [disposition('fix', file='src/e.py')]))
    history.add('review', result=review_result('4' * 40))
    prompt = history.render('fix').spec.prompt or ''
    assert '- `src/e.py` (code): an off-by-one' in prompt
    assert 'src/d.py' not in prompt


def test_implement_continues_an_existing_factory_branch(books: dict[str, Playbook]) -> None:
    history = sc(books)
    history.add('shape')
    history.add('plan')
    prompt = re.sub(r'\s+', ' ', history.render('implement').spec.prompt or '')
    branch = f'factory/{str(history.task.id)[:8]}'
    assert (
        f'When `origin/{branch}` exists (an earlier implement pushed it), continue it: `git checkout -B {branch} origin/{branch}`'
        in prompt
    )
    assert f'git push -u origin {branch}' in prompt
    assert 'glab mr create --draft' in prompt
    assert 'names a Linear issue' in prompt
    assert "don't end your turn before the last one" in prompt  # D6


def test_implement_without_the_plans_session_gets_the_plan(books: dict[str, Playbook]) -> None:
    history = sc(books)
    history.add('plan', reported=False)
    prompt = history.render('implement').spec.prompt or ''
    assert '## The plan' in prompt
    assert 'A clean error Files: src/cli.py.' in prompt
    resumed = sc(books)
    resumed.add('plan')
    assert '## The plan' not in (resumed.render('implement').spec.prompt or '')


def steps_of(prompt: str) -> dict[int, str]:
    """The top-level numbered steps after `## The steps`, each flattened (an indented list stays in its step)."""
    parts = re.split(r'\n(\d+)\. ', prompt.split('## The steps', 1)[1])
    return {int(n): flat(text) for n, text in zip(parts[1::2], parts[2::2], strict=True)}


NO_WAIT = (
    "Don't wait for the branch's pipeline after the push, and don't poll it, whatever the repo's CLAUDE.md says about "
    'a green pipeline before a merge'
)
MR_LINE = (
    'Read the MR with `glab mr view`, and change its title and description with `glab mr update`; never `glab api` on '
    "the MR: the job's deny list refuses it."
)
BACKGROUND = (
    'Before returning the result, stop every background command you started (`TaskStop`, or `kill`): one still running '
    'can wake the session after the result, and the worker then kills that turn.'
)


@pytest.mark.parametrize(('template', 'wait', 'mr', 'background'), [('implement', 4, 5, 7), ('fix', 3, 4, 6)])
def test_implement_and_fix_dont_wait_for_the_pipeline(
    books: dict[str, Playbook], template: str, wait: int, mr: int, background: int
) -> None:
    """R17 (D19, D20): no pipeline wait after the push, `glab mr` on the MR, the background commands stopped; each
    line in its step."""
    history = sc(books)
    history.add('shape')
    history.add('plan')
    if template == 'fix':
        history.add('implement')
        history.add('review')
    steps = steps_of(history.render(template).spec.prompt or '')
    for line, number in ((NO_WAIT, wait), (MR_LINE, mr), (BACKGROUND, background)):
        assert [n for n, text in steps.items() if line in text] == [number], (template, line)
    assert '(for runtime `make check`, the command of its CI `test` job)' in steps[wait]


RECORDED = (
    '`checks` lists only these runs (for runtime `make check`), each command with its exit code, so it shows the state '
    'of {state}. Earlier runs while you work, and other commands (probes such as `glab ci get`, single test files), '
    "don't go in. A final run that fails means the {what} isn't done: {failing}"
)
# the final step's sentences, in the order a job carries them out: the commit, the final run before any push with what
# it records and what a failing one means (one string, so nothing can come between them), the push, and the stop
# path after the push (D21)
FINAL_STEP = {
    'implement': [
        'Commit, with messages that say what and why.',
        'Then, before the push, run those checks once more, on the final commit: '
        + RECORDED.format(
            state='the head you push', what='work', failing='fix it, commit, and run them again, still before the push.'
        ),
        'Then push: `git push -u origin {branch}`.',
        'If you stop instead while a final run still fails, push all the same and name the failing check in '
        '`questions`; step 5 makes the MR a draft.',
    ],
    'fix': [
        'One commit for the round, with a message that says what it fixes, or none when there is nothing to commit.',
        "Then, before any push, run those checks once more, on the round's final head: its commit, or the branch's head "
        'when the round has none. '
        + RECORDED.format(
            state="the branch's head after the round",
            what='round',
            failing='fix it and run them again, still before any push.',
        ),
        "The fix goes into the round's commit: `git commit --amend` when the round has its own, unpushed commit, and a "
        'new commit when it has none (never amend a commit already pushed: its push would need force).',
        'Then push to `{branch}`: `git push origin {branch}`, when there is a commit to push.',
        'If you stop instead while a final run still fails: once the commit is pushed, or at once when the round has no '
        'commit to push, mark the MR a draft (`glab mr update {branch} --draft`) and name the failing check in '
        '`questions`.',
        "Never return a failing final check with empty `questions`: the router reads a fix's `questions`, not its "
        '`checks`.',
    ],
}
# the MR step's draft and ready sentences, in order (D21, Christian, !75's review round 6): implement's step 5 holds
# every draft and ready command, fix's step 4 the ready one
MR_STEP = {
    'implement': [
        'When the job stops (a final check that fails, step 4, or a reason step 6 names), the MR is a draft: create it '
        'as one (`glab mr create --draft …`), or, when the branch has its MR already, mark it one '
        '(`glab mr update {branch} --draft`).',
        'When the work is done (the final checks pass and `questions` is empty) and the branch had its MR already, mark '
        'it ready: `--ready` in the `glab mr update` that keeps its title and description current.',
    ],
    'fix': [
        "When the round's final checks pass and `questions` is empty, mark the MR ready: `--ready` in the "
        '`glab mr update` that keeps it current.',
        'When you ask with passing checks, leave the MR as it is.',
    ],
}
CHECKS_SCHEMA = {
    'implement': "Only the checks the repo's CLAUDE.md names, each run once on the final commit, after it and before "
    'the push: the state of the pushed head. Not earlier runs, nor other commands. A failing one is named in questions '
    'too.',
    'fix': "Only the checks the repo's CLAUDE.md names, each run once on the round's final head (its commit, or the "
    "branch's head without one), before any push: the state of the branch's head after the round. Not earlier runs, "
    'nor other commands. A failing one is named in questions too.',
}


@pytest.mark.parametrize(
    # the step that runs the checks while working, the one that commits, the MR step, the steps holding `--draft`
    ('template', 'working', 'final', 'push', 'mr', 'draft'),
    [('implement', 3, 4, 'git push -u origin', 5, [5]), ('fix', 2, 3, 'git push origin', 4, [3])],
)
def test_implement_and_fix_record_only_their_final_checks(
    books: dict[str, Playbook], template: str, working: int, final: int, push: str, mr: int, draft: list[int]
) -> None:
    """R17 (D21): `checks` holds the repo's checks, each run once on the final head (implement's final commit, which
    it pushes; a fix round's commit, which it pushes, or the branch's head when the round has none, with nothing to
    push), before any push, not every run while working; a failing final run is fixed before any push (a fix amends
    only its own, unpushed commit); a job that stops on one pushes once (a fix without a commit pushes nothing), then
    makes the MR a draft and names the failing check in `questions`; the result schemas say exactly that. Each
    sentence stands once in the whole prompt, in the step that commits, in this order. implement's draft and ready
    commands stand in its MR step only, which steps 4 and 6 point to; fix's ready in its MR step, its draft in the
    step that commits."""
    history = sc(books)
    history.add('shape')
    history.add('plan')
    if template == 'fix':
        history.add('implement')
        history.add('review')
    prompt = history.render(template).spec.prompt or ''
    steps = steps_of(prompt)
    whole = flat(prompt)
    branch = f'factory/{str(history.task.id)[:8]}'
    text = steps[final]
    sentences = [s.format(branch=branch) for s in FINAL_STEP[template]]
    for sentence in sentences:
        assert (text.count(sentence), whole.count(sentence)) == (1, 1), (template, sentence, text)
    places = [text.index(s) for s in sentences]
    assert places == sorted(places), (template, places)
    for once in (f'{push} {branch}', '`checks` lists only these runs', 'A final run that fails means the'):
        assert whole.count(once) == 1, (template, once)  # nowhere else in the prompt, the one push included
    assert f'These runs are for you: step {final} records the final ones.' in steps[working]
    assert '`checks`' not in steps[working]
    assert 'Record every run' not in ' '.join(steps.values())
    mr_sentences = [s.format(branch=branch) for s in MR_STEP[template]]
    for sentence in mr_sentences:
        assert (steps[mr].count(sentence), whole.count(sentence)) == (1, 1), (template, sentence, steps[mr])
    places = [steps[mr].index(s) for s in mr_sentences]
    assert places == sorted(places), (template, places)
    assert [n for n, text in steps.items() if '--draft' in text] == draft
    assert [n for n, text in steps.items() if '--ready' in text] == [mr]
    assert whole.count('--ready') == 1
    if template == 'implement':  # the stops point to the MR step instead of repeating it
        assert 'step 5 makes the MR a draft.' in steps[4]
        assert 'step 5 makes it a draft.' in steps[6]
    schema = books['software-change'].templates[template].schema
    assert schema is not None
    assert schema['properties']['checks']['description'] == CHECKS_SCHEMA[template]


SCRATCH = (
    "Scratch files (a script, a draft of the MR's description) go under `local_state/` in this checkout, which the "
    "worker creates and every target repo's `.gitignore` ignores (a workspace rule), so they are never committed. Never "
    "under `/tmp`, which your Read and Write can't reach (the permission mode `acceptEdits` covers only this checkout): "
    "Bash can write there, but Read and Write then can't."
)
OLD_SCRATCH = "go under `local_state/` in this checkout, which every target repo's"  # D25's, before the worker made it


@pytest.mark.parametrize('template', ['implement', 'fix'])
@pytest.mark.parametrize('resumed', [True, False])
def test_implement_and_fix_keep_scratch_files_in_the_clone(
    books: dict[str, Playbook], template: str, resumed: bool
) -> None:
    """R17 (D25, worker R9): the scratch line once, in the part the new and the resumed prompts share, saying that the
    worker creates `local_state/`; implement's list of the host's rules no longer names `local_state/`."""
    history = sc(books)
    history.add('shape')
    history.add('plan', reported=resumed or template == 'fix')
    if template == 'fix':
        history.add('implement', reported=resumed)
        history.add('review')
    job = history.render(template)
    prompt = flat(job.spec.prompt)
    assert (job.resumes_job_id is not None, prompt.count(SCRATCH)) == (resumed, 1)
    assert OLD_SCRATCH not in prompt
    if template == 'implement':
        assert '(worktrees, the submit skill, memory)' in prompt
        assert '(worktrees, `local_state/`' not in prompt


@pytest.mark.parametrize('template', ['shape', 'plan', 'implement', 'review', 'fix', 'report'])
def test_many_step_prompts_say_not_to_end_the_turn_early(books: dict[str, Playbook], template: str) -> None:
    """D6."""
    history = sc(books)
    history.add('implement')
    history.add('review')
    assert "don't end your turn before" in (history.render(template).spec.prompt or '')


def test_every_template_renders_with_failed_jobs_among_the_jobs(books: dict[str, Playbook]) -> None:
    history = sc(books)
    shape = history.add('shape')
    history.say('approval', 'Go.', approved=True, approves_job_id=shape.id)
    history.add('plan', 'failed', failure_reason='timeout')
    history.add('plan')
    history.add('implement', 'failed', failure_reason='max_turns')
    history.add('implement')
    r1 = history.add('review')
    history.add('fix', 'failed', failure_reason='timeout')
    history.add('fix', result=fix_result(str(r1.id), [disposition('fix'), disposition('reject')]))
    history.add('review', 'failed', failure_reason='claude_error', reported=False)
    history.add('review', result=review_result('9' * 40, []))
    history.add('report', 'failed', failure_reason='setup', reported=False)
    history.say('reply', 'Go on.')
    for template in books['software-change'].allowed:
        params = {'question': 'Why?'} if template in ('research', 'ask') else {}
        for trigger in (None, 'reply'):  # plan new, and resumed after a reply (D18)
            job = history.render(
                template, params=params, source_job=r1.id if template == 'ask' else None, trigger=trigger
            )
            assert job.spec.prompt, template


def test_the_report_lists_the_rounds_and_the_jobs(books: dict[str, Playbook]) -> None:
    history = sc(books)
    history.add('implement', cost_usd=3.5)
    r1 = history.add('review', cost_usd=1.25)
    dispositions = [
        disposition('fix', finding='an off-by-one'),
        disposition('reject', file='src/b.py', finding='a broad except'),
        disposition('leave', file='src/c.py', finding='a rename', evidence='later'),
    ]
    history.add('fix', result=fix_result(str(r1.id), dispositions, commit='e' * 40), cost_usd=2.0)
    history.add('review', 'failed', failure_reason='claude_error', failure_detail='no result', reported=False)
    history.add('review', result=review_result('f' * 40, []), cost_usd=0.5)
    prompt = history.render('report').spec.prompt or ''
    assert f'glab mr note create factory/{str(history.task.id)[:8]}' in prompt
    assert 'Jobs: 5, $7.25 in all' in prompt
    assert '### Round 1: review' in prompt
    assert 'Fixed:\n  - `src/a.py`: an off-by-one' in prompt
    assert 'Rejected:\n  - `src/b.py`: a broad except (' in prompt
    assert 'Left as follow-ups:\n  - `src/c.py`: a rename (later)' in prompt
    assert '### Round 2: review' in prompt
    assert 'This review failed (claude_error): no result' in prompt
    assert '### Round 3: review' in prompt
    assert '(extraction `clean`)' in prompt
    assert f'- fix `{str(history.jobs[2].id)[:8]}`: eeeeeeeeeeee' in prompt
    assert prompt.count('\n| `') == 5


def test_the_report_sums_every_stints_jobs(books: dict[str, Playbook]) -> None:
    """A7, D42 (orchestrator R41): the report rendered in a task's second stint."""
    history = sc(books, cost_usd=100.5)
    history.add('implement', cost_usd=60.0)
    history.add('review', cost_usd=40.0)
    history.task = history.task.model_copy(update={'stint_started_at': history.clock(), 'stint_base_cost_usd': 100.0})
    history.add('review', result=review_result('f' * 40, []), cost_usd=0.5)
    rendered = history.render('report')
    assert 'Jobs: 3, $100.50 in all' in (rendered.spec.prompt or '')
    assert rendered.spec.limits.max_budget_usd == pytest.approx(99.5)


def test_the_report_says_what_each_round_left(books: dict[str, Playbook]) -> None:
    """R17: the findings open per round; a clean round, one whose findings were all suppressed, one whose findings
    were lost and a lost job each say so, and only a round with findings no fix sorted calls them open."""
    history = sc(books)
    history.add('implement')
    suppressed = [{'file': 'src/a.py', 'summary': 'a rename', 'matches': 'D3'}]
    history.add('review', result=review_result('1' * 40, [], extraction='text', suppressed=suppressed))
    history.add('review', result=review_result('2' * 40, [], extraction='lost'))
    history.add('review', 'lost', reported=False)
    history.add('review', result=review_result('3' * 40, []))
    history.add('review', result=review_result('4' * 40))
    rounds = (history.render('report').spec.prompt or '').split('### Round ')[1:]
    assert len(rounds) == 5
    assert 'Nothing to sort: the review found nothing outside "Not findings".' in rounds[0]
    assert '1 suppressed' in rounds[0]
    assert 'what it found is unknown' in rounds[1]
    assert "This review's job was lost" in rounds[2]
    assert 'None' not in rounds[2]
    assert 'Nothing to sort' in rounds[3]
    assert 'they are open' in rounds[4]
    assert all('they are open' not in r for r in rounds[:4])


def test_the_report_counts_five_kinds_old_results_too(books: dict[str, Playbook]) -> None:
    """R17 (report), D36."""
    history = sc(books)
    history.add('implement')
    history.add('review', result=review_result('1' * 40, [finding(kind='precision')]))
    old = review_result('2' * 40)
    del old['counts']['precision'], old['mutations']
    history.add('review', result=old)
    rounds = (history.render('report').spec.prompt or '').split('### Round ')[1:]
    assert len(rounds) == 2
    assert '0 code, 0 test, 0 docs, 1 precision, 0 wording; 0 suppressed' in rounds[0]
    assert 'Nothing to sort' not in rounds[0]
    assert 'they are open' in rounds[0]
    assert '1 code, 0 test, 0 docs, 0 precision, 0 wording; 0 suppressed' in rounds[1]
    assert 'they are open' in rounds[1]


NOTE_FILE = 'local_state/factory-note.md'
NOTE_POSTING = (
    f'write it with the Write tool to `{NOTE_FILE}` in this checkout, as one file holding the note and nothing else: '
    'from its line `## The factory\'s report` to its end, without "The note:" and the `---` line above it, which are '
    "this prompt's.",
    'The worker creates `local_state/` in every clone.',
    'Then post that file with exactly the one command below, with nothing added to it.',
    "Claude Code refuses a Bash command it can't parse, and a note inside the command fails that check once it is long.",
)


def assert_report_posts_its_file(prompt: str, branch: str) -> None:
    """D30: the note written to `local_state/factory-note.md` with the Write tool, then posted from stdin with exactly
    the one command, in a flush-left block; neither `--message` nor the old heredoc's delimiter, not even to forbid
    them."""
    text = flat(prompt)
    for sentence in NOTE_POSTING:
        assert text.count(sentence) == 1, sentence
    assert f'\n```\nglab mr note create {branch} < {NOTE_FILE}\n```\n' in prompt  # flush left, nothing added
    assert prompt.count(f'< {NOTE_FILE}') == 1
    assert '--message' not in prompt
    assert 'FACTORY_NOTE' not in prompt


def test_the_report_reads_the_heads_pipeline_once(books: dict[str, Playbook]) -> None:
    """R17 (D19, D30): the head of the newest finished implement or fix, one `glab ci get` without a wait, the note's
    line with the token the job replaces, right after the task's line, and the note posted from its file."""
    history = sc(books)
    history.add('implement')  # its head: c * 40
    r1 = history.add('review')
    history.add('fix', result=fix_result(str(r1.id), head='d' * 40))
    history.add('fix', 'failed', failure_reason='timeout')
    prompt = history.render('report').spec.prompt or ''
    text = flat(prompt)
    branch = f'factory/{str(history.task.id)[:8]}'
    assert prompt.count('glab ci get') == 1
    assert f'```\n   glab ci get --branch {branch} --output json\n   ```' in prompt
    assert f"Read the pipeline of the MR's head, commit `{'d' * 40}`, once" in text
    assert 'no second call, and no waiting for it' in text
    assert 'c' * 40 not in prompt
    assert f"the JSON's `sha` is `{'d' * 40}`: `pipeline` is its `status`" in text
    assert f'`<status>, pipeline <id>, commit {"d" * 12}`' in text
    assert f'`pipeline` is `none`, and the text `none for commit {"d" * 12}`' in text
    assert "any other error: `pipeline` is the error, and the text `not read: <the error's first line>`" in text
    assert 'Post the note below, unchanged but for that one token' in text
    note = prompt.split("## The factory's report\n\n", 1)[1].splitlines()
    assert (note[0].startswith(f'Task `{str(history.task.id)[:8]}`, branch'), note[1:3]) == (
        True,
        ['', 'Pipeline: FACTORY_PIPELINE'],
    )
    assert prompt.count('FACTORY_PIPELINE') == 2  # step 1's case list and the note's line
    # step 2 holds all it asks before the command, which stands in its own flush-left block (D30)
    step_2 = flat(prompt.split('\n2. ', 1)[1].split('\n```\n', 1)[0])
    for asked in (
        'First, with that token replaced as step 1 says, write it with the Write tool',
        'with exactly the one command below',
        "Don't change the MR otherwise, and post nothing else.",
        'Set `posted` to whether `glab mr note create` succeeded',
        "`note` to the text you posted (or, when it failed, the note and the command's error)",  # A4, D30
        'and `pipeline` as step 1 says.',
        'This is the last step: the command and the note below are its own.',
    ):
        assert asked in step_2, asked
    assert step_2.index('write it with the Write tool') < step_2.index('with exactly the one command below')
    assert_report_posts_its_file(prompt, branch)
    assert f'\n```\nglab mr note create {branch} < {NOTE_FILE}\n```\n\nThe note:' in prompt
    assert prompt.count("Don't change the MR otherwise") == 1


def test_the_report_without_a_head_runs_no_command(books: dict[str, Playbook]) -> None:
    """R17 (D19, D30): no finished implement or fix: no `glab ci get`, `pipeline` `none`, the note says why, and it is
    posted from its file; the Write call is a tool call, not a command."""
    history = sc(books)
    history.add('implement', 'failed', failure_reason='max_turns')
    prompt = history.render('report').spec.prompt or ''
    branch = f'factory/{str(history.task.id)[:8]}'
    assert 'glab ci get' not in prompt
    assert 'FACTORY_PIPELINE' not in prompt
    assert prompt.startswith('Post the note below, unchanged, as one note')
    assert 'First write it with the Write tool' in flat(prompt)
    assert_report_posts_its_file(prompt, branch)
    assert f"\n```\nglab mr note create {branch} < {NOTE_FILE}\n```\n\nDon't change the MR otherwise" in prompt
    assert 'Set `posted` to whether `glab mr note create` succeeded' in flat(prompt)
    assert (  # A4, D30: what `note` holds
        'Set `posted` to whether `glab mr note create` succeeded, and `note` to the text you posted (or, when it '
        "failed, the note and the command's error)."
    ) in flat(prompt)
    assert 'Set `pipeline` to `none`, and run no other command: no implement or fix job reported a head' in flat(prompt)
    note = prompt.split("## The factory's report\n\n", 1)[1].splitlines()
    assert note[1:3] == ['', 'Pipeline: not read, since no implement or fix job reported a head.']


# --- D32: a GitHub repo gets the forge's commands, a GitLab repo the prompts it got before ---


def branch_of(history: History) -> str:
    return f'factory/{str(history.task.id)[:8]}'


def mr_renders(books: dict[str, Playbook], repo: str) -> dict[str, str]:
    """D32's paths (decision 4): implement new and resumed; fix with a review and without one, resumed and not; report
    with a head and without one; each rendered for `repo`."""
    renders: dict[str, str] = {}
    for resumed in (False, True):
        history = sc(books, repo=repo)
        history.add('shape')
        history.add('plan', reported=resumed)
        job = history.render('implement')
        assert (job.resumes_job_id is not None) == resumed
        renders[f'implement {"resumed" if resumed else "new"}'] = job.spec.prompt or ''
    for review in (True, False):
        for resumed in (True, False):
            history = sc(books, repo=repo)
            history.add('shape')
            history.add('plan')
            history.add('implement', reported=resumed)
            if review:
                history.add('review')
            job = history.render('fix')
            assert (job.resumes_job_id is not None) == resumed
            assert ("## The review's findings" in (job.spec.prompt or '')) == review
            name = f'fix {"with" if review else "without"} a review, {"resumed" if resumed else "new"}'
            renders[name] = job.spec.prompt or ''
    for head in (True, False):
        history = sc(books, repo=repo)
        if head:
            history.add('implement')
        else:
            history.add('implement', 'failed', failure_reason='max_turns')
        prompt = history.render('report').spec.prompt or ''
        assert ('FACTORY_PIPELINE' in prompt) == head
        renders[f'report {"with" if head else "without"} a head'] = prompt
    return renders


@pytest.mark.parametrize(
    ('repo', 'own', 'other'), [('shibuihq', r'\bgh pr\b', r'\bglab\b'), ('runtime', r'\bglab\b', r'\bgh pr\b')]
)
def test_the_mr_templates_name_only_their_forges_commands(
    books: dict[str, Playbook], repo: str, own: str, other: str
) -> None:
    """D32 (decisions 4, 6): on every path, a render for shibuihq (GitHub) holds no `glab`, and one for runtime
    (GitLab) no `gh pr`."""
    renders = mr_renders(books, repo)
    assert len(renders) == 8
    for name, prompt in renders.items():
        assert re.search(own, prompt), (repo, name)
        assert not re.search(other, prompt), (repo, name)


GITHUB_MR = (
    'The repo is on GitHub: "the MR" in this prompt is the pull request of the branch `{branch}`, which you {verbs} '
    'with `gh pr`.'
)
PR_FILE = 'local_state/factory-pr.md'


@pytest.mark.parametrize('resumed', [False, True])
def test_github_implement_runs_gh_pr(books: dict[str, Playbook], resumed: bool) -> None:
    """D32 (decisions 5, 6, 8): implement for shibuihq, new and resumed: the sentence that "the MR" is the branch's pull
    request once, in the part both share; every `gh pr` command in the MR step (5), the description from its file; the
    probe example in step 4."""
    history = sc(books, repo='shibuihq')
    history.add('shape')
    history.add('plan', reported=resumed)
    job = history.render('implement')
    assert (job.resumes_job_id is not None) == resumed
    prompt = job.spec.prompt or ''
    branch = branch_of(history)
    steps = steps_of(prompt)
    assert flat(prompt).count(GITHUB_MR.format(branch=branch, verbs='open, read and change')) == 1
    assert flat(prompt.split('## The steps', 1)[0]).count('GitHub') == 1
    for command in (
        f'`gh pr create --head {branch} --base master --title <the title> --body-file {PR_FILE}`',
        f'`gh pr list --head {branch} --json url,title,isDraft`',
        f'`gh pr edit {branch} --title <the title> --body-file {PR_FILE}`',
        '`gh pr create --draft …`',
        f'`gh pr ready {branch} --undo`',
        f'`gh pr ready {branch}`',
        f'`gh pr view {branch} --json isDraft`',
        f'Read the MR with `gh pr view {branch}` (with `--json url,title,body,isDraft` where you need its fields), and '
        "change its title and description with `gh pr edit`; never `gh api` on the MR: the job's deny list refuses it.",
        f'Before each of these commands, write the description with the Write tool to `{PR_FILE}`: Claude Code refuses '
        "a Bash command it can't parse, and a long text inside the command fails that check.",
    ):
        assert [n for n, text in steps.items() if command in text] == [5], command
    assert 'probes such as `gh pr checks`, single test files' in steps[4]
    assert 'glab' not in prompt


@pytest.mark.parametrize('review', [True, False])
@pytest.mark.parametrize('resumed', [True, False])
def test_github_fix_runs_gh_pr(books: dict[str, Playbook], review: bool, resumed: bool) -> None:
    """D32 (decisions 5, 6, 8): fix for shibuihq, with a review and without one, resumed and not: the pull-request
    sentence once; `gh pr view` in the not-resumed context line; the probe example in step 3; `gh pr edit` from the
    description's file and `gh pr view` in the MR step (4)."""
    history = sc(books, repo='shibuihq')
    history.add('shape')
    history.add('plan')
    history.add('implement', reported=resumed)
    if review:
        history.add('review')
    job = history.render('fix')
    assert (job.resumes_job_id is not None) == resumed
    prompt = job.spec.prompt or ''
    branch = branch_of(history)
    steps = steps_of(prompt)
    text = flat(prompt)
    assert text.count(GITHUB_MR.format(branch=branch, verbs='read and change')) == 1
    context_line = f"and the MR's description (`gh pr view {branch}`) first."
    assert text.count(context_line) == (0 if resumed else 1)
    assert context_line not in ' '.join(steps.values())
    assert 'probes such as `gh pr checks`, single test files' in steps[3]
    for command in (
        f'`gh pr edit {branch} --title <the title> --body-file {PR_FILE}`, the description written first with the '
        f"Write tool to `{PR_FILE}`: Claude Code refuses a Bash command it can't parse, and a long text inside the "
        'command fails that check',
        f'Read the MR with `gh pr view {branch}` (with `--json url,title,body,isDraft` where you need its fields), and '
        "change its title and description with `gh pr edit`; never `gh api` on the MR: the job's deny list refuses it.",
    ):
        assert [n for n, text in steps.items() if command in text] == [4], command
    assert 'glab' not in prompt


# D32 (decision 7): the drafts GitHub may refuse, in the steps D21 places them in, each sentence once and in order
GITHUB_DRAFTS = {
    'implement': [
        (5, 'When the job stops (a final check that fails, step 4, or a reason step 6 names), the MR is a draft: create '
         'it as one (`gh pr create --draft …`), or, when the branch has its MR already, mark it one '
         '(`gh pr ready {branch} --undo`).'),
        (5, 'GitHub may refuse a draft on this repo: when `gh pr create --draft` is refused, open a normal pull request '
         'whose title starts with `Draft: `; when `gh pr ready {branch} --undo` is refused, keep the pull request and '
         'make its title start with `Draft: ` (`gh pr edit {branch} --title`).'),
        (5, "Say in `handoff` which of the two happened: a real draft, or the title's `Draft: `."),
        (5, "Until this step marks the MR ready, `<the title>` in `gh pr edit` keeps a `Draft: ` prefix the pull "
         "request's title has (an earlier job's, which the `gh pr list` above shows when the branch has its MR "
         "already, or this job's own), and only marking the MR ready removes the prefix."),
        (5, 'When the work is done (the final checks pass and `questions` is empty) and the branch had its MR already, '
         'mark it ready: remove a `Draft: ` prefix in the `gh pr edit` that keeps its title and description current, '
         'then run `gh pr ready {branch}`, only when `gh pr view {branch} --json isDraft` says it is a draft.'),
        (5, '`mr_title` is the title as the pull request holds it, a `Draft: ` prefix included.'),
    ],
    'fix': [
        (3, 'mark the MR a draft (`gh pr ready {branch} --undo`; when GitHub refuses the draft, keep the pull request and '
         'make its title start with `Draft: ` (`gh pr edit {branch} --title`), and say in `questions` which of the two '
         "happened: a real draft, or the title's `Draft: `) and name the failing check in `questions`."),
        (4, 'the title as the pull request holds it, a `Draft: ` prefix included'),
        (4, "Until this step marks the MR ready, `<the title>` keeps a `Draft: ` prefix the pull request's title has "
         "(step 3's, or an earlier job's): read the title first, with `gh pr view {branch} --json title,isDraft`, "
         'and only marking the MR ready removes the prefix.'),
        (4, "When the round's final checks pass and `questions` is empty, mark the MR ready: remove a `Draft: ` prefix "
         'in the `gh pr edit` that keeps it current, then run `gh pr ready {branch}`, only when '
         '`gh pr view {branch} --json isDraft` says it is a draft.'),
        (4, 'When you ask with passing checks, leave the MR as it is.'),
    ],
}  # fmt: skip
# where each draft and ready word stands (D21): implement's MR step holds them all; fix's draft in the step that
# commits, its ready in its MR step
GITHUB_DRAFT_STEPS = {
    'implement': {'--draft': [5], '--undo': [5], 'Draft: ': [5], 'isDraft': [5], '`gh pr ready {branch}`': [5]},
    'fix': {'--draft': [], '--undo': [3], 'Draft: ': [3, 4], 'isDraft': [4], '`gh pr ready {branch}`': [4]},
}


@pytest.mark.parametrize(
    ('template', 'review', 'resumed'),
    [
        ('implement', False, False),
        ('implement', False, True),
        ('fix', True, True),
        ('fix', True, False),
        ('fix', False, True),
        ('fix', False, False),
    ],
)
def test_github_drafts_fall_back_to_a_draft_title(
    books: dict[str, Playbook], template: str, review: bool, resumed: bool
) -> None:
    """D32 (decisions 4, 7), on every path implement and fix render: a draft GitHub refuses becomes a `Draft: ` title;
    until the MR is marked ready, the `gh pr edit` that keeps the title current keeps the prefix (implement's step 5,
    with the title its `gh pr list` shows; fix's step 4, after step 3 set it, with the title read first); marking it
    ready removes the prefix, and
    `gh pr ready` runs only on a real draft (`isDraft`); which of the two happened goes into implement's `handoff` or
    fix's `questions`; D21's placement holds on GitHub too."""
    history = sc(books, repo='shibuihq')
    history.add('shape')
    history.add('plan', reported=resumed or template == 'fix')
    if template == 'fix':
        history.add('implement', reported=resumed)
        if review:
            history.add('review')
    job = history.render(template)
    assert (job.resumes_job_id is not None) == resumed
    prompt = job.spec.prompt or ''
    assert ("## The review's findings" in prompt) == review
    steps = steps_of(prompt)
    whole = flat(prompt)
    branch = branch_of(history)
    sentences = [(n, s.format(branch=branch)) for n, s in GITHUB_DRAFTS[template]]
    for number, sentence in sentences:
        assert (steps[number].count(sentence), whole.count(sentence)) == (1, 1), (template, sentence)
    places = [(number, steps[number].index(sentence)) for number, sentence in sentences]
    assert places == sorted(places), (template, places)
    for word, numbers in GITHUB_DRAFT_STEPS[template].items():
        word = word.format(branch=branch)
        assert [n for n, text in steps.items() if word in text] == numbers, (template, word)
    assert '--ready' not in prompt
    if template == 'implement':  # the stops point to the MR step instead of repeating it
        assert 'step 5 makes the MR a draft.' in steps[4]
        assert 'step 5 makes it a draft.' in steps[6]
        # the title comes from the `gh pr list` that finds the MR: `gh pr view` exits 1 on a branch without one, as a
        # first implement's is (checked with gh 2.103.3, Nov 6 2026)
        assert '--json title' not in whole


GITHUB_POSTING = 'gh pr comment {branch} --body-file local_state/factory-note.md'


def assert_github_report_posts_its_file(prompt: str, branch: str) -> None:
    """D32 (decision 9), as D30: the note written to `local_state/factory-note.md` with the Write tool, then posted with
    exactly `gh pr comment` from that file, in a flush-left block, nothing added; no `glab`."""
    text = flat(prompt)
    for sentence in NOTE_POSTING:
        assert text.count(sentence) == 1, sentence
    command = GITHUB_POSTING.format(branch=branch)
    assert f'\n```\n{command}\n```\n' in prompt  # flush left, nothing added
    assert prompt.count(command) == 1
    assert prompt.count(f'--body-file {NOTE_FILE}') == 1
    assert prompt.count('`gh pr comment` succeeded') == 1
    assert '--message' not in prompt
    assert 'FACTORY_NOTE' not in prompt
    assert 'glab' not in prompt


def test_the_github_report_reads_the_checks_once(books: dict[str, Playbook]) -> None:
    """D32 (decision 9): for shibuihq, step 1 reads the head's checks once with `gh pr view … --json
    headRefOid,statusCheckRollup`, sets `pipeline` by the first of three cases, with what counts as passed and failed;
    step 2 holds all it asks before the `gh pr comment` block; the note is the same as on GitLab."""
    history = sc(books, repo='shibuihq')
    history.add('implement')  # its head: c * 40
    r1 = history.add('review')
    history.add('fix', result=fix_result(str(r1.id), head='d' * 40))
    history.add('fix', 'failed', failure_reason='timeout')
    prompt = history.render('report').spec.prompt or ''
    text = flat(prompt)
    branch = branch_of(history)
    head, short_head = 'd' * 40, 'd' * 12
    assert prompt.count('gh pr view') == 1
    assert f'```\n   gh pr view {branch} --json headRefOid,statusCheckRollup\n   ```' in prompt
    assert f"Read the pipeline of the MR's head, commit `{head}`, once" in text
    assert 'no second call, and no waiting for it' in text
    assert 'c' * 40 not in prompt
    step_1 = flat(prompt.split('\n1. ', 1)[1].split('\n2. ', 1)[0])
    cases = [
        f'- `headRefOid` is `{head}` and `statusCheckRollup` is empty, or `headRefOid` is another commit: `pipeline` is '
        f'`none`, and the text `none for commit {short_head}`;',
        f'- `headRefOid` is `{head}`, with checks: `pipeline` is `failure` when any check failed, `success` when all '
        f'passed, otherwise `pending`, and the text `<pipeline>, commit {short_head}`;',
        "- any other error: `pipeline` is the error, and the text `not read: <the error's first line>`.",
        'What passed and what failed, for each entry of `statusCheckRollup`:',
        '- an entry with a `conclusion` (a check run) passed on `SUCCESS`, `NEUTRAL` or `SKIPPED`, and failed on '
        '`FAILURE`, `TIMED_OUT`, `CANCELLED`, `ACTION_REQUIRED` or `STARTUP_FAILURE`;',
        '- an entry with a `state` (a status context) passed on `SUCCESS`, and failed on `FAILURE` or `ERROR`;',
        '- anything else, a check run without a conclusion yet included, is pending.',
    ]
    for case in cases:
        assert (step_1.count(case), text.count(case)) == (1, 1), case
    places = [step_1.index(case) for case in cases]
    assert places == sorted(places)
    assert prompt.count('FACTORY_PIPELINE') == 2  # step 1's case list and the note's line
    note = prompt.split("## The factory's report\n\n", 1)[1].splitlines()
    assert note[1:3] == ['', 'Pipeline: FACTORY_PIPELINE']
    step_2 = flat(prompt.split('\n2. ', 1)[1].split('\n```\n', 1)[0])
    for asked in (
        'First, with that token replaced as step 1 says, write it with the Write tool',
        'with exactly the one command below',
        "Don't change the MR otherwise, and post nothing else.",
        'Set `posted` to whether `gh pr comment` succeeded',
        "`note` to the text you posted (or, when it failed, the note and the command's error)",  # A4, D30
        'and `pipeline` as step 1 says.',
        'This is the last step: the command and the note below are its own.',
    ):
        assert asked in step_2, asked
    assert step_2.index('write it with the Write tool') < step_2.index('with exactly the one command below')
    assert_github_report_posts_its_file(prompt, branch)
    assert f'\n```\n{GITHUB_POSTING.format(branch=branch)}\n```\n\nThe note:' in prompt


def test_the_github_report_without_a_head_runs_no_command(books: dict[str, Playbook]) -> None:
    """D32 (decision 9): for shibuihq without a finished implement or fix: no `gh pr view`, `pipeline` `none`, and the
    note posted from its file with `gh pr comment`."""
    history = sc(books, repo='shibuihq')
    history.add('implement', 'failed', failure_reason='max_turns')
    prompt = history.render('report').spec.prompt or ''
    branch = branch_of(history)
    assert 'gh pr view' not in prompt
    assert 'FACTORY_PIPELINE' not in prompt
    assert prompt.startswith('Post the note below, unchanged, as one note')
    assert_github_report_posts_its_file(prompt, branch)
    assert f"\n```\n{GITHUB_POSTING.format(branch=branch)}\n```\n\nDon't change the MR otherwise" in prompt
    assert 'Set `posted` to whether `gh pr comment` succeeded' in flat(prompt)
    assert (  # A4, D30: what `note` holds
        'Set `posted` to whether `gh pr comment` succeeded, and `note` to the text you posted (or, when it failed, '
        "the note and the command's error)."
    ) in flat(prompt)
    assert 'Set `pipeline` to `none`, and run no other command: no implement or fix job reported a head' in flat(prompt)
    note = prompt.split("## The factory's report\n\n", 1)[1].splitlines()
    assert note[1:3] == ['', 'Pipeline: not read, since no implement or fix job reported a head.']


def test_the_report_schema_names_no_forge(books: dict[str, Playbook]) -> None:
    """D32 (decision 13): only the descriptions of `posted` and `pipeline` changed, worded for both forges; the fields,
    their types and `required` are as before."""
    schema = books['software-change'].templates['report'].schema
    assert schema is not None
    fields = schema['properties']
    assert fields['posted']['description'] == 'Whether the command that posts the note on the MR succeeded.'
    assert fields['pipeline']['description'] == (
        "The pipeline of the MR's head, read once with the command the prompt names: its status when its commit is the "
        "head; none when there is no pipeline for the head, or no head; otherwise the command's error."
    )
    for name in ('posted', 'pipeline'):
        assert not re.search(r'\b(glab|gh)\b', fields[name]['description']), name
    assert {name: field['type'] for name, field in fields.items()} == {
        'posted': 'boolean',
        'note': 'string',
        'pipeline': 'string',
    }
    assert all(set(field) == {'type', 'description'} for field in fields.values())
    assert schema['required'] == ['posted', 'note', 'pipeline']
    assert (schema['type'], schema['additionalProperties']) == ('object', False)
    assert set(schema) == {'type', 'properties', 'required', 'additionalProperties'}


# --- D34: a task's Linear issue (linear R43, R44) ---

ISSUE = 'GAM-7'
LINEAR_ID = re.compile(r'(?<![A-Za-z0-9])[A-Z][A-Z0-9]*-\d+(?!\d)')  # a Linear issue's ID, of any key
CLOSES = {
    'implement': (
        'The title and the description name no Linear issue but `{issue}`, and the branch and the commits name none (an '
        'ID like `GAM-<number>`): a merge closes every issue its MR names. The description ends with the line '
        "`Closes {issue}`, so that Christian's merge closes it."
    ),
    'fix': (
        "The title and the description name no Linear issue but `{issue}`, and the branch and the round's commit name "
        'none (an ID like `GAM-<number>`): a merge closes every issue its MR names. The description ends with the line '
        "`Closes {issue}`, and still does after `{command}` keeps it current, so that Christian's merge closes it."
    ),
}
KEEPS_CURRENT = {'runtime': 'glab mr update', 'shibuihq': 'gh pr edit'}


def raw_steps(prompt: str) -> tuple[str, list[str]]:
    """The text before `## The steps`, and what follows it cut before each top-level step, as rendered: item 0 is the
    text before step 1, item n step n."""
    head, steps = prompt.split('## The steps', 1)
    return head, re.split(r'\n(?=\d+\. )', steps)


@pytest.mark.parametrize('repo', ['runtime', 'shibuihq'])
def test_implement_and_fix_close_the_tasks_issue(books: dict[str, Playbook], repo: str) -> None:
    """D34, linear R43 (decision 7, on GitLab and on GitHub): implement new and resumed, and fix with a review and
    without one, resumed and not, rendered for a task with an issue, ask in their MR step, once, for the description's
    line `Closes <the issue>`, and name no other issue: every match of orchestrator R36's pattern, in any case, and of a
    Linear ID of any key is the task's. Everything outside that step renders as it does without an issue, and so does
    every other template's prompt."""
    plain = prompt_cases(books, repo)
    closing = prompt_cases(books, repo, linear_issue=ISSUE)
    assert set(closing) == set(plain)
    for name, step in MR_CASES.items():
        prompt = closing[name]
        sentence = CLOSES[name.split('/')[1].split('-')[0]].format(issue=ISSUE, command=KEEPS_CURRENT[repo])
        assert [n for n, text in steps_of(prompt).items() if sentence in text] == [step], (repo, name)
        assert flat(prompt).count(sentence) == 1, (repo, name)
        named = issue_pattern('GAM').findall(prompt) + LINEAR_ID.findall(prompt)
        assert named, (repo, name)
        assert set(named) == {ISSUE}, (repo, name, named)
        head, parts = raw_steps(prompt)
        plain_head, plain_parts = raw_steps(plain[name])
        assert head == plain_head, (repo, name)
        changed = [i for i, (a, b) in enumerate(zip(parts, plain_parts, strict=True)) if a != b]
        assert changed == [step], (repo, name)
        assert not LINEAR_ID.search(plain[name]), (repo, name)  # without an issue, none is named
    for name in sorted(set(plain) - set(MR_CASES)):
        assert closing[name] == plain[name], (repo, name)


@pytest.mark.parametrize('repo', ['runtime', 'shibuihq'])
def test_every_template_has_a_prompt_case(books: dict[str, Playbook], repo: str) -> None:
    """playbooks D34, linear R43: every template of every playbook in `playbooks/` but `job` (which runs its task's
    template unrendered) has a case in `prompt_cases`, keyed `<playbook>/<template>` or
    `<playbook>/<template>-<variant>`, so that linear R43's check that every other prompt renders unchanged with an
    issue covers each template."""
    cases = set(prompt_cases(books, repo))
    missing = [
        f'{name}/{template}'
        for name, book in sorted(books.items())
        if name != 'job'
        for template in sorted(book.templates)
        if not any(key == f'{name}/{template}' or key.startswith(f'{name}/{template}-') for key in cases)
    ]
    assert missing == [], repo


def test_rule_6_ends_a_prose_round_and_decides_a_review_on_its_counts(books: dict[str, Playbook]) -> None:
    """R18 (the review loop), D36."""
    prose = flat(books['software-change'].prose)
    rule6 = prose.split('## 6.', 1)[1].split('## 7.', 1)[0]
    after_review = rule6.split('- After a `fix` job finished', 1)[0]
    lost = '- its `extraction` is `lost`'
    clean = (
        '- otherwise, its `counts` are all 0 (the skill found nothing and the review no test gap, or every finding is '
        'in `suppressed`): `start_job report`;'
    )
    fix = (
        '- otherwise (a finding of the skill, or a test gap the review found, also with `extraction` `clean`): '
        '`start_job fix`.'
    )
    assert after_review.index(lost) < after_review.index(clean) < after_review.index(fix)
    assert (
        "- `outcome` `nothing_to_fix` or `prose_only`: `start_job report` (the round's commit is the last; no review "
        'follows it);'
    ) in rule6
    assert '- `outcome` `fixed`: `start_job review`.' in rule6
    assert 'wording_only' not in prose


def test_a_fix_takes_a_clean_review_that_found_a_test_gap(books: dict[str, Playbook]) -> None:
    """R16 (a fix's review), D36, A4."""
    history = sc(books)
    history.add('implement')
    review = history.add('review', result=review_result('1' * 40, [finding(kind='test')], extraction='clean'))
    assert fix_review(history) == str(review.id)


def test_rule_1_spares_the_tasks_own_issue(books: dict[str, Playbook]) -> None:
    """D34, linear R44: the MR guard's rule names a Linear issue other than the task's own, and nothing else of the
    prose changed."""
    prose = flat(books['software-change'].prose)
    assert "(a branch, title or description that names a Linear issue other than the task's own)" in prose
    assert 'names a Linear issue):' not in prose


def test_the_router_prompt_shows_the_stints(books: dict[str, Playbook]) -> None:
    """A7, D42 (orchestrator R25, R31, R41): the router's prompt in a task's second stint (`router_prompt`)."""
    text = router_prompt(books)
    frame, sent = text.split('```json\n', 1)
    data = json.loads(sent.rsplit('\n```', 1)[0])
    assert (
        '`at_limit`: true when you ask because a limit in `task.left` has been reached; his reply then starts a new '
        'stint, with fresh limits.'
    ) in flat(frame)
    prose = flat(data['playbook']['prose'])
    assert STINTS in prose
    assert TOTAL_COST in prose
    assert "At ask's limit or the stint's limits (rule 7)" in prose
    task = data['task']
    assert (task['cost_usd'], task['stint_cost_usd'], task['stint_started_at'] is not None) == (12.5, 0.0, True)
    assert task['left']['per_template']['review'] == 5
    assert len(data['history']) == 8
    assert data['trigger'] == {'kind': 'reply', 'text': 'Go on.', 'source': 'api'}


def test_shape_renders_the_conversation_new_and_the_newest_message_resumed(books: dict[str, Playbook]) -> None:
    history = sc(books)
    first = history.render('shape').spec.prompt or ''
    assert 'Make `srt session pull` fail cleanly.' in first
    assert 'The Task:**' not in first
    shape = history.add('shape')
    history.say('question', 'Two questions.', source='factory')
    history.say('approval', 'Not yet: name the exit code.', approved=False, approves_job_id=shape.id)
    later = history.render('shape').spec.prompt or ''
    assert later.startswith('Christian answered. His newest message:\n\nNot yet: name the exit code.')
    assert 'He rejected the spec' in later


def flat(text: str | None) -> str:
    return re.sub(r'\s+', ' ', text or '')


REFERENCE = "## For a session that doesn't hold them already: the spec and the plan being revised"
READ_LINE = (
    'Read files with Read, Grep and Glob, which need no permission. Bash runs only `git log`, `git show`, `git diff`, '
    '`git grep`, `ls`, `grep`, `head`, `tail` and `wc`, in this checkout (no `git -C`): one command per Bash call, or a '
    'pipe of these commands. A `;`, a `&&`, a loop, a `cd` or a variable assignment makes the whole call refused, and '
    'so does any other command, since nobody answers a permission prompt. To search for many patterns, use the Grep '
    'tool once per pattern.'
)
OLD_READ_LINE = 'Bash runs only `git log`, `git show`, `git diff` and `ls`'  # D20's, before D24
D24_READ_LINE = 'Bash runs only `git log`, `git show`, `git diff`, `ls`, `grep`'  # D24's, before D28


def branch_line(history: History) -> str:
    """D29: the MR's branch, as shape's and plan's prompts name it."""
    return (
        f"The MR's branch is `factory/{str(history.task.id)[:8]}`, fixed by the factory; implement creates it. A spec "
        "or a plan names no other branch, and a plan's steps create none."
    )


def test_the_resumed_plan_prompt_revises_the_plan_to_the_newest_reply(books: dict[str, Playbook]) -> None:
    """R17 (D18): Christian's newest reply, the whole plan asked again, and last the reference section with the spec
    and the newest finished plan."""
    history, _plan_1 = planned(books)
    history.say('reply', 'Use exit code 9.')
    second = {
        'summary': 'The second plan.',
        'steps': [{'what': 'Exit 9.', 'files': ['src/b.py'], 'tests': ['tests/test_b.py'], 'proof': 'make test'}],
        'questions': ['Which code?'],
    }
    plan_2 = history.add('plan', result=second, session_id=history.render('plan', trigger='reply').session_id)
    history.say('question', 'Which code?', source='factory')
    history.say('reply', 'Exit code 10.')
    prompt = history.render('plan', trigger='reply').spec.prompt or ''
    assert prompt.startswith('Christian answered:\n\nExit code 10.\n\nRevise the plan to it')
    assert 'Use exit code 9.' not in prompt
    assert (
        'Revise the plan to it, re-reading only what the answer touches, and return the whole plan again (`steps`, '
        "`summary`, `questions`), not a diff: the approval's question shows `summary`."
    ) in flat(prompt)
    assert 'before its result' not in prompt
    assert '## The earlier plan' not in prompt
    steps, reference = prompt.split(REFERENCE)
    shared = f"## The steps {branch_line(history)} Work through these steps; don't end your turn before the last one."
    assert shared in flat(steps)
    assert f'### The spec\n\n{history.task.spec}\n' in reference
    assert f'### The plan being revised (plan job {str(plan_2.id)[:8]})\n\nThe second plan.\n' in reference
    assert '1. Exit 9. Files: src/b.py. Tests: tests/test_b.py. Proof:\n   make test' in reference
    assert 'The plan.' not in reference  # plan 1's summary


def test_a_resumed_plan_after_a_failed_one_names_its_reason_and_holds_the_spec_alone(
    books: dict[str, Playbook],
) -> None:
    """R17 (D18): the session's last run ended before its result; no plan finished, so the reference section holds
    the spec alone."""
    history = sc(books)
    shape = history.add('shape')
    history.say('approval', 'Go.', approved=True, approves_job_id=shape.id)
    failed = history.add('plan', 'failed', failure_reason='max_turns')
    history.say('question', 'The plan failed (max_turns). Again?', source='factory')
    history.say('reply', 'Yes, with fewer reads.')
    prompt = history.render('plan', trigger='reply').spec.prompt or ''
    assert prompt.startswith('Christian answered:\n\nYes, with fewer reads.\n')
    assert (
        f"This session's last run, plan job {str(failed.id)[:8]}, ended (max_turns) before its result: finish the "
        'plan, taking in the answer.'
    ) in flat(prompt)
    reference = prompt.split(REFERENCE)[1]
    assert reference.rstrip().endswith(f'### The spec\n\n{history.task.spec}')
    assert '### The plan being revised' not in reference


def shape_and_plan_renders(books: dict[str, Playbook]) -> tuple[History, list[tuple[RenderedJob, bool]]]:
    """shape and plan rendered new and resumed, each with whether it resumes."""
    history = sc(books)
    new_shape = history.render('shape')
    shape = history.add('shape')
    history.say('approval', 'Not yet.', approved=False, approves_job_id=shape.id)
    resumed_shape = history.render('shape', trigger='rejection')
    history.say('approval', 'Go.', approved=True, approves_job_id=shape.id)
    new_plan = history.render('plan', trigger='approval')
    history.add('plan')
    history.say('reply', 'Split step 2.')
    resumed_plan = history.render('plan', trigger='reply')
    assert REFERENCE not in (new_plan.spec.prompt or '')
    return history, [(new_shape, False), (resumed_shape, True), (new_plan, False), (resumed_plan, True)]


def test_shape_and_plan_say_how_to_read_new_and_resumed(books: dict[str, Playbook]) -> None:
    """R17 (D20, D24, D28): the tools line once, in the part the new and the resumed render share: the nine commands,
    `git grep` among them, and what makes a Bash call refused; D20's and D24's lines are gone."""
    _history, renders = shape_and_plan_renders(books)
    for job, resumed in renders:
        assert (job.resumes_job_id is not None, flat(job.spec.prompt).count(READ_LINE)) == (resumed, 1), job.template
        assert OLD_READ_LINE not in flat(job.spec.prompt), job.template
        assert D24_READ_LINE not in flat(job.spec.prompt), job.template


def test_shape_and_plan_name_the_mrs_branch_new_and_resumed(books: dict[str, Playbook]) -> None:
    """R17 (D14, D29): the MR's branch, `factory/<the task's 8 hex>`, once, in the part the new and the resumed render
    share, before their steps."""
    history, renders = shape_and_plan_renders(books)
    line = branch_line(history)
    for job, resumed in renders:
        prompt = flat(job.spec.prompt)
        assert (job.resumes_job_id is not None, prompt.count(line)) == (resumed, 1), job.template
        assert prompt.index(line) < prompt.index('Work through these steps'), job.template


NO_TOKENS = 'This checkout is a fresh clone in a container, without GitLab or GitHub credentials;'


def test_shape_and_plan_run_without_tokens(books: dict[str, Playbook]) -> None:
    """R16, R17 (D27): shape's and plan's jobs, new and resumed, carry `credentials` false, and their new prompts say
    once that the checkout has no credentials; the resumed ones don't change (their session saw the intro).
    implement keeps its tokens, to push and open the MR."""
    history = sc(books)
    new_shape = history.render('shape')
    shape = history.add('shape')
    history.say('approval', 'Not yet.', approved=False, approves_job_id=shape.id)
    resumed_shape = history.render('shape', trigger='rejection')
    history.say('approval', 'Go.', approved=True, approves_job_id=shape.id)
    new_plan = history.render('plan', trigger='approval')
    plan = history.add('plan')
    history.say('reply', 'Split step 2.')
    resumed_plan = history.render('plan', trigger='reply')
    for job, resumed in ((new_shape, False), (resumed_shape, True), (new_plan, False), (resumed_plan, True)):
        assert job.spec.tools.credentials is False, job.template
        assert (job.resumes_job_id is not None) == resumed, job.template
        assert flat(job.spec.prompt).count(NO_TOKENS) == (0 if resumed else 1), job.template
    history.say('approval', 'Go.', approved=True, approves_job_id=plan.id)
    implement = history.render('implement', trigger='approval')
    assert implement.spec.tools.credentials is True
    assert 'without GitLab or GitHub credentials' not in flat(implement.spec.prompt)


POINTER = "(the workspace file's rule *Build the least that meets the spec*)"
PLAN_STEP_2 = (
    'Write the plan as steps, in the order they are implemented, for the simplest design that meets the spec (the '
    "workspace file's rule *Build the least that meets the spec*). Each step names"
)
PLAN_DESIGN = (
    'Write `summary`: the plan for Christian to approve, in prose. It opens with the design: the simplest design that '
    'meets the spec; the more elaborate alternatives it rejects, each with a reason; and a rough size (the files '
    "touched, the lines added and removed, roughly). Then the steps in a few lines each, what it doesn't do, the "
    'risks. It ends with your questions written out in full, each as it stands in `questions`, or says that there are '
    'none; never a pointer to them elsewhere ("listed below", "see `questions`").'
)
IMPLEMENT_STEP_2 = (
    'Implement each step of the plan, with its tests. Keep to the spec and build the least that meets it (the '
    "workspace file's rule *Build the least that meets the spec*); no change beyond it."
)
FIX_STEP_1 = (
    "Keep to the task's spec and build the least that meets it (the workspace file's rule *Build the least that meets "
    'the spec*); no change beyond it.'
)


@pytest.mark.parametrize('repo', ['runtime', 'shibuihq'])
def test_plan_implement_and_fix_point_to_the_rule(books: dict[str, Playbook], repo: str) -> None:
    """D38: plan's step 2, implement's step 2 and fix's step 1, new and resumed (and fix with a review and without),
    each point to the workspace file's rule once, and implement's and fix's old sentences are gone. D39, D44: plan's
    step 3, new and resumed, is `PLAN_DESIGN`, once."""
    cases = prompt_cases(books, repo)
    for name in ('plan-new', 'plan-resumed'):
        prompt = cases[f'software-change/{name}'].split(REFERENCE)[0]
        steps = steps_of(prompt)
        assert steps[2].startswith(PLAN_STEP_2), name
        assert flat(prompt).count(POINTER) == 1, name
        assert (steps[3], flat(prompt).count(PLAN_DESIGN)) == (PLAN_DESIGN, 1), name
    for name in ('implement-new', 'implement-resumed'):
        prompt = cases[f'software-change/{name}']
        assert (steps_of(prompt)[2], flat(prompt).count(POINTER)) == (IMPLEMENT_STEP_2, 1), name
        assert 'Keep to the spec; no change beyond it' not in flat(prompt), name
    for name in ('fix-review-new', 'fix-review-resumed', 'fix-no-review-new', 'fix-no-review-resumed'):
        prompt = cases[f'software-change/{name}']
        assert (steps_of(prompt)[1].count(FIX_STEP_1), flat(prompt).count(POINTER)) == (1, 1), name
        assert 'spec; no change beyond it' not in flat(prompt), name


# --- A5: the version (R6) ---


def test_the_version_follows_the_files(tmp_path: Path) -> None:
    folder = write_playbook(tmp_path)
    version, files = version_of(folder)
    assert files == ('one.md', 'one.schema.json', 'playbook.md', 'two.md', 'two.schema.json')
    (folder / 'one.md').write_text((folder / 'one.md').read_text())  # rewritten, unchanged
    assert version_of(folder)[0] == version
    assert load_playbook(folder).version == version
    (folder / 'one.md').write_text((folder / 'one.md').read_text() + ' ')
    changed = version_of(folder)[0]
    assert changed != version
    (folder / 'one.md').rename(folder / 'three.md')
    assert version_of(folder)[0] != changed


# --- principle 7: the code names no playbook and no template ---


def test_the_code_names_no_template_of_the_playbooks(books: dict[str, Playbook]) -> None:
    """DESIGN.md principle 7 (orchestrator Stops): no orchestrator, router, API or store code names a playbook or a
    template. Three names are left out, since the code uses them as words of its own: `job` and `question` (a
    message's kind, store R8; the API's default playbook, a setting, playbooks R1) and `mr` (guard 6's name, orchestrator
    R33, which test-guards' template is named after)."""
    names = {name for book in books.values() for name in (book.name, *book.templates)} - {'job', 'question', 'mr'}
    code = [
        p
        for part in ('orchestrator', 'router', 'api', 'store', 'playbooks')
        for p in (SRC / 'shibui_runtime' / 'factory' / part).rglob('*.py')
    ]
    assert code
    for path in code:
        text = path.read_text()
        for name in sorted(names):
            assert not re.search(rf"""['"]{re.escape(name)}['"]""", text), f'{path.name} names {name!r}'
