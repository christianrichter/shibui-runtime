"""Every prompt the built-in playbooks render, on the paths a task takes, with fixed IDs and times (playbooks D34,
linear R43), for a task of a GitLab repo (the fixture workspace's alpha) or a GitHub repo (its beta), with a Linear
issue or without one, through the package's `Story` (playbooks R19), to which software-change's stories pass its spec
and its sample results, and small-change's stories its text and the sample results (D63). The `job` playbook runs its
task's template unrendered and has no case. The tests of linear R43 render these histories. And the router's prompt,
the frame and software-change's prose with its input (playbooks A7, orchestrator R25, R31)."""

from __future__ import annotations

from typing import Any

from shibui_runtime.factory.playbooks import Playbook
from shibui_runtime.factory.router.input import build_input
from shibui_runtime.factory.router.input import prompt
from shibui_runtime.factory.store import Trigger
from shibui_runtime.factory.testing import Story
from tests.factory_samples import disposition
from tests.factory_samples import finding
from tests.factory_samples import fix_result
from tests.factory_samples import review_result
from tests.factory_samples import sample
from tests.factory_workspaces import fixture_workspace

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
    'small-change/implement-new': 5,
    'small-change/implement-resumed': 5,
    'small-change/fix-review-new': 4,
    'small-change/fix-review-resumed': 4,
    'small-change/fix-no-review-new': 4,
    'small-change/fix-no-review-resumed': 4,
    'small-change/fix-after-the-end': 4,
}
TEXT = 'Make `srt session pull` exit with 3 when the session is missing.'  # small-change's task: its text, its spec
ASKED = 'Exit 3 or 4 for a missing session?'  # implement's question in small-change's stories


def _software_change(book: Playbook, repo: str, task_fields: dict[str, Any], attached: bool) -> dict[str, str]:
    cases: dict[str, str] = {}

    def story() -> Story:
        fields = {'spec': SPEC} | task_fields
        return Story(
            book, repo, prompt=PROMPT, workspace=fixture_workspace(), attached=attached, results=sample, **fields
        )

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


def _small_change(book: Playbook, repo: str, task_fields: dict[str, Any], attached: bool) -> dict[str, str]:
    """playbooks D63's paths: implement new and after its question's reply, the two reviews, fix with its review and
    without, new and resumed, a fix after the end, ask, and the report with the second review's findings open and
    without a head."""
    cases: dict[str, str] = {}

    def story() -> Story:
        """A task as it starts: its text, and no spec of a `spec_field` (playbooks D5)."""
        return Story(
            book, repo, prompt=TEXT, workspace=fixture_workspace(), attached=attached, results=sample, **task_fields
        )

    def asked() -> Story:
        """implement asked, and the user replied."""
        s = story()
        s.add('implement', result=sample('implement') | {'mr_url': '', 'questions': [ASKED]})
        s.say('question', f'implement asks:\n\n{ASKED}', source='factory')
        s.say('reply', 'Exit 3.')
        return s

    cases['implement-new'] = story().render('implement')
    cases['implement-resumed'] = asked().render('implement')
    s = asked()
    implement = s.add('implement', cost_usd=3.5)
    cases['review-round-1'] = s.render('review')
    cases['ask'] = s.render('ask', params={'question': 'Why exit 3?'}, source_job=implement.id)
    r1 = s.add('review', result=review_result('1' * 40))
    fixed = [disposition('fix'), disposition('reject', file='src/b.py', finding='a broad except')]
    s.add('fix', result=fix_result(str(r1.id), fixed, commit='e' * 40, head='e' * 40))
    cases['review-second'] = s.render('review')
    open_ = [
        finding('src/b.py', 'test', 'no test of the exit code'),
        finding('docs/cli.md', 'docs', 'exit 3 is unnamed'),
    ]
    s.add('review', result=review_result('e' * 40, open_), cost_usd=0.75)
    cases['report-with-an-open-finding'] = s.render('report')
    s.add('report')
    s.say('reply', 'Add the test.')
    cases['fix-after-the-end'] = s.render('fix')

    for review in (True, False):
        for resumed in (False, True):
            s = story()
            s.add('implement', reported=resumed, cost_usd=3.5)
            if review:
                s.add('review', result=review_result('c' * 40), cost_usd=1.25)
            name = f'fix-{"review" if review else "no-review"}-{"resumed" if resumed else "new"}'
            cases[name] = s.render('fix')

    s = story()
    s.add('implement', 'failed', failure_reason='max_turns', reported=False)
    cases['report-without-a-head'] = s.render('report')
    return cases


def prompt_cases(
    books: dict[str, Playbook], repo: str, *, attached: bool = False, **task_fields: Any
) -> dict[str, str]:
    """Every case's prompt for a task of `repo`, keyed `<playbook>/<case>`; `task_fields` change the task; with
    `attached`, every message comes with a file (inputs R10)."""
    software_change = _software_change(books['software-change'], repo, task_fields, attached)
    cases = {f'software-change/{k}': v for k, v in software_change.items()}
    small_change = _small_change(books['small-change'], repo, task_fields, attached)
    cases |= {f'small-change/{k}': v for k, v in small_change.items()}

    s = Story(books['question'], repo, prompt=PROMPT, workspace=fixture_workspace(), attached=attached, **task_fields)
    cases['question/answer-new'] = s.render('answer')
    s.add('answer', result={'answer': 'It starts workers.'})
    s.say('reply', 'And the orchestrator?')
    cases['question/answer-resumed'] = s.render('answer')

    s = Story(books['test-flow'], repo, prompt=PROMPT, workspace=fixture_workspace(), attached=attached, **task_fields)
    cases['test-flow/count'] = s.render('count')
    count = s.add('count', result={'files': 3, 'names': ['README.md', 'api.md', 'clients.md']})
    s.say('question', 'Approve the count?', source='factory', approves_job_id=count.id)
    s.say('approval', 'Yes.', approved=True, approves_job_id=count.id)
    cases['test-flow/confirm'] = s.render('confirm')

    s = Story(
        books['test-guards'], repo, prompt=PROMPT, workspace=fixture_workspace(), attached=attached, **task_fields
    )
    cases['test-guards/step'] = s.render('step')
    s.add('step', result={'done': True})
    cases['test-guards/mr'] = s.render('mr', params={'title': 'Fix the title check'})
    return cases


def router_prompt(books: dict[str, Playbook], repo: str = 'alpha') -> str:
    """The router's prompt as sent (orchestrator R25, R31) for a software-change task in its second stint (orchestrator
    R41): review's limit reached in the first, the router's question asked at it, and the user's reply, which started
    the stint and is the trigger."""
    s = Story(books['software-change'], repo, prompt=PROMPT, workspace=fixture_workspace(), results=sample, spec=SPEC)
    s.add('shape')
    s.add('plan')
    s.add('implement', cost_usd=3.5)
    for _ in range(5):
        s.add('review', result=review_result('c' * 40), cost_usd=1.25)
    s.say('question', 'Review has reached its limit of 5. Go on?', source='factory')
    reply = s.say('reply', 'Go on.')
    task = s.task.model_copy(update={'cost_usd': 12.5, 'stint_started_at': s.clock(), 'stint_base_cost_usd': 12.5})
    trigger = Trigger.model_validate({'kind': 'reply', 'message_id': str(reply.id)})
    data = build_input(
        s.book, task=task, jobs=s.jobs, messages=s.messages, decisions=[], trigger=trigger, mr_guard=None
    )
    return prompt(data)
