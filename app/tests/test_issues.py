"""Synthetic workbench checks. No external accounts, files or network."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, select

from src.core.artist_tracking import ISSUES_KEY
from src.core.database import ArchiveDatabase
from src.core.issues_config import EXEMPT_KEY, NOTES_KEY
from src.core.library import Library
from src.core.models import ApplicationState, Artist, ArchiveIntent, Asset, Derivative, TrackingPolicy, Work
from src.routes.archive_api import create_router
from test_missing_media_maintenance import archive


def fact(state, account="7"):
    return {"state": state, "confirmed": True, "policy": "source-v2", "account_id": account,
            "deletion_evidence": state == "deleted"}


def client_for(db, queue=None):
    runtime = SimpleNamespace(database=db, library=Library(db), queue=queue, media_access=Mock())
    runtime.library.account_id = "7"
    app = FastAPI()
    app.include_router(create_router(lambda: runtime))
    return TestClient(app), runtime


@pytest.fixture
def catalogue(tmp_path):
    db = ArchiveDatabase.create(tmp_path / "synthetic.db")
    with db.write() as session:
        session.add_all([Artist(id=i, pixiv_user_id=str(i), name=str(i), avatar_path=f"{i}.png")
                         for i in (1, 2, 3)])
        session.flush()
        session.add(TrackingPolicy(artist_id=1, mode="paused"))
        session.add(ApplicationState(key="artist_source:1", value=fact("private")))
        session.add(ApplicationState(key=ISSUES_KEY, value={
            "1": {"auto_paused": True, "pause_reason": "连续 3 轮", "consecutive_unavailable": 3},
            "2": {"consecutive_unavailable": 1}, "3": {"consecutive_unavailable": 0},
            "99": {"consecutive_unavailable": 1}}))
        for i in range(1, 10):
            source = fact("deleted" if i in (1, 3) else "private", "8" if i == 6 else "7")
            work = Work(id=i, artist_id=1, title=f"w{i}", pixiv_illust_id=str(i),
                        caption_state="missing" if i == 3 else "empty",
                        source_metadata={} if i in (5, 9) else {"remote_availability": source})
            work.assets = [Asset(role="image", state="missing" if i in (1, 2, 5, 6, 7)
                                 else "unknown" if i == 8 else "verified", relative_path=f"{i}.png")]
            session.add(work)
        session.flush()
        for i in (1, 2, 3, 5, 6, 7, 8):
            session.add(Derivative(work_id=i, kind="thumbnail", spec_key="v1", state="verified",
                                   relative_path=f"{i}.webp"))
        session.add(ArchiveIntent(pixiv_illust_id="7", mode="suppressed"))
        session.add(ApplicationState(key="maintenance_work:5", value={"reason": "合成失败"}))
    client, runtime = client_for(db)
    with client:
        yield client, runtime
    db.close()


def test_scope_originals_and_derivative_boundary(catalogue):
    client, runtime = catalogue
    path = "/api/issues/overview"
    summary = client.get("/api/issues/summary").json()
    assert "items" not in summary
    assert summary["counts"] == dict(missing=4, partial=2, partial_exempt=0, preserved=2, artists=2, attention_total=8)
    missing = {item["id"]: item for item in client.get(path).json()["items"]}
    assert set(missing) == {4, 5, 6, 9}
    assert missing[5]["failure_reason"] == "合成失败"
    assert missing[4]["local"]["missing"][0]["kind"] == "derivative"
    partial = {item["id"]: item for item in client.get(path+"?tab=partial").json()["items"]}
    assert set(partial) == {1, 2}
    assert partial[1]["availability"]["state"] == "deleted"
    assert partial[2]["availability"]["state"] == "private"
    assert partial[1]["thumbnail"] == "/images/1.webp"
    assert "1.webp" in runtime.media_access.publish.call_args.args[0]
    preserved = client.get(path+"?tab=preserved").json()["items"]
    assert [item["id"] for item in preserved] == [4, 3]
    assert preserved[1]["local"]["missing"][0]["role"] == "caption"
    assert client.get(path+"?limit=101").status_code == 422
    assert client.get(path+"?tab=unknown").status_code == 422


def test_ugoira_timing_is_required_but_gif_is_rebuildable(catalogue):
    client, runtime = catalogue
    with runtime.database.write() as session:
        for identity in (10, 11):
            work = Work(id=identity, artist_id=1, pixiv_illust_id=str(identity), title="animation",
                        type="ugoira", source_metadata={"remote_availability": fact("unavailable")})
            work.assets = [Asset(role="ugoira_zip", state="verified", relative_path="frames.zip"),
                           Asset(role="ugoira_timing", state="missing" if identity == 10 else "verified",
                                 relative_path="timing.json")]
            session.add(work)
    partial = client.get("/api/issues/overview?tab=partial").json()["items"][0]
    assert partial["id"] == 10 and partial["availability"]["state"] == "unavailable"
    assert partial["local"]["missing"][0]["role"] == "ugoira_timing"
    preserved = client.get("/api/issues/overview?tab=preserved").json()["items"][0]
    assert preserved["id"] == 11
    assert "gif" in [slot["role"] for slot in preserved["local"]["missing"]]
    assert client.get("/api/issues/overview").json()["items"][0]["id"] == 11


def test_batch_keep_restore_and_stale_selection(catalogue):
    client, runtime = catalogue
    path = "/api/issues/exempt"
    assert client.post(path, json={"work_ids": [1, 5], "exempt": True}).status_code == 409
    assert client.post(path, json={"work_ids": [], "exempt": True}).status_code == 422
    saved = client.post(path, json={"work_ids": [2, 1, 1], "exempt": True}).json()
    assert saved["counts"]["attention_total"] == 6
    assert saved["counts"]["partial"] == 0 and saved["counts"]["partial_exempt"] == 2
    with runtime.database.read() as session:
        assert session.get(ApplicationState, EXEMPT_KEY).value == {"work_ids": [1, 2]}
    assert client.get("/api/issues/overview?tab=partial").json()["items"] == []
    kept = client.get("/api/issues/overview?tab=partial&include_exempt=true&limit=1&offset=1").json()
    assert kept["total"] == 2 and kept["items"][0]["id"] == 1
    restored = client.post(path, json={"work_ids": [1], "exempt": False}).json()
    assert restored["counts"]["attention_total"] == 7
    assert client.get("/api/library/source-status").json()["total"] == 5


def test_note_survives_tracking_reset_and_source_recovery(catalogue):
    client, runtime = catalogue
    path = "/api/issues/artists/1/note"
    artists = "/api/issues/overview?tab=artists"
    rows = client.get(artists).json()["items"]
    assert [row["id"] for row in rows] == [1, 2]
    assert rows[0]["work_count"] == 8 and rows[0]["partial_count"] == 2
    assert rows[0]["auto_pause_reason"] == "连续 3 轮"
    assert client.put(path, json={"note": "x"*501}).status_code == 422
    assert client.put(path, json={"note": "新主页"}).json()["note"] == "新主页"
    assert client.patch("/api/artists/1/tracking", json={"mode": "active"}).is_success
    row = client.get(artists).json()["items"][0]
    assert row["note"] == "新主页" and not row["auto_pause_reason"]
    with runtime.database.write() as session:
        session.get(ApplicationState, "artist_source:1").value = fact("available")
    assert client.get(artists).json()["total"] == 1
    with runtime.database.read() as session:
        assert session.get(ApplicationState, NOTES_KEY).value["1"]["note"] == "新主页"
    assert client.put(path, json={"note": ""}).json()["note"] == ""
    assert client.put("/api/issues/artists/99/note", json={"note": "x"}).status_code == 404


def test_retention_only_blocks_automatic_remote(tmp_path):
    db, _, queue, download, maintenance, _ = archive(tmp_path)
    try:
        with db.write() as session:
            session.get(Work, 1).source_metadata = {"remote_availability": fact("private")}
        client, _ = client_for(db, queue)
        with client:
            assert client.post("/api/issues/exempt", json={"work_ids": [1], "exempt": True}).is_success
            # Removing the remote block isolates the user exemption from the existing source guard.
            with db.write() as session:
                session.get(Work, 1).source_metadata = {}
            assert maintenance.tick(force=True) == []
            with db.write() as session:
                session.get(Work, 1).source_metadata = {"remote_availability": fact("private")}
            refresh = queue.handlers["repair"]._refresh_work = Mock()
            result = client.post("/api/tasks", json={"kind": "repair", "work_ids": [1]}).json()
            queue.run_round()
            refresh.assert_called_once_with(1, "101", 1)
            assert queue.details(result["operation_id"])["result"]["outcome"] == "succeeded"
            assert len(download.calls) == 1
            with db.write() as session:
                for derivative in session.scalars(select(Derivative)):
                    derivative.state = "missing"
            remote, local, *_ = maintenance._candidates()
            assert 1 not in remote and 1 in local
    finally:
        db.close()


def test_large_catalogue_hydrates_only_requested_page(catalogue):
    client, runtime = catalogue
    db = runtime.database
    with db.write() as session:
        session.execute(Work.__table__.insert(), [
            {"id": i, "artist_id": 2, "pixiv_illust_id": str(i), "title": str(i)}
            for i in range(10, 2010)])
    statements = []

    def record(conn, cursor, statement, parameters, *args):
        statements.append((statement.lower(), parameters))

    event.listen(db.engine, "before_cursor_execute", record)
    try:
        assert client.get("/api/issues/summary").json()["counts"]["missing"] == 2004
        assert not any("read_source_slot_facts" in sql or "read_gallery_cards" in sql for sql, _ in statements)
        statements.clear()
        page = client.get("/api/issues/overview?offset=1500&limit=3").json()
        assert [item["id"] for item in page["items"]] == [509, 508, 507]
        assert [args[0] for sql, args in statements if "read_source_slot_facts" in sql] == [509, 508, 507]
        assert [sorted(args) for sql, args in statements if "read_gallery_cards" in sql] == [[507, 508, 509]]
        keys = [arg for _, args in statements for arg in args if str(arg).startswith("maintenance_work:")]
        assert set(keys) == {"maintenance_work:509", "maintenance_work:508", "maintenance_work:507"}
        assert not any("from works " in sql or "from assets " in sql for sql, _ in statements)
    finally:
        event.remove(db.engine, "before_cursor_execute", record)
