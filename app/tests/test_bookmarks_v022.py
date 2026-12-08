import sqlite3
import time
from threading import Event, Thread
from uuid import uuid4

import pytest

from src.core.bookmarks import BookmarkService, bookmark_snapshot
from src.core.database import ArchiveDatabase
from src.core.models import ArchiveIntent, Artist, BookmarkOperation, RemoteBookmark, Work, utcnow
from src.client import PixivRequestError


class Remote:
    def __init__(self):
        self.account = "123"
        self.value = False
        self.writes = 0
        self.reads = 0
        self.unknown = False
        self.block_write = None

    def get_account_id(self):
        return self.account

    def write_bookmark(self, _pixiv_id, desired, account):
        assert account == self.account
        self.writes += 1
        if self.block_write:
            self.block_write.wait(2)
        self.value = desired

    def read_bookmark_bound(self, _pixiv_id, account):
        assert account == self.account
        self.reads += 1
        return None if self.unknown else self.value


@pytest.fixture
def database(tmp_path):
    db = ArchiveDatabase.create(tmp_path / "isolated.db")
    with db.write() as session:
        artist = Artist(id=1, pixiv_user_id="10", name="Artist")
        session.add(Work(id=2, pixiv_illust_id="20", artist=artist, title="Work"))
    yield db
    db.close()


def wait_result(service, operation_id):
    for _ in range(200):
        result = service.operation(operation_id)
        if result["status"] != "pending":
            return result
        time.sleep(.01)
    pytest.fail("bookmark operation did not finish")


def test_explicit_write_queues_behind_refresh_with_its_own_receipt(database):
    remote = Remote()
    entered, release = Event(), Event()
    original_read = remote.read_bookmark_bound

    def blocked_read(*args):
        entered.set()
        assert release.wait(3)
        return original_read(*args)

    remote.read_bookmark_bound = blocked_read
    service = BookmarkService(database, remote, current_account=lambda: remote.account)
    service.start()
    try:
        refresh = service.refresh(2)
        assert entered.wait(2)
        identity = str(uuid4())
        write = service.submit(2, True, identity, expected_account_id="123")
        assert write["operation_id"] != refresh["operation_id"]
        assert write["kind"] == "write" and write["desired"] is True
        assert remote.writes == 0  # The earlier remote read still owns this work.
        assert service.submit(2, True, identity, expected_account_id="123")["operation_id"] == write["operation_id"]
        release.set()
        assert wait_result(service, refresh["operation_id"])["status"] == "confirmed"
        final = wait_result(service, write["operation_id"])
        assert final["status"] == "confirmed" and final["value"] is True
        assert remote.writes == 1 and remote.reads == 2
    finally:
        release.set()
        assert service.stop()


def test_queued_write_keeps_bound_account_and_never_writes_after_switch(database):
    remote = Remote()
    entered, release = Event(), Event()

    def blocked_read(*_args):
        entered.set()
        assert release.wait(3)
        return False

    remote.read_bookmark_bound = blocked_read
    service = BookmarkService(database, remote, current_account=lambda: remote.account)
    service.start()
    try:
        service.refresh(2)
        assert entered.wait(2)
        queued = service.submit(2, True, str(uuid4()), expected_account_id="123")
        remote.account = "999"
        release.set()
        assert wait_result(service, queued["operation_id"])["status"] == "unconfirmed"
        assert remote.writes == 0
    finally:
        release.set()
        assert service.stop()


def test_restart_serializes_refresh_and_queued_write_as_readback_only(database):
    with database.write() as session:
        session.add(RemoteBookmark(work_id=2, value=None, source="legacy_cache", version=2))
        for identity, version, kind, desired in [
                ("old-refresh", 1, "refresh", None), ("queued-write", 2, "write", True)]:
            session.add(BookmarkOperation(id=identity, request_id=str(uuid4()), work_id=2,
                version=version, kind=kind, desired=desired, account_id="123",
                status="pending", phase="queued"))
    remote = Remote()
    remote.value = True
    service = BookmarkService(database, remote)
    service.start()
    try:
        assert wait_result(service, "old-refresh")["status"] == "confirmed"
        assert wait_result(service, "queued-write")["status"] == "confirmed"
        assert remote.writes == 0 and remote.reads == 2
    finally:
        assert service.stop()


def test_durable_fact_survives_expiry_restart_and_account_switch(database):
    remote = Remote()
    clock = [100.0]
    with database.write() as session:
        session.add(RemoteBookmark(work_id=2, value=True, source="readback",
                                   account_id="123", confirmed_at=utcnow(), version=1))
    service = BookmarkService(database, remote, current_account=lambda: remote.account,
                              clock=lambda: clock[0])
    service.start()
    try:
        initial = service.state(2)
        assert initial["value"] is True and initial["verified"] is True
        assert initial["confirmed_at"].endswith("Z")
        assert initial["fact_account_id"] == initial["current_account_id"] == "123"
        assert initial["cached"] is True
        service._mark_fresh(2, 1, "123")
        assert service.state(2)["cached"] is False
        clock[0] += 46
        expired = service.state(2)
        assert expired["cached"] is True and expired["verified"] is True
        first_epoch = expired["account_epoch"]
    finally:
        assert service.stop()

    restarted = BookmarkService(database, remote, current_account=lambda: remote.account)
    restarted.start()
    try:
        same = restarted.state(2)
        assert same["cached"] is True and same["verified"] is True
        assert same["confirmed_at"].endswith("Z")
        assert same["fact_account_id"] == same["current_account_id"] == "123"
        assert same["account_epoch"] > first_epoch
        remote.account = None
        offline = restarted.state(2)
        assert offline["verified"] is True and offline["current_account_id"] is None
        assert offline["account_epoch"] > same["account_epoch"]
        remote.account = "999"
        switched = restarted.state(2)
        assert switched["fact_account_id"] == "123" and switched["current_account_id"] == "999"
        assert switched["account_epoch"] > offline["account_epoch"]
        assert remote.reads == remote.writes == 0
    finally:
        assert restarted.stop()


def test_automatic_refresh_reuses_recent_same_account_fact_and_manual_forces_read(database):
    remote = Remote()
    remote.value = True
    with database.write() as session:
        session.add(RemoteBookmark(work_id=2, value=True, source="readback",
                                   account_id="123", confirmed_at=utcnow(), version=1))
    service = BookmarkService(database, remote, current_account=lambda: remote.account)
    service.start()
    try:
        reused = service.refresh(2, automatic=True)
        assert reused["value"] is True and reused["operation_id"] is None
        assert remote.reads == remote.writes == 0
        explicit = service.refresh(2)
        assert wait_result(service, explicit["operation_id"])["value"] is True
        assert remote.reads == 1 and remote.writes == 0
    finally:
        assert service.stop()


def test_write_rejects_stale_account_before_creating_intent(database):
    remote = Remote()
    service = BookmarkService(database, remote, current_account=lambda: remote.account)
    service.start()
    try:
        with pytest.raises(ValueError, match="账号已变化"):
            service.submit(2, False, str(uuid4()), expected_account_id="other-account")
        assert service.state(2)["operation_id"] is None
        assert remote.writes == remote.reads == 0
    finally:
        assert service.stop()


def test_unknown_write_preflight_then_post_confirmation_and_duplicate_suppressed(database):
    remote = Remote()
    gate = Event()
    remote.block_write = gate
    service = BookmarkService(database, remote)
    service.start()
    try:
        request_id = str(uuid4())
        first = service.submit(2, True, request_id)
        assert first["value"] is None and first["status"] == "pending"
        assert service.busy()  # A queued or active network operation retains the lease.
        assert service.submit(2, True, request_id)["operation_id"] == first["operation_id"]
        assert service.submit(2, True, str(uuid4()))["operation_id"] == first["operation_id"]
        assert service.state(2)["value"] is None
        gate.set()
        result = wait_result(service, first["operation_id"])
        assert result["status"] == "confirmed" and result["value"] is True
        assert result["confirmed_at"].endswith("Z")
        assert remote.writes == 1 and remote.reads == 1
    finally:
        gate.set()
        assert service.stop()


def test_successful_post_confirms_without_reading_unknown_replica(database):
    remote = Remote()
    with database.write() as session:
        session.add(RemoteBookmark(work_id=2, value=False, source="readback",
                                   account_id="123", version=1))
    remote.unknown = True
    service = BookmarkService(database, remote)
    service.start()
    try:
        result = service.submit(2, True, str(uuid4()))
        final = wait_result(service, result["operation_id"])
        assert final["status"] == "confirmed"
        assert final["value"] is True and final["cached"] is False
        assert remote.writes == 1 and remote.reads == 0
    finally:
        assert service.stop()


def test_old_metadata_response_cannot_override_manual_operation(database):
    remote = Remote()
    gate = Event()
    remote.block_write = gate
    service = BookmarkService(database, remote)
    service.start()
    try:
        old_version = service.begin_observation(2)
        receipt = service.submit(2, True, str(uuid4()))
        assert service.begin_observation(2) is None
        assert not service.apply_observation(2, False, "123", old_version)
        gate.set()
        assert wait_result(service, receipt["operation_id"])["value"] is True
        assert not service.apply_observation(2, False, "123", old_version)
    finally:
        gate.set()
        assert service.stop()


def test_restart_reconciles_without_replaying_write(database):
    with database.write() as session:
        session.add(RemoteBookmark(work_id=2, value=None, source="legacy_cache", version=4))
        session.add(BookmarkOperation(id="pending", request_id=str(uuid4()), work_id=2,
                                      desired=True, kind="write", account_id="123",
                                      status="pending", phase="writing", version=4))
    remote = Remote()
    remote.value = True
    service = BookmarkService(database, remote)
    service.start()
    try:
        assert wait_result(service, "pending")["status"] == "confirmed"
        assert remote.writes == 0 and remote.reads == 1
    finally:
        assert service.stop()


def test_offline_start_keeps_pending_until_connection_ready_then_only_reads(database):
    with database.write() as session:
        session.add(RemoteBookmark(work_id=2, value=None, source="legacy_cache", version=5))
        session.add(BookmarkOperation(id="offline-pending", request_id=str(uuid4()),
                                      work_id=2, desired=True, kind="write",
                                      account_id="123", status="pending",
                                      phase="writing", version=5))
    remote = Remote()
    remote.value = True
    available = False
    service = BookmarkService(database, remote, is_available=lambda: available)
    service.start()
    try:
        assert service.reconcile_pending() == 0
        assert service.operation("offline-pending")["status"] == "pending"
        assert remote.writes == 0 and remote.reads == 0
        available = True
        assert service.reconcile_pending() == 1
        result = wait_result(service, "offline-pending")
        assert result["status"] == "confirmed" and result["value"] is True
        assert remote.writes == 0 and remote.reads == 1
    finally:
        assert service.stop()


def test_dormant_pending_is_not_busy_and_survives_sqlite_snapshot(database, tmp_path):
    with database.write() as session:
        session.add(RemoteBookmark(work_id=2, value=None, source="legacy_cache", version=6))
        session.add(BookmarkOperation(id="move-pending", request_id=str(uuid4()),
                                      work_id=2, desired=True, kind="write",
                                      account_id="123", status="pending",
                                      phase="writing", version=6))
    original_remote = Remote()
    source = BookmarkService(database, original_remote, is_available=lambda: False)
    source.start()
    candidate_path = tmp_path / "snapshot.db"
    try:
        assert not source.busy()
        with sqlite3.connect(database.path) as original, sqlite3.connect(candidate_path) as snapshot:
            original.backup(snapshot)
    finally:
        assert source.stop()
    copied = ArchiveDatabase(candidate_path)
    remote = Remote()
    remote.value = True
    target = BookmarkService(copied, remote)
    target.start()
    try:
        assert wait_result(target, "move-pending")["status"] == "confirmed"
        assert original_remote.writes == 0 and remote.writes == 0
        assert remote.reads == 1
    finally:
        assert target.stop()
        copied.close()


def test_suppressed_work_pending_ends_without_remote_read_or_write(database):
    with database.write() as session:
        session.add(ArchiveIntent(pixiv_illust_id="20", mode="suppressed"))
        session.add(RemoteBookmark(work_id=2, value=None, source="legacy_cache", version=7))
        session.add(BookmarkOperation(id="deleted-pending", request_id=str(uuid4()),
                                      work_id=2, desired=True, kind="write",
                                      account_id="123", status="pending",
                                      phase="writing", version=7))
    remote = Remote()
    service = BookmarkService(database, remote)
    service.start()
    try:
        assert wait_result(service, "deleted-pending")["status"] == "failed"
        assert remote.reads == 0 and remote.writes == 0
        with pytest.raises(LookupError):
            service.submit(2, True, str(uuid4()))
    finally:
        assert service.stop()


def test_fresh_same_account_readback_controls_cached_without_network_on_get(database):
    remote = Remote()
    available = [True]
    now = [100.0]
    service = BookmarkService(database, remote,
        is_available=lambda: available[0], current_account=lambda: remote.account,
        clock=lambda: now[0])
    service.start()
    try:
        receipt = service.submit(2, True, str(uuid4()))
        confirmed = wait_result(service, receipt["operation_id"])
        assert confirmed["status"] == "confirmed"
        assert confirmed["value"] is True and confirmed["cached"] is False
        assert service.state(2)["cached"] is False
        reads = remote.reads
        assert service.operation(receipt["operation_id"])["cached"] is False
        assert remote.reads == reads  # GET remains local-only.
        available[0] = False
        assert service.state(2)["cached"] is True
        available[0] = True
        assert service.state(2)["cached"] is True  # Offline invalidated freshness.
        refreshed = service.refresh(2)
        assert wait_result(service, refreshed["operation_id"])["cached"] is False
        remote.account = "999"
        assert service.state(2)["cached"] is True
        remote.account = "123"
        now[0] += 46
        assert service.state(2)["cached"] is True
    finally:
        assert service.stop()
    restarted = BookmarkService(database, remote,
        is_available=lambda: True, current_account=lambda: remote.account)
    restarted.start()
    try:
        assert restarted.state(2)["cached"] is True
    finally:
        assert restarted.stop()


def test_metadata_observation_gets_same_short_freshness(database):
    remote = Remote()
    now = [50.0]
    service = BookmarkService(database, remote,
        current_account=lambda: remote.account, clock=lambda: now[0])
    service.start()
    try:
        version = service.begin_observation(2)
        assert service.apply_observation(2, True, "123", version)
        state = service.state(2)
        assert state["value"] is True and state["cached"] is False
        now[0] += 45
        assert service.state(2)["cached"] is True
        assert remote.reads == 0 and remote.writes == 0
    finally:
        assert service.stop()


def test_committed_fact_is_readable_while_freshness_publication_waits(database):
    remote = Remote()
    service = BookmarkService(database, remote,
        current_account=lambda: remote.account)
    entered, release, reader_started, reader_done = Event(), Event(), Event(), Event()
    original_mark = service._mark_fresh

    def delayed_mark(*args):
        entered.set()
        assert release.wait(2)
        original_mark(*args)

    service._mark_fresh = delayed_mark
    service.start()
    reader_result = {}
    try:
        receipt = service.submit(2, True, str(uuid4()))
        assert entered.wait(2)  # The confirmed DB transaction has committed.

        def read_state():
            reader_started.set()
            reader_result.update(service.state(2))
            reader_done.set()

        reader = Thread(target=read_state)
        reader.start()
        assert reader_started.wait(1)
        assert reader_done.wait(1)  # Memory publication must not retain the reader's connection.
        assert reader_result["status"] == "confirmed" and reader_result["value"] is True
        assert reader_result["cached"] is True  # Conservative until freshness is published.
        release.set()
        reader.join(2)
        assert reader_done.is_set()
        assert reader_result["status"] == "confirmed"
        assert wait_result(service, receipt["operation_id"])["cached"] is False
    finally:
        release.set()
        assert service.stop()


def test_old_failed_operation_does_not_taint_newer_metadata_fact(database):
    remote = Remote()
    with database.write() as session:
        session.add(RemoteBookmark(work_id=2, value=True, source="metadata",
                                   account_id="123", version=2))
        session.add(BookmarkOperation(id="older-failure", request_id=str(uuid4()),
                                      work_id=2, desired=False, kind="write",
                                      account_id="123", status="failed", phase="finished",
                                      version=1))
    service = BookmarkService(database, remote,
        current_account=lambda: remote.account)
    service.start()
    try:
        service._mark_fresh(2, 2, "123")
        state = service.state(2)
        assert state["status"] == "confirmed" and state["cached"] is False
        assert service.operation("older-failure")["cached"] is False
    finally:
        assert service.stop()


def test_missing_account_fails_closed(database):
    remote = Remote()
    remote.account = None
    service = BookmarkService(database, remote)
    service.start()
    try:
        receipt = service.submit(2, True, str(uuid4()))
        assert wait_result(service, receipt["operation_id"])["status"] == "unconfirmed"
        assert remote.writes == 0
    finally:
        assert service.stop()


def test_account_change_after_write_cannot_confirm_other_account(database):
    remote = Remote()

    def switch(_pixiv_id, _desired, _account):
        remote.writes += 1
        remote.account = "999"

    remote.write_bookmark = switch
    service = BookmarkService(database, remote)
    service.start()
    try:
        receipt = service.submit(2, True, str(uuid4()))
        final = wait_result(service, receipt["operation_id"])
        assert final["status"] == "unconfirmed" and final["value"] is None
        assert remote.writes == 1 and remote.reads == 1
    finally:
        assert service.stop()


def test_explicit_rejection_with_opposite_readback_is_failed_fact(database):
    remote = Remote()

    def reject(_pixiv_id, _desired, _account):
        remote.writes += 1
        raise PixivRequestError(403, "refused")

    remote.write_bookmark = reject
    service = BookmarkService(database, remote)
    service.start()
    try:
        receipt = service.submit(2, True, str(uuid4()))
        final = wait_result(service, receipt["operation_id"])
        assert final["status"] == "failed" and final["value"] is None
        assert final["confirmed_at"] is None and remote.writes == 1
    finally:
        assert service.stop()


@pytest.mark.parametrize("desired", [True, False])
def test_rejected_write_with_unknown_read_has_clear_failure_reason(database, desired):
    remote = Remote()
    remote.unknown = True
    with database.write() as session:
        session.add(RemoteBookmark(work_id=2, value=not desired, source="readback",
                                   account_id="123", confirmed_at=utcnow(), version=1))

    def reject(*_args):
        remote.writes += 1
        raise PixivRequestError(403, "Pixiv 请求未成功（403）")

    remote.write_bookmark = reject
    service = BookmarkService(database, remote)
    service.start()
    try:
        receipt = service.submit(2, desired, str(uuid4()))
        final = wait_result(service, receipt["operation_id"])
        assert final["status"] == "failed"
        assert final["value"] is not desired
        assert ("收藏失败" if desired else "取消收藏失败") in final["error"]
        assert "403" in final["error"]
        assert "不确定" not in final["error"] and "未确认" not in final["error"]
        assert remote.writes == 1 and remote.reads == 0
    finally:
        assert service.stop()


def test_lost_write_response_has_bounded_retries_and_clear_failure(database, monkeypatch):
    remote = Remote()

    def response_lost(_id, desired, _account):
        remote.writes += 1
        remote.value = desired
        raise TimeoutError("synthetic transport failure")

    remote.write_bookmark = response_lost
    service = BookmarkService(database, remote)
    monkeypatch.setattr(service._stopping, "wait", lambda _: False)
    service.start()
    try:
        receipt = service.submit(2, True, str(uuid4()))
        final = wait_result(service, receipt["operation_id"])
        assert final["status"] == "failed" and final["value"] is None
        assert remote.writes == 3 and remote.reads == 1
    finally:
        assert service.stop()


@pytest.mark.parametrize("status", [408, 429, 503, None])
def test_uncertain_write_preserves_fact_and_avoids_technical_wording(database, status, monkeypatch):
    remote = Remote()
    remote.unknown = True
    with database.write() as session:
        session.add(RemoteBookmark(work_id=2, value=False, source="readback",
                                   account_id="123", confirmed_at=utcnow(), version=1))

    def uncertain(*_args):
        remote.writes += 1
        raise PixivRequestError(status, "synthetic uncertainty")

    remote.write_bookmark = uncertain
    service = BookmarkService(database, remote)
    monkeypatch.setattr(service._stopping, "wait", lambda _: False)
    service.start()
    try:
        receipt = service.submit(2, True, str(uuid4()))
        final = wait_result(service, receipt["operation_id"])
        assert final["status"] == "failed" and final["value"] is False
        assert "收藏失败" in final["error"]
        assert "回读" not in final["error"] and "写入" not in final["error"]
        assert remote.writes == (1 if status is None else 3) and remote.reads == 0
    finally:
        assert service.stop()


def test_historical_ambiguous_failure_is_presented_without_rewriting_record():
    fact = RemoteBookmark(work_id=2, value=False, source="readback", account_id="123", version=1)
    operation = BookmarkOperation(id="old", work_id=2, desired=True, version=1, account_id="123",
        status="failed", error="写入结果不确定，回读未确认")
    snapshot = bookmark_snapshot(fact, operation, account_id="123")
    assert snapshot["error"] == "收藏失败；旧记录未保存具体原因"
    assert snapshot["value"] is False
    assert operation.error == "写入结果不确定，回读未确认"


def test_successful_write_does_not_consult_rate_limited_read_replica(database):
    remote = Remote()
    with database.write() as session:
        session.add(RemoteBookmark(work_id=2, value=False, source="readback",
                                   account_id="123", confirmed_at=utcnow(), version=1))

    def limited(*_args):
        remote.reads += 1
        raise PixivRequestError(200, "Pixiv 请求受限", retryable=True,
                                retry_after=300, failure_code="api_rate_limit")

    remote.read_bookmark_bound = limited
    service = BookmarkService(database, remote)
    service.start()
    try:
        receipt = service.submit(2, True, str(uuid4()))
        final = wait_result(service, receipt["operation_id"])
        assert final["status"] == "confirmed" and final["value"] is True
        assert final["error"] is None
        assert remote.writes == 1 and remote.reads == 0
    finally:
        assert service.stop()
