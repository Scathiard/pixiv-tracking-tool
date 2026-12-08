from datetime import timedelta
import io
import pytest
from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select

from src.client import PixivClient, PixivRequestError, _is_restricted_illust_stub
from src.core.archive import ArchiveHandler
from src.core.bookmarks import BookmarkService
from src.core.database import ArchiveDatabase
from src.core.media import Publisher
from src.core.models import ApplicationState, Artist, Operation, TrackingPolicy, Work, utcnow
from src.core.source_status import SourceStatus
from src.core.tasks import TaskQueue
from src.security import NetworkPolicy, RequestBoundaryMiddleware
from src.web import _ApiAndAssetGZipMiddleware


def test_restricted_illust_stub_detected_and_rejected_as_work_private(monkeypatch):
    stub = {
        "id": 10001,
        "title": "",
        "type": "illust",
        "image_urls": {
            "square_medium": "https://s.pximg.net/common/images/limit_unknown_360.png",
            "medium": "https://s.pximg.net/common/images/limit_unknown_360.png",
            "large": "https://s.pximg.net/common/images/limit_unknown_360.png",
        },
        "caption": "",
        "user": {"id": 20001, "name": "synthetic_user", "account": "synthetic_acc"},
        "tags": [],
        "page_count": 1,
        "meta_single_page": {
            "original_image_url": "https://s.pximg.net/common/images/limit_unknown_360.png"
        },
        "meta_pages": [],
        "is_bookmarked": False,
    }
    assert _is_restricted_illust_stub(stub) is True
    client = PixivClient()
    monkeypatch.setattr(client, "_get", lambda *_a, **_k: {"illust": stub})
    with pytest.raises(PixivRequestError) as exc_info:
        client.get_illust_detail(10001)
    assert exc_info.value.failure_code == "work_private"
    assert client.read_bookmark(10001) is None


def test_http_200_deleted_user_and_illust_stubs_raise_unavailable(monkeypatch, tmp_path):
    client = PixivClient()
    monkeypatch.setattr(
        client,
        "_get",
        lambda path, *_a, **_k: (
            {"user": {"id": 0, "name": "", "account": ""}}
            if "user" in path
            else {"illust": {"id": 0, "title": "", "user": {"id": 0, "name": ""}}}
        ),
    )
    with pytest.raises(PixivRequestError) as artist_exc:
        client.get_artist_detail(20001)
    assert artist_exc.value.failure_code == "artist_unavailable"
    assert artist_exc.value.status == 404

    with pytest.raises(PixivRequestError) as work_exc:
        client.get_illust_detail(10001)
    assert work_exc.value.failure_code == "work_unavailable"
    assert work_exc.value.status == 404

    db = ArchiveDatabase.create(tmp_path / "source_stub.db")
    try:
        with db.write() as session:
            artist = Artist(id=1, pixiv_user_id="20001", name="Synthetic Artist")
            work = Work(
                id=1,
                pixiv_illust_id="10001",
                artist=artist,
                title="Synthetic Work",
                page_count=1,
                caption_state="empty",
            )
            session.add_all([artist, work])
        source = SourceStatus(db)
        v_artist = source.begin("artist", 1, "acc-1")
        assert source.apply_failure("artist", 1, artist_exc.value, v_artist, "acc-1") is True
        snap_artist = source.snapshot("artist", 1, "acc-1")
        assert snap_artist["state"] == "unavailable" and snap_artist["effective"] is True

        v_work = source.begin("work", 1, "acc-1")
        assert source.apply_failure("work", 1, work_exc.value, v_work, "acc-1") is True
        snap_work = source.snapshot("work", 1, "acc-1")
        assert snap_work["state"] == "unavailable" and snap_work["effective"] is True
    finally:
        db.close()


def test_incremental_check_watermark_stops_at_known_work_after_multi_page_new_works(tmp_path):
    db = ArchiveDatabase.create(tmp_path / "inc_watermark.db")

    class SyntheticRemote:
        def __init__(self):
            self.pages = {}
            self.calls = []

        def get_account_id(self):
            return "synthetic"

        def get_artist_illusts_page(self, artist, kind, offset):
            self.calls.append((kind, offset))
            return self.pages.get((kind, offset), {"items": [], "next_offset": None})

    class SyntheticDownloader:
        def download(self, url, destination, report=None):
            buf = io.BytesIO()
            Image.new("RGB", (8, 8), "blue").save(buf, "PNG")
            destination.write_bytes(buf.getvalue())

    def make_item(ident, posted=None):
        return {
            "illust_id": str(ident),
            "title": f"work-{ident}",
            "type": "illust",
            "page_count": 1,
            "posted_at": (posted or utcnow()).isoformat(),
            "caption": "",
            "is_bookmarked": False,
            "urls": [{"original": f"https://synthetic.invalid/{ident}.png"}],
        }

    remote = SyntheticRemote()
    bookmarks = BookmarkService(db, remote, current_account=lambda: "synthetic")
    publisher = Publisher(db, tmp_path / "images")
    handler = ArchiveHandler("check", db, publisher, remote, bookmarks=bookmarks)
    repair = ArchiveHandler("repair", db, publisher, remote, SyntheticDownloader(), bookmarks=bookmarks)
    queue = TaskQueue(db, {"check": handler, "repair": repair})
    try:
        with db.write() as session:
            artist = Artist(id=1, pixiv_user_id="10", name="synthetic", last_checked_at=utcnow())
            artist.policy = TrackingPolicy(mode="active")
            session.add(artist)
        old_time = utcnow() - timedelta(days=2)
        handler._save_remote_work(1, make_item(104, old_time))
        with db.write() as session:
            session.add(
                ApplicationState(
                    key="incremental_check:1:illust",
                    value={
                        "mode": "incremental-v1",
                        "checked_at": old_time.isoformat(),
                        "head_id": 104,
                        "anchor_ids": ["104"],
                    },
                )
            )
        # Page 0 has 30 brand-new works (139..110), Page 1 (at overlap offset 27) has 112..105 + known 104, Page 2 should never be called.
        remote.pages = {
            ("illust", 0): {
                "items": [make_item(i) for i in range(139, 109, -1)],
                "next_offset": 30,
            },
            ("illust", 27): {
                "items": [make_item(i) for i in range(112, 103, -1)],
                "next_offset": 57,
            },
            ("illust", 54): {
                "items": [make_item(i, old_time) for i in range(103, 90, -1)],
                "next_offset": None,
            },
        }
        op_id = queue.submit(
            "check", {"artist_ids": [1], "incremental": True}, "手动增量检查", source="manual"
        )["operation_id"]
        for _ in range(150):
            if not any(queue._step(lane) for lane in ("check", "download", "local")):
                break
        with db.read() as session:
            op = session.get(Operation, op_id)
            assert op.result["incremental_check"]["new_works"] == 35
            assert op.result["incremental_check"]["scan_complete"] is True
            state = session.get(ApplicationState, "incremental_check:1:illust").value
            assert state["head_id"] == 139
        assert ("illust", 0) in remote.calls
        assert ("illust", 27) in remote.calls
        assert ("illust", 54) not in remote.calls
    finally:
        queue.stop()
        bookmarks.stop()
        db.close()


def test_gzip_middleware_compresses_api_and_skips_images():
    app = FastAPI()
    app.add_middleware(_ApiAndAssetGZipMiddleware, minimum_size=100, compresslevel=5)

    @app.get("/api/test")
    def api_test():
        return {"payload": "x" * 2000}

    @app.get("/images/test.webp")
    def image_test():
        return PlainTextResponse("y" * 2000, media_type="image/webp")

    with TestClient(app) as client:
        r_api = client.get("/api/test", headers={"Accept-Encoding": "gzip"})
        assert r_api.status_code == 200
        assert r_api.headers.get("content-encoding") == "gzip"

        r_img = client.get("/images/test.webp", headers={"Accept-Encoding": "gzip"})
        assert r_img.status_code == 200
        assert r_img.headers.get("content-encoding") is None


def test_tailscale_ipv6_and_magicdns_allowed():
    policy = NetworkPolicy.from_interfaces(
        [
            ("100.64.0.0", "255.192.0.0"),
            ("fd7a:115c:a1e0::", "ffff:ffff:ffff::"),
        ]
    )
    app = FastAPI()
    app.add_middleware(RequestBoundaryMiddleware, policy=policy)

    @app.get("/api/ping")
    def ping():
        return {"ok": True}

    with TestClient(
        app,
        base_url="http://my-pc.tail1234.ts.net:1919",
        client=("fd7a:115c:a1e0::1234", 40000),
    ) as client:
        r = client.get("/api/ping")
        assert r.status_code == 200 and r.json() == {"ok": True}
