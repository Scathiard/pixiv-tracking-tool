from datetime import datetime

from src.core.database import ArchiveDatabase
from src.core.library import Library, LibraryFilter
from src.core.models import Artist, Work, Asset, ArchiveIntent
from src.routes.archive_api import parse_filters


def test_page_windows_cross_work_boundaries_without_loading_whole_long_work(tmp_path):
    db = ArchiveDatabase.create(tmp_path / "reading.db")
    try:
        with db.write() as session:
            artist = Artist(id=1, pixiv_user_id="1", name="local")
            session.add(artist)
            for index, (kind, count) in enumerate((("illust", 1), ("manga", 2000), ("ugoira", 60)), 1):
                work = Work(id=index, pixiv_illust_id=str(index), artist=artist, title=str(index), type=kind, page_count=count)
                session.add_all([work, ArchiveIntent(pixiv_illust_id=str(index))])
            session.add(Asset(work_id=2, role="image", page_index=1999, relative_path="2_p1999.png", width=900, height=1200))
        library = Library(db)
        filters = LibraryFilter(sort="oldest")
        result = library.feed(filters, offset=1980, limit=48, ceiling=3)
        assert result["total"] == 2002 and len(result["items"]) == 22
        assert result["items"][-2]["src"] == "/images/2_p1999.png"
        assert result["items"][-1]["work_id"] == 3 and result["items"][-1]["page_count"] == 1
        assert result["items"][0]["page"] == 1979 and result["items"][0]["state"] == "missing"
        anchor = library.locate(2, filters, ceiling=3, page=1500)
        assert anchor == {"work_id": 2, "work_index": 1, "page": 1500, "index": 1501, "next_work_index": 2001}
        assert library.feed(filters, offset=anchor["index"], limit=1, ceiling=3)["items"][0]["page"] == 1500
        assert library.feed(LibraryFilter(artist_ids=()), ceiling=3)["items"] == []
    finally:
        db.close()


def test_relative_period_is_frozen_by_browser_snapshot_time():
    filters = parse_filters({"period": "week", "as_of": "2026-09-26T12:00:00", "sort": "oldest"})
    assert filters.posted_after == datetime(2026, 9, 19, 12)


def test_read_work_states_and_task_winner_caches_persist_across_connections(tmp_path):
    from sqlalchemy import event
    from sqlalchemy.orm import Session
    from src.core.models import Operation, OperationItem, utcnow
    from src.core.projection_maintenance import _cached_task_winners, read_work_states, rebuild_projections

    db = ArchiveDatabase.create(tmp_path / "cache.db")
    try:
        with db.write() as session:
            artist = Artist(id=1, pixiv_user_id="1", name="artist")
            work = Work(id=1, pixiv_illust_id="101", artist=artist, title="w1", type="illust", page_count=1)
            op = Operation(id="op-hist", kind="verify", dedupe_key="verify:hist", label="verify",
                source="manual", state="finished", created_at=utcnow(), finished_at=utcnow())
            item = OperationItem(operation_id="op-hist", item_key="work-1", kind="verify_work",
                target={"work_id": 1}, phase="verifying", unit="works", state="failed",
                position=1, attempts=1, result={"message": "synthetic error"})
            session.add_all([artist, work, ArchiveIntent(pixiv_illust_id="101"), op, item])
            session.flush()
            rebuild_projections(session)

        statements = []

        def record(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement)

        event.listen(db.engine, "before_cursor_execute", record)
        try:
            with db.engine.connect() as conn1, db.engine.connect() as conn2:
                assert conn1 is not conn2
                with Session(conn1) as s1, Session(conn2) as s2:
                    s1.info["read_projection_generation"] = 1
                    s2.info["read_projection_generation"] = 1
                    w1 = s1.get(Work, 1)
                    w2 = s2.get(Work, 1)
                    statements.clear()
                    first = read_work_states(s1, [w1])
                    first_winners = _cached_task_winners(s1, s1.connection(), [1], {1})
                    assert any("FROM read_work_state" in sql for sql in statements)
                    assert first_winners[1]["payload"]["operation_id"] == "op-hist"

                    statements.clear()
                    second = read_work_states(s2, [w2])
                    second_winners = _cached_task_winners(s2, s2.connection(), [1], {1})
                    assert second == first
                    assert second_winners == first_winners
                    assert not any("FROM read_work_state" in sql for sql in statements)
                    assert not any("read_task_work_parent" in sql for sql in statements)
        finally:
            event.remove(db.engine, "before_cursor_execute", record)
    finally:
        db.close()
