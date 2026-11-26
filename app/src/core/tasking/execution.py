"""Planning execution, item execution, settlement, deferral, and byte progress."""
from __future__ import annotations

import time
from collections import Counter
from datetime import timedelta

from sqlalchemy import event, func, or_, select, true
from sqlalchemy.orm import aliased

from .. import task_read_projection as task_reads
from ..models import Operation, OperationItem, TaskRound
from ..read_control import LocalReadError
from .contracts import (
    AccountChanged,
    ConnectionRequired,
    ItemResult,
    ItemSpec,
    ManualPauseRequested,
    RequestDeferred,
    SETTLED,
    ShutdownRequested,
    TaskContext,
    TaskRemoteRetry,
    _now,
    _task_event,
    _task_span,
    log,
    outcome,
    safe_failure,
)


class TaskExecutionMixin:
    @property
    def byte_progress_generation(self):
        with self._scheduler_lock:
            return self._byte_progress_generation

    def _begin_byte_attempt(self, operation_id, item):
        token = object()
        with self._scheduler_lock:
            self._byte_attempts[item.id] = (operation_id, token, item.attempts, None)
            self._byte_progress_generation += 1
        return token

    def _end_byte_attempt(self, item_id, token):
        with self._scheduler_lock:
            current = self._byte_attempts.get(item_id)
            if current is not None and current[1] is token:
                self._byte_attempts.pop(item_id)
                self._byte_progress_generation += 1

    def _clear_byte_attempts(self, operation_ids=None):
        with self._scheduler_lock:
            removed = [ident for ident, value in self._byte_attempts.items()
                       if operation_ids is None or value[0] in operation_ids]
            for ident in removed:
                self._byte_attempts.pop(ident)
            if removed:
                self._byte_progress_generation += 1

    def _record_byte_progress(self, item_id, token, done, total):
        if (type(done) is not int or done < 0 or
                total is not None and (type(total) is not int or total < 0 or done > total)):
            return
        value = {"id": item_id, "unit": "bytes", "done": done, "total": total}
        with self._scheduler_lock:
            current = self._byte_attempts.get(item_id)
            if current is None or current[1] is not token or self._stop.is_set():
                return
            if current[3] != value:
                self._byte_attempts[item_id] = (*current[:3], value)
                self._byte_progress_generation += 1

    def _merge_byte_progress(self, views, running_items):
        # Call only after returning the foreground read connection. Each copy
        # is bounded by current executions, never by historical operation size.
        with self._scheduler_lock:
            current = {ident: (value[0], value[2], dict(value[3]))
                       for ident, value in self._byte_attempts.items() if value[3] is not None}
        for view in views:
            items = {}
            for ident, attempt in running_items.get(view["id"], ()):
                value = current.get(ident)
                if value is not None and value[0] == view["id"] and value[1] == attempt:
                    items[ident] = value[2]
            view["result"]["current_items"] = items
            if items:
                view["result"]["current_item"] = next(iter(items.values()))
        return views

    def _plan(self, operation_id):
        with self.database.write() as session:
            operation = session.get(Operation, operation_id)
            if not self.kind_allowed(operation.kind):
                return False
            from ..models import ApplicationState
            paused = session.get(ApplicationState, "automatic_paused")
            if (operation.source == "automatic" and operation.state == "queued"
                    and operation.started_at is None and paused is not None and paused.value is True):
                # A pause may arrive after round selection but before this batch starts.
                operation.round_id = None
                return False
            self._set_operation_state(operation, "planning", start=True)
            operation.phase = "checking"
            auth_refreshed_before = bool((operation.result or {}).get("plan_auth_refreshed"))
            operation.result = {**operation.result, "planning_complete": False}
            kind, parameters = operation.kind, operation.parameters
        context = TaskContext(self, operation_id, kind=kind)
        context.allow_token_refresh = not auth_refreshed_before
        failure = None
        try:
            context.checkpoint()
            handler = self.handlers[kind]
            with _task_span("task.plan_handler", operation_id, lane="check", kind=kind), self._handler_scope(handler, context):
                if callable(getattr(handler, "plan_batch", None)):
                    with self.database.read() as session:
                        cursor = dict(session.get(Operation, operation_id).result.get("planning_cursor", {}))
                    batch = handler.plan_batch(parameters, context, cursor)
                    specs, complete = batch.specs, batch.complete
                else:
                    specs, complete = handler.plan(parameters, context), True
            seen = set()
            for spec in specs:
                if spec.key in seen:
                    raise ValueError("清单重复或依赖顺序不合法")
                seen.add(spec.key)
        except (AccountChanged, RequestDeferred, LocalReadError) as exc:
            _task_event("task.plan_deferred", operation_id, reason=type(exc).__name__,
                expected_delay_seconds=getattr(exc, "retry_after", 0.2), requests_sent=context.requests_sent)
            if getattr(context, "auth_refreshed", False):
                with self.database.write() as session:
                    operation = session.get(Operation, operation_id)
                    if operation is not None:
                        operation.result = {**(operation.result or {}), "plan_auth_refreshed": True}
            self._defer_plan(operation_id, getattr(exc, "retry_after", 0.2),
                getattr(exc, "user_message", "等待本地容量或新的账号连接"))
            return False
        except (ShutdownRequested, ManualPauseRequested, ConnectionRequired) as exc:
            _task_event("task.plan_interrupted", operation_id, reason=type(exc).__name__, requests_sent=context.requests_sent)
            with self.database.write() as session:
                operation = session.get(Operation, operation_id)
                self._set_operation_state(operation, "interrupted" if self._stop.is_set() else "planning")
                operation.detail = "退出前已保存进度，下次启动继续" if self._stop.is_set() else "已暂停，清单进度已保存" if self.kind_allowed(kind) else "等待连接 Pixiv，任务进度已保留"
            return False
        except (Exception, TaskRemoteRetry) as exc:
            if not self.kind_allowed(kind):
                return False
            if isinstance(exc, TaskRemoteRetry):
                exc = exc.error
            _task_event("task.plan_error", operation_id, exception_type=type(exc).__name__, requests_sent=context.requests_sent)
            failure = safe_failure(exc)
            if failure.get("retryable"):
                with self.database.read() as session:
                    attempts = session.get(Operation, operation_id).result.get("planning_retry_attempts", 0)
                unsent = failure.get("status") is None and failure.get("failure_code") in ("api_rate_limit", "image_rate_limit")
                if unsent or attempts < 2:
                    _task_event("task.plan_retry_scheduled", operation_id, attempts=attempts,
                        status_code=failure.get("status"), unsent=unsent,
                        expected_delay_seconds=failure.get("retry_after") or 2 ** (attempts + 1))
                    self._defer_plan(operation_id, failure.get("retry_after") or 2 ** (attempts + 1),
                        "远端暂时未响应，清单进度已保存", retry_attempts=attempts + int(not unsent))
                    return False
            complete = True
            specs = [ItemSpec("inventory-failed", "inventory-failed", {}, "checking")]
        with self.database.write() as session:
            operation = session.get(Operation, operation_id)
            operation.result = {**{key: value for key, value in operation.result.items() if key not in ("planning_not_before", "planning_retry_attempts")}, "planning_complete": complete, "planning_cursor": batch.cursor if callable(getattr(self.handlers[kind], "plan_batch", None)) and failure is None else {}, "inventory_complete": complete and failure is None and not operation.result.get("inventory_failed") and not any(
                spec.kind == "error" and spec.phase == "checking" for spec in specs), "inventory": {
                "phase": operation.phase, "unit": operation.phase_unit,
                "done": operation.phase_done, "total": operation.phase_total,
            }}
            self.materialize_in_transaction(session, operation_id, specs)
            if failure:
                for stored in session.scalars(select(OperationItem).where(OperationItem.operation_id == operation_id, OperationItem.item_key == "inventory-failed")):
                    stored.state, stored.result = "failed", failure
            running_item = session.scalar(select(OperationItem.id).where(OperationItem.operation_id == operation_id, OperationItem.state == "running").limit(1))
            self._set_operation_state(operation, "planning" if not complete else "running" if running_item else "ready")
            if not complete:
                with self._scheduler_lock:
                    operation.last_claim_seq = self._claim_sequence
            self._finalize(session, [operation_id])
        _task_event("task.plan_committed", operation_id, spec_count=len(specs), complete=complete,
            failed=failure is not None, requests_sent=context.requests_sent)
        return True

    @staticmethod
    def _item_states(operation_id):
        # Walk distinct state values through the existing operation/state
        # index. DISTINCT itself scans every row on SQLite; successive MIN
        # probes seek once per state and retain even unfamiliar saved states.
        states = select(func.min(OperationItem.state).label("state")).where(
            OperationItem.operation_id == operation_id).cte("item_states", recursive=True)
        next_state = select(func.min(OperationItem.state)).where(
            OperationItem.operation_id == operation_id, OperationItem.state > states.c.state).correlate(states).scalar_subquery()
        return states.union_all(select(next_state).where(states.c.state.is_not(None)))

    @classmethod
    def _phase_counts(cls, session, operation_id, phase, unit):
        return task_reads.phase_counts(session, operation_id, phase, unit)

    def _step_progress(self, session, operation, phase, unit, *, initialize=False, result_override=None):
        key = phase + ":" + unit
        progress = dict((operation.result if result_override is None else result_override).get("step_progress", {}))
        value = progress.get(key)
        with self._scheduler_lock:
            trusted = (operation.id, key) in self._validated_phases
        if value is None or not trusted:
            started = time.monotonic()
            counts = self._phase_counts(session, operation.id, phase, unit)
            value = {"done": sum(counts.get(state, 0) for state in SETTLED), "total": sum(counts.values())}
            log.debug("task_phase_baseline operation=%s phase=%s rows=%s elapsed_ms=%.3f", operation.id,
                key, value["total"], (time.monotonic() - started) * 1000)
            if initialize:
                progress[key] = value
                operation.result = {**operation.result, "step_progress": progress}
        return value

    def _report_step_in_transaction(self, session, operation, phase, unit):
        progress = self._step_progress(session, operation, phase, unit, initialize=True)
        operation.phase, operation.phase_unit = phase, unit
        operation.phase_done, operation.phase_total = progress["done"], progress["total"]
        operation.detail = "正在处理"
        snapshots = dict(operation.result.get("phase_snapshots", {}))
        snapshots[phase + ":" + unit] = {"phase": phase, "unit": unit, **progress}
        operation.result = {**{key: value for key, value in operation.result.items()
                              if key not in ("current_item", "current_items")}, "phase_snapshots": snapshots}

    @staticmethod
    def record_settlement_in_transaction(session, item, previous_state):
        if (previous_state in SETTLED) == (item.state in SETTLED):
            return
        operation = session.get(Operation, item.operation_id)
        progress = dict(operation.result.get("step_progress", {}))
        key = item.phase + ":" + item.unit
        if key in progress:
            progress[key] = {**progress[key], "done": progress[key]["done"] + (1 if item.state in SETTLED else -1)}
            operation.result = {**operation.result, "step_progress": progress}

    def _execute_item(self, operation_id, item, dependency_failed=False, *, progress_prepared=False):
        token = self._begin_byte_attempt(operation_id, item)
        try:
            with _task_span("task.item_execute", operation_id, item.id, lane=self._lane(item),
                    phase=item.phase, item_kind=item.kind, attempts=item.attempts, dependency_failed=dependency_failed):
                return self._execute_item_attempt(operation_id, item, dependency_failed,
                    progress_prepared=progress_prepared, byte_token=token)
        finally:
            self._end_byte_attempt(item.id, token)

    def _execute_item_attempt(self, operation_id, item, dependency_failed=False, *, progress_prepared=False, byte_token=None):
        phase_key = item.phase + ":" + item.unit
        with self.database.read() as session:
            kind = session.get(Operation, operation_id).kind
        context = TaskContext(self, operation_id, item.id, kind=kind, byte_token=byte_token)
        context.allow_token_refresh = not item.result.get("auth_refreshed", False)
        # Claim happened just before shutdown: leave the item pending rather than
        # classifying cancellation as a failed or successful attempt.
        try:
            if progress_prepared:
                context.checkpoint()
            else:
                context.report_step(item.phase, item.unit)
        except (ShutdownRequested, ManualPauseRequested, ConnectionRequired) as exc:
            _task_event("task.item_interrupted", operation_id, item.id, reason=type(exc).__name__, requests_sent=context.requests_sent)
            self._interrupt_item(item.id, operation_id, refund_attempt=isinstance(exc, ConnectionRequired))
            return
        if dependency_failed:
            with self.database.read() as session:
                dependency_states = dict(session.execute(select(OperationItem.item_key, OperationItem.state).where(
                    OperationItem.operation_id == operation_id, OperationItem.item_key.in_(item.depends_on))).all())
            superseded = all(dependency_states.get(key) in ("succeeded", "skipped") for key in item.depends_on)
            if superseded and item.kind == "discover_page" and item.target.get("incremental") == "incremental-v1":
                dependency_failed = False
            elif item.kind == "bookmark_artist" and all(dependency_states.get(key) in ("succeeded", "skipped", "failed") for key in item.depends_on):
                dependency_failed = False
        if dependency_failed:
            result = ItemResult("skipped" if superseded else "not_executed", {"message": "前置保存决定已改变，此项不再执行" if superseded else "前置步骤未成功，此项尚未执行"})
        else:
            try:
                spec = ItemSpec(item.item_key, item.kind, item.target, item.phase, item.unit, tuple(item.depends_on))
                handler = self.handlers[kind]
                with _task_span("task.item_handler", operation_id, item.id, lane=self._lane(item),
                        phase=item.phase, item_kind=item.kind, attempts=item.attempts), self._handler_scope(handler, context):
                    result = handler.execute(spec, context)
                can_yield = item.kind == "bookmark_artist" or (item.kind == "discover_page" and item.target.get("incremental") == "incremental-v1")
                if not isinstance(result, ItemResult) or result.state not in SETTLED and not (can_yield and result.state == "yielded"):
                    raise TypeError("任务必须返回明确的处理结果")
            except (ShutdownRequested, ManualPauseRequested, ConnectionRequired) as exc:
                _task_event("task.item_interrupted", operation_id, item.id, reason=type(exc).__name__, requests_sent=context.requests_sent)
                self._interrupt_item(item.id, operation_id, refund_attempt=isinstance(exc, ConnectionRequired))
                return
            except (AccountChanged, RequestDeferred, LocalReadError) as exc:
                refund = isinstance(exc, (AccountChanged, RequestDeferred)) or context.requests_sent == 0
                _task_event("task.item_deferred", operation_id, item.id, reason=type(exc).__name__,
                    expected_delay_seconds=getattr(exc, "retry_after", 0.2), requests_sent=context.requests_sent,
                    attempts=item.attempts, refund_attempt=refund)
                self._defer_item(item.id, operation_id, getattr(exc, "retry_after", 0.2),
                    getattr(exc, "user_message", "等待本地容量或新的账号连接"),
                    refund_attempt=refund,
                    detail={"auth_refreshed": True} if getattr(context, "auth_refreshed", False) else None)
                return
            except (Exception, TaskRemoteRetry) as exc:
                if isinstance(exc, TaskRemoteRetry):
                    exc = exc.error
                _task_event("task.item_error", operation_id, item.id, exception_type=type(exc).__name__,
                    requests_sent=context.requests_sent, attempts=item.attempts)
                if not self.kind_allowed(kind):
                    self._interrupt_item(item.id, operation_id, refund_attempt=True)
                    return
                detail = safe_failure(exc)
                unsent = detail.get("status") is None and detail.get("failure_code") in ("api_rate_limit", "image_rate_limit")
                if detail.get("retryable") and (unsent or item.attempts < 3):
                    _task_event("task.item_retry_scheduled", operation_id, item.id, attempts=item.attempts,
                        status_code=detail.get("status"), unsent=unsent,
                        expected_delay_seconds=detail.get("retry_after") or 2 ** item.attempts)
                    self._defer_item(item.id, operation_id, detail.get("retry_after") or 2 ** item.attempts,
                        "远端暂时未响应，已保存进度，等待重试", refund_attempt=unsent, detail=detail)
                    return
                result = ItemResult("failed", detail)
        if result.state == "yielded":
            with self.database.write() as session:
                stored = session.get(OperationItem, item.id)
                stored.state, stored.result = "pending", result.detail
                stored.attempts = 0  # Retry budget belongs to the next persisted page.
                stored.not_before = None
            _task_event("task.item_yielded", operation_id, item.id, new_state="pending", attempts=0)
            return
        with self.database.write() as session:
            stored = session.get(OperationItem, item.id)
            previous_state = stored.state
            stored.state, stored.result = result.state, result.detail
            if (result.state in ("succeeded", "skipped") and stored.kind == "discover_work"
                    and isinstance(stored.target, dict) and isinstance(stored.target.get("data"), dict)):
                stored.target = {**stored.target, "data": {"illust_id": stored.target["data"].get("illust_id")}}
            self.record_settlement_in_transaction(session, stored, previous_state)
            session.flush()
            operation = session.get(Operation, operation_id)
            if operation.kind == "check" and (operation.source == "automatic" or bool((operation.parameters or {}).get("incremental"))):
                from ..incremental_check import record_settlement
                record_settlement(session, operation, stored, result)
            if (result.state == "failed" and operation.kind in ("artist_source", "reconcile", "compare")
                    and item.kind in ("artist_source", "metadata_artist")):
                from ..artist_tracking import record_artist_round
                record_artist_round(session, item.target["artist_id"], operation_id, unavailable=False,
                                    failure_code=result.detail.get("failure_code"))
            if result.state == "failed" and (item.kind in ("discover_page", "bookmark_page") or
                    item.kind == "bookmark_artist" and "unconfirmed_works" not in result.detail):
                operation.result = {**operation.result, "inventory_failed": True, "inventory_complete": False}
            progress = self._step_progress(session, operation, item.phase, item.unit)
            done, total = progress["done"], progress["total"]
            if (operation.phase, operation.phase_unit) == (item.phase, item.unit):
                operation.phase_done, operation.phase_total = done, total
            snapshots = dict(operation.result.get("phase_snapshots", {}))
            snapshots[phase_key] = {"phase": item.phase, "unit": item.unit, "done": done, "total": total}
            current_items = dict(operation.result.get("current_items", {}))
            current_items.pop(item.id, None)
            operation.result = {**{k: v for k, v in operation.result.items() if k != "current_item"}, "current_items": current_items, "phase_snapshots": snapshots}
            if current_items:
                operation.result = {**operation.result, "current_item": next(iter(current_items.values()))}
            if (done >= total and operation.result.get("planning_complete") is not False
                    and all(v.get("done", 0) >= v.get("total", 0) for v in operation.result.get("step_progress", {}).values())):
                self._finalize(session, [operation_id])
        _task_event("task.item_settled", operation_id, item.id, old_state=previous_state,
            new_state=result.state, lane=self._lane(item), phase=item.phase, attempts=item.attempts,
            requests_sent=context.requests_sent)
        return True

    def _defer_plan(self, operation_id, seconds, message, *, retry_attempts=None):
        with self.database.write() as session:
            operation = session.get(Operation, operation_id)
            self._set_operation_state(operation, "planning")
            operation.detail = message
            result = {**operation.result, "planning_not_before": (_now() + timedelta(seconds=seconds)).isoformat()}
            if retry_attempts is not None:
                result["planning_retry_attempts"] = retry_attempts
            operation.result = result
        _task_event("task.plan_delay_committed", operation_id, expected_delay_seconds=seconds,
            retry_attempts=retry_attempts)
        self._wake.schedule(seconds)

    def _defer_item(self, item_id, operation_id, seconds, message, *, refund_attempt=False, detail=None):
        self._interrupt_item(item_id, operation_id, refund_attempt=refund_attempt,
            not_before=_now() + timedelta(seconds=max(0.05, seconds)), message=message, detail=detail)

    def _interrupt_item(self, item_id, operation_id, *, refund_attempt=False, not_before=None, message=None, detail=None):
        with self.database.write() as session:
            item = session.get(OperationItem, item_id)
            previous_state, previous_attempts = item.state, item.attempts
            item.state, item.not_before = "pending", not_before
            if detail is not None:
                item.result = {**item.result, **detail}
            if refund_attempt:
                item.attempts = max(0, item.attempts - 1)
            operation = session.get(Operation, operation_id)
            self._set_operation_state(operation, "interrupted" if self._stop.is_set() else "ready" if operation.result.get("planning_complete") is not False else "planning")
            operation.detail = "退出前已保存进度，下次启动继续" if self._stop.is_set() else "已保存进度，等待继续"
            if message:
                operation.detail = message
            current_items = dict(operation.result.get("current_items", {}))
            current_items.pop(item_id, None)
            operation.result = {**{key: value for key, value in operation.result.items() if key != "current_item"},
                                "current_items": current_items}
        _task_event("task.item_delay_committed" if not_before is not None else "task.item_interrupt_committed",
            operation_id, item_id, old_state=previous_state, new_state="pending",
            previous_attempts=previous_attempts, attempts=item.attempts, refund_attempt=refund_attempt,
            parent_state=operation.state, phase=item.phase, lane=self._lane(item),
            wait_seconds=max(0, (not_before - _now()).total_seconds()) if not_before is not None else None)
        if not_before is not None:
            self._wake.schedule((not_before - _now()).total_seconds())

    def _finalize(self, session, operation_ids):
        session.flush()
        pending = list(operation_ids)
        seen = set()
        rounds = set()
        while pending:
            operation_id = pending.pop(0)
            if operation_id in seen:
                continue
            seen.add(operation_id)
            operation = session.get(Operation, operation_id)
            if operation is None:
                continue
            if operation.round_id:
                rounds.add(operation.round_id)
            if operation.state not in ("ready", "running") or operation.result.get("planning_complete") is False:
                continue
            counts = task_reads.operation_counts(session, operation.id)
            # The previous SQL completion gate ignored NULL states while still
            # retaining unknown non-NULL states (including the empty string).
            if any(state is not None and state not in SETTLED for state in counts):
                continue
            child_counts = None
            if operation.result.get("child_operation_ids"):
                parent_record = aliased(Operation)
                child_keys = func.json_each(parent_record.result, "$.child_operation_ids").table_valued("value").alias("child_keys")
                child_query = select(child_keys.c.value).select_from(parent_record).join(child_keys, true()).outerjoin(Operation, Operation.id == child_keys.c.value).where(parent_record.id == operation.id)
                unfinished_child = session.scalar(child_query.where(or_(Operation.id.is_(None), Operation.state != "finished")).limit(1))
                if unfinished_child:
                    operation.detail = "发现已完成，等待保存与本地处理结案"
                    self._set_operation_state(operation, "ready")
                    operation.result = {**operation.result, "lane": None}
                    continue
                # Aggregate persisted child results once, after the SQL completion gate.
                child_counts = session.execute(select(*[func.coalesce(func.sum(Operation.result["counts"][state].as_integer()), 0) for state in SETTLED]).select_from(parent_record).join(child_keys, true()).join(Operation, Operation.id == child_keys.c.value).where(parent_record.id == operation.id)).one()
            aggregate = Counter(counts)
            if child_counts:
                aggregate.update({state: count for state, count in zip(SETTLED, child_counts) if count})
            combined = dict(aggregate)
            result = outcome(combined)
            operation.result = {**operation.result, **combined, "counts": combined, "outcome": result, "lane": None}
            operation.needs_attention = result in ("partial_failure", "failed")
            self._set_operation_state(operation, "finished")
            operation.finished_at = operation.updated_at
            if operation.kind == "check" and callable(getattr(self, "on_check_finished", None)):
                # Dispatch only after commit. The callback merely queues work;
                # network I/O belongs to the bookmark refresh executor.
                key = ("bookmark_check_sync", id(self))
                if not session.info.get(key):
                    session.info[key] = True
                    event.listen(session, "after_commit", lambda owner: self.on_check_finished(), once=True)
            _task_event("task.parent_settled", operation_id, outcome=result,
                succeeded_count=combined.get("succeeded", 0), failed_count=combined.get("failed", 0),
                skipped_count=combined.get("skipped", 0), not_executed_count=combined.get("not_executed", 0),
                persistence="transaction")
            phase_keys = tuple(operation.result.get("step_progress", {}))
            with self._scheduler_lock:
                self._check_turns.pop(operation_id, None)
                for key in phase_keys:
                    self._validated_phases.discard((operation_id, key))
            session.flush()
            session.connection().exec_driver_sql(
                """UPDATE operation_items
                   SET target = json_set(json_remove(target, '$.data'), '$.data',
                                         json_object('illust_id', coalesce(json_extract(target, '$.data.id'), json_extract(target, '$.data.illust_id'))))
                   WHERE operation_id = ? AND json_type(target, '$.data') = 'object'
                     AND json_extract(target, '$.data.title') IS NOT NULL""",
                (operation.id,),
            )
            pending.extend(operation.result.get("parent_operation_ids", []))
        for round_id in rounds:
            self._finalize_round(session, round_id)
        self.prune_history(session)

    def _finalize_round(self, session, round_id):
        current = session.get(TaskRound, round_id)
        planning = session.scalar(select(Operation.id).where(Operation.round_id == round_id, or_(Operation.state.in_(("queued", "planning")), Operation.result["planning_complete"].as_boolean().is_(False))).limit(1))
        if not planning:
            current.state, current.frozen_at = "running", current.frozen_at or _now()
        unfinished = session.scalar(select(Operation.id).where(Operation.round_id == round_id, Operation.state != "finished").limit(1))
        if not unfinished:
            counts = self._round_counts(session, round_id)
            aggregate_failures = session.scalar(select(Operation.id).where(Operation.round_id == round_id,
                Operation.result["outcome"].as_string().in_(("failed", "partial_failure"))).limit(1))
            final_outcome = outcome(counts)
            if aggregate_failures and final_outcome not in ("failed", "partial_failure"):
                final_outcome = "partial_failure" if counts.get("succeeded") or counts.get("skipped") else "failed"
            current.result = {**counts, "outcome": final_outcome}
            current.state, current.finished_at = "finished", _now()
