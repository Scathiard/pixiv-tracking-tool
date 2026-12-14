"""Artist browsing and cross-device order using an isolated synthetic catalogue."""
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.core.database import ArchiveDatabase
from src.core.library import Library
from src.core.models import ApplicationState, Artist, TrackingPolicy, Work
from src.routes.archive_api import create_router


@pytest.fixture
def artists(tmp_path):
    database = ArchiveDatabase.create(tmp_path / "artists.db")
    with database.write() as session:
        for i in range(1, 56):
            session.add(Artist(id=i, pixiv_user_id=str(2000+i), name=f"Artist {i:02}",
                               added_at=datetime(2026, 1, 1 if i > 1 else 2)))
        session.add(Artist(id=56, pixiv_user_id="3030", name="Artist 03", account="local_x",
                           avatar_path="art/face.png", added_at=datetime(2026, 1, 1)))
        session.flush()
        session.add(TrackingPolicy(artist_id=56, mode="paused"))
        session.add(Work(artist_id=56, pixiv_illust_id="700", title="test"))
    app = FastAPI()
    runtime = SimpleNamespace(database=database, library=Library(database), media_access=Mock())
    app.include_router(create_router(lambda: runtime))
    with TestClient(app) as client:
        yield client, runtime
    database.close()


def test_sort_filter_and_compact_contract(artists):
    client, _ = artists

    def ids(**query):
        response = client.get("/api/artists", params=query)
        assert response.status_code == 200
        return [row["id"] for row in response.json()["items"]]

    assert ids(limit=3) == [1, 56, 55]
    assert ids(sort="added_desc", offset=50) == [7, 6, 5, 4, 3, 2]
    assert ids(sort="added_asc", offset=50) == [52, 53, 54, 55, 56, 1]
    assert ids(sort="name", limit=4) == [1, 2, 3, 56]
    assert ids(sort="custom", compact=1, limit=4) == [1, 2, 3, 56]
    assert ids(q="local_x") == ids(q="3030") == ids(q="https://www.pixiv.net/en/users/3030") == [56]
    assert ids(q="Artist 03") == [56, 3]
    assert client.get("/api/artists?sort=random").status_code == 422


def test_lightweight_order_and_versioned_save(artists, monkeypatch):
    client, runtime = artists
    path = "/api/artists/order"
    with monkeypatch.context() as patch:
        patch.setattr(runtime.library, "_artist_views", lambda *_: pytest.fail("loaded full profiles"))
        first = client.get(path).json()
    assert len(first["items"]) == 56
    assert first["items"][-2] == {"id": 56, "name": "Artist 03", "pixiv_id": "3030",
        "mode": "paused", "work_count": 1, "avatar": "/images/art/face.png", "added_at": "2026-01-01T00:00:00"}
    runtime.media_access.publish.assert_called_once()
    with runtime.database.write() as session:
        session.delete(session.get(Artist, 4))
        session.add(Artist(id=57, pixiv_user_id="9999", name="New"))
    proposal = [56, 56, 4, 12345, 3] + [row["id"] for row in first["items"]]
    change = {"ids": proposal, "expected_version": first["order_version"]}
    result = client.put(path, json=change).json()
    expected = [56, 3, 2, *range(5, 56), 1, 57]
    assert result["ids"] == expected and result["order_version"] != first["order_version"]
    stale = client.put(path, json={**change, "ids": []})
    assert stale.status_code == 409
    assert "其他设备" in stale.json()["detail"]
    assert [v["id"] for v in client.get(path).json()["items"]] == expected
    with runtime.database.read() as session:
        assert session.get(ApplicationState, "cfg:artist_order_v1").value["ids"] == expected
    for offset in (0, 50):
        page = client.get("/api/artists", params={"offset": offset, "sort": "custom"}).json()
        assert [v["id"] for v in page["items"]] == expected[offset:offset+50]
    assert [v["id"] for v in client.get("/api/artists?sort=custom&q=Artist%2003").json()["items"]] == [56, 3]


def test_list_format_ignores_stale_ids_and_appends_new_artists(artists):
    client, runtime = artists
    with runtime.database.write() as session:
        session.add(ApplicationState(key="cfg:artist_order_v1", value=[9, 5, 999, 9]))
    assert [v["id"] for v in client.get("/api/artists/order").json()["items"]][:4] == [9, 5, 2, 3]
    assert client.put("/api/artists/order", json={"ids": [1]}).json()["ids"] == list(range(1, 57))
