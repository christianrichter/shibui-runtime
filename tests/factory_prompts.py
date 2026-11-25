"""Every prompt the playbooks render, on the paths a task takes, with fixed IDs and times (playbooks D34, linear R43),
for a task of a GitLab repo (the fixture workspace's alpha) or a GitHub repo (its beta), with a Linear issue or without
one. The `job` playbook runs its task's template unrendered and has no case. The tests of linear R43 render these
histories. blog-post, a playbook of runtime's conf/ (conf/docs/blog-post.md), has its cases rendered for resume-template
alone, a repo of conf/ (`conf_repos`), and kept apart (`blog_post_cases`, blog-post A4): its prompts name `gh` whatever
the forge (blog-post D1). And the router's prompt, the frame and software-change's prose with its input (playbooks A7,
orchestrator R25, R31)."""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest import mock
from uuid import UUID

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory import repos
from shibui_runtime.factory.playbooks import Playbook
from shibui_runtime.factory.playbooks import RenderedJob
from shibui_runtime.factory.playbooks import render_job
from shibui_runtime.factory.router.input import build_input
from shibui_runtime.factory.router.input import prompt
from shibui_runtime.factory.store import InputRow
from shibui_runtime.factory.store import JobRow
from shibui_runtime.factory.store import MessageRow
from shibui_runtime.factory.store import TaskRow
from shibui_runtime.factory.store import Trigger
from tests.factory_rows import Clock
from tests.factory_rows import job_row
from tests.factory_rows import message_row
from tests.factory_rows import task_row
from tests.factory_samples import disposition
from tests.factory_samples import fix_result
from tests.factory_samples import post_disposition
from tests.factory_samples import post_finding
from tests.factory_samples import post_fix
from tests.factory_samples import post_review
from tests.factory_samples import review_result
from tests.factory_samples import sample

TASK_ID = UUID('7a51c0de-0000-4000-8000-000000000000')
PROMPT = 'Make `srt session pull` fail cleanly.'
SPEC = '## The task\nMake srt session pull fail cleanly.'
# playbooks D34's six cases of implement and fix, and D40's second fix round, each with the step that holds the MR's
# title and description
MR_CASES = {
    'software-change/implement-new': 5,
    'software-change/implement-resumed': 5,
    'software-change/fix-review-new': 4,
    'software-change/fix-review-resumed': 4,
    'software-change/fix-no-review-new': 4,
    'software-change/fix-no-review-resumed': 4,
    'software-change/fix-second-round': 4,
}


class Story:
    """A task, its messages and its jobs, oldest first, every ID from a counter and every time from a clock, so that a
    prompt renders the same each time; `render` renders a template for the task's next job. With `attached`, every
    message comes with a file (inputs R10), whose IDs and times take nothing from the counter or the clock."""

    def __init__(
        self, book: Playbook, repo: str, *, attached: bool = False, prompt: str = PROMPT, **task_fields: Any
    ) -> None:
        self.book = book
        self.clock = Clock()
        self.count = 0
        self.attached = attached
        fields: dict[str, Any] = {'id': TASK_ID, 'repo': repo, 'playbook': book.name, 'template': None}
        if book.name == 'software-change':
            fields['spec'] = SPEC
        fields.update(task_fields)
        self.task: TaskRow = task_row(self.clock(), **fields)
        self.messages: list[MessageRow] = []
        self.jobs: list[JobRow] = []
        self.inputs: list[InputRow] = []
        self.say('prompt', prompt)

    def next_id(self) -> UUID:
        self.count += 1
        return UUID(f'{self.count:08x}-0000-4000-8000-{self.count:012x}')

    def say(self, kind: str, text: str, **fields: Any) -> MessageRow:
        message = message_row(self.task.id, self.clock(), id=self.next_id(), kind=kind, text=text, **fields)
        self.messages.append(message)
        if self.attached:
            name = f'file-{len(self.messages)}.png'
            key = c.input_key(self.task.id, message.id, name)
            row = InputRow(
                task_id=self.task.id, message_id=message.id, name=name, key=key, sha256='0' * 64, bytes=7,
                created_at=message.created_at,
            )  # fmt: skip
            self.inputs.append(row)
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
        session = self.next_id()
        if state == 'finished' and result is None:
            result = sample(template, self.book.name)
        job = job_row(
            self.task.id,
            self.clock(),
            id=self.next_id(),
            template=template,
            state=state,
            result=result if state == 'finished' else None,
            session_id=session,
            reported_session_id=session if reported else None,
            ended_at=self.clock(),
            **fields,
        )
        self.jobs.append(job)
        return job

    def render(
        self,
        template: str,
        *,
        params: dict[str, Any] | None = None,
        source_job: UUID | None = None,
    ) -> str:
        """The prompt of the next job, rendered as the orchestrator renders it (playbooks R7 to R9). A new session's ID
        is random, but no template prints it: it only tells a resumed session from a new one."""
        return self.job(template, params=params, source_job=source_job).spec.prompt or ''

    def job(
        self,
        template: str,
        *,
        params: dict[str, Any] | None = None,
        source_job: UUID | None = None,
    ) -> RenderedJob:
        """The next job as `render` renders it, its spec whole."""
        job = render_job(
            self.book,
            template,
            task=self.task,
            messages=self.messages,
            jobs=self.jobs,
            created_at=self.clock(),
            job_id=self.next_id(),
            params=params,
            source_job=source_job,
            inputs=self.inputs,
        )
        assert [i.name for i in job.spec.inputs] == [i.name for i in self.inputs if not self._refused(i.message_id)]
        return job

    def _refused(self, message_id: UUID) -> bool:
        return next(m for m in self.messages if m.id == message_id).refused


def _software_change(book: Playbook, repo: str, task_fields: dict[str, Any], attached: bool) -> dict[str, str]:
    cases: dict[str, str] = {}

    def story() -> Story:
        return Story(book, repo, attached=attached, **task_fields)

    s = story()
    cases['shape-new'] = s.render('shape')
    shape = s.add('shape')
    s.say('question', 'Do you approve the spec?', source='factory', approves_job_id=shape.id)
    s.say('approval', 'Not yet: name the exit code.', approved=False, approves_job_id=shape.id)
    cases['shape-resumed'] = s.render('shape')
    s.say('approval', 'Go.', approved=True, approves_job_id=shape.id)
    cases['plan-new'] = s.render('plan')
    plan = s.add('plan')
    s.say('question', 'Do you approve the plan?', source='factory', approves_job_id=plan.id)
    s.say('reply', 'Split step 2.')
    cases['plan-resumed'] = s.render('plan')

    def planned(reported: bool = True) -> Story:
        s = story()
        shape = s.add('shape')
        s.say('approval', 'Go.', approved=True, approves_job_id=shape.id)
        plan = s.add('plan', reported=reported)
        s.say('approval', 'Yes.', approved=True, approves_job_id=plan.id)
        return s

    for resumed in (False, True):
        cases[f'implement-{"resumed" if resumed else "new"}'] = planned(resumed).render('implement')
    for review in (True, False):
        for resumed in (False, True):
            s = planned()
            s.add('implement', reported=resumed, cost_usd=3.5)
            if review:
                s.add('review', result=review_result('c' * 40), cost_usd=1.25)
            name = f'fix-{"review" if review else "no-review"}-{"resumed" if resumed else "new"}'
            cases[name] = s.render('fix')

    s = planned()
    implement = s.add('implement')
    cases['review-round-1'] = s.render('review')
    cases['research'] = s.render('research', params={'question': 'Does boto3 raise NoCredentialsError?'})
    cases['ask'] = s.render('ask', params={'question': 'Why that exit code?'}, source_job=implement.id)
    r1 = s.add('review', result=review_result('1' * 40))
    dispositions = [
        disposition('fix'),
        disposition('reject', file='src/b.py', finding='a broad except'),
        disposition('leave', file='src/c.py', finding='a rename', evidence='a follow-up: rename later'),
    ]
    s.add('fix', result=fix_result(str(r1.id), dispositions))
    cases['review-after-a-fix'] = s.render('review')

    s = planned()
    s.add('implement', cost_usd=3.5)
    r1 = s.add('review', result=review_result('1' * 40), cost_usd=1.25)
    s.add('fix', result=fix_result(str(r1.id), dispositions, commit='e' * 40, head='e' * 40), cost_usd=2.0)
    s.add('review', 'failed', failure_reason='claude_error', failure_detail='no result', reported=False)
    set_aside = [{'file': 'src/a.py', 'summary': 'a rename', 'matches': 'D3'}]
    s.add('review', result=review_result('f' * 40, [], suppressed=set_aside), cost_usd=0.5)
    cases['report-with-a-head'] = s.render('report')
    s = planned()
    s.add('implement', 'failed', failure_reason='max_turns', reported=False)
    cases['report-without-a-head'] = s.render('report')
    s = planned()  # playbooks D54: the newest finished fix's final checks hold a failing run
    s.add('implement')
    r1 = s.add('review', result=review_result('1' * 40))
    checks = [{'command': 'make lint', 'exit_code': 0}, {'command': 'make test', 'exit_code': 1}]
    s.add('fix', result=fix_result(str(r1.id), dispositions, checks=checks, questions=['`make test` fails.']))
    cases['report-with-a-failing-check'] = s.render('report')
    s = planned()  # playbooks D54: a fix failed after a finished one, which reported a head
    s.add('implement')
    r1 = s.add('review', result=review_result('1' * 40))
    s.add('fix', result=fix_result(str(r1.id), dispositions))
    s.add('review', result=review_result('d' * 40))
    s.add('fix', 'failed', failure_reason='timeout', reported=False)
    cases['report-after-a-failed-fix'] = s.render('report')

    s = planned()  # playbooks D40: the previous round fixed a `code` and a `test` finding, and rejected and left two
    s.add('implement')
    r1 = s.add('review', result=review_result('1' * 40))
    fixed = [disposition('fix'), disposition('fix', kind='test', file='tests/test_a.py', finding='a missing test')]
    s.add('fix', result=fix_result(str(r1.id), fixed + dispositions[1:]))
    s.add('review', result=review_result('2' * 40))
    cases['fix-second-round'] = s.render('fix')
    return cases


def prompt_cases(
    books: dict[str, Playbook], repo: str, *, attached: bool = False, **task_fields: Any
) -> dict[str, str]:
    """Every case's prompt for a task of `repo`, keyed `<playbook>/<case>`; `task_fields` change the task; with
    `attached`, every message comes with a file (inputs R10)."""
    software_change = _software_change(books['software-change'], repo, task_fields, attached)
    cases = {f'software-change/{k}': v for k, v in software_change.items()}

    s = Story(books['question'], repo, attached=attached, **task_fields)
    cases['question/answer-new'] = s.render('answer')
    s.add('answer', result={'answer': 'It starts workers.'})
    s.say('reply', 'And the orchestrator?')
    cases['question/answer-resumed'] = s.render('answer')

    s = Story(books['test-flow'], repo, attached=attached, **task_fields)
    cases['test-flow/count'] = s.render('count')
    count = s.add('count', result={'files': 3, 'names': ['README.md', 'api.md', 'clients.md']})
    s.say('question', 'Approve the count?', source='factory', approves_job_id=count.id)
    s.say('approval', 'Yes.', approved=True, approves_job_id=count.id)
    cases['test-flow/confirm'] = s.render('confirm')

    s = Story(books['test-guards'], repo, attached=attached, **task_fields)
    cases['test-guards/step'] = s.render('step')
    s.add('step', result={'done': True})
    cases['test-guards/mr'] = s.render('mr', params={'title': 'Fix the title check'})
    return cases


NAMED = 'idea: claude-code-deny-rules'  # blog-post D3: a task by hand names its idea with this line
CONF_REPOS_TOML = Path(__file__).resolve().parents[1] / 'conf' / 'repos.toml'


@contextlib.contextmanager
def conf_repos() -> Iterator[None]:
    """The repo maps of runtime's conf/repos.toml in place of the fixture workspace's (worker D29), for blog-post's
    renders, which are resume-template's (conf/docs/blog-post.md A4): every reader of the maps, the render's forge and
    servers included, gets them while it lasts."""
    maps = repos.load_repos(CONF_REPOS_TOML.read_text())
    with mock.patch.object(repos, 'repo_maps', return_value=maps):
        yield


def blog_post_cases(books: dict[str, Playbook], *, attached: bool = False, **task_fields: Any) -> dict[str, str]:
    """blog-post's cases (conf/docs/blog-post.md A4), keyed `blog-post/<case>`, for a task of resume-template on the
    paths a task takes, from `books` as the caller loads them from conf/playbooks/; `task_fields` change the task; with
    `attached`, every message comes with a file (inputs R10)."""
    book = books['blog-post']
    cases: dict[str, str] = {}

    def story(prompt: str = NAMED) -> Story:
        return Story(book, 'resume-template', attached=attached, prompt=prompt, **task_fields)

    def research(**fields: Any) -> dict[str, Any]:
        return sample('research', 'blog-post') | fields

    def drafted(prompt: str = NAMED) -> Story:
        s = story(prompt)
        s.add('research', cost_usd=0.8)
        s.add('draft', cost_usd=4.0)
        return s

    s = story()
    cases['research-named'] = s.render('research')
    cases['research-scheduled'] = story('Write the next post.').render('research')
    s.add('research', cost_usd=0.8)
    cases['draft'] = s.render('draft')
    s.add('draft', cost_usd=4.0)
    cases['review-round-1'] = s.render('review')
    r1 = s.add('review', result=post_review('1' * 40), cost_usd=1.5)
    cases['fix-review'] = s.render('fix')
    sorts = [
        post_disposition('fix'),
        post_disposition('reject', kind='rule', finding='a sentence of 40 words', evidence='WRITING.md sets no cap'),
        post_disposition('leave', kind='wording', finding='a plain verb', evidence='no rule names it'),
    ]
    s.add('fix', result=post_fix(str(r1.id), sorts), cost_usd=2.0)
    cases['review-after-a-fix'] = s.render('review')
    s.add('review', result=post_review('d' * 40, [], cold_read=False), cost_usd=0.9)
    cases['report-ready'] = s.render('report', params={'ready': True})

    cases['fix-no-review'] = drafted().render('fix')  # the MR guard's fix (blog-post D16)

    s = drafted()  # a failed fix stopped the task with the review open; a reply asks to go on (blog-post D17)
    r1 = s.add('review', result=post_review('1' * 40))
    s.add('fix', result=post_fix(str(r1.id), [post_disposition('fix')]))
    s.add('review', result=post_review('d' * 40, [post_finding('rule', 'no link to a page of the site', line=30)]))
    s.add('fix', 'failed', failure_reason='max_turns', reported=False)
    s.add('report', result={'posted': True, 'ready': False, 'labeled': False, 'note': 'Stopped.'})
    s.say('reply', 'Go on, and cut the second FAQ.')
    cases['fix-after-a-reply'] = s.render('fix')

    s = drafted()
    s.add('review', 'failed', failure_reason='timeout', reported=False)
    stopped = 'the review job failed (timeout)'
    cases['report-not-ready'] = s.render('report', params={'ready': False, 'reason': stopped})

    s = story()
    s.add('research', result=research(verdict='park', reason='A post on the site answers its question.'))
    cases['park'] = s.render('park')
    s.add('park')
    cases['report-after-park'] = s.render('report', params={'ready': True})

    s = story()
    s.add('research')
    s.add('draft', result=sample('draft', 'blog-post') | {'park': 'Row 1 is not_found.', 'post': '', 'checks': []})
    cases['park-after-a-draft'] = s.render('park')
    s.add('park')
    cases['report-after-a-draft-that-parked'] = s.render('report', params={'ready': True})

    s = story()  # a failed draft; a reply asks to go on (blog-post D17)
    s.add('research')
    s.add('draft', 'failed', failure_reason='timeout', reported=False)
    s.say('reply', 'Go on.')
    cases['draft-after-a-reply'] = s.render('draft')
    return {f'blog-post/{k}': v for k, v in cases.items()}


def router_prompt(books: dict[str, Playbook], repo: str = 'runtime') -> str:
    """The router's prompt as sent (orchestrator R25, R31) for a software-change task in its second stint (orchestrator
    R41): review's limit reached in the first, the router's question asked at it (`at_limit`), and the user's reply,
    which started the stint and is the trigger."""
    s = Story(books['software-change'], repo)
    s.add('shape')
    s.add('plan')
    s.add('implement', cost_usd=3.5)
    for _ in range(5):
        s.add('review', result=review_result('c' * 40), cost_usd=1.25)
    s.say('question', 'Review has reached its limit of 5. Go on?', source='factory', at_limit=True)
    reply = s.say('reply', 'Go on.')
    task = s.task.model_copy(update={'cost_usd': 12.5, 'stint_started_at': s.clock(), 'stint_base_cost_usd': 12.5})
    trigger = Trigger.model_validate({'kind': 'reply', 'received_id': str(s.next_id()), 'message_id': str(reply.id)})
    data = build_input(
        s.book, task=task, jobs=s.jobs, messages=s.messages, decisions=[], trigger=trigger, mr_guard=None
    )
    return prompt(data)
