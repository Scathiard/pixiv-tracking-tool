"""Lane workers, round admission, window scanning, and pause/control state."""
from __future__ import annotations

import threading
import time
from collections import deque
from contextlib import ExitStack, contextmanager
from datetime import datetime

from sqlalchemy import and_, case, event, exists, func, or_, select, tuple_
from sqlalchemy.orm import aliased

from ...version import __build__
from .. import diagnostics
from ..models import ApplicationState, Asset, Derivative, Operation, OperationItem, TaskRound, Work
from ..read_control import LocalReadError
from .contracts import ACTIVE, SETTLED, ShutdownRequested, _now, _task_event, _task_span, log


class TaskSchedulerMixin:
    @property
    def _last_scan_more(self):
        return getattr(self._scan_context, "more", False)

    @_last_scan_more.setter
    def _last_scan_more(self, value):
        self._scan_context.more = value

    def _advance_candidate_cursor(self, key, expected_epoch, after):
        with self._scheduler_lock:
            if self._candidate_epochs.get(key, 0) != expected_epoch:
                return None
            epoch = expected_epoch + 1
            self._candidate_epochs[key] = epoch
            if after is None:
                self._candidate_after.pop(key, None)
            else:
                self._candidate_after[key] = after
            return epoch

    def kind_allowed(self, kind):
        allowed = self.allowed_kinds() if self.allowed_kinds else None
        return allowed is None or kind in allowed

    def _reset_operation_windows_locked(self, key=None):
        keys = (set(self._operation_epochs) | set(self._operation_after)) if key is None else (key,)
        for current in keys:
            self._operation_after.pop(current, None)
            self._operation_epochs[current] = self._operation_epochs.get(current, 0) + 1

    def _advance_operation_cursor(self, key, expected_epoch, after):
        with self._scheduler_lock:
            if self._operation_epochs.get(key, 0) != expected_epoch:
                return False
            self._operation_epochs[key] = expected_epoch + 1
            if after is None:
                self._operation_after.pop(key, None)
            else:
                self._operation_after[key] = after
            return True

    def _publish_controls_after_commit(self, session, *, parents=None, paused=None):
        # Caller-owned transactions can append to an existing child's parents.
        # Publish only committed relationships; callbacks use no SQL/connection.
        key = ("task_controls", id(self))
        changes = session.info.get(key)
        if changes is None:
            changes = session.info[key] = {"parents": {}, "paused": {}}

            def committed(owner):
                pending = owner.info.pop(key, None)
                if pending is None:
                    return
                with self._scheduler_lock:
                    self._control_parents.update(pending["parents"])
                    for ident, value in pending["paused"].items():
                        if value:
                            self._paused_operations.add(ident)
                        else:
                            self._paused_operations.discard(ident)
                    if pending["parents"] or pending["paused"]:
                        self._pause_generation += 1
                        self._pause_cache = None
                    self._reset_operation_windows_locked()
                if pending["parents"] or pending["paused"]:
                    self._clear_byte_attempts(self._effective_paused())
                self._wake.set()

            def rolled_back(owner):
                owner.info.pop(key, None)

            event.listen(session, "after_commit", committed, once=True)
            event.listen(session, "after_rollback", rolled_back, once=True)
        if parents is not None:
            changes["parents"][parents[0]] = tuple(parents[1])
        if paused is not None:
            changes["paused"][paused[0]] = paused[1]

    @staticmethod
    def _paused_closure(paused, parents):
        children = {}
        for child, ancestors in parents.items():
            for ancestor in ancestors:
                children.setdefault(ancestor, []).append(child)
        effective = set(paused)
        pending = deque(paused)
        while pending:
            for child in children.get(pending.popleft(), ()):
                if child not in effective:
                    effective.add(child)
                    pending.append(child)
        return frozenset(effective)

    def _effective_paused(self):
        while True:
            with self._scheduler_lock:
                generation = self._pause_generation
                if self._pause_cache is not None and self._pause_cache[0] == generation:
                    return self._pause_cache[1]
                if not self._paused_operations:
                    effective = frozenset()
                    self._pause_cache = (generation, effective)
                    return effective
                paused = set(self._paused_operations)
                parents = {ident: tuple(values) for ident, values in self._control_parents.items()}
            effective = self._paused_closure(paused, parents)
            with self._scheduler_lock:
                if self._pause_generation == generation:
                    self._pause_cache = (generation, effective)
                    return effective

    def _allowed_query(self, query):
        allowed = self.allowed_kinds() if self.allowed_kinds else None
        return query if allowed is None else query.where(Operation.kind.in_(allowed))

    @staticmethod
    @contextmanager
    def _handler_scope(handler, context):
        with ExitStack() as stack:
            for owner in (getattr(handler, "client", None), getattr(handler, "downloader", None)):
                factory = getattr(type(owner), "task_scope", None)
                if callable(factory):
                    stack.enter_context(factory(owner, context))
            yield

    @staticmethod
    def _needs_planning(operation):
        return (operation.state in ("queued", "planning") or operation.result.get("planning_complete") is False or
                operation.state == "interrupted" and operation.result.get("planning_complete") is not True and
                operation.result.get("inventory_complete") is not True)

    def accept_submissions(self, accepting):
        with self.database.write():
            self._accepting = bool(accepting)

    def automatic_paused(self) -> bool:
        with self.database.read() as session:
            setting = session.get(ApplicationState, "automatic_paused")
            return setting is not None and setting.value is True

    def set_automatic_paused(self, paused: bool) -> bool:
        if type(paused) is not bool:
            raise ValueError("暂停设置必须是布尔值")
        with self.database.write() as session:
            setting = session.get(ApplicationState, "automatic_paused")
            if setting is None:
                session.add(ApplicationState(key="automatic_paused", value=paused))
            else:
                setting.value = paused
            self._publish_controls_after_commit(session)
        self._wake.set()
        return paused

    def operation_paused(self, operation_id):
        # A visible task needs only its own ancestors. Rebuilding the complete
        # descendant closure here made a cold/invalidated status read scale
        # with every unrelated task relationship. The scheduler still uses the
        # shared closure when it actually needs the complete paused set.
        with self._scheduler_lock:
            pending, seen = [operation_id], set()
            while pending:
                ident = pending.pop()
                if ident in seen:
                    continue
                seen.add(ident)
                if ident in self._paused_operations:
                    return True
                pending.extend(self._control_parents.get(ident, ()))
        return False

    @staticmethod
    def _paused_in_transaction(session, operation):
        if operation.pause_requested:
            return True
        for parent_id in operation.result.get("parent_operation_ids", []):
            parent = session.get(Operation, parent_id)
            if parent is not None and parent.pause_requested:
                return True
        return False

    @staticmethod
    def _set_operation_state(operation, state, *, start=False):
        # Parent time records lifecycle events, never per-item display progress.
        # Repeated claims of an already-running parent must not fan out recency.
        first_start = start and operation.started_at is None
        previous_state = operation.state
        if operation.state != state or first_start:
            operation.updated_at = _now()
            if first_start:
                operation.started_at = operation.updated_at
        operation.state = state
        if previous_state != state or first_start:
            _task_event("task.parent_state", operation.id, old_state=previous_state, new_state=state,
                phase=operation.phase, first_start=first_start, persistence="transaction")

    def set_manual_paused(self, operation_id, paused):
        if type(paused) is not bool:
            raise ValueError("暂停设置必须是布尔值")
        _task_event('task.pause_requested', operation_id, paused=paused)
        with self.database.write() as session:
            operation = session.get(Operation, operation_id)
            if operation is None:
                raise KeyError(operation_id)
            if operation.kind != "reconcile" or operation.source != "manual" or operation.state == "finished":
                raise ValueError("只能暂停或继续尚未结束的手动检查并补齐")
            changed = operation.pause_requested != paused
            operation.pause_requested = paused
            if not paused and operation.state == "interrupted":
                self._set_operation_state(operation, "planning" if operation.result.get("planning_complete") is False else "ready")
            if changed:
                operation.updated_at = _now()
            operation.detail = "已请求暂停，当前步骤安全结束后停下" if paused else "已继续，等待处理未完成部分"
            result = {"operation_id": operation_id, "pause_requested": paused, "state": operation.state}
            self._publish_controls_after_commit(session, paused=(operation_id, paused))
        self._wake.set()
        _task_event('task.pause_committed', operation_id, paused=paused, changed=changed)
        return result

    def start(self):
        if any(thread.is_alive() for thread in self._threads):
            return
        self._stop.clear()
        self._threads = [threading.Thread(target=self._worker, args=(lane,),
            name=f"archive-{lane}-{index}", daemon=True)
            for index, lane in enumerate(("check",) * self.check_workers + ("download", "download", "local"))]
        self._thread = self._threads[0]  # Compatibility for older callers.
        for thread in self._threads:
            thread.start()
        _task_event("task.workers_started", worker_count=len(self._threads), check_workers=self.check_workers)
        self._wake.set()

    def request_stop(self):
        # Called directly from the tray: do not wait for an in-flight DB writer.
        self._accepting = False
        self._stop.set()
        self._clear_byte_attempts()
        self._wake.set()
        _task_event("task.stop_requested", worker_count=len(self._threads))

    def stop(self, timeout=5):
        self.request_stop()
        deadline = None if timeout is None else time.monotonic() + timeout
        for thread in self._threads:
            with _task_span("task.worker_join", None, worker=thread.name, timeout_seconds=timeout):
                thread.join(timeout=None if deadline is None else max(0, deadline - time.monotonic()))
        _task_event("task.stop_result", alive_count=sum(thread.is_alive() for thread in self._threads))
        return not any(thread.is_alive() for thread in self._threads)

    def _worker(self, lane):
        _task_event("task.worker_enter", lane=lane)
        while not self._stop.is_set():
            generation = self._wake.snapshot()
            try:
                if not self.database.background_can_advance():
                    diagnostics.aggregate('task.scheduler_wait', lane=lane, reason='pressure')
                    self._wake.wait_since(generation, 0.5)
                    continue
                tick = self._on_idle_tick or (self.maintenance.tick if self.maintenance is not None else None)
                if (lane == "check" and not self.database.background_pressured()
                        and tick is not None and self._maintenance_lock.acquire(blocking=False)):
                    try:
                        tick()
                        self.maintenance_error = None
                    except Exception as exc:
                        self.maintenance_error = type(exc).__name__
                    finally:
                        self._maintenance_lock.release()
                if self.database.reads.active["frontend"] > 0 or self.database.reads.pending["frontend"] > 0:
                    self._stop.wait(0.06)
                if self._step(lane):
                    continue
                # New submissions and dependency settlements wake every lane.
                # Timed retries wake at their deadline; the low-frequency scan
                # covers persisted deadlines and maintenance after restart.
                self._wake.wait_since(generation, 1.0 if self._last_scan_more else 5.0)
            except ShutdownRequested:
                _task_event("task.worker_exit", lane=lane, reason="shutdown")
                return
            except LocalReadError:
                # Local capacity/budget is expected pressure, not corrupt state.
                self._wake.wait_since(generation, 0.5)
            except Exception as exc:
                _task_event("task.worker_error", lane=lane, exception_type=type(exc).__name__)
                self.worker_error = type(exc).__name__
                log.error("任务执行器中断，未完成记录已保留", exc_info=False)
                self._stop.set()
                self._wake.set()
                self._clear_byte_attempts()
        _task_event("task.worker_exit", lane=lane, reason="stop")

    @staticmethod
    def _lane(item):
        if item.phase == "checking" or item.kind in ("metadata_artist", "metadata_work", "bookmark_artist", "bookmark_page", "discover_page", "discover_work"):
            return "check"
        return "download" if item.kind == "download" or item.phase == "downloading" and item.kind not in ("timing", "error") else "local"

    @staticmethod
    def _resource(item):
        target = item.target
        if target.get("asset_id"):
            return ("asset", target["asset_id"])
        if target.get("record_id"):
            return ("derivative", target["record_id"])
        return ("item", item.id)

    def _item_resources(self, session, item):
        resources = {self._resource(item)}
        work_id = item.target.get("work_id")
        if work_id and item.kind.startswith("reconcile_"):
            resources.add(("work", work_id))
            if item.kind in ("reconcile_prepare", "reconcile_pair", "reconcile_snapshot"):
                resources.update(("asset", value) for value in session.scalars(select(Asset.id).where(Asset.work_id == work_id)))
                resources.update(("derivative", value) for value in session.scalars(select(Derivative.id).where(Derivative.work_id == work_id)))
        if work_id and item.kind in ("gif", "thumbnail", "ugoira_pair"):
            work = session.get(Work, work_id)
            if item.kind in ("gif", "ugoira_pair"):
                ids = session.scalars(select(Asset.id).where(Asset.work_id == work_id, Asset.role.in_(("ugoira_zip", "ugoira_timing"))))
                resources.update(("asset", value) for value in ids)
            elif work and work.type == "ugoira":
                ids = session.scalars(select(Derivative.id).where(Derivative.work_id == work_id, Derivative.kind == "gif", Derivative.spec_key == "v1"))
                resources.update(("derivative", value) for value in ids)
            else:
                ids = session.scalars(select(Asset.id).where(Asset.work_id == work_id, Asset.role == "image", Asset.page_index == 0))
                resources.update(("asset", value) for value in ids)
        return resources

    @staticmethod
    def _candidate_window(session, operation, lane, after):
        columns = (OperationItem.id, OperationItem.position, OperationItem.kind,
            OperationItem.phase, OperationItem.lane, OperationItem.depends_on, OperationItem.not_before)
        query = select(*columns).where(OperationItem.operation_id == operation.id,
            OperationItem.state == "pending", OperationItem.position > after)
        if lane == "check" and operation.kind in ("check", "bookmarks"):
            # Discovery handlers deliberately process already fetched works
            # before fetching another page. Reconciliation has no such items.
            check = or_(OperationItem.phase == "checking", OperationItem.kind.in_(
                ("metadata_artist", "metadata_work", "bookmark_artist", "bookmark_page", "discover_page", "discover_work")))
            keys = func.json_each(OperationItem.depends_on).table_valued("value").alias("candidate_dependencies")
            dependency = aliased(OperationItem)
            state = select(dependency.state).where(dependency.operation_id == operation.id,
                dependency.item_key == keys.c.value).correlate(keys).scalar_subquery()
            waiting = exists(select(1).select_from(keys).where(or_(state.is_(None), ~state.in_(SETTLED))).correlate(OperationItem))
            return list(session.execute(query.where(or_(OperationItem.lane == lane,
                and_(OperationItem.lane.is_(None), check)), ~waiting,
                or_(OperationItem.not_before.is_(None), OperationItem.not_before <= _now())).order_by(
                case((OperationItem.kind == "discover_work", 0), else_=1), OperationItem.position).limit(64)))
        # Equality on lane lets the existing composite index supply position
        # order. Separate old/new streams avoid an OR plus full temporary sort.
        current = list(session.execute(query.where(OperationItem.lane == lane).order_by(OperationItem.position).limit(64)))
        legacy = list(session.execute(query.where(OperationItem.lane.is_(None)).order_by(OperationItem.position).limit(64)))
        return sorted(current + legacy, key=lambda item: item.position)[:64]

    def _step(self, lane, round_id=None):
        background_tokens = []
        began = time.perf_counter()
        observation = {'outcome': 'error'}
        try:
            with _task_span("task.scheduler_step", None, lane=lane) as detail:
                try:
                    return self._step_candidate(lane, round_id, background_tokens, observation)
                except BaseException:
                    observation['outcome'] = 'error'
                    raise
                finally:
                    detail.update(observation)
        finally:
            for token in background_tokens:
                self.database.finish_background_step(token)
            diagnostics.aggregate('task.scheduler_poll', duration_ms=(time.perf_counter() - began) * 1000,
                lane=lane, outcome=observation['outcome'])

    def _step_candidate(self, lane, round_id, background_tokens, observation=None):
        """Select a bounded indexed window before entering the atomic claim."""
        observation = {} if observation is None else observation
        if not self.database.background_can_advance():
            observation['outcome'] = 'pressure'
            return False
        started = time.monotonic()
        self._last_scan_more = False
        with self._scheduler_lock:
            planning, checking, resources = set(self._planning), set(self._checking), set(self._resources)
            cursors = dict(self._candidate_after)
            epochs = dict(self._candidate_epochs)
            claim_sequence = self._claim_sequence
            check_turns = dict(self._check_turns)
        if not self._accepting or self._stop.is_set():
            observation['outcome'] = 'stopped'
            return False
        if lane == "check" and round_id is None:
            with self.database.read() as session:
                waiting = self._allowed_query(select(Operation.id).where(
                    Operation.state.in_(("queued", "ready", "planning", "interrupted")),
                    Operation.round_id.is_(None), Operation.pause_requested.is_(False)))
                paused = session.get(ApplicationState, "automatic_paused")
                if paused and paused.value is True:
                    waiting = waiting.where(or_(Operation.source != "automatic", Operation.started_at.is_not(None)))
                admission_pending = session.scalar(waiting.limit(1)) is not None
            if admission_pending:
                with self.database.write() as session:
                    self._claim_round_in_transaction(session, background_tokens=background_tokens)
                if background_tokens:
                    # Round allocation used the one pressure probe. It is a
                    # completed unit, not permission to claim another item.
                    observation['outcome'] = 'round_allocated'
                    return True
        claim = None
        operation_key = (lane, round_id)
        with self._scheduler_lock:
            operation_after = self._operation_after.get(operation_key)
            operation_epoch = self._operation_epochs.get(operation_key, 0)
        paused_ids = self._effective_paused()
        with self.database.read() as session:
            query = self._allowed_query(select(Operation).where(Operation.state.in_(("queued", "planning", "ready", "running", "interrupted")),
                Operation.pause_requested.is_(False)))
            if round_id is not None:
                query = query.where(Operation.round_id == round_id)
            if paused_ids:
                query = query.where(~Operation.id.in_(paused_ids))
            priority = case((Operation.source == "manual", 0), else_=1)
            window = query
            if operation_after is not None:
                window = window.where(tuple_(Operation.last_claim_seq, priority, Operation.created_at, Operation.id) > operation_after)
            scanned = list(session.scalars(window.order_by(Operation.last_claim_seq,
                priority, Operation.created_at, Operation.id).limit(64)))
            operations = list(scanned)
            if claim_sequence % 8 == 7:
                maintenance = session.scalar(query.where(Operation.source == "maintenance",
                    Operation.round_id.is_not(None)).order_by(Operation.last_claim_seq,
                    Operation.created_at, Operation.id).limit(1))
                if maintenance:
                    operations = [maintenance] + [op for op in operations if op.id != maintenance.id][:63]
            paused = session.get(ApplicationState, "automatic_paused")
            candidates = []
            deferred = []
            for operation in operations:
                if self._paused_in_transaction(session, operation):
                    continue
                if lane == "check" and operation.id in planning | checking:
                    continue
                not_before = operation.result.get("planning_not_before")
                if not_before and not_before > _now().isoformat():
                    self._wake.schedule((datetime.fromisoformat(not_before) - _now()).total_seconds())
                    if diagnostics.enabled():
                        diagnostics.aggregate('task.scheduler_wait', lane=lane, reason='planning_deferred')
                plan_ready = (lane == "check" and operation.round_id is not None and self._needs_planning(operation)
                    and not (not_before and not_before > _now().isoformat()))
                if plan_ready:
                    if operation.source == "automatic" and operation.started_at is None and paused and paused.value is True:
                        deferred.append(operation.id)
                        continue
                    if check_turns.get(operation.id, "plan") == "plan":
                        candidates.append(("plan", operation.id))
                        break
                if operation.state == "queued":
                    continue
                if lane == "check" and operation.source == "automatic" and not (paused and paused.value is True) and any(
                    other.source == "automatic" and other.round_id == operation.round_id and other.started_at is None
                    for other in operations):
                    # Freeze every admitted automatic selection before its
                    # batch starts executing. Later pause only affects future batches.
                    continue
                cursor_key = (operation.id, lane)
                after = cursors.get(cursor_key, -1)
                epoch = epochs.get(cursor_key, 0)
                # Bound candidates before dependency checks. Legacy NULL lanes
                # are classified inside the window rather than scanning the
                # whole remaining manifest for an empty channel.
                for _ in range(32):
                    items = self._candidate_window(session, operation, lane, after)
                    if not items:
                        self._advance_candidate_cursor(cursor_key, epoch, None)
                        break
                    after = items[-1].position
                    epoch = self._advance_candidate_cursor(cursor_key, epoch, after)
                    now = _now()
                    delayed = [item for item in items if item.not_before is not None and item.not_before > now]
                    if delayed:
                        self._wake.schedule((min(item.not_before for item in delayed) - now).total_seconds())
                        if diagnostics.enabled():
                            diagnostics.aggregate('task.scheduler_wait', count=len(delayed), lane=lane, reason='item_deferred')
                    eligible = [item for item in items if (item.lane == lane or item.lane is None and self._lane(item) == lane)
                        and (item.not_before is None or item.not_before <= now)]
                    keys = list({key for item in eligible for key in item.depends_on})
                    states = {}
                    for offset in range(0, len(keys), 500):
                        states.update(session.execute(select(OperationItem.item_key, OperationItem.state).where(
                            OperationItem.operation_id == operation.id, OperationItem.item_key.in_(keys[offset:offset + 500]))).all())
                    for candidate in eligible:
                        if any(states.get(key) not in SETTLED for key in candidate.depends_on):
                            continue
                        item = session.get(OperationItem, candidate.id)
                        resource = self._item_resources(session, item)
                        if resource & resources:
                            continue
                        candidates.append(("item", operation.id, item.id, resource))
                        break
                    if candidates:
                        break
                else:
                    self._last_scan_more = True
                # Give planning a turn when the checking window has no ready
                # item. Neither planning nor checking waits for the other to
                # drain its complete manifest, including during cooldown.
                if not candidates and plan_ready:
                    candidates.append(("plan", operation.id))
                if candidates:
                    break
        if not candidates:
            after = ((scanned[-1].last_claim_seq, 0 if scanned[-1].source == "manual" else 1,
                      scanned[-1].created_at, scanned[-1].id) if len(scanned) == 64 else None)
            advanced = self._advance_operation_cursor(operation_key, operation_epoch, after)
            self._last_scan_more = self._last_scan_more or after is not None or not advanced
        # Finalization belongs to planning/item completion and deferred round
        # release below. An empty lane has no state change to commit; a later
        # submission or dependency settlement wakes the workers normally.
        if not candidates and not deferred:
            observation['outcome'] = 'scan_more' if self._last_scan_more else 'no_candidate'
            return False
        write_started = time.monotonic()
        try:
            with self.database.write() as session:
                if not self._accepting or self._stop.is_set():
                    observation['outcome'] = 'stopped'
                    return False
                for operation_id in deferred:
                    operation = session.get(Operation, operation_id)
                    if operation.source == "automatic" and operation.started_at is None:
                        allowed, token = self.database.begin_background_step()
                        if not allowed:
                            observation['outcome'] = 'pressure'
                            return False
                        if token is not None:
                            background_tokens.append(token)
                        previous_round, operation.round_id = operation.round_id, None
                        session.flush()
                        if previous_round:
                            self._finalize_round(session, previous_round)
                        if background_tokens:
                            observation['outcome'] = 'round_released'
                            return True
                for candidate in candidates:
                    operation = session.get(Operation, candidate[1])
                    if (operation is None or operation.state == "finished" or self.operation_paused(operation.id)
                            or self._paused_in_transaction(session, operation) or not self.kind_allowed(operation.kind)):
                        continue
                    if candidate[0] == "plan":
                        not_before = operation.result.get("planning_not_before")
                        if (not self._needs_planning(operation) or
                                not_before and not_before > _now().isoformat()):
                            continue
                        with self._scheduler_lock:
                            if operation.id in self._planning | self._checking:
                                continue
                            if self._check_turns.get(operation.id, "plan") != check_turns.get(operation.id, "plan"):
                                continue
                            allowed, token = self.database.begin_background_step()
                            if not allowed:
                                continue
                            if token is not None:
                                background_tokens.append(token)
                            self._planning.add(operation.id)
                            self._check_turns[operation.id] = "item"
                        self._set_operation_state(operation, "planning", start=True)
                        claim = candidate
                    else:
                        item = session.get(OperationItem, candidate[2])
                        if item.state != "pending" or item.not_before and item.not_before > _now():
                            continue
                        states = dict(session.execute(select(OperationItem.item_key, OperationItem.state).where(
                            OperationItem.operation_id == operation.id, OperationItem.item_key.in_(item.depends_on))).all()) if item.depends_on else {}
                        if any(states.get(key) not in SETTLED for key in item.depends_on):
                            continue
                        resource = self._item_resources(session, item)
                        with self._scheduler_lock:
                            if resource & self._resources or lane == "check" and operation.id in self._planning | self._checking:
                                continue
                            if lane == "check" and self._check_turns.get(operation.id, "plan") != check_turns.get(operation.id, "plan"):
                                continue
                            allowed, token = self.database.begin_background_step()
                            if not allowed:
                                continue
                            if token is not None:
                                background_tokens.append(token)
                            self._resources.update(resource)
                            if lane == "check":
                                self._checking.add(operation.id)
                                self._check_turns[operation.id] = "plan"
                            self._candidate_after.pop((operation.id, lane), None)
                            self._candidate_epochs[operation.id, lane] = self._candidate_epochs.get((operation.id, lane), 0) + 1
                        item.state, item.attempts = "running", item.attempts + 1
                        _task_event("task.item_state", operation.id, item.id, old_state="pending",
                            new_state="running", lane=lane, phase=item.phase, attempts=item.attempts,
                            persistence="transaction")
                        self._set_operation_state(operation, "running", start=True)
                        operation.result = {**operation.result, "lane": lane}
                        claim = ("item", operation.id, item, resource, any(states.get(key) != "succeeded" for key in item.depends_on))
                        self._report_step_in_transaction(session, operation, item.phase, item.unit)
                    with self._scheduler_lock:
                        self._claim_sequence = max(self._claim_sequence, operation.last_claim_seq) + 1
                        sequence = self._claim_sequence
                        self._reset_operation_windows_locked(operation_key)
                    if candidate[0] != "plan":
                        operation.last_claim_seq = sequence
                    break
        except BaseException as exc:
            _task_event("task.claim_rollback", claim[1] if claim else None, lane=lane,
                exception_type=type(exc).__name__)
            if claim is not None:
                with self._scheduler_lock:
                    if claim[0] == "plan":
                        self._planning.discard(claim[1])
                    else:
                        self._resources.difference_update(claim[3])
                        self._checking.discard(claim[1])
                    if lane == "check":
                        if claim[1] in check_turns:
                            self._check_turns[claim[1]] = check_turns[claim[1]]
                        else:
                            self._check_turns.pop(claim[1], None)
            raise
        if claim and claim[0] == "item":
            # Trust the baseline only after the transaction that prepared it
            # committed. Failed writes must leave recovery free to recount.
            with self._scheduler_lock:
                self._validated_phases.add((claim[1], claim[2].phase + ":" + claim[2].unit))
        log.debug("task_claim build=%s lane=%s operation=%s step=%s elapsed_ms=%.3f write_ms=%.3f", __build__, lane,
            claim[1] if claim else "none", claim[2].id if claim and claim[0] == "item" else "plan" if claim else "none",
            (time.monotonic() - started) * 1000, (time.monotonic() - write_started) * 1000)
        if claim is None:
            observation['outcome'] = 'claim_unavailable'
            return False
        observation['outcome'] = 'claimed_' + claim[0]
        _task_event("task.claim_committed", claim[1], claim[2].id if claim[0] == "item" else None,
            lane=lane, claim_type=claim[0], attempts=claim[2].attempts if claim[0] == "item" else None,
            phase=claim[2].phase if claim[0] == "item" else "checking",
            elapsed_ms=(time.monotonic() - started) * 1000,
            write_ms=(time.monotonic() - write_started) * 1000)
        if claim[0] == "plan":
            try:
                self._plan(claim[1])
            except LocalReadError as exc:
                _task_event("task.plan_deferred", claim[1], reason=type(exc).__name__,
                    expected_delay_seconds=0.2)
                self._defer_plan(claim[1], 0.2, "等待本地读取容量")
            finally:
                with self._scheduler_lock:
                    self._planning.discard(claim[1])
            return True
        _, operation_id, item, resource, dependency_failed = claim
        settled = False
        try:
            settled = bool(self._execute_item(operation_id, item, dependency_failed, progress_prepared=True))
        except LocalReadError as exc:
            _task_event("task.item_deferred", operation_id, item.id, reason=type(exc).__name__,
                expected_delay_seconds=0.2, refund_attempt=True)
            self._defer_item(item.id, operation_id, 0.2, "等待本地读取容量", refund_attempt=True)
        finally:
            with self._scheduler_lock:
                self._resources.difference_update(resource)
                self._checking.discard(operation_id)
            if not settled:
                with self.database.write() as session:
                    self._finalize(session, [operation_id])
            self._wake.set()
        return True

    def _claim_round_in_transaction(self, session, *, background_tokens=None):
        paused = session.get(ApplicationState, "automatic_paused")
        query = self._allowed_query(select(Operation).where(Operation.state.in_(("queued", "ready", "planning", "interrupted")),
            Operation.round_id.is_(None), Operation.pause_requested.is_(False)))
        if paused and paused.value is True:
            query = query.where(or_(Operation.source != "automatic", Operation.started_at.is_not(None)))
        waiting = list(session.scalars(query.order_by(case((Operation.source == "manual", 0),
            (Operation.source == "maintenance", 2), else_=1), Operation.created_at, Operation.id).limit(64)))
        with self._scheduler_lock:
            admissions = self._round_admissions
        if any(op.source != "maintenance" for op in waiting):
            if admissions % 2 == 0:
                waiting = [op for op in waiting if op.source != "maintenance"]
            else:
                # Reserve a place even when the bounded foreground window is
                # full. Continuous submissions must not hide maintenance.
                maintenance = session.scalar(query.where(Operation.source == "maintenance")
                    .order_by(Operation.created_at, Operation.id).limit(1))
                if maintenance and all(op.id != maintenance.id for op in waiting):
                    waiting = waiting[:63] + [maintenance]
        if not waiting:
            return None
        if background_tokens is not None:
            allowed, token = self.database.begin_background_step()
            if not allowed:
                return None
            if token is not None:
                background_tokens.append(token)
        with self._scheduler_lock:
            self._round_admissions += 1
        current = TaskRound()
        session.add(current)
        session.flush()
        for op in waiting:
            op.round_id = current.id
        return current.id

    def _claim_round(self):
        tokens = []
        try:
            with self.database.write() as session:
                eligible_rounds = self._allowed_query(select(Operation.round_id).where(Operation.state.in_(ACTIVE)))
                current = session.scalar(select(TaskRound).where(TaskRound.state.in_(("planning", "running")),
                    TaskRound.id.in_(eligible_rounds)).order_by(TaskRound.created_at))
                return current.id if current else self._claim_round_in_transaction(session, background_tokens=tokens)
        finally:
            for token in tokens:
                self.database.finish_background_step(token)

    def run_round(self) -> bool:
        """Synchronous driver used by isolated callers; production uses lane workers."""
        if not self._run_lock.acquire(blocking=False):
            return False
        try:
            round_id = self._claim_round()
            if round_id is None:
                return False
            idle_lanes = set()
            while not self._stop.is_set():
                progressed = False
                for lane in ("check", "download", "local"):
                    if lane in idle_lanes:
                        continue
                    handled = self._step(lane, round_id)
                    if handled:
                        progressed = True
                    elif not self._last_scan_more:
                        idle_lanes.add(lane)
                if progressed:
                    idle_lanes.clear()
                with self.database.read() as session:
                    current = session.get(TaskRound, round_id)
                    if current.state == "finished":
                        return True
                if len(idle_lanes) == 3:
                    return False
            return False
        finally:
            self._run_lock.release()
