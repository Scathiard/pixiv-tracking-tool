"""P-14: authoritative writes and bounded, account-scoped background reads."""
from contextlib import contextmanager
from datetime import timedelta
from threading import Event, local
import time
from uuid import uuid4

import pytest
from sqlalchemy import select, text

from src.client import PixivRequestError
from src.core.bookmarks import BookmarkService
from src.core.database import ArchiveDatabase
from src.core.models import ApplicationState, Artist, BookmarkOperation, RemoteBookmark, Work, utcnow


class Remote:
    def __init__(self):
        self.account = "123"
        self.value = False
        self.reads, self.writes, self.pages = [], [], []
        self.feed = []

    def get_account_id(self):
        return self.account

    def read_bookmark_bound(self, pixiv_id, account):
        assert account == self.account
        self.reads.append(pixiv_id)
        return self.value

    def write_bookmark(self, pixiv_id, desired, account):
        assert account == self.account
        self.writes.append((pixiv_id, desired))
        self.value = desired

    def get_user_bookmarks(self, account, restrict="public", max_bookmark_id=None):
        assert account == self.account and restrict == "public"
        self.pages.append(max_bookmark_id)
        return self.feed[len(self.pages) - 1]


@pytest.fixture
def case(tmp_path):
    database = ArchiveDatabase.create(tmp_path / "library.db")
    with database.write() as session:
        session.add(Artist(id=1, pixiv_user_id="10", name="synthetic"))
        session.add_all([Work(id=i, pixiv_illust_id=str(i * 10), artist_id=1, title=str(i)) for i in (1, 2, 3)])
    remote = Remote()
    service = BookmarkService(database, remote, current_account=lambda: remote.account)
    service.start()
    yield database, remote, service
    service.request_stop()
    assert service.stop(timeout=5)
    database.close()


def done(service, receipt):
    deadline = time.monotonic() + 7
    while time.monotonic() < deadline:
        state = service.operation(receipt["operation_id"])
        if state["status"] != "pending":
            return state
        time.sleep(.01)
    pytest.fail("operation did not settle")


def seed(database, work_id=1, value=False):
    with database.write() as session:
        session.add(RemoteBookmark(work_id=work_id, value=value, source="metadata",
            account_id="123", confirmed_at=utcnow(), version=1))


def test_confirmed_write_never_reads_lagging_detail(case):
    database, remote, service = case
    seed(database)
    remote.read_bookmark_bound = lambda *_: pytest.fail("read after confirmed write")
    state = done(service, service.submit(1, True, str(uuid4()), expected_account_id="123"))
    assert state["status"] == "confirmed" and state["value"] is True
    assert state["phase"] == "done" and remote.writes == [("10", True)]
    with database.read() as session:
        assert session.get(RemoteBookmark, 1).source == "write"
        assert session.execute(text("SELECT favorite FROM read_work_order WHERE work_id=1")).scalar() == 1


def test_unknown_click_reads_once_and_reports_already_in_state(case):
    _, remote, service = case
    remote.value = True
    receipt = service.submit(1, True, str(uuid4()))
    result = done(service, receipt)
    assert result["status"] == "confirmed" and result["already_in_state"] is True
    assert service.state(1)["already_in_state"] is True
    assert remote.reads == ["10"] and remote.writes == []


def test_unknown_opposite_reads_once_then_writes_without_readback(case):
    _, remote, service = case
    state = done(service, service.submit(1, True, str(uuid4())))
    assert state["status"] == "confirmed" and state["value"] is True
    assert remote.reads == ["10"] and remote.writes == [("10", True)]


@pytest.mark.parametrize("status,attempts", [(429, 3), (503, 3), (404, 1), (401, 1)])
def test_bounded_write_retry_preserves_prior_confirmed_fact(case, monkeypatch, status, attempts):
    database, remote, service = case
    seed(database)
    waits = []
    monkeypatch.setattr(service._stopping, "wait", lambda delay: waits.append(delay) or False)
    def reject(*args):
        remote.writes.append(args)
        raise PixivRequestError(status, "synthetic rejection", retryable=status in (429, 503))
    remote.write_bookmark = reject
    result = done(service, service.submit(1, True, str(uuid4())))
    assert result["status"] == "failed" and result["value"] is False
    assert len(remote.writes) == attempts and remote.reads == []
    assert waits == ([1.5, 3.0] if attempts == 3 else [])


def test_refresh_lane_does_not_block_click_and_stale_read_cannot_overwrite_write(case):
    database, remote, service = case
    entered, release = Event(), Event()
    def read(pixiv_id, account):
        remote.reads.append(pixiv_id)
        if len(remote.reads) == 1:
            entered.set()
            assert release.wait(4)
        return False
    remote.read_bookmark_bound = read
    refresh = service.refresh(1, automatic=True)
    try:
        assert entered.wait(2)
        result = done(service, service.submit(1, True, str(uuid4())))
        assert result["status"] == "confirmed" and remote.writes == [("10", True)]
        release.set()
        done(service, refresh)
        assert service.state(1)["value"] is True
    finally:
        release.set()


def test_lifo_skips_middle_automatic_refresh_before_http(case):
    _, remote, service = case
    entered, release = Event(), Event()
    def read(pixiv_id, account):
        remote.reads.append(pixiv_id)
        if pixiv_id == "10":
            entered.set()
            assert release.wait(4)
        return False
    remote.read_bookmark_bound = read
    first = service.refresh(1, automatic=True)
    try:
        assert entered.wait(2)
        middle = service.refresh(2, automatic=True)
        latest = service.refresh(3, automatic=True)
        release.set()
        done(service, first)
        done(service, middle)
        done(service, latest)
        assert remote.reads == ["10", "30"]
    finally:
        release.set()


def test_recent_feed_updates_only_local_records_and_account_watermark(case):
    database, remote, service = case
    remote.feed = [{"items": [{"id": 10}, {"id": 999}], "next_max_bookmark_id": "next"},
        {"items": [{"id": 20}], "next_max_bookmark_id": "third"}]
    assert service.sync_recent_bookmarks(max_pages=99) == 2
    assert remote.pages == [None, "next"]
    with database.read() as session:
        assert session.get(RemoteBookmark, 1).source == "bookmark_sync"
        assert session.get(RemoteBookmark, 2).value is True
        assert session.get(RemoteBookmark, 3) is None
        assert session.get(ApplicationState, "cfg:bookmark_watermark_v1").value == {
            "account_id": "123", "illust_id": "10"}
        assert session.execute(text("SELECT count(*) FROM read_model_dirty")).scalar() == 0
    remote.pages.clear()
    assert service.sync_recent_bookmarks() == 0
    assert remote.pages == [None]


def test_late_feed_cannot_override_write_completed_during_network(case):
    database, remote, service = case
    seed(database, value=True)
    entered, release = Event(), Event()
    def feed(*args, **kwargs):
        entered.set()
        assert release.wait(4)
        return {"items": [{"id": 10}]}
    remote.get_user_bookmarks = feed
    try:
        assert service.request_recent_sync()["scheduled"]
        assert entered.wait(2)
        assert done(service, service.submit(1, False, str(uuid4())))["value"] is False
        release.set()
        assert service.stop(timeout=4)
        with database.read() as session:
            assert session.get(RemoteBookmark, 1).value is False
    finally:
        release.set()


def test_foreground_sync_cooldown_deduplicates(case):
    _, remote, service = case
    remote.feed = [{"items": []}]
    assert service.request_recent_sync(cooldown=True)["scheduled"]
    service._sync_future.result(timeout=4)
    assert service.request_recent_sync(cooldown=True) == {"scheduled": False, "cooldown": True}
    assert remote.pages == [None]

def test_sync_rejects_other_account_result_and_does_not_advance_watermark(case):
    database, remote, service = case
    def changed_account(*args, **kwargs):
        remote.account = "999"
        return {"items": [{"id": 10}]}
    remote.get_user_bookmarks = changed_account
    assert service.sync_recent_bookmarks() == 0
    with database.read() as session:
        assert session.get(RemoteBookmark, 1) is None
        assert session.get(ApplicationState, "cfg:bookmark_watermark_v1") is None


def test_bookmark_network_calls_never_hold_sql_sessions(case, monkeypatch):
    database, remote, service = case
    original_read, original_write, original_feed = remote.read_bookmark_bound, remote.write_bookmark, remote.get_user_bookmarks
    original_session_read = database.read
    active_read = local()
    @contextmanager
    def tracked_read():
        with original_session_read() as session:
            active_read.open = True
            try:
                yield session
            finally:
                active_read.open = False
    monkeypatch.setattr(database, "read", tracked_read)
    remote.feed = [{"items": [{"id": 20}]}]
    def outside(method):
        def invoke(*args, **kwargs):
            assert not getattr(active_read, "open", False)
            assert not getattr(database._writer_state, "active", False)
            return method(*args, **kwargs)
        return invoke
    remote.read_bookmark_bound = outside(original_read)
    remote.write_bookmark = outside(original_write)
    remote.get_user_bookmarks = outside(original_feed)
    assert done(service, service.submit(1, True, str(uuid4())))["status"] == "confirmed"
    assert service.sync_recent_bookmarks() == 1


def test_same_account_renewal_keeps_metadata_observation_context(case):
    database, remote, service = case
    version = service.begin_observation(1)
    before = service._account_context()
    remote.token = "renewed-synthetic-token"
    assert service._account_context() == before
    assert service.apply_observation(1, True, "123", version)
    assert service.state(1)["value"] is True

def test_account_switch_does_not_present_previous_account_fact_as_current(case):
    database, remote, service = case
    seed(database, value=True)
    remote.account = "999"
    state = service.state(1)
    assert state["value"] is None and state["status"] == "unconfirmed"
    assert state["fact_account_id"] == "123"
    with database.read() as session:
        assert session.get(RemoteBookmark, 1).value is True

@pytest.mark.parametrize("retry_after,expected_waits", [(None, [1.5, 3.0]), ("9", [9, 3.0])])
def test_real_client_write_retries_send_three_posts_and_honor_server_delay(case, monkeypatch, retry_after, expected_waits):
    from src import auth, client as client_module
    from src.client import PixivClient
    database, remote, service = case
    seed(database)
    client = PixivClient()
    service.remote = client
    monkeypatch.setattr(auth, "_load_token", lambda: {"user_id": "123", "access_token": "synthetic"})
    clock = [100.0]
    waits, posts = [], []
    monkeypatch.setattr(client_module.time, "monotonic", lambda: clock[0])
    for name in ("_last_request", "_api_cooldown_until", "_bookmark_cooldown_until", "_explicit_api_cooldown_until"):
        monkeypatch.setattr(PixivClient, name, 0.0)
    def wait(delay):
        waits.append(delay)
        clock[0] += delay
        return False
    monkeypatch.setattr(service._stopping, "wait", wait)
    class Response:
        def __init__(self, status, headers):
            self.status_code, self.headers = status, headers
        def json(self):
            return {}
    def post(*args):
        posts.append(1)
        return Response(429 if len(posts) < 3 else 200,
            {"Retry-After": retry_after} if len(posts) == 1 and retry_after else {})
    monkeypatch.setattr(client, "_do_post", post)
    receipt = service.submit(1, True, str(uuid4()))
    assert service.stop(timeout=None)
    assert service.operation(receipt["operation_id"])["status"] == "confirmed"
    assert len(posts) == 3 and waits == expected_waits


def test_unsent_client_cooldown_wait_does_not_consume_write_attempt(case, monkeypatch):
    from src import auth, client as client_module
    from src.client import PixivClient
    database, remote, service = case
    seed(database)
    client = PixivClient()
    service.remote = client
    monkeypatch.setattr(auth, "_load_token", lambda: {"user_id": "123", "access_token": "synthetic"})
    clock, waits, posts = [100.0], [], []
    monkeypatch.setattr(client_module.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(PixivClient, "_last_request", 0.0)
    monkeypatch.setattr(PixivClient, "_api_cooldown_until", 0.0)
    monkeypatch.setattr(PixivClient, "_explicit_api_cooldown_until", 0.0)
    monkeypatch.setattr(PixivClient, "_bookmark_cooldown_until", 105.0)
    def wait(delay):
        waits.append(delay)
        clock[0] += delay
        return False
    monkeypatch.setattr(service._stopping, "wait", wait)
    class Response:
        headers = {}
        status_code = 429
        def json(self):
            return {}
    monkeypatch.setattr(client, "_do_post", lambda *args: posts.append(1) or Response())
    receipt = service.submit(1, True, str(uuid4()))
    assert service.stop(timeout=None)
    assert service.operation(receipt["operation_id"])["status"] == "failed"
    assert len(posts) == 3 and waits == [5, 1.5, 3.0]

def test_retry_after_wait_is_interrupted_without_extra_post_or_false_success(case, monkeypatch):
    database, remote, service = case
    seed(database)
    entered = Event()
    original_wait = service._stopping.wait
    def waiting(delay):
        assert delay == 120
        entered.set()
        return original_wait(delay)
    monkeypatch.setattr(service._stopping, "wait", waiting)
    def limited(*args):
        remote.writes.append(args)
        raise PixivRequestError(429, "synthetic retry-after", retry_after=120)
    remote.write_bookmark = limited
    receipt = service.submit(1, True, str(uuid4()))
    assert entered.wait(2)
    service.request_stop()
    assert service.stop(timeout=2)
    assert len(remote.writes) == 1
    with database.read() as session:
        assert session.get(BookmarkOperation, receipt["operation_id"]).status == "pending"
        assert session.get(RemoteBookmark, 1).value is False


def test_automatic_refresh_rechecks_remote_after_15s_cooldown(case):
    database, remote, service = case
    with database.write() as session:
        session.add(RemoteBookmark(work_id=1, value=False, source="write",
            account_id="123", confirmed_at=utcnow() - timedelta(seconds=16), version=1))
    remote.value = True
    receipt = service.refresh(1, automatic=True)
    result = done(service, receipt)
    assert remote.reads == ["10"]
    assert result["status"] == "confirmed" and result["value"] is True
    assert service.state(1)["value"] is True


def test_foreground_sync_allows_retry_after_30s_cooldown(tmp_path):
    database = ArchiveDatabase.create(tmp_path / "sync-cooldown.db")
    with database.write() as session:
        session.add(Artist(id=1, pixiv_user_id="10", name="synthetic"))
        session.add(Work(id=1, pixiv_illust_id="10", artist_id=1, title="1"))
    remote = Remote()
    remote.feed = [{"items": []}, {"items": []}]
    clock = [100.0]
    service = BookmarkService(database, remote, current_account=lambda: remote.account, clock=lambda: clock[0])
    service.start()
    try:
        assert service.request_recent_sync(cooldown=True) == {"scheduled": True}
        service._sync_future.result(timeout=4)
        clock[0] = 129.0
        assert service.request_recent_sync(cooldown=True) == {"scheduled": False, "cooldown": True}
        clock[0] = 130.0
        assert service.request_recent_sync(cooldown=True) == {"scheduled": True}
        service._sync_future.result(timeout=4)
    finally:
        service.request_stop()
        assert service.stop(timeout=5)
        database.close()
