"""Durable, account-scoped Pixiv bookmark operations.

User writes and background reads have separate single-worker lanes. Persisted
intents recovered after a restart are resolved by readback only.
"""
from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import timedelta
from threading import Condition, Event, RLock
import time
from uuid import UUID, uuid4

from sqlalchemy import func, select

from .models import ApplicationState, ArchiveIntent, BookmarkOperation, RemoteBookmark, Work, utcnow

VERIFIED_SOURCES = ("readback", "metadata", "write", "bookmark_sync")


def bookmark_snapshot(bookmark, operation=None, account_id=None, work_id=None,
                      fresh=False, account_epoch=0):
    """Serialize one already-loaded fact and latest operation without querying."""
    verified = bool(bookmark and bookmark.source in VERIFIED_SOURCES
                    and bookmark.account_id)
    other_account = bool(verified and account_id is not None and bookmark.account_id != account_id)
    cached = bool(bookmark and bookmark.value is not None and
                  (not verified or not fresh or account_id is None or
                   bookmark.account_id != account_id))
    operation_is_current = bool(operation and (
        not bookmark or operation.version >= bookmark.version) and
        (account_id is None or operation.account_id is None or
         operation.account_id == account_id))
    preserve_confirmed = bool(operation_is_current and operation.kind == "refresh"
                              and operation.status == "unconfirmed" and verified and not other_account)
    status = ("confirmed" if preserve_confirmed else
              operation.status if operation_is_current else
              "unconfirmed" if other_account else "confirmed" if verified else "idle")
    error = (None if preserve_confirmed else
             operation.error if operation_is_current else bookmark.error if bookmark else None)
    if operation_is_current and error == "写入结果不确定，回读未确认":
        action = "收藏" if operation.desired else "取消收藏"
        error = (f"{action}失败；旧记录未保存具体原因" if status == "failed" else
                 "暂时无法确认 Pixiv 上的收藏状态，已保留上次确认的状态")
    return {
        "work_id": work_id if work_id is not None else (
            bookmark.work_id if bookmark else operation.work_id if operation else None),
        "operation_id": operation.id if operation_is_current else None,
        "status": status,
        "desired": operation.desired if operation_is_current else None,
        "kind": operation.kind if operation_is_current else None,
        "value": bookmark.value if bookmark and not other_account else None,
        "confirmed_at": bookmark.confirmed_at.isoformat() + "Z" if verified and bookmark.confirmed_at else None,
        "error": error,
        "version": bookmark.version if bookmark else operation.version if operation else 0,
        "cached": cached,
        "verified": verified,
        "fact_account_id": bookmark.account_id if verified else None,
        "current_account_id": account_id,
        "account_epoch": account_epoch,
        "already_in_state": bool(operation_is_current and operation.phase == "already_in_state"),
    }


class BookmarkService:
    def __init__(self, database, remote, max_workers=4, max_pending=128,
                 is_available=None, current_account=None, fresh_seconds=45,
                 clock=None, auto_refresh_seconds=15, recent_sync_cooldown_seconds=30):
        self.database = database
        self.remote = remote
        self.max_workers = max_workers
        self.max_pending = max_pending
        # Runtime supplies connection readiness; tests with an injected remote
        # can omit it because that remote is ready from construction.
        self._is_available = is_available or (lambda: True)
        self._current_account = current_account
        self._fresh_seconds = fresh_seconds
        self._auto_refresh_seconds = auto_refresh_seconds
        self._recent_sync_cooldown_seconds = recent_sync_cooldown_seconds
        self._clock = clock or time.monotonic
        self._fresh = OrderedDict()
        self._last_account_id = None
        self._observed_account_id = None
        # Microseconds fit JavaScript's safe integer range and order responses
        # across server restarts as well as account switches within a process.
        self._account_epoch = time.time_ns() // 1000
        self._lock = RLock()
        self._idle = Condition(self._lock)
        self._submitting = 0
        self._recovering = False
        self._callbacks = 0
        self._write_executor = None
        self._refresh_executor = None
        self._latest_auto_refresh_work_id = None
        self._auto_refresh_ids = set()
        self._known_operations = {}
        self._sync_future = None
        self._last_sync = {}
        self._futures = set()
        self._scheduled_ids = set()
        self._scheduled_works = {}
        # Only operations accepted in this process may still send their write.
        # Persisted operations discovered at startup are always readback-only.
        self._live_writes = set()
        self._accepting = True
        self._stopping = Event()

    def start(self):
        with self._lock:
            if self._write_executor is not None:
                return
            self._stopping.clear()
            self._write_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="bookmark-write")
            self._refresh_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="bookmark-refresh")
        self.reconcile_pending()

    def reconcile_pending(self):
        """Wake persisted intents only when a remote connection is ready.

        Recovery always schedules readback-only work, regardless of whether the
        original operation reached its write phase before shutdown.
        """
        with self._lock:
            available = self._is_available()
            if self._write_executor is None or not self._accepting or not available:
                if not available:
                    self._fresh.clear()
                return 0
        return self._refill_recovery()

    def mark_disconnected(self):
        """Drop in-process confidence when Runtime knows the connection ended."""
        with self._lock:
            self._fresh.clear()
            self._last_account_id = None

    def request_recent_sync(self, *, cooldown=False):
        """Queue one bounded background scan; foreground calls share a 30s gate."""
        account, _ = self._account_context()
        with self._lock:
            if (self._refresh_executor is None or not self._accepting
                    or self._stopping.is_set() or not self._is_available()):
                return {"scheduled": False}
            if self._sync_future is not None and not self._sync_future.done():
                return {"scheduled": False}
            if cooldown and self._clock() - self._last_sync.get(account, float("-inf")) < self._recent_sync_cooldown_seconds:
                return {"scheduled": False, "cooldown": True}
            self._last_sync[account] = self._clock()
            future = self._refresh_executor.submit(self.sync_recent_bookmarks)
            self._sync_future = future
            self._futures.add(future)
        future.add_done_callback(lambda done, acct=account: self._recent_sync_done(done, acct))
        return {"scheduled": True}

    def _recent_sync_done(self, future, account=None):
        # No UI success is inferred from this opportunistic background scan.
        # Failed/offline scans leave the watermark untouched and may retry later.
        if account is not None and (future.cancelled() or future.exception() is not None):
            with self._lock:
                self._last_sync.pop(account, None)
        with self._idle:
            self._futures.discard(future)
            self._idle.notify_all()

    def sync_recent_bookmarks(self, max_pages=2):
        """Import positive facts only; absence from a short feed proves nothing."""
        if self._stopping.is_set() or not self._is_available():
            return 0
        account = self._account_id()
        account_context = self._account_context()
        started_at = utcnow()
        with self.database.read() as session:
            setting = session.get(ApplicationState, "cfg:bookmark_watermark_v1")
            stored = setting.value if setting and isinstance(setting.value, dict) else {}
            watermark = stored.get("illust_id") if stored.get("account_id") == account else None
            if watermark and not session.scalar(select(RemoteBookmark.work_id).join(Work).where(
                    Work.pixiv_illust_id == watermark, RemoteBookmark.value.is_(True),
                    RemoteBookmark.account_id == account, RemoteBookmark.source.in_(VERIFIED_SOURCES)
                    ).limit(1)):
                watermark = None
        ids, newest, cursor = [], None, None
        for _ in range(max(0, min(2, int(max_pages)))):
            if self._stopping.is_set() or self._account_context() != account_context:
                return 0
            page = self.remote.get_user_bookmarks(account, restrict="public", max_bookmark_id=cursor)
            if self._account_id() != account or self._account_context() != account_context:
                return 0
            items = page.get("items", page.get("illusts", []))
            page_ids = [str(item.get("illust_id", item.get("id", ""))) for item in items]
            page_ids = [value for value in page_ids if value.isdigit()]
            if newest is None and page_ids:
                newest = page_ids[0]
            ids.extend(page_ids)
            if watermark and watermark in page_ids:
                break
            cursor = page.get("next_max_bookmark_id")
            if cursor is None:
                break
        if not ids or self._stopping.is_set() or self._account_context() != account_context:
            return 0
        applied = []
        with self.database.write() as session:
            session.info["bookmark_only_write"] = True
            if self._account_context() != account_context:
                return 0
            works = list(session.scalars(select(Work).where(Work.pixiv_illust_id.in_(set(ids)),
                ~Work.pixiv_illust_id.in_(select(ArchiveIntent.pixiv_illust_id).where(
                    ArchiveIntent.mode == "suppressed")))))
            work_ids = [work.id for work in works]
            pending = set(session.scalars(select(BookmarkOperation.work_id).where(
                BookmarkOperation.work_id.in_(work_ids), BookmarkOperation.kind == "write",
                BookmarkOperation.status == "pending")))
            facts = {fact.work_id: fact for fact in session.scalars(select(RemoteBookmark).where(
                RemoteBookmark.work_id.in_(work_ids)))}
            for work in works:
                fact = facts.get(work.id)
                if work.id in pending or fact and fact.confirmed_at and fact.confirmed_at >= started_at:
                    continue
                if fact and fact.value is True and fact.account_id == account and fact.source in VERIFIED_SOURCES:
                    continue
                if fact is None:
                    fact = RemoteBookmark(work_id=work.id, version=0)
                    session.add(fact)
                fact.version += 1
                fact.value, fact.account_id, fact.source = True, account, "bookmark_sync"
                fact.confirmed_at, fact.error = utcnow(), None
                applied.append((work.id, fact.version))
            setting = session.get(ApplicationState, "cfg:bookmark_watermark_v1")
            value = {"account_id": account, "illust_id": newest}
            if setting is None:
                session.add(ApplicationState(key="cfg:bookmark_watermark_v1", value=value))
            else:
                setting.value = value
        for work_id, version in applied:
            self._mark_fresh(work_id, version, account, expected_context=account_context)
        with self._lock:
            self._last_sync[account] = self._clock()
        return len(applied)

    def _account_context(self):
        with self._lock:
            try:
                current = (self._current_account() if self._current_account is not None
                           else self._last_account_id)
            except Exception:
                current = None
            current = str(current) if current is not None else None
            if current != self._observed_account_id:
                self._observed_account_id = current
                self._account_epoch = max(time.time_ns() // 1000, self._account_epoch + 1)
            return current, self._account_epoch

    def _mark_fresh(self, work_id, version, account_id, *, expected_context=None):
        with self._lock:
            if expected_context is not None and self._account_context() != expected_context:
                return
            current = self._current_account() if self._current_account is not None else account_id
            if current is None or str(current) != str(account_id):
                return
            marker = self._fresh.get(work_id)
            if marker is not None and marker[0] > version:
                return
            self._last_account_id = str(account_id)
            self._fresh[work_id] = (version, str(account_id),
                                    self._clock() + self._fresh_seconds)
            self._fresh.move_to_end(work_id)
            while len(self._fresh) > 4096:
                self._fresh.popitem(last=False)

    def _fresh_account_for(self, work_id, version):
        with self._lock:
            try:
                available = self._is_available()
            except Exception:
                available = False
            if not available:
                self._fresh.clear()
                return None
            if self._current_account is None:
                current = self._last_account_id
            else:
                try:
                    current = self._current_account()
                except Exception:
                    current = None
            marker = self._fresh.get(work_id)
            if not marker or not current or marker[0] != version or marker[1] != str(current):
                return None
            if marker[2] <= self._clock():
                self._fresh.pop(work_id, None)
                return None
            self._fresh.move_to_end(work_id)
            return str(current)

    def snapshot(self, bookmark, operation=None, work_id=None):
        """Keep durable account facts separate from short-lived remote freshness."""
        identity = work_id if work_id is not None else (
            bookmark.work_id if bookmark else operation.work_id if operation else None)
        version = bookmark.version if bookmark else operation.version if operation else 0
        account, epoch = self._account_context()
        fresh_account = self._fresh_account_for(identity, version) if identity is not None else None
        result = bookmark_snapshot(bookmark, operation, account_id=account,
                                   work_id=identity, fresh=fresh_account == account and account is not None,
                                   account_epoch=epoch)
        operation_is_current = operation is not None and (
            bookmark is None or operation.version >= bookmark.version) and (
            account is None or operation.account_id is None or operation.account_id == account)
        if operation_is_current and operation.status in ("failed", "unconfirmed"):
            result["cached"] = result["value"] is not None
        return result

    def request_stop(self):
        self._stopping.set()
        with self._lock:
            self._accepting = False
            futures = list(self._futures)
        # Cancel only calls that have not entered a worker. Their durable pending
        # intent stays available for readback-only recovery at next startup.
        for future in futures:
            future.cancel()

    def stop(self, timeout=5.0):
        deadline = None if timeout is None else time.monotonic() + timeout
        def remaining():
            return None if deadline is None else max(0, deadline - time.monotonic())
        with self._idle:
            executors = (self._write_executor, self._refresh_executor)
            self._accepting = False
            if not self._idle.wait_for(lambda: not self._submitting and not self._recovering and not self._callbacks,
                                       timeout=remaining()):
                return False
            active = {future for future in self._futures if not future.done()}
        if active and wait(active, timeout=remaining()).not_done:
            return False
        for executor in executors:
            if executor is not None:
                executor.shutdown(wait=True, cancel_futures=self._stopping.is_set())
        with self._lock:
            self._write_executor = self._refresh_executor = None
            self._live_writes.clear()
            self._fresh.clear()
            self._last_account_id = None
        return True

    def accept_submissions(self, accepting: bool):
        with self._lock:
            self._accepting = bool(accepting)

    def busy(self):
        with self._lock:
            # Dormant persisted intents are safe to carry in a SQLite snapshot.
            # Scheduled work is not: the caller must retain DB/lease until it exits.
            return bool(self._submitting or self._recovering or self._callbacks or self._scheduled_ids or any(
                not future.done() for future in self._futures))

    def _schedule(self, operation_id, readback_only=False):
        with self._lock:
            if self._write_executor is None or not self._accepting:
                return False
            known = self._known_operations.pop(operation_id, None)
        work_id, kind = known if known is not None else (None, None)
        if work_id is None or kind is None or kind == "write":
            with self.database.read() as session:
                operation = session.get(BookmarkOperation, operation_id)
                if operation is None or operation.status != "pending":
                    return False
                work_id = operation.work_id
                kind = operation.kind
                if kind == "write" and session.scalar(select(BookmarkOperation.id).where(
                        BookmarkOperation.work_id == work_id,
                        BookmarkOperation.kind == "write",
                        BookmarkOperation.status == "pending",
                        BookmarkOperation.version < operation.version).limit(1)):
                    return False
        with self._lock:
            if (self._write_executor is None or not self._accepting
                    or operation_id in self._scheduled_ids
                    or sum(not future.done() for future in self._futures) >= self.max_pending
                    or readback_only and self._submitting):
                return False
            self._scheduled_ids.add(operation_id)
            self._scheduled_works[operation_id] = work_id
            readback_only = readback_only and operation_id not in self._live_writes
            executor = self._write_executor if kind == "write" and not readback_only else self._refresh_executor
            future = executor.submit(self._run, operation_id, readback_only)
            self._futures.add(future)
        # A completed Future calls its callback immediately. Register after
        # leaving the memory lock: recovery/finishing may need a DB connection.
        future.add_done_callback(lambda completed: self._done(operation_id, completed))
        return True

    def _done(self, operation_id, future):
        with self._lock:
            self._callbacks += 1
            self._futures.discard(future)
            self._scheduled_ids.discard(operation_id)
            self._scheduled_works.pop(operation_id, None)
            self._live_writes.discard(operation_id)
            self._auto_refresh_ids.discard(operation_id)
            recover = self._accepting and self._write_executor is not None and self._is_available()
        try:
            if not future.cancelled() and future.exception() is not None:
                try:
                    self._finish(operation_id, "unconfirmed", "收藏核对意外中断")
                except Exception:
                    # The persisted pending intent remains readback-only on restart.
                    pass
            if recover:
                self._refill_recovery()
        finally:
            with self._idle:
                self._callbacks -= 1
                self._idle.notify_all()

    def _refill_recovery(self):
        """Bound queued recovery work as well as active threads."""
        with self._lock:
            # A Future is complete before its callback runs. Such a callback
            # still counts toward safe shutdown, but cannot occupy a pending
            # slot and turn a newly accepted write into recovery-only work.
            room = self.max_pending - sum(not future.done() for future in self._futures)
            if room <= 0 or self._recovering or self._submitting or not self._accepting:
                return 0
            self._recovering = True
            scheduled = tuple(self._scheduled_ids)
        try:
            with self.database.read() as session:
                query = select(BookmarkOperation.id).where(BookmarkOperation.status == "pending")
                if scheduled:
                    query = query.where(BookmarkOperation.id.not_in(scheduled))
                pending = session.scalars(query.order_by(BookmarkOperation.created_at).limit(room)).all()
            return sum(self._schedule(identity, readback_only=True) for identity in pending)
        finally:
            with self._idle:
                self._recovering = False
                self._idle.notify_all()

    @staticmethod
    def _request_id(value):
        try:
            return str(UUID(str(value)))
        except (TypeError, ValueError, AttributeError) as exc:
            raise ValueError("request_id 必须是 UUID") from exc

    def submit(self, work_id, desired, request_id, expected_account_id=None):
        if type(desired) is not bool:
            raise ValueError("desired 必须是布尔值")
        request_id = self._request_id(request_id)
        if expected_account_id is not None:
            account, _ = self._account_context()
            if not account or account != str(expected_account_id):
                raise ValueError("当前 Pixiv 账号已变化，请核对后重试")
        return self._enqueue(work_id, desired, request_id, "write", expected_account_id)

    def refresh(self, work_id, automatic=False):
        if automatic:
            account, _ = self._account_context()
            with self.database.read() as session:
                work = session.get(Work, work_id)
                if work is None:
                    raise LookupError("作品不存在")
                fact, operation = self._state_records(session, work_id)
                from .source_status import availability_snapshot
                availability = availability_snapshot(
                    (work.source_metadata or {}).get("remote_availability"), account
                ) or {}
                source_blocked = (
                    availability.get("effective") is True
                    and availability.get("state") in ("unavailable", "private", "deleted")
                )
                cached = (source_blocked or not account or not self._is_available() or
                    fact and fact.source in VERIFIED_SOURCES and
                    fact.account_id == account and fact.confirmed_at and
                    timedelta(0) <= utcnow() - fact.confirmed_at <
                    timedelta(seconds=self._auto_refresh_seconds))
            if cached:
                return self.snapshot(fact, operation, work_id=work_id)
            with self._lock:
                self._latest_auto_refresh_work_id = work_id
        return self._enqueue(work_id, None, str(uuid4()), "refresh", automatic=automatic)

    def _enqueue(self, work_id, desired, request_id, kind, expected_account_id=None, automatic=False):
        with self._lock:
            if not self._accepting:
                raise RuntimeError("当前正在切换图库，暂不接收收藏操作")
            if self._write_executor is None:
                raise RuntimeError("收藏服务尚未启动")
            self._submitting += 1
        try:
            return self._persist_submission(work_id, desired, request_id, kind, expected_account_id, automatic)
        finally:
            with self._idle:
                self._submitting -= 1
                self._idle.notify_all()
                refill = not any(not future.done() for future in self._futures)
            if refill:
                self._refill_recovery()

    def _persist_submission(self, work_id, desired, request_id, kind, expected_account_id, automatic=False):
        operation_id = None
        with self.database.write() as session:
            operation_id = self._enqueue_in_session(session, work_id, desired, request_id, kind, expected_account_id)
            records = self._state_records(session, work_id)
        if operation_id is not None:
            with self._lock:
                self._known_operations[operation_id] = (work_id, kind)
                if automatic:
                    self._auto_refresh_ids.add(operation_id)
                if kind == "write":
                    self._live_writes.add(operation_id)
            self._schedule(operation_id)
        return self.snapshot(*records, work_id=work_id)

    def _enqueue_in_session(self, session, work_id, desired, request_id, kind, expected_account_id):
        existing = session.scalar(select(BookmarkOperation).where(
            BookmarkOperation.request_id == request_id))
        if existing:
            if (existing.work_id != work_id or existing.desired != desired or existing.kind != kind
                    or expected_account_id is not None and existing.account_id != str(expected_account_id)):
                raise ValueError("request_id 已用于另一项收藏操作")
            return None
        work = session.get(Work, work_id)
        if work is None:
            raise LookupError("作品不存在")
        intent = session.get(ArchiveIntent, work.pixiv_illust_id)
        if intent is not None and intent.mode == "suppressed":
            raise LookupError("作品已从本地存档删除")
        existing = session.scalar(select(BookmarkOperation).where(
            BookmarkOperation.work_id == work_id,
            BookmarkOperation.status == "pending").order_by(
            BookmarkOperation.version.desc()).limit(1))
        if existing:
            if expected_account_id is not None and existing.account_id != str(expected_account_id):
                if existing.account_id is not None:
                    raise ValueError("另一账号的收藏操作尚未核对，请稍后重试")
            # Reads may share a pending operation; a refresh can never serve as
            # the receipt for a deliberate write. Distinct write targets queue
            # behind the earlier operation, while repeats remain idempotent.
            if kind == "refresh" or existing.kind == "write" and existing.desired == desired:
                return None
        pending_statement = select(func.count()).select_from(BookmarkOperation).where(
            BookmarkOperation.status == "pending")
        if kind == "write":
            pending_statement = pending_statement.where(BookmarkOperation.kind == "write")
        pending_total = session.scalar(pending_statement)
        if pending_total >= self.max_pending:
            raise RuntimeError("收藏操作繁忙，请稍后重试")
        session.info["bookmark_only_write"] = True
        fact = session.get(RemoteBookmark, work_id)
        if fact is None:
            fact = RemoteBookmark(work_id=work_id, value=None,
                                  source="legacy_cache", version=0)
            session.add(fact)
        fact.version += 1
        operation = BookmarkOperation(
            request_id=request_id, work_id=work_id, desired=desired,
            kind=kind, version=fact.version, status="pending", phase="queued",
            account_id=str(expected_account_id) if expected_account_id is not None else None)
        session.add(operation)
        session.flush()
        return operation.id

    def state(self, work_id):
        with self.database.read() as session:
            if session.get(Work, work_id) is None:
                raise LookupError("作品不存在")
            records = self._state_records(session, work_id)
        return self.snapshot(*records, work_id=work_id)

    def _state_records(self, session, work_id):
        fact = session.get(RemoteBookmark, work_id)
        operation = session.scalar(select(BookmarkOperation).where(
            BookmarkOperation.work_id == work_id).order_by(
            BookmarkOperation.version.desc(), BookmarkOperation.created_at.desc()).limit(1))
        return fact, operation

    def operation(self, operation_id):
        with self.database.read() as session:
            item = session.get(BookmarkOperation, operation_id)
            if item is None:
                raise LookupError("收藏操作不存在")
            fact = session.get(RemoteBookmark, item.work_id)
        result = self.snapshot(fact, item, work_id=item.work_id)
        result.update({"id": item.id, "request_id": item.request_id,
                       "kind": item.kind, "phase": item.phase,
                       "read_attempts": item.read_attempts,
                       "created_at": item.created_at.isoformat() + "Z"})
        result.update({"operation_id": item.id, "status": item.status,
                       "desired": item.desired, "error": item.error,
                       "version": item.version})
        return result

    def begin_observation(self, work_id):
        """Reserve a version before a remote metadata request begins."""
        return self.begin_observations([work_id]).get(work_id)

    def begin_observations(self, work_ids):
        """Reserve versions for a page in one transaction before network work."""
        with self.database.write() as session:
            return self._begin_observations(session, work_ids)

    def _begin_observations(self, session, work_ids):
        """Reserve using an explicitly owned transaction; no I/O or cache publication."""
        session.info["bookmark_only_write"] = True
        ids = list(dict.fromkeys(work_ids))
        results = {work_id: None for work_id in ids}
        for start in range(0, len(ids), 900):
            batch = ids[start:start + 900]
            existing = set(session.scalars(select(Work.id).where(Work.id.in_(batch))))
            pending = set(session.scalars(select(BookmarkOperation.work_id).where(
                BookmarkOperation.work_id.in_(batch), BookmarkOperation.status == "pending")))
            facts = {fact.work_id: fact for fact in session.scalars(
                select(RemoteBookmark).where(RemoteBookmark.work_id.in_(batch)))}
            for work_id in batch:
                if work_id not in existing or work_id in pending:
                    continue
                fact = facts.get(work_id)
                if fact is None:
                    fact = RemoteBookmark(work_id=work_id, value=None,
                                          source="legacy_cache", version=0)
                    session.add(fact)
                fact.version += 1
                results[work_id] = fact.version
        return results

    def apply_observation(self, work_id, value, account_id, version, source="metadata"):
        if type(value) is not bool or not account_id or version is None:
            return False
        account_context = self._account_context()
        if self._current_account is not None and account_context[0] != str(account_id):
            return False
        with self.database.write() as session:
            applied = (self._account_context() == account_context and
                self._apply_observation(session, work_id, value, account_id, version, source))
        if applied:
            self._mark_fresh(work_id, version, account_id, expected_context=account_context)
        return applied

    def _apply_observation(self, session, work_id, value, account_id, version, source="metadata"):
        """Apply durable facts only; the transaction owner publishes freshness after commit."""
        if type(value) is not bool or not account_id or version is None:
            return False
        if self._current_account is not None and self._account_context()[0] != str(account_id):
            return False
        fact = session.get(RemoteBookmark, work_id)
        if fact is None or fact.version != version:
            return False
        if session.scalar(select(BookmarkOperation.id).where(
                BookmarkOperation.work_id == work_id,
                BookmarkOperation.status == "pending").limit(1)):
            return False
        session.info["bookmark_only_write"] = True
        fact.value, fact.account_id, fact.source = value, str(account_id), source
        fact.confirmed_at, fact.error = utcnow(), None
        return True

    def _run(self, operation_id, readback_only):
        from ..request_policy import AccountChanged, RequestDeferred, ShutdownRequested
        from .read_control import LocalReadError
        try:
            for pressure_attempt in range(3):
                try:
                    self._run_active(operation_id, readback_only)
                    return
                except LocalReadError:
                    if self._stopping.wait(.1 * (pressure_attempt + 1)):
                        return
            self._finish(operation_id, "unconfirmed", "本地读取繁忙，收藏状态待确认")
        except ShutdownRequested:
            # A write may already have reached Pixiv: retain pending for a
            # readback on restart, never mark it successful or replay the write.
            return
        except (AccountChanged, RequestDeferred):
            self._finish(operation_id, "unconfirmed", "账号或连接状态变化，收藏状态待确认")

    def _run_active(self, operation_id, readback_only):
        if self._stopping.is_set() or readback_only and not self._is_available():
            return
        with self.database.read() as session:
            item = session.get(BookmarkOperation, operation_id)
            if item is None or item.status != "pending":
                return
            work = session.get(Work, item.work_id)
            pixiv_id = work.pixiv_illust_id if work else None
            expected_account, desired, kind = item.account_id, item.desired, item.kind
            work_id = item.work_id
            readback_only = readback_only or item.write_started_at is not None
            fact = session.get(RemoteBookmark, work_id)
            needs_read = (fact is None or fact.value is None or fact.source not in VERIFIED_SOURCES
                or session.scalar(select(BookmarkOperation.id).where(
                    BookmarkOperation.work_id == work_id, BookmarkOperation.kind == "refresh",
                    BookmarkOperation.status == "pending").limit(1)) is not None)
            previous = session.scalar(select(BookmarkOperation).where(
                BookmarkOperation.work_id == work_id, BookmarkOperation.version < item.version
                ).order_by(BookmarkOperation.version.desc()).limit(1))
            needs_read = needs_read or previous is not None and previous.status == "unconfirmed"
        with self._lock:
            superseded = (operation_id in self._auto_refresh_ids and
                self._latest_auto_refresh_work_id != work_id)
        if superseded:
            self._finish(operation_id, "unconfirmed", None)
            return
        if pixiv_id is None or self._is_suppressed(pixiv_id):
            self._finish(operation_id, "failed", "作品已从本地存档删除")
            return
        try:
            account = self._account_id()
            if expected_account and account != expected_account:
                self._finish(operation_id, "unconfirmed", "账号已变化，收藏状态待确认")
                return
        except Exception:
            if readback_only and not self._is_available():
                return
            self._finish(operation_id, "unconfirmed", "无法确认当前账号")
            return
        # A fact from another account is never a confirmed starting state.
        needs_read = needs_read or fact is None or fact.account_id != account
        account_context = self._account_context()
        if expected_account != account:
            with self.database.write() as session:
                item = session.get(BookmarkOperation, operation_id)
                if item.status != "pending" or self._stopping.is_set():
                    return
                item.account_id = account
        if kind == "refresh" or readback_only:
            try:
                value = self._read_once(operation_id, pixiv_id, account)
            except Exception:
                if readback_only and not self._is_available():
                    return
                value = None
            if self._account_context() != account_context:
                self._finish(operation_id, "unconfirmed", "账号已变化，收藏状态待确认")
            elif type(value) is bool:
                if kind == "write" and value != desired:
                    self._record_readback(operation_id, value, account, expected_context=account_context)
                    self._finish(operation_id, "unconfirmed", "恢复核对与原目标不同，请重试收藏操作")
                else:
                    self._confirm(operation_id, value, account, expected_context=account_context)
            else:
                self._finish(operation_id, "unconfirmed", "暂时无法确认 Pixiv 上的收藏状态，已保留上次确认的状态")
            return
        if needs_read:
            try:
                value = self._read_once(operation_id, pixiv_id, account)
            except Exception:
                value = None
            if self._account_context() != account_context:
                self._finish(operation_id, "unconfirmed", "账号已变化，收藏状态待确认")
                return
            if type(value) is bool and value == desired:
                self._confirm(operation_id, value, account, phase="already_in_state",
                    expected_context=account_context)
                return
        self._run_write(operation_id, pixiv_id, desired, account, account_context)

    def _read_once(self, operation_id, pixiv_id, account):
        with self.database.write() as session:
            item = session.get(BookmarkOperation, operation_id)
            item.phase, item.read_attempts = "readback", item.read_attempts + 1
            work_id = item.work_id
        if self._stopping.is_set():
            from ..request_policy import ShutdownRequested
            raise ShutdownRequested()
        if self._account_id() != account:
            from ..request_policy import AccountChanged
            raise AccountChanged()
        with self._lock:
            if operation_id in self._auto_refresh_ids and self._latest_auto_refresh_work_id != work_id:
                return None
        if hasattr(self.remote, "read_bookmark_bound"):
            try:
                value = self.remote.read_bookmark_bound(pixiv_id, account)
            except Exception as exc:
                if getattr(exc, "failure_code", None) != "api_token_refreshed":
                    raise
                if self._stopping.is_set():
                    from ..request_policy import ShutdownRequested
                    raise ShutdownRequested() from exc
                if self._account_id() != account:
                    from ..request_policy import AccountChanged
                    raise AccountChanged() from exc
                value = self.remote.read_bookmark_bound(pixiv_id, account)
        else:
            value = self.remote.read_bookmark(pixiv_id)
        if self._account_id() != account:
            from ..request_policy import AccountChanged
            raise AccountChanged()
        return value

    def _run_write(self, operation_id, pixiv_id, desired, account, account_context):
        from ..request_policy import AccountChanged, ShutdownRequested
        attempt = 0
        while attempt < 3:
            if self._stopping.is_set():
                raise ShutdownRequested()
            if self._account_context() != account_context or self._account_id() != account:
                raise AccountChanged()
            if self._is_suppressed(pixiv_id):
                self._finish(operation_id, "failed", "作品已从本地存档删除")
                return
            with self.database.write() as session:
                item = session.get(BookmarkOperation, operation_id)
                if item.status != "pending":
                    return
                item.phase, item.write_started_at = "writing", utcnow()
            try:
                if attempt and hasattr(self.remote, "retry_write_bookmark"):
                    self.remote.retry_write_bookmark(pixiv_id, desired, account)
                elif hasattr(self.remote, "write_bookmark"):
                    self.remote.write_bookmark(pixiv_id, desired, account)
                elif desired:
                    self.remote.add_bookmark(pixiv_id, restrict="public")
                else:
                    self.remote.delete_bookmark(pixiv_id)
            except (AccountChanged, ShutdownRequested):
                raise
            except Exception as exc:
                status = getattr(exc, "status", None)
                code = getattr(exc, "failure_code", None)
                transient = (status == 429 or status is not None and status >= 500
                    or code in ("api_network", "api_write_unconfirmed", "api_rate_limit")
                    or getattr(exc, "retryable", False)
                    or isinstance(exc, (ConnectionError, TimeoutError)))
                sent = getattr(exc, "request_sent", True)
                if not sent or transient and attempt < 2:
                    base_delay = (1.5, 3.0)[min(attempt, 1)]
                    retry_after = getattr(exc, "retry_after", None)
                    delay = max(base_delay, retry_after if isinstance(retry_after, (int, float)) else 0)
                    if self._stopping.wait(delay):
                        raise ShutdownRequested()
                    if sent:
                        attempt += 1
                    continue
                reason = getattr(exc, "user_message", None)
                if not isinstance(reason, str) or not reason:
                    reason = (f"请求未成功（{status}）" if status is not None else "网络连接失败，请稍后重试")
                self._finish(operation_id, "failed", f"{'收藏' if desired else '取消收藏'}失败：{reason}")
                return
            if self._account_context() != account_context or self._account_id() != account:
                raise AccountChanged()
            # A successful POST is authoritative. A lagging detail replica must
            # never overwrite it, and no readback follows this branch.
            self._confirm(operation_id, desired, account, source="write", phase="done",
                expected_context=account_context)
            return

    def _is_suppressed(self, pixiv_id):
        with self.database.read() as session:
            intent = session.get(ArchiveIntent, pixiv_id)
            return intent is not None and intent.mode == "suppressed"

    def _account_id(self):
        value = self.remote.get_account_id()
        if isinstance(value, bool) or not isinstance(value, (str, int)) or not str(value).strip():
            raise RuntimeError("无法确认账号")
        if self._current_account is None:
            with self._lock:
                self._last_account_id = str(value)
        return str(value)

    def _record_readback(self, operation_id, value, account, expected_context=None):
        with self.database.write() as session:
            session.info["bookmark_only_write"] = True
            if expected_context is not None and self._account_context() != expected_context:
                return
            item = session.get(BookmarkOperation, operation_id)
            fact = session.get(RemoteBookmark, item.work_id)
            if item.status != "pending" or fact.version != item.version:
                return
            fact.value, fact.account_id, fact.source = value, account, "readback"
            fact.confirmed_at, fact.error = utcnow(), None

    def _confirm(self, operation_id, value, account, source="readback", phase="finished", expected_context=None):
        with self.database.write() as session:
            session.info["bookmark_only_write"] = True
            item = session.get(BookmarkOperation, operation_id)
            fact = session.get(RemoteBookmark, item.work_id)
            if item.status != "pending":
                return
            if expected_context is not None and self._account_context() != expected_context:
                item.status, item.phase, item.error = "unconfirmed", "finished", "账号已变化，收藏状态待确认"
                item.finished_at = utcnow()
                return
            # A queued newer intent reserves a version before this read ends.
            # Finish this operation without publishing its older fact over it.
            current = fact.version == item.version
            if current:
                fact.value, fact.account_id, fact.source = value, account, source
                fact.confirmed_at, fact.error = utcnow(), None
            item.status, item.phase, item.error = "confirmed", phase, None
            item.finished_at = utcnow()
            confirmed = (item.work_id, item.version)
        if current:
            self._mark_fresh(*confirmed, account)

    def _finish(self, operation_id, status, error):
        with self.database.write() as session:
            item = session.get(BookmarkOperation, operation_id)
            if item is None or item.status != "pending":
                return
            item.status, item.phase, item.error = status, "finished", error
            item.finished_at = utcnow()
            work_id, version = item.work_id, item.version
        with self._lock:
            marker = self._fresh.get(work_id)
            if marker is not None and marker[0] == version:
                self._fresh.pop(work_id, None)
