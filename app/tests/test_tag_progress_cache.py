"""R-077 detached internal read data, synthetic databases and no remote calls."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from src.core.database import ArchiveDatabase
from src.core.library import Library, LibraryFilter
from src.core.models import Artist, ArchiveIntent, Operation, OperationItem, Work, WorkTag, utcnow
from src.core.read_control import ReadBudget, ReadCancelled, current_read
from src.core.read_projection import ProjectionUnavailable
from src.core.tasks import TaskQueue
from src.routes.archive_api import create_router


@pytest.fixture
def catalogue(tmp_path):
    database = ArchiveDatabase.create(tmp_path / 'synthetic.db')
    with database.write() as session:
        session.add(Artist(id=1, pixiv_user_id='1', name='synthetic'))
        session.add(Work(id=1, pixiv_illust_id='1', artist_id=1, title='synthetic',
            downloaded_at=utcnow(), source_metadata={'tag_translations': {'tag': {
                'translated_name': 'old', 'source': 'pixiv', 'language': 'zh-cn',
                'checked_at': '2026-11-01T00:00:00'}}}))
        session.add(WorkTag(work_id=1, tag='tag'))
    yield database, Library(database)
    database.close()


def test_tag_cache_ignores_unused_clock_and_order_but_tracks_translation_and_suppression(catalogue, monkeypatch):
    database, library = catalogue
    library.refresh_tag_cache()
    original, calls = library._tag_counts, []
    def counted(*args):
        calls.append(1)
        return original(*args)
    monkeypatch.setattr(library, '_tag_counts', counted)
    first = library.tag_catalogue(LibraryFilter(show_hidden=True, as_of=utcnow()))
    first['tag_counts']['tag'] = 999
    repeated = library.tag_catalogue(LibraryFilter(show_hidden=True, as_of=utcnow(), sort='oldest'))
    assert repeated['tag_counts'] == {'tag': 1} and len(calls) == 1
    with database.write() as session:
        session.get(Work, 1).source_metadata = {'tag_translations': {'tag': {
            'translated_name': 'new', 'source': 'pixiv', 'language': 'zh-cn',
            'checked_at': '2026-11-02T00:00:00'}}}
    library.refresh_tag_cache(force_translations=True)
    assert library.tag_catalogue(LibraryFilter(show_hidden=True))['tag_details'][0]['translated_name'] == 'new'
    assert len(calls) == 2
    with pytest.raises(RuntimeError):
        with database.write() as session:
            session.add(ArchiveIntent(pixiv_illust_id='1', mode='suppressed'))
            raise RuntimeError('rollback')
    assert library.tag_catalogue(LibraryFilter(show_hidden=True))['tags'] == ['tag']
    assert len(calls) == 2
    with database.write() as session:
        session.add(ArchiveIntent(pixiv_illust_id='1', mode='suppressed'))
    assert library.tag_catalogue(LibraryFilter(show_hidden=True))['tags'] == []


def test_tag_dynamic_dates_and_explicit_empty_are_distinct(catalogue):
    _, library = catalogue
    now = utcnow()
    assert library.tag_catalogue(LibraryFilter(recent=True, as_of=now))['tags'] == ['tag']
    assert library.tag_catalogue(LibraryFilter(recent=True, as_of=now + timedelta(days=31)))['tags'] == []
    assert library.tag_catalogue(LibraryFilter(tags=()))['tags'] == []
    assert library.tag_catalogue()['tags'] == ['tag']


def test_tag_cache_retains_external_dirty_guard(catalogue):
    database, library = catalogue
    library.tag_catalogue()
    with database.writer_engine.begin() as connection:
        connection.exec_driver_sql("UPDATE works SET title='external' WHERE id=1")
    with pytest.raises(ProjectionUnavailable):
        library.tag_catalogue()


def test_old_inflight_tag_read_cannot_fill_new_generation(catalogue, monkeypatch):
    database, library = catalogue
    original = library._tag_catalogue_data_read
    changed = []
    def changing(*args, **kwargs):
        value = original(*args, **kwargs)
        if not changed:
            changed.append(1)
            with database.write() as session:
                session.add(WorkTag(work_id=1, tag='added'))
        return value
    monkeypatch.setattr(library, '_tag_catalogue_data_read', changing)
    assert library.tag_catalogue()['tags'] == ['tag']
    assert library.tag_catalogue()['tags'] == ['added', 'tag']


def test_cancelled_tag_read_and_failure_do_not_publish(catalogue, monkeypatch):
    _, library = catalogue
    original = library._tag_catalogue_data_read
    budget = ReadBudget()
    def cancelled(*args, **kwargs):
        result = original(*args, **kwargs)
        budget.cancel()
        return result
    monkeypatch.setattr(library, '_tag_catalogue_data_read', cancelled)
    token = current_read.set(budget)
    try:
        with pytest.raises(ReadCancelled):
            library.tag_catalogue()
    finally:
        current_read.reset(token)
    def failed(*args, **kwargs):
        raise RuntimeError('synthetic failure')
    monkeypatch.setattr(library, '_tag_catalogue_data_read', failed)
    with pytest.raises(RuntimeError):
        library.tag_catalogue()
    monkeypatch.setattr(library, '_tag_catalogue_data_read', original)
    assert library.tag_catalogue()['tags'] == ['tag']


def test_equivalent_tag_requests_share_one_worker_before_admission(catalogue, monkeypatch):
    database, library = catalogue
    original = library._tag_counts
    entered, release, joined = Event(), Event(), Event()
    calls = []
    def held(*args):
        calls.append(1)
        entered.set()
        assert release.wait(3)
        return original(*args)
    monkeypatch.setattr(library, '_tag_counts', held)
    runtime = SimpleNamespace(database=database, library=library)
    app = FastAPI()
    app.include_router(create_router(lambda: runtime))
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(client.get, '/api/library/tags?show_hidden=1&sort=newest')
        assert entered.wait(3)
        second = pool.submit(client.get, '/api/library/tags?sort=oldest&show_hidden=1')
        try:
            deadline = monotonic() + 3
            while monotonic() < deadline:
                if any(job[2] == 2 for job in database.reads._shared.values()):
                    joined.set()
                    break
                sleep(.005)
            assert joined.is_set()
            assert database.reads.active['frontend'] == 1
        finally:
            release.set()
        assert first.result().json() == second.result().json()
    assert calls == [1]


def test_progress_reuses_database_facts_but_live_state_and_bytes_always_refresh(catalogue, monkeypatch):
    database, _ = catalogue
    allowed = [True]
    queue = TaskQueue(database, {}, allowed_kinds=lambda: None if allowed[0] else ())
    with database.write() as session:
        session.add(Operation(id='running', kind='repair', label='synthetic', dedupe_key='running', state='running'))
        session.add(OperationItem(id='item', operation_id='running', item_key='one', kind='repair',
            target={}, phase='downloading', unit='assets', state='running', attempts=1))
    with database.read() as session:
        item = session.get(OperationItem, 'item')
        byte_token = queue._begin_byte_attempt('running', item)
    original, calls = queue._snapshot_database_data, []
    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)
    monkeypatch.setattr(queue, '_snapshot_database_data', counted)
    try:
        queue._record_byte_progress('item', byte_token, 10, 100)
        first = queue.snapshot()
        assert first['operations'][0]['result']['current_item']['done'] == 10
        queue._record_byte_progress('item', byte_token, 50, 100)
        queue.worker_error = 'synthetic_error'
        repeated = queue.snapshot()
        assert repeated['worker_error'] == 'synthetic_error'
        assert repeated['operations'][0]['result']['current_item']['done'] == 50
        assert first['operations'][0]['result']['current_item']['done'] == 10
        assert len(calls) == 1
        allowed[0] = False
        waiting = queue.snapshot()['operations'][0]
        assert waiting['phase']['name'] == 'waiting_connection'
        assert 'current_item' not in waiting['result']
        allowed[0] = True
        assert queue.snapshot()['operations'][0]['phase']['name'] == 'downloading'
        queue._end_byte_attempt('item', byte_token)
        assert 'current_item' not in queue.snapshot()['operations'][0]['result']
        with database.write() as session:
            operation = session.get(Operation, 'running')
            operation.state, operation.finished_at = 'finished', utcnow()
        finished = queue.snapshot(watch_ids=['running'])
        assert finished['operations'][0]['state'] == 'finished'
        assert len(calls) == 2
    finally:
        queue.stop()
