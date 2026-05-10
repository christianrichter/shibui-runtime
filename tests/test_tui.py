"""Tests for the tui/ subpackage.

Covers:
- Pure helpers in tui.format (age_str, stage_display)
- Pure helper in tui.commands (parse_repo_flag)
- Command router tui.commands.dispatch (routing branches + state transitions)
- Stage-advance state machine tui.commands.advance_selected_task (edge cases + happy path)
- External-task stub creation branch in tui.messages.on_progress

Widget rendering (app.py display methods), Textual-glue (widgets.py),
and trivial buffer-append handlers (on_thinking_msg, on_text_msg) are
intentionally not covered — see plans/fluffy-prancing-ember.md.
"""

from __future__ import annotations

from datetime import UTC
from datetime import datetime
from datetime import timedelta
from unittest.mock import AsyncMock
from unittest.mock import MagicMock

from shibui_runtime.client.pipeline_task import PipelineTask
from shibui_runtime.client.tui import commands
from shibui_runtime.client.tui import messages
from shibui_runtime.client.tui.format import age_str
from shibui_runtime.client.tui.format import format_stage_result
from shibui_runtime.client.tui.format import stage_display
from shibui_runtime.common.envelope import TaskEnvelope
from shibui_runtime.common.progress import ProgressEvent

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


class FakeStore:
    """Mock TaskStore — records calls but does nothing."""

    def __init__(self):
        self.calls: list[tuple[str, tuple]] = []

    async def create_task(self, envelope, status='pending'):
        self.calls.append(('create_task', (envelope.correlation_id,)))

    async def update_stage_started(self, cid, stage, iteration):
        self.calls.append(('update_stage_started', (cid, stage, iteration)))

    async def update_stage_completed(self, cid, envelope):
        self.calls.append(('update_stage_completed', (cid,)))

    async def update_completed(self, cid, envelope):
        self.calls.append(('update_completed', (cid,)))

    async def update_failed(self, cid, envelope, error=None):
        self.calls.append(('update_failed', (cid, error)))

    async def update_response(self, cid, envelope, chat_entry):
        self.calls.append(('update_response', (cid,)))

    async def update_reply_sent(self, cid, envelope, chat_entry):
        self.calls.append(('update_reply_sent', (cid,)))

    async def delete_task(self, cid):
        self.calls.append(('delete_task', (cid,)))

    async def prune_tasks(self, older_than_days):
        self.calls.append(('prune_tasks', (older_than_days,)))
        return []


# ---------------------------------------------------------------------------
# Tier 1 — pure functions
# ---------------------------------------------------------------------------

# --- format.age_str ---


def test_age_str_just_now():
    """An ISO timestamp created moments ago renders as 'just now'."""
    ts = datetime.now(UTC).isoformat()
    assert age_str(ts) == 'just now'


def test_age_str_hours():
    """Same-day timestamps render as 'Nh ago'."""
    ts = (datetime.now(UTC) - timedelta(hours=3)).isoformat()
    assert age_str(ts) == '3h ago'


def test_age_str_days():
    """Multi-day timestamps render as 'Nd ago'."""
    ts = (datetime.now(UTC) - timedelta(days=5)).isoformat()
    assert age_str(ts) == '5d ago'


def test_age_str_none_or_malformed():
    """None and unparseable strings return 'unknown'."""
    assert age_str(None) == 'unknown'
    assert age_str('not-a-date') == 'unknown'


# --- format.stage_display ---


def test_stage_display_known_workflow():
    """Known workflow brackets the current stage between the siblings."""
    assert stage_display('plan-implement-review', 'implement') == 'plan > \\[implement] > review'


def test_stage_display_unknown_workflow():
    """Unknown workflow falls back to the raw current stage."""
    assert stage_display('nonexistent', 'plan') == 'plan'


# --- format.format_stage_result ---


class _LogStub:
    """Duck-typed RichLog: collects whatever was passed to .write()."""

    def __init__(self) -> None:
        self.lines: list = []

    def write(self, msg) -> None:
        self.lines.append(msg)


def _rendered(log: _LogStub) -> str:
    """Join every written item to one string for substring assertions.

    Rich Markdown objects don't stringify to their source, so reach into
    `.markup` when present. Text objects stringify cleanly already.
    """
    parts = []
    for line in log.lines:
        markup = getattr(line, 'markup', None)
        parts.append(str(markup) if markup is not None else str(line))
    return '\n'.join(parts)


def test_format_stage_result_error_only():
    """Error with no success fields renders only the error line."""
    log = _LogStub()
    format_stage_result(log, {'error': 'report_result tool not called'})
    text = _rendered(log)
    assert 'report_result tool not called' in text
    assert 'Verdict' not in text


def test_format_stage_result_error_renders_raw_output_preview():
    """When raw_output is present alongside an error, show a truncated preview."""
    log = _LogStub()
    format_stage_result(
        log,
        {
            'error': 'report_result tool not called',
            'raw_output': 'Verdict: approved\nIssues: []\nSummary: all good',
        },
    )
    text = _rendered(log)
    assert 'Error: report_result tool not called' in text
    assert 'Claude output:' in text
    assert 'Verdict: approved' in text  # inside the raw_output preview


def test_format_stage_result_error_shadows_success_fields():
    """Contradictory state: error wins, verdict/summary/issues are skipped.

    Prevents the 'Verdict: approved AND Error: tool not called' regression.
    """
    log = _LogStub()
    format_stage_result(
        log,
        {
            'error': 'report_result tool not called',
            'verdict': 'complete',
            'summary': 'should not appear',
            'issues': ['should not appear either'],
        },
    )
    text = _rendered(log)
    assert 'Error: report_result tool not called' in text
    assert 'Verdict' not in text
    assert 'should not appear' not in text


def test_format_stage_result_success_path_unchanged():
    """Success-field rendering works as before when no error is present."""
    log = _LogStub()
    format_stage_result(
        log,
        {
            'verdict': 'complete',
            'summary': 'All tests pass.',
            'issues': ['minor nit'],
        },
    )
    text = _rendered(log)
    assert 'Verdict: complete' in text
    assert 'All tests pass' in text
    assert 'minor nit' in text


def test_format_stage_result_pr_fields():
    """Implement-stage success fields render PR URL / branch / PR number."""
    log = _LogStub()
    format_stage_result(
        log,
        {
            'pr_url': 'https://example.com/pr/42',
            'branch': 'agent/task-xyz',
            'pr_number': 42,
        },
    )
    text = _rendered(log)
    assert 'https://example.com/pr/42' in text
    assert 'agent/task-xyz' in text
    assert '42' in text


# --- commands.parse_repo_flag ---


def test_parse_repo_flag_hash_at_start():
    """`#repo message` form assigns repo and strips the prefix."""
    prompt, repo = commands.parse_repo_flag('#shibuihq add health check')
    assert repo == 'shibuihq'
    assert prompt == 'add health check'


def test_parse_repo_flag_hash_in_middle():
    """`#repo` anywhere in the line is extracted."""
    prompt, repo = commands.parse_repo_flag('/workflow plan #shibuihq add health check')
    assert repo == 'shibuihq'
    assert prompt == '/workflow plan add health check'


def test_parse_repo_flag_hash_at_end():
    """`#repo` at the end of the line is extracted."""
    prompt, repo = commands.parse_repo_flag('fix the bug #runtime')
    assert repo == 'runtime'
    assert prompt == 'fix the bug'


def test_parse_repo_flag_hash_not_in_repos():
    """`#unknown` is left in the prompt — only known repos are extracted."""
    prompt, repo = commands.parse_repo_flag('#nonexistent do something')
    assert repo is None
    assert '#nonexistent' in prompt


def test_parse_repo_flag_double_dash_repo_no_longer_parsed():
    """`--repo X` is no longer a TUI syntax — left untouched in the prompt."""
    prompt, repo = commands.parse_repo_flag('do something --repo shibuihq')
    assert repo is None
    assert '--repo shibuihq' in prompt


def test_parse_repo_flag_plain_text():
    """Plain text without markers returns the input unchanged and repo None."""
    prompt, repo = commands.parse_repo_flag('just a plain prompt')
    assert prompt == 'just a plain prompt'
    assert repo is None


def test_parse_repo_flag_hash_only():
    """A bare `#repo` with no message extracts the repo and leaves empty text."""
    prompt, repo = commands.parse_repo_flag('#shibuihq')
    assert repo == 'shibuihq'
    assert prompt == ''


# --- commands.parse_tag_flags ---


def test_parse_tag_flags_single():
    text, tags = commands.parse_tag_flags('+tweet post about top movers')
    assert text == 'post about top movers'
    assert tags == ['tweet']


def test_parse_tag_flags_multiple():
    text, tags = commands.parse_tag_flags('do something +urgent +backend')
    assert text == 'do something'
    assert tags == ['urgent', 'backend']


def test_parse_tag_flags_none():
    text, tags = commands.parse_tag_flags('no tags here')
    assert text == 'no tags here'
    assert tags == []


def test_parse_tag_flags_mixed_position():
    text, tags = commands.parse_tag_flags('+first middle +second end')
    assert text == 'middle end'
    assert tags == ['first', 'second']


# --- commands.resolve_workflow ---


def test_resolve_workflow_exact_match_wins():
    """An exact workflow name always resolves to itself."""
    match, candidates = commands.resolve_workflow('direct')
    assert match == 'direct'
    assert candidates == ['direct']


def test_resolve_workflow_unique_prefix():
    """A unique prefix resolves to the full name."""
    match, candidates = commands.resolve_workflow('brain')
    assert match == 'brainstorm-pipeline'
    assert candidates == ['brainstorm-pipeline']


def test_resolve_workflow_no_match():
    """An unknown prefix returns (None, []) for caller to surface 'available' list."""
    match, candidates = commands.resolve_workflow('nonexistent-xyz')
    assert match is None
    assert candidates == []


def test_resolve_workflow_ambiguous():
    """Prefixes matching 2+ keys return None + candidate list."""
    stub = {
        'direct': None,  # value unused by resolve_workflow
        'direct-alt': None,
        'other': None,
    }
    match, candidates = commands.resolve_workflow('direc', registry=stub)  # type: ignore[arg-type]
    assert match is None
    assert sorted(candidates) == ['direct', 'direct-alt']


def test_resolve_workflow_exact_beats_prefix_collision():
    """An exact match wins even when the same query is also a prefix of other names."""
    stub = {
        'plan': None,
        'plan-implement-review': None,
    }
    match, candidates = commands.resolve_workflow('plan', registry=stub)  # type: ignore[arg-type]
    assert match == 'plan'
    assert candidates == ['plan']


# ---------------------------------------------------------------------------
# Tier 2 — FakeApp stub for dispatch & advance tests
# ---------------------------------------------------------------------------


class FakeApp:
    """Minimal stub exposing the attrs tui.commands / tui.messages touch.

    This works because the free-function split means the module-level
    handlers take `app` as a parameter — we don't need a real PipelineTUI
    or a Textual widget tree.
    """

    def __init__(self):
        self.pipeline_tasks: dict[str, PipelineTask] = {}
        self.selected_task_id: str | None = None
        self.task_stream_buffers: dict[str, list] = {}
        self.exchange = AsyncMock()
        self.store = FakeStore()
        self.emitted: list = []

    def _emit_detail(self, msg):
        self.emitted.append(msg)

    def _refresh_task_table(self):
        pass

    def _refresh_stream_pane(self):
        pass

    def _show_task_detail(self, task_id):
        pass

    def _update_prompt_placeholder(self):
        pass

    def query_one(self, *args, **kwargs):
        return MagicMock()


def _emitted_text(app: FakeApp) -> str:
    """Join all emitted messages into one string for substring assertions."""
    return '\n'.join(str(m) for m in app.emitted)


def _make_task(
    task_id: str = 'task-abc-123',
    workflow: str = 'plan-implement-review',
    stage: str = 'plan',
    awaiting: bool = False,
) -> PipelineTask:
    envelope = TaskEnvelope(
        correlation_id=task_id,
        workflow=workflow,
        stage=stage,
        original_prompt='do something',
    )
    return PipelineTask(envelope=envelope, status='running', awaiting_input=awaiting)


# --- commands.dispatch — routing branches ---


async def test_dispatch_tasks_empty():
    """/tasks on an empty registry emits a 'No tasks' notice."""
    app = FakeApp()
    await commands.dispatch(app, '/tasks')
    assert 'No tasks' in _emitted_text(app)


async def test_dispatch_task_prefix_unique_match():
    """/task <prefix> with one match selects that task."""
    app = FakeApp()
    app.pipeline_tasks['task-alpha-111'] = _make_task('task-alpha-111')
    await commands.dispatch(app, '/task task-alp')
    assert app.selected_task_id == 'task-alpha-111'


async def test_dispatch_task_prefix_ambiguous():
    """/task <prefix> with multiple matches reports ambiguity and selects nothing."""
    app = FakeApp()
    app.pipeline_tasks['task-alpha-111'] = _make_task('task-alpha-111')
    app.pipeline_tasks['task-alpha-222'] = _make_task('task-alpha-222')
    await commands.dispatch(app, '/task task-alpha')
    assert 'Ambiguous' in _emitted_text(app)
    assert app.selected_task_id is None


async def test_dispatch_task_prefix_no_match():
    """/task <prefix> with zero matches emits 'No task matching'."""
    app = FakeApp()
    await commands.dispatch(app, '/task task-xyz')
    assert 'No task matching' in _emitted_text(app)


# --- commands.dispatch — /ask (post-mortem Q&A) ---


def _make_completed_task(
    task_id: str = 'task-done-111',
    session_id: str | None = 'sess-abc',
    repo: str | None = 'shibuihq',
    status: str = 'complete',
) -> PipelineTask:
    envelope = TaskEnvelope(
        correlation_id=task_id,
        workflow='plan-implement-review',
        stage='review',
        original_prompt='original task',
        repo=repo,
        session_id=session_id,
    )
    return PipelineTask(envelope=envelope, status=status)


async def test_dispatch_ask_selected_task_publishes_resume_envelope():
    """/ask <question> on a selected complete task publishes to task.ask with session_id carried over."""
    app = FakeApp()
    app.pipeline_tasks['task-done-111'] = _make_completed_task()
    app.selected_task_id = 'task-done-111'

    await commands.dispatch(app, '/ask why did you choose that approach')

    assert app.exchange.publish.await_count == 1
    routing_key = app.exchange.publish.call_args.kwargs['routing_key']
    assert routing_key == 'task.ask'
    # A new task was created alongside the target
    assert len(app.pipeline_tasks) == 2
    new_task = next(t for tid, t in app.pipeline_tasks.items() if tid != 'task-done-111')
    assert new_task.workflow == 'ask'
    assert new_task.current_stage == 'ask'
    assert new_task.envelope.session_id == 'sess-abc'
    assert new_task.envelope.repo == 'shibuihq'
    assert new_task.original_prompt == 'why did you choose that approach'


async def test_dispatch_ask_explicit_prefix_resolves_target():
    """/ask <prefix> <question> uses partial-prefix lookup independent of selection."""
    app = FakeApp()
    app.pipeline_tasks['task-done-111'] = _make_completed_task('task-done-111', session_id='sess-111')
    app.pipeline_tasks['task-other-222'] = _make_completed_task('task-other-222', session_id='sess-222')
    # No selection — prefix must resolve on its own
    app.selected_task_id = None

    await commands.dispatch(app, '/ask task-done what did you change')

    assert app.exchange.publish.await_count == 1
    new_task = next(t for tid, t in app.pipeline_tasks.items() if tid not in ('task-done-111', 'task-other-222'))
    assert new_task.envelope.session_id == 'sess-111'
    assert new_task.original_prompt == 'what did you change'


async def test_dispatch_ask_no_selection_no_id_errors():
    """/ask <question> with nothing selected and no explicit ID emits usage."""
    app = FakeApp()
    await commands.dispatch(app, '/ask why did it fail')
    assert 'Usage: /ask' in _emitted_text(app)
    assert app.exchange.publish.await_count == 0


async def test_dispatch_ask_bare_command_errors():
    """/ask with no arguments at all emits a usage hint."""
    app = FakeApp()
    await commands.dispatch(app, '/ask')
    assert 'Usage: /ask' in _emitted_text(app)
    assert app.exchange.publish.await_count == 0


async def test_dispatch_ask_on_running_task_rejects():
    """/ask on a non-terminal task emits 'only works on complete/failed'."""
    app = FakeApp()
    task = _make_completed_task('task-busy-111', status='running')
    app.pipeline_tasks['task-busy-111'] = task
    app.selected_task_id = 'task-busy-111'

    await commands.dispatch(app, '/ask why')

    assert 'complete/failed' in _emitted_text(app)
    assert app.exchange.publish.await_count == 0


async def test_dispatch_ask_without_session_id_rejects():
    """/ask on a terminal task with session_id=None emits a clear error."""
    app = FakeApp()
    task = _make_completed_task('task-nosess-111', session_id=None)
    app.pipeline_tasks['task-nosess-111'] = task
    app.selected_task_id = 'task-nosess-111'

    await commands.dispatch(app, '/ask why')

    assert 'no session_id' in _emitted_text(app)
    assert app.exchange.publish.await_count == 0


async def test_dispatch_ask_ambiguous_prefix():
    """/ask with a prefix matching multiple tasks reports ambiguity and publishes nothing."""
    app = FakeApp()
    app.pipeline_tasks['task-alpha-111'] = _make_completed_task('task-alpha-111')
    app.pipeline_tasks['task-alpha-222'] = _make_completed_task('task-alpha-222')

    await commands.dispatch(app, '/ask task-alpha why')

    assert 'Ambiguous' in _emitted_text(app)
    assert app.exchange.publish.await_count == 0


async def test_dispatch_ask_chains_from_follow_up_session():
    """/ask on a completed follow-up task resumes the follow-up's session, not the original's."""
    app = FakeApp()
    # Original task with session A
    app.pipeline_tasks['task-orig-111'] = _make_completed_task('task-orig-111', session_id='sess-original')
    # A prior /ask follow-up has landed and been overwritten by the worker with a new session B
    followup = TaskEnvelope(
        correlation_id='task-ask-222',
        workflow='ask',
        stage='ask',
        original_prompt='earlier question',
        session_id='sess-followup',
    )
    app.pipeline_tasks['task-ask-222'] = PipelineTask(envelope=followup, status='complete')
    app.selected_task_id = 'task-ask-222'

    await commands.dispatch(app, '/ask and what about this edge case')

    assert app.exchange.publish.await_count == 1
    new_task = next(t for tid, t in app.pipeline_tasks.items() if tid not in ('task-orig-111', 'task-ask-222'))
    assert new_task.envelope.session_id == 'sess-followup'


async def test_dispatch_workflow_command():
    """/workflow <name> #repo <prompt> submits a task to the first stage."""
    app = FakeApp()
    await commands.dispatch(app, '/workflow plan-implement-review #shibuihq add health check')

    assert app.exchange.publish.await_count == 1
    assert len(app.pipeline_tasks) == 1
    task = next(iter(app.pipeline_tasks.values()))
    assert task.workflow == 'plan-implement-review'
    assert task.current_stage == 'plan'
    assert task.repo == 'shibuihq'
    assert task.original_prompt == 'add health check'

    routing_key = app.exchange.publish.call_args.kwargs['routing_key']
    assert routing_key == 'task.plan'


async def test_dispatch_workflow_without_repo_errors():
    """/workflow plan-implement-review without a #repo rejects with a clear error."""
    app = FakeApp()
    await commands.dispatch(app, '/workflow plan-implement-review fix the flaky test')

    assert app.exchange.publish.await_count == 0
    assert len(app.pipeline_tasks) == 0
    text = _emitted_text(app)
    assert 'plan-implement-review requires a repo' in text
    assert '#shibuihq' in text


async def test_dispatch_hash_repo_before_workflow_command():
    """'#repo /workflow name msg' works identically to '/workflow name #repo msg'."""
    app = FakeApp()
    await commands.dispatch(app, '#runtime /workflow plan-implement-review refactor tui widgets')

    assert app.exchange.publish.await_count == 1
    task = next(iter(app.pipeline_tasks.values()))
    assert task.workflow == 'plan-implement-review'
    assert task.repo == 'runtime'
    assert task.original_prompt == 'refactor tui widgets'


async def test_dispatch_workflow_prefix_match():
    """/workflow with a unique prefix resolves to the full workflow name."""
    app = FakeApp()
    await commands.dispatch(app, '/workflow brain #shibuihq refine my idea')

    assert app.exchange.publish.await_count == 1
    task = next(iter(app.pipeline_tasks.values()))
    assert task.workflow == 'brainstorm-pipeline'
    assert task.repo == 'shibuihq'
    assert task.original_prompt == 'refine my idea'


async def test_dispatch_workflow_interactive_autoselect():
    """Interactive workflows (brainstorm) auto-select the task after submit."""
    app = FakeApp()
    await commands.dispatch(app, '/workflow brain #shibuihq refine my idea')

    task_id = next(iter(app.pipeline_tasks))
    assert app.selected_task_id == task_id
    task = app.pipeline_tasks[task_id]
    assert task.chat_history == [{'role': 'user', 'content': 'refine my idea'}]


async def test_dispatch_workflow_unknown_name():
    """/workflow with an unknown name errors and publishes nothing."""
    app = FakeApp()
    await commands.dispatch(app, '/workflow nonexistent do something')

    text = _emitted_text(app)
    assert 'Unknown workflow' in text
    assert 'plan-implement-review' in text
    assert app.exchange.publish.await_count == 0


async def test_dispatch_workflow_no_args_prints_help():
    """Bare /workflow prints the workflow list (discovery)."""
    app = FakeApp()
    await commands.dispatch(app, '/workflow')

    text = _emitted_text(app)
    assert 'plan-implement-review' in text
    assert 'brainstorm-pipeline' in text
    assert 'direct' in text
    assert 'ask' in text
    assert app.exchange.publish.await_count == 0


async def test_dispatch_workflow_name_only_prints_usage():
    """/workflow <name> with no body prints a usage hint for that workflow."""
    app = FakeApp()
    await commands.dispatch(app, '/workflow direct')

    text = _emitted_text(app)
    assert 'Usage: /workflow direct' in text
    assert app.exchange.publish.await_count == 0


async def test_dispatch_help_command():
    """/help prints the command reference and workflow list."""
    app = FakeApp()
    await commands.dispatch(app, '/help')

    text = _emitted_text(app)
    assert '/workflow' in text
    assert '/advance' in text
    assert '/tasks' in text
    assert 'plan-implement-review' in text
    assert app.exchange.publish.await_count == 0


async def test_dispatch_hash_repo_submits_direct():
    """'#repo message' (no slash command) submits to the default direct workflow."""
    app = FakeApp()
    await commands.dispatch(app, '#shibuihq add a health check endpoint')

    assert app.exchange.publish.await_count == 1
    task = next(iter(app.pipeline_tasks.values()))
    assert task.workflow == 'direct'
    assert task.repo == 'shibuihq'
    assert task.original_prompt == 'add a health check endpoint'


async def test_dispatch_unknown_slash_command():
    """Unknown slash commands emit an error and submit nothing."""
    app = FakeApp()
    await commands.dispatch(app, '/nopenotreal')
    assert 'Unknown command' in _emitted_text(app)
    assert app.exchange.publish.await_count == 0
    assert len(app.pipeline_tasks) == 0


async def test_dispatch_plain_text_replies_to_awaiting_task():
    """Plain text with a selected awaiting-input task routes to reply_to_task."""
    app = FakeApp()
    task = _make_task('task-xyz', awaiting=True)
    app.pipeline_tasks['task-xyz'] = task
    app.selected_task_id = 'task-xyz'

    await commands.dispatch(app, 'please elaborate')

    assert app.exchange.publish.await_count == 1
    assert task.awaiting_input is False
    assert task.chat_history[-1] == {'role': 'user', 'content': 'please elaborate'}


async def test_dispatch_plain_text_submits_direct():
    """Plain text with no selected task creates a direct-workflow task."""
    app = FakeApp()
    await commands.dispatch(app, 'just do this thing')

    assert app.exchange.publish.await_count == 1
    task = next(iter(app.pipeline_tasks.values()))
    assert task.workflow == 'direct'
    assert task.original_prompt == 'just do this thing'


# --- commands.advance_selected_task — state machine ---


async def test_advance_no_selection():
    """advance_selected_task with no selection warns and publishes nothing."""
    app = FakeApp()
    await commands.advance_selected_task(app)
    assert 'No task selected' in _emitted_text(app)
    assert app.exchange.publish.await_count == 0


async def test_advance_task_not_awaiting():
    """advance_selected_task on a non-awaiting task is a no-op."""
    app = FakeApp()
    app.pipeline_tasks['t1'] = _make_task('t1', awaiting=False)
    app.selected_task_id = 't1'

    await commands.advance_selected_task(app)

    assert 'not awaiting input' in _emitted_text(app)
    assert app.exchange.publish.await_count == 0


async def test_advance_already_at_last_stage():
    """advance_selected_task refuses when already at the last workflow stage."""
    app = FakeApp()
    # 'review' is the last stage in plan-implement-review
    app.pipeline_tasks['t1'] = _make_task('t1', stage='review', awaiting=True)
    app.selected_task_id = 't1'

    await commands.advance_selected_task(app)

    assert 'last stage' in _emitted_text(app)
    assert app.exchange.publish.await_count == 0


async def test_advance_happy_path_packages_conversation():
    """advance_selected_task moves to next stage, resets session, and packages history."""
    app = FakeApp()
    task = _make_task('t1', stage='plan', awaiting=True)
    task.envelope.session_id = 'old-session-xyz'
    task.chat_history = [
        {'role': 'user', 'content': 'initial request'},
        {'role': 'assistant', 'stage': 'plan', 'content': 'draft plan from claude'},
    ]
    app.pipeline_tasks['t1'] = task
    app.selected_task_id = 't1'

    await commands.advance_selected_task(app)

    # Published to the next stage
    assert app.exchange.publish.await_count == 1
    routing_key = app.exchange.publish.call_args.kwargs['routing_key']
    assert routing_key == 'task.implement'

    # Envelope advanced & session cleared so next stage starts fresh
    assert task.current_stage == 'implement'
    assert task.iteration == 1
    assert task.envelope.session_id is None
    assert task.envelope.user_reply is None

    # Chat history packaged into the new prompt
    assert 'initial request' in task.envelope.original_prompt
    assert 'draft plan from claude' in task.envelope.original_prompt

    # Task state reset
    assert task.awaiting_input is False
    assert task.status == 'running'


# ---------------------------------------------------------------------------
# Tier 3 — messages.on_progress stub-task branch
# ---------------------------------------------------------------------------


class _AsyncContextManager:
    """Minimal async-context-manager stand-in for aio_pika msg.process()."""

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return None


def _fake_message(body: bytes, headers: dict | None = None) -> MagicMock:
    """Build a stub AbstractIncomingMessage whose process() is an async CM."""
    msg = MagicMock()
    msg.body = body
    msg.headers = headers or {}
    msg.process.return_value = _AsyncContextManager()
    return msg


async def test_on_progress_creates_stub_for_unknown_task():
    """Progress events for task IDs the TUI didn't submit create a tracking stub."""
    app = FakeApp()
    event = ProgressEvent(
        correlation_id='ext-task-999',
        workflow='plan-implement-review',
        stage='plan',
        event_type='stage_started',
        iteration=1,
        timestamp=datetime.now(UTC).isoformat(),
    )
    msg = _fake_message(event.model_dump_json().encode())

    await messages.on_progress(app, msg)

    assert 'ext-task-999' in app.pipeline_tasks
    stub = app.pipeline_tasks['ext-task-999']
    assert stub.status == 'running'
    assert stub.original_prompt == '(submitted externally)'
    assert stub.current_stage == 'plan'
    assert stub.workflow == 'plan-implement-review'
