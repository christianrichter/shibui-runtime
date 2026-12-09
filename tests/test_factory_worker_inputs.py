"""The worker's part of the inputs (docs/specs/inputs.md A4: R13 to R15), with the worker's fakes: a stubbed S3, the
fake runner (git and `make init`) and the stub `claude`."""

from __future__ import annotations

import asyncio
import hashlib
import json
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.worker.job import EXIT_FAILED
from shibui_runtime.factory.worker.job import EXIT_FINISHED
from tests.factory_fakes import NOW
from tests.factory_fakes import FakeBroker
from tests.factory_fakes import FakeRunner
from tests.factory_fakes import FakeS3
from tests.factory_fakes import job_spec
from tests.factory_fakes import outcome_of
from tests.factory_fakes import paths
from tests.factory_fakes import recorded
from tests.factory_fakes import run
from tests.factory_fakes import success
from tests.factory_fakes import until

ROOT = Path(__file__).resolve().parents[1]
FILES = {'shot.png': b'\x89PNG\r\n\x1a\n', 'run.log': b'the code word is gannet\n'}


def with_inputs(files: dict[str, bytes] = FILES, **sizes: int) -> tuple[dict[str, Any], FakeS3]:
    """A job spec whose task holds `files` (inputs R9), each at its key in a stubbed bucket; `sizes` give another
    `bytes` for a name."""
    spec = job_spec()
    task, message = UUID(spec['task_id']), UUID(int=7)
    s3 = FakeS3()
    entries = []
    for name, data in files.items():
        key = c.input_key(task, message, name)
        s3.objects[key] = data
        size = sizes.get(name.replace('.', '_'), len(data))
        entries.append({'name': name, 'key': key, 'sha256': hashlib.sha256(data).hexdigest(), 'bytes': size})
    spec['inputs'] = entries
    return spec, s3


def status(task_id: str, state: c.TaskState) -> c.TaskStatus:
    return c.TaskStatus(task_id=UUID(task_id), seq=3, sent_at=NOW, state=state)


def local_state(tmp_path: Path) -> Path:
    return paths(tmp_path).work_root / 'alpha' / 'local_state'


def context_json(spec: dict[str, Any], s3: FakeS3) -> Any:
    return json.loads(s3.objects[c.artifact_key(UUID(spec['task_id']), UUID(spec['job_id']), 'context.json')])


async def test_the_inputs_and_the_manifest(tmp_path: Path) -> None:
    """inputs A4, R13, R14."""
    spec, s3 = with_inputs()
    code, _, s3, _ = await run(tmp_path, spec, s3=s3, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED, outcome_of(tmp_path)
    state = local_state(tmp_path)
    for name, data in FILES.items():
        assert (state / 'inputs' / name).read_bytes() == data
    assert json.loads((state / 'manifest.json').read_text()) == {
        'version': 1,
        'inputs': [
            {'name': i['name'], 'path': f'local_state/inputs/{i["name"]}', 'bytes': i['bytes'], 'sha256': i['sha256']}
            for i in spec['inputs']
        ],
    }
    assert [i['name'] for i in json.loads((state / 'manifest.json').read_text())['inputs']] == ['shot.png', 'run.log']
    assert context_json(spec, s3)['inputs'] == ['shot.png', 'run.log']
    assert recorded(tmp_path)['argv']  # claude ran, after the preparation


async def test_without_inputs_no_manifest_and_no_inputs_dir(tmp_path: Path) -> None:
    """inputs A4, R14."""
    spec = job_spec()
    code, _, s3, _ = await run(tmp_path, spec, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    assert sorted(p.name for p in local_state(tmp_path).iterdir()) == []
    assert context_json(spec, s3)['inputs'] == []


def replaced_by_symlink(clone: Path) -> None:
    (clone / 'local_state').rmdir()
    (clone / 'local_state').symlink_to(clone.parent)


def replaced_by_file(clone: Path) -> None:
    (clone / 'local_state').rmdir()
    (clone / 'local_state').write_text('x')


def removed(clone: Path) -> None:
    (clone / 'local_state').rmdir()


def inputs_there(clone: Path) -> None:
    (clone / 'local_state' / 'inputs').mkdir()


@pytest.mark.parametrize(
    ('change', 'detail'),
    [
        (replaced_by_symlink, 'not a directory'),
        (replaced_by_file, 'not a directory'),
        (removed, 'is gone'),
        (inputs_there, '`local_state/inputs` is there already'),
    ],
    ids=['a symlink', 'a file', 'removed', 'inputs there'],
)
async def test_a_local_state_make_init_changed_fails_with_setup(
    tmp_path: Path, change: Callable[[Path], None], detail: str
) -> None:
    """inputs A4, R13: `make init` changes `local_state` after the worker made it."""
    spec, s3 = with_inputs()
    runner = FakeRunner()
    runner.at_make_init = change
    code, _, s3, _ = await run(tmp_path, spec, s3=s3, runner=runner, lines=success('x'))
    assert code == EXIT_FAILED
    assert (outcome_of(tmp_path).reason, detail in outcome_of(tmp_path).detail) == ('setup', True)
    assert [call for call in s3.calls if call[0] == 'get_object'] == []
    assert not (tmp_path / 'record.json').exists()  # claude never started


@pytest.mark.parametrize(
    ('files', 'sizes', 'detail'),
    [
        ({'run.log': None}, {}, 'does not exist'),
        (FILES, {'run_log': 30}, 'is 24 bytes, not 30'),
        ({'run.log': b'the code word is heron!\n'}, {}, 'another SHA-256'),
        (FILES, {'run_log': 4}, 'longer than its 4 bytes'),
    ],
    ids=['missing', 'another size', 'another sha256', 'longer than bytes'],
)
async def test_a_bad_download_fails_with_setup_naming_the_input(
    tmp_path: Path, files: dict[str, bytes | None], sizes: dict[str, int], detail: str
) -> None:
    """inputs A4, R13."""
    spec, s3 = with_inputs(FILES, **sizes)
    for name, data in files.items():
        key = next(i['key'] for i in spec['inputs'] if i['name'] == name)
        if data is None:
            del s3.objects[key]
        elif data != FILES[name]:
            s3.objects[key] = data
    code, _, s3, _ = await run(tmp_path, spec, s3=s3, lines=success('x'))
    assert code == EXIT_FAILED
    failed = outcome_of(tmp_path)
    assert failed.reason == 'setup'
    assert 'the input run.log' in failed.detail
    assert detail in failed.detail
    key = spec['inputs'][1]['key']
    assert s3.calls.count(('get_object', key)) == 1


async def test_a_download_failing_three_times_fails_with_setup(tmp_path: Path) -> None:
    """inputs A4, R13 (worker R20)."""
    spec, s3 = with_inputs()
    key = spec['inputs'][0]['key']
    s3.failing_gets[key] = 3
    code, _, s3, _ = await run(tmp_path, spec, s3=s3, lines=success('x'))
    assert code == EXIT_FAILED
    assert outcome_of(tmp_path).reason == 'setup'
    assert 'the input shot.png' in outcome_of(tmp_path).detail
    assert 'failed 3 times' in outcome_of(tmp_path).detail
    assert s3.calls.count(('get_object', key)) == 3


async def test_a_download_failing_once_is_tried_again(tmp_path: Path) -> None:
    """inputs A4, R13."""
    spec, s3 = with_inputs()
    key = spec['inputs'][0]['key']
    s3.failing_gets[key] = 1
    code, _, s3, _ = await run(tmp_path, spec, s3=s3, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED, outcome_of(tmp_path)
    assert s3.calls.count(('get_object', key)) == 2
    assert (local_state(tmp_path) / 'inputs' / 'shot.png').read_bytes() == FILES['shot.png']


async def test_a_cancel_during_the_downloads(tmp_path: Path) -> None:
    """inputs A4, R13 (worker R30)."""
    spec, s3 = with_inputs()
    s3.held_gets = threading.Event()
    broker = FakeBroker()
    worker = asyncio.create_task(run(tmp_path, spec, broker=broker, s3=s3, lines=success('x')))
    try:
        await until(lambda: any(call[0] == 'get_object' for call in s3.calls))
        broker.deliver_status(status(spec['task_id'], 'cancelled'))
        code, broker, s3, _ = await worker
    finally:
        s3.held_gets.set()
    assert code == EXIT_FAILED
    assert (outcome_of(tmp_path).reason, 'during the preparation' in outcome_of(tmp_path).detail) == ('cancelled', True)
    assert not (tmp_path / 'record.json').exists()


def symlink_at_the_manifest(target: Path) -> Callable[[Path], None]:
    def change(clone: Path) -> None:
        (clone / 'local_state' / 'manifest.json').symlink_to(target)

    return change


async def test_a_symlink_at_the_manifests_path_is_replaced(tmp_path: Path) -> None:
    """inputs A4, R14."""
    target = tmp_path / 'elsewhere.json'
    target.write_text('untouched')
    spec, s3 = with_inputs()
    runner = FakeRunner()
    runner.at_make_init = symlink_at_the_manifest(target)
    code, _, _, _ = await run(tmp_path, spec, s3=s3, runner=runner, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED, outcome_of(tmp_path)
    manifest = local_state(tmp_path) / 'manifest.json'
    assert not manifest.is_symlink()
    assert json.loads(manifest.read_text())['version'] == 1
    assert target.read_text() == 'untouched'


async def test_a_directory_at_the_manifests_path_fails_with_setup(tmp_path: Path) -> None:
    """inputs A4, R14."""
    spec, s3 = with_inputs()
    runner = FakeRunner()
    runner.at_make_init = lambda clone: (clone / 'local_state' / 'manifest.json').mkdir()
    code, _, _, _ = await run(tmp_path, spec, s3=s3, runner=runner, lines=success('x'))
    assert code == EXIT_FAILED
    assert (outcome_of(tmp_path).reason, 'manifest.json` is a directory' in outcome_of(tmp_path).detail) == (
        'setup',
        True,
    )


async def test_a_manifest_that_cannot_be_written_fails_with_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """inputs A4, R14."""
    write_text = Path.write_text

    def failing(self: Path, *args: Any, **kwargs: Any) -> int:
        if self.name == 'manifest.json':
            raise OSError(28, 'No space left on device')
        return write_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, 'write_text', failing)
    spec, s3 = with_inputs()
    code, _, _, _ = await run(tmp_path, spec, s3=s3, lines=success('x'))
    assert code == EXIT_FAILED
    assert (outcome_of(tmp_path).reason, 'writing `local_state/manifest.json`' in outcome_of(tmp_path).detail) == (
        'setup',
        True,
    )


def test_the_workspace_file_points_to_the_manifest() -> None:
    """inputs A4, R15."""
    flat = ' '.join((ROOT / 'docker' / 'workspace.md').read_text().split())
    sentence = (
        'When `local_state/manifest.json` exists, the worker wrote it for this job: it lists the files attached to the '
        'task, which are in `local_state/inputs/`. A resumed session reads it again, since a reply can add files.'
    )
    assert flat.count(sentence) == 1
    bullet = flat[flat.index('- **Scratch files under `local_state/`.**') :]
    assert bullet.index(
        "The worker creates `local_state/` in the clone, empty but for the task's inputs"
    ) < bullet.index(sentence)
