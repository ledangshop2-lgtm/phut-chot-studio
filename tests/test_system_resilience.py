"""Failure-path checks for persistence, engine lifecycle and remote queue races."""
import asyncio
import inspect
import threading
from concurrent.futures import Future

import pytest

from app.core.config import AppConfig, save_config
from app.core.models import Item, ProfileRecord
from app.engine.loop import EngineLoop
from app.remote.controller import RemoteController, RemoteError
from tests.test_remote_server import FakeRuntime


def test_failed_config_replace_preserves_previous_file(tmp_path, monkeypatch):
    target = tmp_path / 'settings.json'
    target.write_text('{"previous":true}', encoding='utf-8')
    def fail(*args):
        raise OSError('disk unavailable')
    monkeypatch.setattr('app.core.config.os.replace', fail)
    with pytest.raises(OSError):
        save_config(AppConfig(), target)
    assert target.read_text(encoding='utf-8') == '{"previous":true}'
    assert list(tmp_path.iterdir()) == [target]


def test_engine_restarts_and_rejects_submissions_after_stop():
    engine = EngineLoop()
    try:
        for expected in range(3):
            engine.start()
            assert engine.run(asyncio.sleep(0, result=expected), timeout=2) == expected
            engine.stop()
            coro = asyncio.sleep(0)
            with pytest.raises(RuntimeError):
                engine.submit(coro)
            assert inspect.getcoroutinestate(coro) == inspect.CORO_CLOSED
    finally:
        engine.stop()


def test_engine_timeout_cancels_work():
    engine = EngineLoop()
    finished = threading.Event()
    async def work():
        try:
            await asyncio.sleep(30)
        finally:
            finished.set()
    engine.start()
    try:
        with pytest.raises(TimeoutError):
            engine.run(work(), timeout=.05)
        assert finished.wait(2)
    finally:
        engine.stop()


def test_batch_counts_immediately_completed_futures(tmp_path):
    runtime = FakeRuntime(tmp_path)
    runtime.profile_backend_ready = lambda: True
    def submit(*args, **kwargs):
        future = Future()
        future.set_result('completed')
        return future
    runtime.submit_item = submit
    remote = RemoteController(runtime)
    try:
        for i in range(3):
            remote.db.upsert_item(Item(name=f'Mục {i}'))
        remote.run_all(skip_completed=False)
        remote._batch_thread.join(3)
        assert not remote._batch_thread.is_alive()
        assert remote._batch_done == remote._batch_total == 3
        assert not remote._futures
    finally:
        remote.shutdown()


@pytest.mark.parametrize('action', ['post-now', 'retry', 'defer'])
def test_completed_upload_cannot_be_requeued(tmp_path, action):
    remote = RemoteController(FakeRuntime(tmp_path))
    try:
        job = remote.db.add_youtube_job({'status':'success', 'video_url':'https://example.invalid/video'})
        with pytest.raises(RemoteError):
            remote.queue_action(job, action, {})
        assert remote.db.get_youtube_job(job)['status'] == 'success'
    finally:
        remote.shutdown()


def test_queue_change_does_not_overwrite_newly_running_job(tmp_path, monkeypatch):
    remote = RemoteController(FakeRuntime(tmp_path))
    try:
        job = remote.db.add_youtube_job({'status':'pending'})
        original = remote.db.update_youtube_job_if_status
        def race(job_id, statuses, **fields):
            remote.db.update_youtube_job(job_id, status='running')
            return original(job_id, statuses, **fields)
        monkeypatch.setattr(remote.db, 'update_youtube_job_if_status', race)
        with pytest.raises(RemoteError):
            remote.queue_action(job, 'defer', {'minutes':30})
        assert remote.db.get_youtube_job(job)['status'] == 'running'
    finally:
        remote.shutdown()


def test_remote_roles_use_stable_profile_id(tmp_path):
    remote = RemoteController(FakeRuntime(tmp_path))
    try:
        remote.db.upsert_profiles([ProfileRecord(id='profile-1', name='Kênh cũ')])
        remote.cfg.roles.by_profile['Kênh cũ'] = 'flow'
        remote.set_profile_roles('profile-1', [])
        assert 'Kênh cũ' not in remote.cfg.roles.by_profile
        assert 'profile-1' in remote.cfg.roles.by_profile
    finally:
        remote.shutdown()
