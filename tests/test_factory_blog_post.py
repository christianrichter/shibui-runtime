"""blog-post (conf/docs/blog-post.md A1 to A11), a playbook of runtime's own conf/, the workspace's (playbooks R1): its
fields and schemas, its templates' tools, its prompts rendered for resume-template on the paths a task takes
(`blog_post_cases` and the stories here), and the router's prose. These are conf/'s tests, as `test_factory_conf.py`
is: they read conf/playbooks/ by its path from the repo root, beside the built-in playbooks as the start loads them
(playbooks R5), so with conf/ gone they fail and the factory's own tests still pass. The tests check facts, a field, a
value, a command or the order of named items, never a whole sentence, and copy no value of the front matter (playbooks
D46)."""

from __future__ import annotations

import re
import shutil
from collections.abc import Iterator
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from shibui_runtime.factory import repos
from shibui_runtime.factory.playbooks import Playbook
from shibui_runtime.factory.playbooks import load_playbook
from shibui_runtime.factory.playbooks import load_playbooks
from shibui_runtime.factory.repos import repo_dir
from shibui_runtime.factory.testing import RESTATED
from shibui_runtime.factory.testing import Story
from shibui_runtime.factory.testing import allows
from shibui_runtime.factory.testing import flat
from shibui_runtime.factory.testing import refuses
from shibui_runtime.factory.testing import rule_globs
from shibui_runtime.factory.testing import section
from shibui_runtime.factory.testing import steps_of
from tests.blog_post_support import NAMED
from tests.blog_post_support import POST_KINDS
from tests.blog_post_support import blog_post_cases
from tests.blog_post_support import conf_repos
from tests.blog_post_support import post_disposition
from tests.blog_post_support import post_fix
from tests.blog_post_support import post_review
from tests.blog_post_support import post_sample

ROOT = Path(__file__).resolve().parents[1]
PLAYBOOKS = ROOT / 'conf' / 'playbooks'  # the workspace's playbooks, read by their path, not through FACTORY_CONF_DIR
# playbooks D47: what `conf/workspace.md` says and runtime's own examples, which no prompt restates, besides the
# factory's file's phrases (`RESTATED`)
CONF_RESTATED = (
    "rules for sessions on Christian's host",
    'submit skill',
    'uv run',
    'pipefail',
    'PIPESTATUS',
    'pgrep',
    'pkill',
    'for runtime',
    '-vv',
)
SHORT = '7a51c0de'  # the task of `Story` (`shibui_runtime.factory.testing.TASK_ID`)
BRANCH = f'factory/{SHORT}'
LABEL = f'gh pr edit {BRANCH} --add-label auto-publish'
READY = f'gh pr ready {BRANCH}'  # blog-post D9: report's alone
UNDO = f'gh pr ready {BRANCH} --undo'
LINEAR_ID = re.compile(r'(?<![A-Za-z0-9])[A-Z][A-Z0-9]*-\d+(?!\d)')  # a Linear issue's ID, of any key
SWITCH = '{%- set publish = false -%}'  # blog-post D10: the switch, a constant in report.md
READER = "Write for a reader who hasn't seen the sources"  # WRITING.md's section (blog-post D7)


@pytest.fixture(scope='module', autouse=True)
def conf() -> Iterator[None]:
    """worker D29: the module runs on runtime's conf/repos.toml, which holds resume-template (`conf_repos`)."""
    with conf_repos():
        yield


@pytest.fixture(scope='module')
def books() -> dict[str, Playbook]:
    """playbooks R1, R5: the built-in playbooks and conf/'s, loaded as the start loads them."""
    return load_playbooks(ROOT / 'playbooks', workspace=PLAYBOOKS)


@pytest.fixture(scope='module')
def book(books: dict[str, Playbook]) -> Playbook:
    return books['blog-post']


@pytest.fixture(scope='module')
def cases(books: dict[str, Playbook]) -> dict[str, str]:
    return {name.split('/', 1)[1]: prompt for name, prompt in blog_post_cases(books).items()}


def researched(book: Playbook, research: dict[str, Any] | None = None) -> Story:
    s = Story(book, 'resume-template', prompt=NAMED, results=post_sample)
    s.add('research', result=research)
    return s


def drafted(book: Playbook, **draft: Any) -> Story:
    s = researched(book)
    s.add('draft', result=post_sample('draft') | draft)
    return s


def commands(prompt: str) -> list[str]:
    """The commands a prompt gives in its code blocks, one per line."""
    blocks = re.findall(r'```\n(.*?)```', prompt, re.S)
    return [line.strip() for block in blocks for line in block.splitlines() if line.strip()]


def kind_of(name: str) -> str:
    """A case's template: `fix-after-a-reply` is fix's."""
    return name.split('-')[0]


# --- A1: R1's and R2's fields ---


def test_the_playbooks_front_matter(book: Playbook) -> None:
    """blog-post A1 (R1, D14, D15): `first`, the templates, a limit of the jobs, of the cost and of each template's
    jobs, no approvals and no task template."""
    front = book.front
    assert (front.first, front.templates) == ('research', ['research', 'draft', 'review', 'fix', 'report', 'park'])
    assert (front.approvals, front.task_template) == ([], False)
    assert (front.limits.max_jobs is not None, front.limits.max_cost_usd is not None) == (True, True)
    assert sorted(front.limits.per_template) == sorted(front.templates)


R2 = {  # template: (phase, session, retry, credentials, a ref at the pull request's branch)
    'research': ('research', 'new', 'fresh', True, False),
    'draft': ('draft', 'new', 'resume', True, False),
    'review': ('review', 'new', 'fresh', False, True),
    'fix': ('review', {'resume': ['draft', 'fix']}, 'resume', True, True),
    'report': ('report', 'new', 'fresh', True, True),
    'park': ('park', 'new', 'none', True, False),
}
MR_FIELDS = ['branch', 'mr_title', 'mr_description']


@pytest.mark.parametrize('name', sorted(R2))
def test_each_templates_phase_session_retry_credentials_and_ref(book: Playbook, name: str) -> None:
    """blog-post A1 (R2): each template's phase, session, retry, credentials, and its `ref` as rendered: review, fix
    and report at the pull request's branch, the others at the task's ref."""
    template = book.templates[name]
    mode = template.front.session
    session = mode if isinstance(mode, str) else mode.model_dump(exclude_none=True)
    assert template.tools is not None
    phase, mode_, retry, credentials, at_branch = R2[name]
    assert (template.front.phase, session, template.front.retry, template.tools.credentials) == (
        phase,
        mode_,
        retry,
        credentials,
    )
    s = drafted(book)
    s.add('review')
    job = s.job(name, params={'ready': True} if name == 'report' else None)
    assert job.spec.ref == (BRANCH if at_branch else s.task.ref)


def test_each_templates_result_fields_and_params(book: Playbook) -> None:
    """blog-post A1 (R2, D15, D16): `router_fields`, `mr_fields`, report's `params` (`ready` required, `reason` with
    `ready` false) and none for the others, and no `user_field` or `spec_field`."""
    fields = {
        name: (t.front.router_fields, t.front.mr_fields, t.front.user_field, t.front.spec_field)
        for name, t in book.templates.items()
    }
    assert fields == {
        'research': (['verdict', 'reason'], [], None, None),
        'draft': (['mr_url', 'checks'], MR_FIELDS, None, None),
        'review': (['counts'], [], None, None),
        'fix': (['review', 'outcome', 'checks'], MR_FIELDS, None, None),
        'report': (['posted', 'ready'], [], None, None),
        'park': (['mr_url'], MR_FIELDS, None, None),
    }
    for name, template in book.templates.items():
        if name != 'report':
            assert template.params['properties'] == {}, name
    params = book.templates['report'].params
    assert ({k: v['type'] for k, v in params['properties'].items()}, params['required']) == (
        {'ready': 'boolean', 'reason': 'string'},
        ['ready'],
    )
    validator = Draft202012Validator(params)
    assert [bool(list(validator.iter_errors(p))) for p in ({'ready': True}, {'ready': False, 'reason': 'x'})] == [
        False,
        False,
    ]
    assert list(validator.iter_errors({'ready': False}))


# --- A2: the schemas ---


@pytest.mark.parametrize('name', ['research', 'draft', 'review', 'fix', 'report', 'park'])
def test_each_schema_takes_a_sample_and_refuses_one_without_a_required_field(book: Playbook, name: str) -> None:
    """blog-post A2 (R3): a sample result passes; one without any of its fields, or without a field of a list's first
    item, fails."""
    schema = book.templates[name].schema
    assert schema is not None
    validator = Draft202012Validator(schema)
    assert list(validator.iter_errors(post_sample(name))) == []
    for field in schema['properties']:
        broken = post_sample(name)
        del broken[field]
        assert list(validator.iter_errors(broken)), field
    for field, spec in schema['properties'].items():
        items = spec.get('items', {})
        if items.get('type') != 'object' or not post_sample(name)[field]:
            continue
        for inner in items['properties']:
            broken = post_sample(name)
            del broken[field][0][inner]
            assert list(validator.iter_errors(broken)), (field, inner)


def test_the_result_enums(book: Playbook) -> None:
    """blog-post A2 (R3, D4, D5, D7): research's verdicts and a row's states, review's kinds and counts, fix's sorts and
    outcomes, each in its order."""
    research, review, fix = (book.templates[n].schema['properties'] for n in ('research', 'review', 'fix'))  # type: ignore[index]
    assert research['verdict']['enum'] == ['go', 'park', 'none']
    assert research['facts']['items']['properties']['state']['enum'] == ['holds', 'changed', 'not_found', 'unchecked']
    assert review['findings']['items']['properties']['kind']['enum'] == list(POST_KINDS)
    assert review['counts']['required'] == list(POST_KINDS)
    assert fix['dispositions']['items']['properties']['kind']['enum'] == list(POST_KINDS)
    assert fix['dispositions']['items']['properties']['disposition']['enum'] == ['fix', 'reject', 'leave']
    assert fix['outcome']['enum'] == ['fixed', 'prose_only', 'nothing_to_fix']


# --- A3: the deny and allow lists ---

MERGES = ('gh pr merge 12', f'gh pr merge {BRANCH} --squash', 'gh pr review 12 --approve', 'gh api repos/o/r/pulls/12')
PUSHES = (
    f'git push --force origin {BRANCH}',
    f'git push -f origin {BRANCH}',
    f'git push origin +{BRANCH}',
    'git push origin master',
    'git push origin main',
    f'git push origin {BRANCH}:master',
)
LABELS = (
    LABEL,
    f'gh pr edit {BRANCH} --add-label other',
    f"gh pr create --head {BRANCH} --base master --title 'x' --label other --body-file local_state/factory-pr.md",
    'gh label create auto-publish',
    'gh label list',
    'echo auto-publish',
)
CREATE = f"gh pr create --head {BRANCH} --base master --draft --title 'x' --body-file local_state/factory-pr.md"
NAMING_CLAUDE = (  # a post on `claude -p` names it in its title and its commit
    f"gh pr create --head {BRANCH} --base master --title 'Add the post on claude -p' --body-file x.md",
    "git commit -m 'Add the post on what .claude/ does to claude -p'",
)
EDIT = f"gh pr edit {BRANCH} --title '<the title>' --body-file local_state/factory-pr.md"  # D9: draft's, fix's


@pytest.mark.parametrize('name', ['draft', 'fix', 'park'])
def test_draft_fix_and_park_never_merge_review_force_or_label(book: Playbook, name: str) -> None:
    """blog-post A3 (R2, D10): a merge, a review, `gh api`, a forced push, a push to master or main, and the label
    (`--label`, `--add-label`, `auto-publish`, `gh label`) are refused."""
    tools = book.templates[name].tools
    for command in (*MERGES, *PUSHES, *LABELS):
        assert refuses(tools, command), command


@pytest.mark.parametrize('name', ['draft', 'fix'])
def test_draft_and_fix_refuse_claude_and_the_evidence_and_let_the_pull_request_through(
    book: Playbook, name: str
) -> None:
    """blog-post A3 (R2, D5, D9): `claude -p` and an edit under `_blog/evidence/` are refused; the branch's push,
    `gh pr create`, `gh pr edit` and `gh pr ready <branch> --undo` get through, and so do a title and a `git commit`
    message that name `claude -p`."""
    tools = book.templates[name].tools
    assert tools is not None
    assert refuses(tools, 'claude -p "check the probe"')
    denied = rule_globs(tools.disallowed_tools, 'Edit')
    assert (
        any(fnmatchcase('_blog/evidence/claude-code-deny-rules.md', g) for g in denied),
        any(fnmatchcase('_posts/2026-11-23-x.md', g) for g in denied),
    ) == (True, False)
    for command in (f'git push -u origin {BRANCH}', f'git push origin {BRANCH}', CREATE, EDIT, UNDO, *NAMING_CLAUDE):
        assert allows(tools, command), command


def test_park_pushes_its_branch_and_edits_only_ideas_md(book: Playbook) -> None:
    """blog-post A3 (R2, D11): park's push and `gh pr create` get through; it edits `_blog/IDEAS.md` and files under
    `local_state/`, and nothing else."""
    tools = book.templates['park'].tools
    assert tools is not None
    for command in (f'git push origin {BRANCH}', CREATE):
        assert allows(tools, command), command
    edits = rule_globs(tools.allowed_tools, 'Edit')
    for path, allowed in (
        ('_blog/IDEAS.md', True),
        ('local_state/factory-pr.md', True),
        ('_posts/2026-11-23-x.md', False),
        ('_blog/evidence/x.md', False),
    ):
        assert any(fnmatchcase(path, g) for g in edits) == allowed, path


def test_review_changes_nothing_and_reaches_neither_the_forge_nor_the_web(book: Playbook) -> None:
    """blog-post A3 (R2): review refuses edits, `git commit`, `git push`, any `gh`, curl and wget, and allows neither
    WebSearch nor WebFetch; it runs its git commands and voice_stats."""
    tools = book.templates['review'].tools
    assert tools is not None
    assert {'Edit', 'Write', 'NotebookEdit'} <= set(tools.disallowed_tools)
    for command in (
        'git commit -m x',
        f'git push origin {BRANCH}',
        'gh pr view 12',
        'gh api user',
        'curl https://example.com',
        'wget https://example.com',
    ):
        assert refuses(tools, command), command
    assert not {'WebSearch', 'WebFetch'} & set(tools.allowed_tools)
    for command in (
        'git log -1 --format=%H',
        f'git diff {"1" * 40} HEAD',
        'python3 -I _blog/tools/voice_stats.py --markdown _posts/2026-11-23-claude-code-deny-rules.md',
    ):
        assert allows(tools, command), command


def test_research_reads_each_context_repo_by_its_path_and_nothing_else(book: Playbook) -> None:
    """blog-post A3 (R2, D5): `git -C <path> log` and `show` for each of resume-template's context repos get through,
    and `wc` in the checkout and on each one's path; refused: an option before `log` or `show`, another path, and
    `GIT_`, `--ext-diff` or `--output` anywhere."""
    tools = book.templates['research'].tools
    assert tools is not None
    context = repos.REPO_CONTEXT['resume-template']
    assert context
    for repo in context:
        path = repo_dir(repo)
        for count in (f'wc -l {path}/CLAUDE.md', f'wc -m {path}/CLAUDE.md'):
            assert allows(tools, count), count
        for sub in ('log', 'show'):
            assert allows(tools, f'git -C {path} {sub} --oneline -1'), (repo, sub)
            for refused in (
                f'git -C {path} -c diff.external=x {sub}',
                f'git -C {path} --no-pager {sub}',
                f'git -C {path} {sub} --ext-diff',
                f'git -C {path} {sub} --output=x',
                f'GIT_EXTERNAL_DIFF=x git -C {path} {sub}',
                f'git -C {path} {sub} --grep GIT_X',
            ):
                assert not allows(tools, refused), refused
    assert not allows(tools, f'git -C {repo_dir("gamble-infra")} log --oneline -1')
    for command in (
        'git log --oneline -1',
        'git show HEAD',
        'ls _blog',
        'wc -m CLAUDE.md',
        'gh pr list --state open --json title',
    ):
        assert allows(tools, command), command
    for command in ('git log --output=x', 'git show --ext-diff HEAD', 'GIT_PAGER=x git log'):
        assert not allows(tools, command), command
    assert (
        {'WebSearch', 'WebFetch'} <= set(tools.allowed_tools),
        {'Edit', 'Write'} <= set(tools.disallowed_tools),
    ) == (
        True,
        True,
    )


@pytest.mark.parametrize(
    'name', ['report-ready', 'report-not-ready', 'report-after-park', 'park', 'park-after-a-draft']
)
def test_every_command_report_and_park_give_is_one_their_tools_allow(
    book: Playbook, cases: dict[str, str], name: str
) -> None:
    """blog-post A3, A10 (R2): every command of report's and park's prompts is one their tools allow, and a file they
    write is under their `Edit` rules; park's deny list refuses a push to `<branch>:master` and a forced push."""
    tools = book.templates[kind_of(name)].tools
    assert tools is not None
    given = commands(cases[name])
    assert given
    for command in given:
        assert allows(tools, command), command
    for path in re.findall(r'local_state/\S+', cases[name]):
        assert any(fnmatchcase(path.rstrip('`.,:'), g) for g in rule_globs(tools.allowed_tools, 'Edit')), path
    if kind_of(name) == 'park':
        assert (refuses(tools, f'git push origin {BRANCH}:master'), refuses(tools, f'git push -f origin {BRANCH}')) == (
            True,
            True,
        )


# --- A4: every case ---


def test_every_template_has_a_case(book: Playbook, cases: dict[str, str]) -> None:
    """blog-post A4: every template of blog-post has a case in `blog_post_cases` (playbooks A4 counts the built-in
    playbooks' templates)."""
    assert {kind_of(name) for name in cases} == set(book.templates)


MARKS_READY = ('report-ready', 'report-after-park', 'report-after-a-draft-that-parked')  # `ready` true, checks passed


def test_no_case_names_glab_or_a_linear_issue_and_the_draft_is_githubs(cases: dict[str, str]) -> None:
    """blog-post A4 (R4, D1, D9, playbooks D34)."""
    for name, prompt in cases.items():
        assert not re.search(r'\bglab\b', prompt), name
        for word in ('--ready', 'isDraft', 'Draft: '):
            assert word not in prompt, (name, word)
        creates = re.findall(r'gh pr create [^`\n]*', prompt)  # a command, not its bare name
        assert (bool(creates), all('--draft' in c.split() for c in creates)) == (
            kind_of(name) in ('draft', 'park'),
            True,
        ), name
        readies = {r.strip() for r in re.findall(r'gh pr ready[^`\n]*', prompt)} - {UNDO}
        assert readies == ({READY} if name in MARKS_READY else set()), name
        if kind_of(name) in ('draft', 'fix'):
            assert f'`{UNDO}`' in steps_of(prompt)[1], name
        assert not LINEAR_ID.search(prompt), name


def test_no_case_restates_the_workspace_file(cases: dict[str, str]) -> None:
    """blog-post A4 (playbooks D47, A4's list, and conf/workspace.md's host rule)."""
    for name, prompt in cases.items():
        for restated in (*RESTATED, *CONF_RESTATED):
            assert restated not in prompt, (name, restated)


def test_every_case_of_several_steps_says_to_work_to_the_last(book: Playbook, cases: dict[str, str]) -> None:
    """blog-post A4 (playbooks D6)."""
    several = {name: prompt for name, prompt in cases.items() if 2 in steps_of(prompt)}
    assert {kind_of(name) for name in several} == set(book.templates)
    for name, prompt in several.items():
        assert "don't end your turn before" in prompt, name


def test_every_case_renders_the_same_with_inputs(books: dict[str, Playbook]) -> None:
    """blog-post A4 (inputs A3, R10): `Story.render` checks each spec's inputs."""
    assert blog_post_cases(books, attached=True) == blog_post_cases(books)


# --- A5 to A8: research, draft, review and fix ---


@pytest.mark.parametrize(
    ('name', 'prompt'), [('research-named', NAMED), ('research-scheduled', 'Write the next post.')]
)
def test_research_renders_the_pick_the_verdicts_and_the_states(cases: dict[str, str], name: str, prompt: str) -> None:
    """blog-post A5 (R4, D3 to D5)."""
    text = cases[name]
    assert prompt in text
    for fact in (
        '`idea: <slug>`',
        '"Recommended order"',
        '`_blog/evidence/`',
        'gh pr list --state open --json headRefName,title,body,files,createdAt',
        '`factory/`',
        '`ready`',
        '`go`',
        '`park`',
        '`none`',
        '`holds`',
        '`changed`',
        '`not_found`',
        '`unchecked`',
    ):
        assert fact in text, fact


@pytest.mark.parametrize('name', ['research-named', 'research-scheduled'])
def test_research_counts_a_dated_number_at_its_source_and_at_the_head(
    book: Playbook, cases: dict[str, str], name: str
) -> None:
    """blog-post A3, A5 (R4, D5)."""
    tools = book.templates['research'].tools
    paragraph = next(p for p in cases[name].split('\n\n') if 'Bash runs only' in p)
    assert ('`wc`' in paragraph, allows(tools, 'wc -m CLAUDE.md')) == (True, True), name
    fifth = steps_of(cases[name])[5]
    dated = fifth[fifth.index('measured at a named commit') : fifth.index('a row whose Where is `host`')]
    assert -1 < dated.find('show <commit>:<path> | wc -m') < dated.find('`HEAD`'), name
    for word in (
        "its state is that source's",
        '`holds` when the cited commit',
        'log -1 --format=%h',
        '`found`',
        '`fact`',
        'and the command as `source`',
        '`day`',
        'When it gives the same value, add nothing',
        "can't count at the head",
        'follows the row as written',
    ):
        assert word in dated, (name, word)
    context = repos.REPO_CONTEXT['resume-template'][0]
    filled = {'<commit>': '4ea243c', '<path>': 'CLAUDE.md', '<repo>': context}
    counts = [c for c in re.findall(r'`([^`]+)`', dated) if '| wc' in c or '--format=%h' in c]
    assert any('| wc -m' in c for c in counts), name
    for command in counts:
        for placeholder, value in filled.items():
            command = command.replace(placeholder, value)
        for part in command.split(' | '):
            assert allows(tools, part), (name, part)


def rows(prompt: str) -> list[tuple[int, str]]:
    """The evidence file's rows a prompt lists, each with research's state."""
    return [(int(n), state) for n, state in re.findall(r'^- row (\d+): `(\w+)`', prompt, re.M)]


RESEARCHED = [(row['row'], row['state']) for row in post_sample('research')['facts']]


def test_draft_renders_research_the_branch_the_post_and_the_pull_request(cases: dict[str, str]) -> None:
    """blog-post A6 (R4, D6, D9, D13, D15)."""
    prompt = cases['draft']
    research = post_sample('research')
    assert rows(prompt) == RESEARCHED
    for fact in (
        research['slug'],
        research['evidence'],
        '`park`',
        f'git checkout -b {BRANCH}',
        f'origin/{BRANCH}',
        f'gh pr list --head {BRANCH}',
        f'_posts/<day>-{research["slug"]}.md',
        f'factory_task: {SHORT}',
        'bundle exec jekyll build',
        'ruby _blog/tools/check_posts.rb',
        f"gh pr create --head {BRANCH} --base master --draft --title '",
        '--body-file local_state/factory-pr.md',
        f'`{EDIT}`',
    ):
        assert fact in prompt, fact
    assert '--label' not in prompt
    first = steps_of(prompt)[1]
    assert -1 < first.find(f'gh pr list --head {BRANCH}') < first.index(f'`{UNDO}`')


def test_draft_states_a_dated_number_at_the_head(cases: dict[str, str]) -> None:
    """blog-post A6 (R4, D5)."""
    third = steps_of(cases['draft'])[3]
    first = third[third.index('State a fact only') : third.index('A check the evidence file')]
    for word in (
        'at the head',
        'commit and day',
        "research's fact",
        'where the story needs it',
        'before and after',
        'its own commit and date',
    ):
        assert word in first, word


def test_draft_checks_its_facts_after_the_comparison(cases: dict[str, str]) -> None:
    """blog-post A6 (R4, D5): step 5's fact check comes after the comparison and checks the post, its FAQ included,
    against the fact sheet and the evidence file's "Don't claim"."""
    fifth = steps_of(cases['draft'])[5]
    assert -1 < fifth.find('**The comparison.**') < fifth.find('**The fact check.**')
    check = fifth.split('**The fact check.**', 1)[1]
    for word in ('fact sheet', "the evidence file as research's check left it", "Don't claim", 'FAQ'):
        assert word in check, word


def test_drafts_content_check_names_the_reader_rules_and_a_line_that_defers(cases: dict[str, str]) -> None:
    """blog-post A6 (R4, D7)."""
    fifth = steps_of(cases['draft'])[5]
    check = fifth[fifth.index('**The content check.**') : fifth.index('**The voice pass.**')]
    for word in (
        READER,
        'basis',
        'adds up',
        'two names',
        '"Sensitive" or "Don\'t claim"',
        'ask Christian before',
        'prohibition',
        'hints at more',
    ):
        assert word in check, word


@pytest.mark.parametrize('name', ['draft', 'fix-review', 'fix-no-review', 'fix-after-a-reply'])
def test_the_step_that_pushes_records_the_checks_before_the_push(cases: dict[str, str], name: str) -> None:
    """blog-post A6, A8 (R4, D1, D9): draft's and fix's step that pushes, its `checks`, and fix's draft command and its
    title and description command before it."""
    steps = steps_of(cases[name])
    push = [n for n, text in steps.items() if f'origin {BRANCH}`' in text and 'git push' in text]
    checks = [n for n, text in steps.items() if '`checks`' in text and 'ruby _blog/tools/check_posts.rb' in text]
    assert (len(push), len(checks)) == (1, 1), name
    assert checks[0] <= push[0]
    if checks[0] == push[0]:
        assert steps[push[0]].index('`checks`') < steps[push[0]].index('git push')
    if name.startswith('fix'):
        for command in (f'`{UNDO}`', f'`{EDIT}`'):
            found = [n for n, text in steps.items() if command in text]
            assert found, (name, command)
            assert found[0] < push[0], (name, command)
    assert '--watch' not in cases[name]


def base_of(prompt: str) -> str | None:
    found = re.search(r'git diff ([0-9a-f]{40}) HEAD', prompt)
    return found.group(1) if found else None


def test_review_renders_the_evidence_and_researchs_check(cases: dict[str, str]) -> None:
    """blog-post A7 (R4, D7): the evidence file's path and each of research's rows with its state."""
    for name in ('review-round-1', 'review-after-a-fix'):
        assert post_sample('research')['evidence'] in cases[name], name
        assert rows(cases[name]) == RESEARCHED, name


REVIEWS = ('review-round-1', 'review-after-a-fix')  # a review's case in a first round and in a later one (D8)


def kinds_of(prompt: str) -> dict[str, str]:
    """review's kinds, each bullet of its step 5, flattened."""
    parts = re.split(r'- `(\w+)`: ', steps_of(prompt)[5])
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def test_reviews_fact_kind_covers_a_false_implication(cases: dict[str, str]) -> None:
    """blog-post A7 (R4, D7): the `fact` kind holds a sentence that implies what the evidence doesn't hold (a contrast,
    a comparison, an "unlike"), and `wording` has nothing false implied."""
    for name in REVIEWS:
        kinds = kinds_of(cases[name])
        for word in ('implies', 'contrast', 'comparison', '"unlike"'):
            assert word in kinds['fact'], (name, word)
        assert 'implied' in kinds['wording'], name


def test_reviews_kinds_hold_the_reader_rules_and_a_line_that_defers(cases: dict[str, str]) -> None:
    """blog-post A7 (R4, D7)."""
    for name in REVIEWS:
        kinds = kinds_of(cases[name])
        assert list(kinds) == list(POST_KINDS), name
        for word in (READER, 'basis', "doesn't add up", 'one name', 'wrong sentence'):
            assert word in kinds['rule'], (name, word)
        for word in (READER, 'implied'):
            assert word in kinds['wording'], (name, word)
        for word in ('ask Christian before', 'prohibition', 'no more than the wording', 'hints at more'):
            assert word in kinds['sensitive'], (name, word)


def test_the_cold_read_sorts_a_point_that_breaks_a_reader_rule_as_rule(cases: dict[str, str]) -> None:
    """blog-post A7 (R4, D7, D8)."""
    first, later = (steps_of(cases[name])[4] for name in REVIEWS)
    assert (READER in first, '`rule`' in first, READER in later) == (True, True, False)


def test_the_cold_read_and_the_base(book: Playbook) -> None:
    """blog-post A7 (D8): the cold read only without an earlier finished review; no base in a first round, after a
    sorted round its review's `head`, and after a review no fix sorted (a fix at its limit, a failed fix) still the
    last sorted round's `head`, or none when no round was sorted."""
    s = drafted(book)
    s.add('review', 'failed', failure_reason='timeout', reported=False)
    first = s.render('review')
    assert ('`cold_read` true' in first, base_of(first)) == (True, None)
    r1 = s.add('review', result=post_review('1' * 40))
    unsorted = s.render('review')
    assert ('`cold_read` false' in unsorted, base_of(unsorted)) == (True, None)
    s.add('fix', result=post_fix(str(r1.id), [post_disposition('fix')]))
    assert base_of(s.render('review')) == '1' * 40
    r2 = s.add('review', result=post_review('2' * 40))
    assert base_of(s.render('review')) == '1' * 40  # at fix's limit
    s.add('fix', 'failed', failure_reason='max_turns', reported=False)
    assert base_of(s.render('review')) == '1' * 40
    s.add('fix', result=post_fix(str(r2.id), [post_disposition('fix')]))
    later = s.render('review')
    assert ('`cold_read` false' in later, base_of(later)) == (True, '2' * 40)


def test_not_findings_come_from_the_finished_fixes_reject_and_leave_entries(book: Playbook) -> None:
    """blog-post A7 (R4, D7)."""
    s = drafted(book)
    r1 = s.add('review', result=post_review('1' * 40))
    sorts = [
        post_disposition('fix', finding='the fixed one'),
        post_disposition('reject', finding='the rejected one', evidence='row 3 holds it'),
        post_disposition('leave', finding='the left one'),
    ]
    s.add('fix', result=post_fix(str(r1.id), sorts))
    s.add('fix', 'failed', failure_reason='timeout', reported=False)
    not_findings = s.render('review').split('## Not findings', 1)[1]
    assert [fact in not_findings for fact in ('the rejected one', 'row 3 holds it', 'the left one')] == [True] * 3
    assert 'the fixed one' not in not_findings


def fix_review(s: Story) -> str | None:
    found = re.search(r'Set `review` to `([0-9a-f-]{36})`', s.render('fix'))
    return found.group(1) if found else None


def test_a_fixs_review(book: Playbook) -> None:
    """blog-post A8 (D17): the newest finished review with a finding after the newest finished draft or fix: none
    after the draft, after a fix and after a clean review; the open one after a failed fix, and after a review left at
    fix's limit when a reply starts the fix."""
    s = drafted(book)
    assert fix_review(s) is None
    r1 = s.add('review', result=post_review('1' * 40))
    assert fix_review(s) == str(r1.id)
    s.add('fix', 'failed', failure_reason='timeout', reported=False)
    assert fix_review(s) == str(r1.id)
    s.add('fix', result=post_fix(str(r1.id), [post_disposition('fix')]))
    assert fix_review(s) is None
    s.add('review', result=post_review('2' * 40, []))
    assert fix_review(s) is None
    r3 = s.add('review', result=post_review('3' * 40))
    s.add('report', result={'posted': True, 'ready': False, 'labeled': False, 'note': 'Stopped at a limit.'})
    s.say('reply', 'Go on.')
    assert fix_review(s) == str(r3.id)
    s.add('draft')  # a finished draft after it: the review is older than the newest draft
    assert fix_review(s) is None


def test_fix_names_its_findings_its_sorts_and_its_outcomes_in_order(book: Playbook, cases: dict[str, str]) -> None:
    """blog-post A8 (R3, R4, D7): with a review, its findings and the three sorts as bullets in the schema's order;
    without one, no findings and the outcome of a fix without a review; the outcomes in the schema's order."""
    schema = book.templates['fix'].schema
    assert schema is not None
    sorts = schema['properties']['dispositions']['items']['properties']['disposition']['enum']
    outcomes = schema['properties']['outcome']['enum']
    finding = post_sample('review')['findings'][0]['summary']
    assert re.findall(r'\n- `(\w+)`: ', cases['fix-review']) == sorts
    assert (finding in cases['fix-review'], finding in cases['fix-no-review']) == (True, False)
    assert re.findall(r'\n- `(\w+)`: ', cases['fix-no-review']) == []
    for name in ('fix-review', 'fix-no-review', 'fix-after-a-reply'):
        step = next(text for text in steps_of(cases[name]).values() if '`prose_only`' in text)
        places = [step.index(f'`{outcome}`') for outcome in outcomes]
        assert places == sorted(places), name
        assert 'without a review' in step, name


FIXES = ('fix-review', 'fix-no-review', 'fix-after-a-reply')
FIRST_AND_LATER = ('fix-review', 'fix-after-a-reply')  # a fix's case in a first round and in a later one (D8)


def findings_of(prompt: str) -> str:
    """fix's section "The review's findings", up to the next heading, unflattened."""
    return prompt.split("## The review's findings", 1)[1].split('\n## ', 1)[0]


def sorts_of(prompt: str) -> dict[str, str]:
    """fix's sorts, each bullet's text flattened."""
    parts = re.split(r'\n- `(\w+)`: ', findings_of(prompt))
    return {name: flat(text.split('\n\n', 1)[0]) for name, text in zip(parts[1::2], parts[2::2], strict=True)}


def test_fix_changes_only_the_sentences_a_finding_quotes(cases: dict[str, str]) -> None:
    """blog-post A8 (R4, D7): step 1 limits a finding's change to the sentences it quotes, with no renamed heading,
    moved paragraph or rewritten passage unless a `rule` finding is about the structure."""
    for name in FIXES:
        first = steps_of(cases[name])[1]
        for word in ('quotes', 'heading', 'paragraph', 'passage', '`rule`'):
            assert word in first, (name, word)


def test_fix_takes_no_source_wording_as_evidence_and_cuts_past_a_line_that_defers(cases: dict[str, str]) -> None:
    """blog-post A8 (R4, D7): in a fix with a review, in either round, and not in one without a review."""
    words = (
        'a fact-sheet row or a source note',
        '`reject` or `leave`',
        READER,
        '"Sensitive" or "Don\'t claim"',
        'ask Christian before',
        'by cutting, in every round',
        'hints at more',
    )
    for name in FIRST_AND_LATER:
        findings = flat(findings_of(cases[name]))
        for word in words:
            assert word in findings, (name, word)
    alone = flat(cases['fix-no-review'])
    assert not [word for word in words if word in alone]


LATER = ('no new number', "in that row's terms", "what the source's words mean", 'by cutting the sentence')


def later_round(prompt: str) -> list[bool]:
    """Whether a fix's render holds each phrase of the later-round rule, `LATER` (blog-post D7)."""
    text = flat(prompt)
    return [phrase in text for phrase in LATER]


def test_the_later_round_rule_renders_only_in_a_later_round(cases: dict[str, str]) -> None:
    """blog-post A8 (D7, D8): the later-round rule for the fixes of a review's findings, only when a finished fix names
    a finished review: in `fix-after-a-reply`, not in a first round's fix or in one without a review."""
    for name in FIXES:
        assert later_round(cases[name]) == [name == 'fix-after-a-reply'] * len(LATER), name
    later = flat(findings_of(cases['fix-after-a-reply']))
    rule = later[later.index('This is a later round') :]
    assert READER in rule
    places = [rule.find(p) for p in ("what the source's words mean", 'by cutting the sentence', 'add no new claim')]
    assert -1 < places[0] < places[1] < places[2], places


def test_the_later_round_rule_needs_a_finished_review_that_a_finished_fix_names(book: Playbook) -> None:
    """blog-post A8 (D7, D8, D16)."""
    s = drafted(book)
    s.add('fix', result=post_fix('', []))  # the MR guard's fix, without a review (D16)
    r1 = s.add('review', result=post_review('1' * 40))
    assert later_round(s.render('fix')) == [False] * len(LATER)
    s.add('fix', result=post_fix(str(r1.id), [post_disposition('fix')]))
    s.add('review', result=post_review('2' * 40))
    assert later_round(s.render('fix')) == [True] * len(LATER)
    s = drafted(book)
    failed = s.add('review', 'failed', failure_reason='timeout', reported=False)
    s.add('fix', result=post_fix(str(failed.id), [post_disposition('fix')]))  # it names a review that isn't finished
    s.add('review', result=post_review('3' * 40))
    assert (later_round(s.render('fix')), base_of(s.render('review'))) == ([False] * len(LATER), None)


def test_fix_checks_its_own_diff_before_the_commit(cases: dict[str, str]) -> None:
    """blog-post A8 (R4, D7): step 3 reads `git diff HEAD` before the round's commit, against the fact sheet and the
    evidence file's "Don't claim"."""
    for name in FIXES:
        third = steps_of(cases[name])[3]
        check = third[: third.index('One commit for the round')]
        for word in ('git diff HEAD', 'fact sheet', "Don't claim"):
            assert word in check, (name, word)


def test_fixed_means_the_page_gains_or_changes_a_claim(cases: dict[str, str]) -> None:
    """blog-post A8 (R4, D7): `fixed` names the page, its body and the front matter's title, description, summary and
    FAQ, and no kind of finding; `prose_only` takes a fact-sheet row added or corrected for a claim the page already
    shows."""
    for name in FIXES:
        step = next(text for text in steps_of(cases[name]).values() if '`prose_only`' in text)
        fixed = step[step.index('`fixed`') : step.index('`prose_only`')]
        prose_only = step[step.index('`prose_only`') : step.index('`nothing_to_fix`')]
        page = ('page', 'title', 'description', 'summary', 'FAQ')
        for word in ('number', 'claim', 'other than by cutting or hedging', *page):
            assert word in fixed, (name, word)
        assert ('`fact`' in fixed, '`sensitive`' in fixed) == (False, False), name
        assert ('fact sheet' in prose_only, 'already shows' in prose_only) == (True, True), name


def test_every_wording_finding_is_left(cases: dict[str, str]) -> None:
    """blog-post A8 (R4, D7): `leave` takes every `wording` finding, and `fix` names none."""
    for name in FIRST_AND_LATER:
        sorts = sorts_of(cases[name])
        assert ('`wording`' in sorts['fix'], '`wording`' in sorts['leave']) == (False, True), name


def test_a_left_findings_sentence_stays_as_it_is(cases: dict[str, str]) -> None:
    """blog-post A8 (R4, D7)."""
    for name in FIRST_AND_LATER:
        leave = sorts_of(cases[name])['leave']
        for word in (
            'the sentence it quotes as it is',
            "a `fix` finding's change forces",
            'the same sentence, or one that refers to the changed one',
            'that finding in `evidence`',
        ):
            assert word in leave, (name, word)


def test_fixs_self_check_keeps_a_left_findings_sentence(cases: dict[str, str]) -> None:
    """blog-post A8 (R4, D7)."""
    for name in FIXES:
        third = steps_of(cases[name])[3]
        check = third[third.index('git diff HEAD') : third.index('One commit for the round')]
        held = name in FIRST_AND_LATER
        assert ('`leave`' in check, "a `fix` finding's" in check, 'undo' in check) == (held, held, held), name
        assert ('`leave`' in third) == held, name


def test_a_reply_that_only_asks_to_go_on_asks_for_no_change(cases: dict[str, str]) -> None:
    """blog-post A8 (D7, D17): the line on a reply that only asks the task to go on stands after the sorts' bullets,
    not in one of them."""
    for name in FIRST_AND_LATER:
        findings = findings_of(cases[name])
        assert findings.index('\n- `leave`: ') < findings.index('asks for no change'), name
        assert not any('asks for no change' in text for text in sorts_of(cases[name]).values()), name


# --- A9: report ---


def switched_on(tmp_path: Path) -> Playbook:
    """blog-post A9 (D10): the playbook copied to a temporary directory with the switch on."""
    folder = tmp_path / 'blog-post'
    shutil.copytree(PLAYBOOKS / 'blog-post', folder)
    report = folder / 'report.md'
    text = report.read_text()
    assert text.count(SWITCH) == 1
    report.write_text(text.replace(SWITCH, SWITCH.replace('false', 'true')))
    return load_playbook(folder)


def reviewed(book: Playbook, *, checks: list[dict[str, Any]] | None = None) -> Story:
    """A task whose loop stopped: a draft, a review, a fix that pushed, a clean review."""
    s = drafted(book)
    r1 = s.add('review', result=post_review('1' * 40), cost_usd=1.5)
    fix = post_fix(str(r1.id), [post_disposition('fix')])
    s.add('fix', result=fix | ({'checks': checks} if checks is not None else {}), cost_usd=2.0)
    s.add('review', result=post_review('2' * 40, []), cost_usd=0.5)
    return s


def test_the_report_names_the_task_the_rounds_and_the_costs(cases: dict[str, str]) -> None:
    """blog-post A9 (R4, D13, D17): the task's 8 hex digits for `srt reply`, the post, research's verdict, each round's
    counts of the four kinds and its fix's sorts, each job's cost and their sum, and draft's `linkedin`."""
    prompt = cases['report-ready']
    note = prompt.split("## The factory's report", 1)[1]
    draft = post_sample('draft')
    for fact in (f'srt reply {SHORT}', draft['post'], 'verdict `go`', draft['linkedin'], '$9.20', '$0.80', '$4.00'):
        assert fact in note, fact
    assert re.findall(r'^### Round (\d+)', note, re.M) == ['1', '2']
    for kind in POST_KINDS:
        assert re.search(rf'\d+ {kind}\b', note), kind
    assert [title in note for title in ('Fixed:', 'Rejected:', 'Left:')] == [True] * 3


def test_a_ready_report_marks_it_ready_once(book: Playbook, tmp_path: Path) -> None:
    """blog-post A9 (D9, D10): with `ready` true and passing checks, `gh pr ready <branch>` once, and, with the switch
    off, no `auto-publish`; with the switch on, the label command once, before it, both allowed by report's tools."""
    s = reviewed(book)
    prompt = s.render('report', params={'ready': True})
    assert (commands(prompt).count(READY), 'auto-publish' in prompt) == (1, False)
    on_book = switched_on(tmp_path)
    s = reviewed(on_book)
    on = commands(s.render('report', params={'ready': True}))
    assert (on.count(LABEL), on.count(READY)) == (1, 1)
    assert on.index(LABEL) < on.index(READY)
    for command in on:
        assert allows(on_book.templates['report'].tools, command), command


@pytest.mark.parametrize('switch', [False, True])
@pytest.mark.parametrize('stop', ['ready false', 'a failing check', 'no check'])
def test_a_report_that_isnt_ready_keeps_the_draft(book: Playbook, tmp_path: Path, switch: bool, stop: str) -> None:
    """blog-post A9 (D9, D15): with `ready` false, or a failing final check of the newest fix, or none, neither the
    label nor `gh pr ready <branch>`, but `gh pr ready <branch> --undo`; with `ready` false, `params.reason`."""
    playbook = switched_on(tmp_path) if switch else book
    checks = {'a failing check': [{'command': 'ruby _blog/tools/check_posts.rb', 'exit_code': 1}], 'no check': []}
    s = reviewed(playbook, checks=checks.get(stop))
    params = {'ready': False, 'reason': 'the review job failed (timeout)'} if stop == 'ready false' else {'ready': True}
    prompt = s.render('report', params=params)
    given = commands(prompt)
    assert (given.count(UNDO), READY in given, LABEL in given) == (1, False, False)
    assert ('the review job failed (timeout)' in prompt) == (stop == 'ready false')


def test_a_report_after_park(cases: dict[str, str]) -> None:
    """blog-post A9 (D11, D15): the parked idea and the reason, research's or a parking draft's, no rounds, and
    `gh pr ready <branch>` with `ready` true."""
    research = post_sample('research')
    for name, reason in (
        ('report-after-park', 'A post on the site answers its question.'),
        ('report-after-a-draft-that-parked', 'Row 1 is not_found.'),
    ):
        prompt = cases[name]
        assert (research['idea'] in prompt, reason in prompt, '### Round' in prompt) == (True, True, False), name
        assert commands(prompt).count(READY) == 1, name
    assert research['reason'] not in cases['report-after-a-draft-that-parked']


# --- A10: park ---


def test_park_renders_the_idea_the_reason_its_branch_and_its_title(cases: dict[str, str]) -> None:
    """blog-post A10 (R4, D11, D15): research's idea and reason, or the reason of a draft that parked; its branch and
    one `gh pr create` with `--draft` and no `Draft: ` title."""
    research = post_sample('research')
    for name, reason in (('park', 'A post on the site answers its question.'), ('park-after-a-draft', 'Row 1')):
        prompt = cases[name]
        given = commands(prompt)
        assert (research['idea'] in prompt, reason in prompt) == (True, True), name
        assert (f'git checkout -b {BRANCH}' in given, f'git push origin {BRANCH}' in given) == (True, True), name
        creates = [c for c in given if c.startswith('gh pr create')]
        assert [('--draft' in c.split(), 'Draft: ' in c) for c in creates] == [(True, False)], name
    assert research['reason'] not in cases['park-after-a-draft']


# --- A11: the prose ---

CAPS = 'Before every `start_job`'  # blog-post R5: the caps, outside the numbered rules
ORDER = ('reply', 'failed job', 'report', 'MR guard', 'research', 'draft', 'review', 'fix', 'park')  # R5


def test_the_prose(book: Playbook) -> None:
    """blog-post A11 (R5, D4, D7, D15): the numbered rules from 1 without a gap, in R5's order, every "rule <n>" one of
    them; the caps outside them, with no number; no `ask_user`; each verdict of research and each outcome of fix
    named; the closing summary's `task.cost_usd`; rule 7's report on the counts of `fact`, `sensitive` and `rule`."""
    prose = book.prose
    titles = re.findall(r'^## (\d+)\. (.*)$', prose, re.M)
    assert [int(n) for n, _ in titles] == list(range(1, len(titles) + 1))
    assert {int(n) for n in re.findall(r'\brules? (\d+)', prose)} <= {int(n) for n, _ in titles}
    firsts = [next(int(n) for n, title in titles if word in title.lower().replace('mr', 'MR')) for word in ORDER]
    assert (firsts == sorted(firsts), len(set(firsts))) == (True, len(ORDER))
    caps = section(prose, CAPS)
    assert not re.search(r'\d', caps)
    assert ('`task.left`' in caps, '`playbook.limits`' in caps) == (True, True)
    assert 'ask_user' not in prose
    schemas = {name: book.templates[name].schema['properties'] for name in ('research', 'fix')}  # type: ignore[index]
    after_research = section(prose, 'After research')
    for verdict in schemas['research']['verdict']['enum']:
        assert f'`{verdict}`' in after_research, verdict
    after_fix = section(prose, 'The review loop: after a fix')
    for outcome in schemas['fix']['outcome']['enum']:
        assert f'`{outcome}`' in after_fix, outcome
    assert '`task.cost_usd`' in section(prose, 'After a report')
    ready = section(prose, 'The review loop: after a review').split('`start_job report`', 1)[0]  # rule 7's report
    assert '`counts`' in ready
    places = [ready.find(f'`{kind}`') for kind in ('fact', 'sensitive', 'rule')]
    assert (min(places) > -1, places == sorted(places)) == (True, True)
