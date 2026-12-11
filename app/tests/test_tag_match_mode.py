"""Isolated synthetic tests for tag_mode=any|all across gallery, reading, cursor, and saved scopes."""
from contextlib import contextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.core.database import ArchiveDatabase
from src.core.library import Library, LibraryFilter
from src.core.models import ArchiveIntent, Artist, Work, WorkTag
from src.core.reading import ReadingSessions
from src.routes.archive_api import create_router

REFERENCE = datetime(2026, 12, 10, 12, 0)


@pytest.fixture
def tag_library(tmp_path):
    database = ArchiveDatabase.create(tmp_path / "synthetic-tags.db")
    library = Library(database)
    cases = [
        (1, ("A",)),
        (2, ("B",)),
        (3, ("A", "B")),
        (4, ("A", "B", "C")),
        (5, ("C",)),
        (6, ()),
    ]
    with database.write() as session:
        session.add(Artist(id=1, pixiv_user_id="1001", name="synthetic-artist"))
        session.flush()
        for work_id, tags in cases:
            session.add(
                Work(
                    id=work_id,
                    pixiv_illust_id=str(5000 + work_id),
                    artist_id=1,
                    title=f"Tag Work {work_id}",
                    type="illust",
                    page_count=1,
                    posted_at=REFERENCE - timedelta(minutes=work_id),
                    downloaded_at=REFERENCE - timedelta(minutes=work_id),
                    time_basis="utc",
                )
            )
            session.add(ArchiveIntent(pixiv_illust_id=str(5000 + work_id)))
        session.flush()
        for work_id, tags in cases:
            for tag in tags:
                session.add(WorkTag(work_id=work_id, tag=tag))
    try:
        yield library
    finally:
        database.close()


@contextmanager
def api_client(library):
    reading = ReadingSessions(library)
    runtime = SimpleNamespace(
        database=library.database,
        library=library,
        reading=reading,
    )
    app = FastAPI()
    app.include_router(create_router(lambda: runtime))
    try:
        with TestClient(app, base_url="http://localhost") as client:
            yield client
    finally:
        reading.stop()


def test_tag_match_mode_projection_and_statement_paths(tag_library):
    with api_client(tag_library) as client:
        for extra in ("", "&show_hidden=1"):
            any_ids = [item["id"] for item in client.get(f"/api/library?tags=A,B{extra}").json()["items"]]
            assert any_ids == [1, 2, 3, 4]

            all_ab = [item["id"] for item in client.get(f"/api/library?tags=A,B&tag_mode=all{extra}").json()["items"]]
            assert all_ab == [3, 4]

            all_abc = [item["id"] for item in client.get(f"/api/library?tags=A,B,C&tag_mode=all{extra}").json()["items"]]
            assert all_abc == [4]

            single_all = [item["id"] for item in client.get(f"/api/library?tags=A&tag_mode=all{extra}").json()["items"]]
            assert single_all == [1, 3, 4]

            empty_all = client.get(f"/api/library?tags=&tag_mode=all{extra}").json()["items"]
            assert empty_all == []

            excl_any = [item["id"] for item in client.get(f"/api/library?tags_exclude=A&tag_mode=any{extra}").json()["items"]]
            assert excl_any == [2, 3, 4, 5]

            excl_all = [item["id"] for item in client.get(f"/api/library?tags_exclude=A&tag_mode=all{extra}").json()["items"]]
            assert excl_all == [2, 5, 6]

            bad = client.get(f"/api/library?tags=A,B&tag_mode=xor{extra}")
            assert bad.status_code == 422


def test_tag_match_mode_reading_session_and_cursors(tag_library):
    manifest = tag_library.reading_manifest(LibraryFilter(tags=("A", "B"), tag_mode="all"))
    assert [item["work_id"] for item in manifest] == [3, 4]

    with api_client(tag_library) as client:
        page1 = client.get("/api/library/cursor?tags=A,B&tag_mode=all&limit=1").json()
        assert [item["id"] for item in page1["items"]] == [3]
        assert client.get("/api/library/counts?tags=A,B&tag_mode=all").json()["total"] == 2
        assert page1["has_more"] is True

        page2 = client.get(
            "/api/library/cursor",
            params={"tags": "A,B", "tag_mode": "all", "limit": 1, "cursor": page1["next_cursor"]},
        ).json()
        assert [item["id"] for item in page2["items"]] == [4]
        assert page2["has_more"] is False

        mismatch = client.get(
            "/api/library/cursor",
            params={"tags": "A,B", "tag_mode": "any", "limit": 1, "cursor": page1["next_cursor"]},
        )
        assert mismatch.status_code == 422

        session = client.post("/api/reading-sessions?tags=A,B&tag_mode=all")
        assert session.status_code == 200
        assert session.json()["total"] == 2


def test_tag_match_mode_saved_scopes_and_validation(tag_library):
    with api_client(tag_library) as client:
        created = client.post(
            "/api/library/scopes",
            json={
                "name": "同时满足AB",
                "filters": {
                    "tags": ["A", "B"],
                    "tag_mode": "all",
                },
            },
        )
        assert created.status_code == 200
        scope = created.json()["item"]
        assert scope["filters"]["tag_mode"] == "all"

        legacy = client.post(
            "/api/library/scopes",
            json={
                "name": "默认或匹配",
                "filters": {"tags": ["A", "B"]},
            },
        )
        assert legacy.status_code == 200
        assert legacy.json()["item"]["filters"]["tag_mode"] == "any"

        listed = client.get("/api/library/scopes").json()["items"]
        assert [s["filters"]["tag_mode"] for s in listed] == ["all", "any"]

        invalid = client.post(
            "/api/library/scopes",
            json={"name": "坏模式", "filters": {"tags": ["A"], "tag_mode": "xor"}},
        )
        assert invalid.status_code == 422
