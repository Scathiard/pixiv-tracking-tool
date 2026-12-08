"""Bounded media grants against synthetic files and real isolated transactions."""
import threading

import pytest
from sqlalchemy import event

from src.core.models import ArchiveIntent, Artist, Asset, Derivative, Work
from src.core.runtime import Runtime


@pytest.fixture
def media_runtime(tmp_path):
    runtime = Runtime(tmp_path / 'archive.db', tmp_path / 'images', create=True)
    with runtime.database.write() as session:
        session.add(Artist(id=1, pixiv_user_id='1', name='synthetic'))
        session.add_all([Work(id=1, artist_id=1, pixiv_illust_id='1', title='one'),
                         Work(id=2, artist_id=1, pixiv_illust_id='2', title='two')])
        session.flush()
        for index in range(65):
            relative = f'legacy-{index}.png'
            (runtime.images / relative).write_bytes(b'synthetic')
            session.add(Asset(id=f'asset-{index}', work_id=1, role='image',
                              page_index=index, relative_path=relative, state='verified'))
    try:
        yield runtime
    finally:
        assert runtime.close()


def test_page_batch_authorizes_distinct_paths_once_and_hits_issue_no_sql(media_runtime):
    runtime = media_runtime
    statements = []
    def observed(connection, cursor, statement, parameters, context, many):
        statements.append(statement)
    event.listen(runtime.database.engine, 'before_cursor_execute', observed)
    try:
        paths = [f'legacy-{index}.png' for index in range(24)]
        assert runtime.warm_media_paths(paths) == 24
        assert sum('UNION' in statement for statement in statements) == 1
        # Schema/dirty/ready checks remain in that one controlled transaction.
        assert len(statements) > 1
        statements.clear()
        for relative in paths + paths:
            assert runtime.media_path(relative) == runtime.images / relative
        assert statements == []
    finally:
        event.remove(runtime.database.engine, 'before_cursor_execute', observed)


def test_suppression_rollback_shared_owner_and_unregistered_paths(media_runtime):
    runtime = media_runtime
    assert runtime.warm_media_paths(['legacy-0.png', 'legacy-1.png']) == 2
    generation = runtime.database.reads.generation
    with pytest.raises(RuntimeError, match='rollback'):
        with runtime.database.write() as session:
            session.add(ArchiveIntent(pixiv_illust_id='1', mode='suppressed'))
            raise RuntimeError('rollback')
    assert runtime.database.reads.generation == generation
    assert runtime.media_path('legacy-0.png') is not None
    with runtime.database.write() as session:
        session.add(ArchiveIntent(pixiv_illust_id='1', mode='suppressed'))
        session.add(Derivative(id='shared', work_id=2, kind='thumbnail', relative_path='legacy-0.png'))
    assert runtime.media_path('legacy-1.png') is None
    assert runtime.media_path('legacy-0.png') is not None
    assert runtime.warm_media_paths(['legacy-1.png']) == 0
    path = runtime.images / 'unregistered.png'
    path.write_bytes(b'synthetic')
    assert runtime.warm_media_paths(['unregistered.png', '../outside.png', '.staging/private.png']) == 0
    assert runtime.media_path('unregistered.png') is None
    with runtime.database.write() as session:
        session.add(Asset(id='new', work_id=2, role='image', relative_path='unregistered.png'))
    assert runtime.media_path('unregistered.png') == path


def test_empty_cached_file_records_gap_and_can_be_rebuilt(media_runtime):
    runtime = media_runtime
    relative = 'legacy-0.png'
    assert runtime.warm_media_paths([relative]) == 1
    path = runtime.images / relative
    path.write_bytes(b'')
    assert runtime.media_path(relative) is None
    with runtime.database.read() as session:
        assert session.get(Asset, 'asset-0').state == 'invalid'
    assert relative not in runtime.media_access._entries
    assert runtime.warm_media_paths([relative]) == 0
    path.write_bytes(b'rebuilt')
    with runtime.database.write() as session:
        session.get(Asset, 'asset-0').state = 'verified'
    assert runtime.media_path(relative) == path


def test_inflight_batch_cannot_publish_grants_after_suppression(media_runtime, monkeypatch):
    runtime = media_runtime
    authorized, resume = threading.Event(), threading.Event()
    original = runtime.media_access.publish
    def held_publish(paths, generation):
        authorized.set()
        assert resume.wait(10)
        return original(paths, generation)
    monkeypatch.setattr(runtime.media_access, 'publish', held_publish)
    result, failures = [], []
    def warm():
        try:
            result.append(runtime.warm_media_paths(['legacy-0.png']))
        except BaseException as exc:
            failures.append(exc)
    worker = threading.Thread(target=warm)
    worker.start()
    try:
        assert authorized.wait(10)
        with runtime.database.write() as session:
            session.add(ArchiveIntent(pixiv_illust_id='1', mode='suppressed'))
    finally:
        resume.set()
        worker.join(10)
    assert not worker.is_alive() and not failures
    assert result == [0]
    assert runtime.media_path('legacy-0.png') is None


def test_batch_and_cache_memory_are_bounded(media_runtime, monkeypatch):
    runtime = media_runtime
    paths = [f'legacy-{index}.png' for index in range(65)]
    assert runtime.warm_media_paths(iter(paths)) == 64
    assert 'legacy-64.png' not in runtime.media_access._entries
    monkeypatch.setattr(runtime.media_access, 'MAX_ENTRIES', 2)
    monkeypatch.setattr(runtime.media_access, 'MAX_BYTES', 512)
    runtime.media_access.publish(paths, runtime.database.reads.generation)
    assert len(runtime.media_access._entries) <= 2
    assert runtime.media_access._bytes <= 512
