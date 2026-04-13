"""Tests for the CLI pipeline-submission client.

Covers the argparse-driven validation path in ``pipeline.pipeline``:
workflow lookup and the ``requires_repo`` check. The happy path
(connect → publish) is not exercised because it requires a live
RabbitMQ; validation errors exit before any network call.
"""

from __future__ import annotations

from argparse import Namespace

import pytest

from shibui_runtime.client import pipeline as pipeline_mod


def _ns(**kwargs) -> Namespace:
    defaults = {
        'host': 'localhost',
        'workflow': 'plan-implement-review',
        'message': 'do something',
        'repo': None,
        'max_iterations': 3,
    }
    defaults.update(kwargs)
    return Namespace(**defaults)


def test_pipeline_requires_repo_errors(capsys):
    """plan-implement-review without --repo exits with a clear error message."""
    with pytest.raises(SystemExit) as exc:
        pipeline_mod.pipeline(_ns(workflow='plan-implement-review', repo=None))
    assert exc.value.code == 2
    out = capsys.readouterr().out
    assert 'requires --repo' in out
    assert 'plan-implement-review' in out


def test_pipeline_unknown_workflow_errors(capsys):
    """An unknown workflow name exits non-zero before any AMQP setup."""
    with pytest.raises(SystemExit) as exc:
        pipeline_mod.pipeline(_ns(workflow='nonexistent-workflow'))
    assert exc.value.code == 2
    out = capsys.readouterr().out
    assert 'Unknown workflow' in out


def test_pipeline_direct_workflow_no_repo_ok(monkeypatch):
    """`direct` workflow has requires_repo=False, so missing --repo passes validation.

    The publish path is stubbed out because it would otherwise open a
    RabbitMQ connection.
    """
    published: list[tuple[str, bytes]] = []

    class FakeChannel:
        def exchange_declare(self, **kwargs):
            pass

        def queue_declare(self, **kwargs):
            pass

        def queue_bind(self, **kwargs):
            pass

        def basic_publish(self, *, exchange, routing_key, body, properties):
            published.append((routing_key, body))

    class FakeConn:
        def channel(self):
            return FakeChannel()

        def close(self):
            pass

    monkeypatch.setattr(pipeline_mod.pika, 'BlockingConnection', lambda *a, **kw: FakeConn())

    pipeline_mod.pipeline(_ns(workflow='direct', repo=None))

    assert len(published) == 1
    routing_key, body = published[0]
    assert routing_key == 'task.execute'
    assert b'"workflow":"direct"' in body


def test_pipeline_requires_repo_passes_with_repo(monkeypatch):
    """plan-implement-review with --repo publishes successfully."""
    published: list[tuple[str, bytes]] = []

    class FakeChannel:
        def exchange_declare(self, **kwargs):
            pass

        def queue_declare(self, **kwargs):
            pass

        def queue_bind(self, **kwargs):
            pass

        def basic_publish(self, *, exchange, routing_key, body, properties):
            published.append((routing_key, body))

    class FakeConn:
        def channel(self):
            return FakeChannel()

        def close(self):
            pass

    monkeypatch.setattr(pipeline_mod.pika, 'BlockingConnection', lambda *a, **kw: FakeConn())

    pipeline_mod.pipeline(_ns(workflow='plan-implement-review', repo='runtime'))

    assert len(published) == 1
    routing_key, body = published[0]
    assert routing_key == 'task.plan'
    assert b'"repo":"runtime"' in body
