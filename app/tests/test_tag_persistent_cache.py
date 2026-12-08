"""P-12 snapshots; synthetic data, no accounts or real catalogue."""
import gzip
import json
from threading import Event
from time import monotonic, sleep
import pytest
from sqlalchemy import event
from src.core.database import ArchiveDatabase
from src.core.library import Library, LibraryFilter, update_tag_translation_cache
from src.core.models import ApplicationState, ArchiveIntent, Artist, LocalPreference, Work, WorkTag
from src.core.read_projection import session_generation
from src.core.read_snapshot_cache import ReadSnapshotCache

@pytest.fixture
def tags(tmp_path):
    db = ArchiveDatabase.create(tmp_path / 'tags.db')
    record = {'translated_name': '标签', 'source': 'pixiv', 'language': 'zh-cn', 'checked_at': '2026-11-15T00:00:00+00:00'}
    with db.write() as session:
        session.add(Artist(id=1, pixiv_user_id='1', name='synthetic'))
        for i in range(1, 4):
            session.add(Work(id=i, artist_id=1, pixiv_illust_id=str(i), title=str(i), source_metadata={'tag_translations': {'tag': record}}))
            session.add(WorkTag(work_id=i, tag='tag'))
            session.add(WorkTag(work_id=i, tag=f'only-{i}'))
        session.add(LocalPreference(work_id=2, is_hidden=True))
        session.add(ArchiveIntent(pixiv_illust_id='3', mode='suppressed'))
    library = Library(db)
    yield db, library, record
    assert library.stop_tag_cache(timeout=3)
    db.close()

def test_worker_prepares_the_filter_drawer_response_without_a_first_request(tags, monkeypatch):
    _, library, _ = tags
    library.refresh_tag_cache()
    ready, published = Event(), []
    original = ReadSnapshotCache.put
    def observe(cache, key, value):
        original(cache, key, value)
        if isinstance(value, bytes) and key[-1][0].show_hidden:
            published.append(value)
            ready.set()
    monkeypatch.setattr(ReadSnapshotCache, "put", observe)
    library.start_tag_cache()
    assert ready.wait(5)
    library.account_id = "synthetic-login-after-startup"
    selected = LibraryFilter(show_hidden=True)
    body = library.tag_catalogue(selected, gzip_json=True)
    assert body is published[0]
    decoded = json.loads(gzip.decompress(body))
    assert decoded == library.tag_catalogue(selected)
    assert decoded["tags"] == ["only-1", "only-2", "tag"]


def test_first_get_never_scans_translation_json_then_background_builds(tags):
    db, library, _ = tags
    statements = []
    event.listen(db.engine, 'before_cursor_execute', lambda c, cu, sql, *args: statements.append(sql.lower()))
    first = library.tag_catalogue()
    assert first['tags'] == ['only-1', 'tag'] and first['tag_details'] == []
    assert not any('from read_display_metadata' in sql for sql in statements)
    library.start_tag_cache()
    deadline = monotonic() + 3
    while monotonic() < deadline:
        if library.tag_catalogue()['tag_details']:
            break
        sleep(.01)
    else:
        pytest.fail('background snapshot not published')
    with db.read() as session:
        assert session.connection().exec_driver_sql('SELECT count(*) FROM read_model_dirty').scalar() == 0

def test_new_owner_reads_two_point_snapshots_without_table_scans(tags):
    db, library, _ = tags
    library.refresh_tag_cache()
    fresh = ArchiveDatabase(db.path)
    try:
        cold, statements = Library(fresh), []
        event.listen(fresh.engine, 'before_cursor_execute', lambda c, cu, sql, *args: statements.append(sql.lower()))
        visible = cold.tag_catalogue()
        all_items = cold.tag_catalogue(LibraryFilter(show_hidden=True))
        assert visible['tag_counts'] == {'only-1': 1, 'tag': 1}
        assert all_items['tag_counts'] == {'only-1': 1, 'only-2': 1, 'tag': 2}
        assert visible['tag_details'][0]['translated_name'] == '标签'
        assert not any('from work_tags' in sql or 'read_display_metadata' in sql or 'source_metadata' in sql for sql in statements)
    finally:
        fresh.close()

def test_counts_generation_ceiling_and_suppression_are_exact(tags):
    db, library, _ = tags
    library.refresh_tag_cache()
    assert library.tag_catalogue(LibraryFilter(show_hidden=True), ceiling=1)['tag_counts'] == {'only-1': 1, 'tag': 1}
    with db.write() as session:
        session.add(ArchiveIntent(pixiv_illust_id='1', mode='suppressed'))
    assert library.tag_catalogue()['tags'] == []
    assert library.tag_catalogue(LibraryFilter(show_hidden=True))['tags'] == ['only-2', 'tag']
    library.refresh_tag_cache()
    with db.read() as session:
        value = session.get(ApplicationState, 'cache:tag_counts_v1').value
        assert value['generation'] == session_generation(session) and value['ceiling'] == 3
        assert value['visible'] == {} and value['all'] == {'only-2': 1, 'tag': 1}

def test_translation_increment_is_transactional(tags):
    db, library, record = tags
    library.refresh_tag_cache()
    updated = {**record, 'translated_name': '新译名', 'checked_at': '2026-11-16T00:00:00+00:00'}
    with pytest.raises(RuntimeError):
        with db.write() as session:
            update_tag_translation_cache(session, db, {'tag': updated}, 3)
            raise RuntimeError('rollback')
    assert Library(db).tag_catalogue()['tag_details'][0]['translated_name'] == '标签'
    with db.write() as session:
        update_tag_translation_cache(session, db, {'tag': updated}, 3)
    assert Library(db).tag_catalogue()['tag_details'][0]['translated_name'] == '新译名'
    with db.read() as session:
        assert session.get(ApplicationState, 'cache:tag_translations_v1').value['records']['tag'] == updated
        assert session.connection().exec_driver_sql('SELECT count(*) FROM read_model_dirty').scalar() == 0

def test_background_discards_snapshot_if_source_commits_mid_build(tags, monkeypatch):
    db, library, _ = tags
    original = library._build_tag_translations
    def changed(session):
        result = original(session)
        with db.write() as writer:
            writer.add(WorkTag(work_id=1, tag='late'))
        return result
    monkeypatch.setattr(library, '_build_tag_translations', changed)
    assert library.refresh_tag_cache() is False
    with db.read() as session:
        assert session.get(ApplicationState, 'cache:tag_counts_v1') is None
    monkeypatch.setattr(library, '_build_tag_translations', original)
    assert library.refresh_tag_cache() and 'late' in library.tag_catalogue()['tags']


def test_new_translation_survives_count_refresh_at_same_generation(tags, monkeypatch):
    db, library, record = tags
    assert library.refresh_tag_cache()
    with db.write() as session:
        session.delete(session.get(ApplicationState, 'cache:tag_counts_v1'))
    scan = library._tag_counts_scan
    updated = dict(record, translated_name='新译名', checked_at='2026-11-16T01:00:00+00:00')
    def metadata_while_counting(session, filters, ceiling):
        if not filters.show_hidden:
            with db.write() as writer:
                update_tag_translation_cache(writer, db, {'tag': updated}, 3)
        return scan(session, filters, ceiling)
    monkeypatch.setattr(library, '_tag_counts_scan', metadata_while_counting)
    assert library.refresh_tag_cache()
    assert Library(db).tag_catalogue()['tag_details'][0]['translated_name'] == '新译名'
