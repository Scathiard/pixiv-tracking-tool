"""Operation history pruning, live snapshots, details, and retry queries."""
from __future__ import annotations

from sqlalchemy import select

from .. import diagnostics
from .. import task_read_projection as task_reads
from ..catalogue_revision import catalogue_revision
from ..models import ApplicationState, Operation, TaskRound
from ..read_control import cache_after_read, current_read, track_read_stage
from .contracts import ACTIVE, SETTLED, _SOURCE_RESULT, _now


class TaskQueriesMixin:
    def prune_history(self, session, *, keep_finished=24, max_delete=32):
        """Automatically bound settled operation history while preserving active/recent/incomplete-work winners."""
        connection = session.connection()
        total_finished = connection.exec_driver_sql(
            "SELECT count(*) FROM operations WHERE state = 'finished'"
        ).scalar_one()
        if total_finished <= keep_finished:
            return 0
        # Never prune if any operation is still active/unfinished, so child/parent links stay intact during a round.
        has_unfinished = connection.exec_driver_sql(
            "SELECT 1 FROM operations WHERE state != 'finished' LIMIT 1"
        ).first()
        if has_unfinished is not None:
            return 0
        prunable_ids = list(
            connection.exec_driver_sql(
                """WITH protected_ops AS (
                    SELECT id FROM (
                        SELECT id FROM operations
                        WHERE state = 'finished'
                        ORDER BY finished_at DESC, id DESC
                        LIMIT ?
                    )
                    UNION
                    SELECT id FROM operations
                    WHERE round_id IN (
                        SELECT id FROM (
                            SELECT id FROM task_rounds ORDER BY created_at DESC LIMIT 2
                        )
                    )
                    UNION
                    SELECT DISTINCT cand.operation_id
                    FROM (
                        SELECT wp.work_id, wp.operation_id, wp.history_id
                        FROM read_task_work_parent wp
                        UNION ALL
                        SELECT s.work_id, s.operation_id, b.history_id
                        FROM read_operation_scope s
                        JOIN read_task_scope_best b ON b.operation_id = s.operation_id
                        WHERE b.history_id IS NOT NULL
                    ) cand
                    JOIN read_task_item_fact f ON f.item_id = cand.history_id
                    LEFT JOIN read_work_state ws ON ws.work_id = cand.work_id
                    WHERE f.state IN ('failed', 'not_executed')
                      AND (
                          json_extract(ws.value, '$.archive.state') != 'complete'
                          OR json_extract(ws.value, '$.source_update.pending') = 1
                          OR EXISTS (
                              SELECT 1 FROM application_state
                              WHERE key = 'maintenance_work:' || cand.work_id
                          )
                      )
                )
                SELECT id FROM operations
                WHERE state = 'finished' AND id NOT IN (SELECT id FROM protected_ops)
                ORDER BY finished_at ASC, id ASC
                LIMIT ?""",
                (keep_finished, max_delete),
            ).scalars()
        )
        if not prunable_ids:
            return 0
        placeholders = ",".join("?" for _ in prunable_ids)
        params = tuple(prunable_ids)
        existing_dirty_items = set(
            connection.exec_driver_sql("SELECT identity FROM read_model_dirty WHERE entity = 'item'").scalars()
        )
        connection.exec_driver_sql(
            f"UPDATE publication_journal SET operation_item_id = NULL "
            f"WHERE operation_item_id IN (SELECT id FROM operation_items WHERE operation_id IN ({placeholders}))",
            params,
        )
        connection.exec_driver_sql(
            f"DELETE FROM operation_items WHERE operation_id IN ({placeholders})",
            params,
        )
        if not existing_dirty_items:
            connection.exec_driver_sql("DELETE FROM read_model_dirty WHERE entity = 'item'")
        connection.exec_driver_sql(
            f"DELETE FROM read_model_dirty WHERE entity = 'scope' AND identity IN ({placeholders})",
            params,
        )
        connection.exec_driver_sql(
            f"DELETE FROM operations WHERE id IN ({placeholders})",
            params,
        )
        connection.exec_driver_sql(
            """DELETE FROM task_rounds
               WHERE state = 'finished'
                 AND id NOT IN (SELECT id FROM (SELECT id FROM task_rounds ORDER BY created_at DESC LIMIT 2))
                 AND id NOT IN (SELECT DISTINCT round_id FROM operations WHERE round_id IS NOT NULL)"""
        )
        return len(prunable_ids)

    @staticmethod
    def _round_counts(session, round_id):
        return task_reads.round_counts(session, round_id)

    def acknowledge(self, operation_id):
        with self.database.write() as session:
            operation = session.get(Operation, operation_id)
            if operation is None:
                raise KeyError(operation_id)
            if operation.needs_attention:
                operation.updated_at = _now()
            operation.needs_attention = False

    def snapshot(self, *, watch_ids=()):
        generation = (self.database.reads.generation, getattr(self.database, "_write_generation", 0))
        watched = tuple(dict.fromkeys(watch_ids))
        with self.database.read() as session:
            key = (generation, session.info.get('read_projection_generation'), watched)
            cached = self._snapshot_data.get(key)
            missing = cached is None
            if cached is None:
                cached = self._snapshot_database_data(session, watch_ids=watched)
        budget = current_read.get()
        if budget is not None:
            budget.checkpoint()
        if missing:
            # Capture database-only values before applying volatile fields.
            from copy import deepcopy
            stored = deepcopy(cached)

            def publish():
                if (self.database.reads.generation, getattr(self.database, "_write_generation", 0)) == generation:
                    self._snapshot_data.put(key, stored)

            cache_after_read(publish)
        response, running_items, stored_phases = cached
        # Only database facts were cached. Re-evaluate connection, control and
        # worker state on every call, after returning the read connection.
        with track_read_stage('progress_assemble'):
            for view in response['operations']:
                paused = self.operation_paused(view['id'])
                waiting_connection = view['state'] in ACTIVE and not self.kind_allowed(view['kind'])
                if waiting_connection:
                    view['lane'] = None
                    view['phase'] = stored_phases[view['id']]
                    view['phase'].update(name='waiting_connection', detail='等待连接 Pixiv，任务进度已保留')
                    running_items.pop(view['id'], None)
                if paused:
                    view['state'] = 'pausing' if running_items.get(view['id']) or view['id'] in self._planning else 'paused'
                elif waiting_connection:
                    view['state'] = 'queued'
            response['worker_error'] = self.worker_error
        self._merge_byte_progress(response['operations'], running_items)
        return response

    def _snapshot_database_data(self, session, *, watch_ids):
        running_items = {}
        with diagnostics.span('read.tasks.database_snapshot'):
            current = session.scalar(select(TaskRound).order_by(TaskRound.created_at.desc()).limit(1))
            counters = task_reads.status_counts(session)
            waiting = counters["waiting"]
            rounds = None
            if current is not None:
                counts = self._round_counts(session, current.id)
                total, settled = sum(counts.values()), sum(counts.get(state, 0) for state in SETTLED)
                rounds = {"id": current.id, "state": current.state, "counts": counts,
                    "total": total if current.frozen_at else None, "settled": settled,
                    "ratio": settled / total if current.frozen_at and total else None,
                    "outcome": current.result.get("outcome"), "created_at": current.created_at.isoformat()}
            active_operation_count = counters["active"]
            queued_operation_count = counters["queued"]
            # Seek bounded IDs in the exact ordered index before hydration.
            # SQLite may otherwise choose a state-leading index and sort the
            # full active set, even with the partial priority index available.
            with diagnostics.span('read.tasks.heads') as observation:
                active = task_reads.active_head(session, running=True, limit=4)
                active += task_reads.active_head(session, running=False, limit=32)
                history = task_reads.completion_feedback(session, operation_ids=watch_ids)
                observation.update(active_count=len(active), history_count=len(history))
            attention_count = counters["attention"]
            with track_read_stage('progress_assemble'), diagnostics.span('read.tasks.assemble', row_count=len(active) + len(history)):
                views = [self._operation_view(op, session, running_items, result_override=result, live=False) for op, result in active + history]
                for view in views:
                    view["result"] = {key: value for key, value in view["result"].items() if key not in ("child_operation_ids", "parent_operation_ids")}
            response = {"active_operation_count": active_operation_count, "queued_operation_count": queued_operation_count,
                    "catalogue_revision": catalogue_revision(session), "round": rounds, "next_round_count": waiting,
                    "needs_attention_count": attention_count,
                    "automatic_paused": bool((setting := session.get(ApplicationState, "automatic_paused")) and setting.value),
                    "operations": views}
            stored_phases = {op.id: {'name': op.phase, 'unit': op.phase_unit,
                'done': op.phase_done, 'total': op.phase_total, 'detail': op.detail} for op, _ in active + history}
        return [response, running_items, stored_phases]

    def _operation_view(self, op, session=None, running_items=None, *, result_override=_SOURCE_RESULT, live=True):
        if result_override is None:
            raise task_reads.ProjectionUnavailable("task operation result projection is missing")
        # Durable snapshots from older versions are never live byte progress.
        result = {key: value for key, value in (op.result if result_override is _SOURCE_RESULT else result_override).items()
            if key not in ("current_item", "current_items")}
        running = []
        manually_paused = live and self.operation_paused(op.id)
        waiting_connection = live and op.state in ACTIVE and not self.kind_allowed(op.kind)
        phase, lane = {"name": op.phase, "unit": op.phase_unit, "done": op.phase_done, "total": op.phase_total, "detail": op.detail}, result.get("lane") or ("check" if op.state == "planning" else None)
        if waiting_connection:
            lane, phase["name"], phase["detail"] = None, "waiting_connection", "等待连接 Pixiv，任务进度已保留"
        if session is not None and op.state in ACTIVE and not waiting_connection:
            running = task_reads.running_window(session, op.id)
            remote_pages = task_reads.remote_inventory_pending(session, op.id)
            if remote_pages:
                phase["total"] = None
            lane = "check" if op.state == "planning" else None
            if running:
                running.sort(key=lambda item: type(self)._lane(item) != "download")
                item = running[0]
                progress = self._step_progress(session, op, item.phase, item.unit, result_override=result)
                phase = {"name": item.phase, "unit": item.unit, "done": progress["done"],
                    "total": None if result.get("planning_complete") is False or remote_pages else progress["total"], "detail": "正在处理"}
                lane = type(self)._lane(item)
                if running_items is not None:
                    running_items[op.id] = [(stored.id, stored.attempts) for stored in running]
        return {"id": op.id, "round_id": op.round_id, "kind": op.kind, "label": op.label,
                "source": op.source, "lane": lane,
                "state": ("pausing" if running or op.id in self._planning else "paused") if manually_paused else "queued" if waiting_connection else op.state,
                "pause_requested": op.pause_requested,
                "control": {"can_pause": op.kind == "reconcile" and op.source == "manual" and op.state in ACTIVE and not op.pause_requested,
                            "can_resume": op.kind == "reconcile" and op.source == "manual" and op.state in ACTIVE and op.pause_requested}, "phase": phase,
                "result": result, "needs_attention": op.needs_attention,
                "created_at": op.created_at.isoformat(), "finished_at": op.finished_at.isoformat() if op.finished_at else None}

    def details(self, operation_id, offset=0, limit=100, problems_only=False):
        limit = max(1, min(limit, 100))
        running_items = {}
        with self.database.read() as session:
            with diagnostics.span('read.tasks.detail.execute'):
                result = session.execute(task_reads.operation_statement().where(Operation.id == operation_id))
            with diagnostics.span('read.tasks.detail.consume') as observation:
                stored = result.first()
                observation['row_count'] = int(stored is not None)
            if stored is None:
                raise KeyError(operation_id)
            operation, operation_result = stored
            counts = task_reads.operation_counts(session, operation_id)
            found = task_reads.item_window(session, operation_id, offset=max(0, offset),
                limit=limit + 1, problems_only=problems_only)
            items = found[:limit]
            phases = task_reads.operation_phases(session, operation_id)
            response = {**self._operation_view(operation, session, running_items, result_override=operation_result), "counts": counts, "has_more_items": len(found) > limit,
                "phases": [{"phase": p, "unit": u, "state": s, "count": c} for p, u, s, c in phases],
                "items": [{"id": i.id, "key": i.item_key, "state": i.state, "phase": i.phase,
                           "attempts": i.attempts, "result": i.result} for i in items]}
        self._merge_byte_progress([response], running_items)
        return response

    def history(self, before=None, limit=20, attention_only=False):
        limit = max(1, min(limit, 100))
        with self.database.read() as session:
            boundary = None
            if before:
                reference = session.execute(select(Operation.id, Operation.finished_at).where(Operation.id == before)).first()
                if reference is None or reference.finished_at is None:
                    raise KeyError(before)
                boundary = (reference.finished_at, reference.id)
            found = task_reads.history_head(session, limit=limit + 1, before=boundary, attention_only=attention_only)
            return {"items": [self._operation_view(operation, result_override=result) for operation, result in found[:limit]],
                    "has_more": len(found) > limit}

    def retry(self, operation_id):
        with self.database.read() as session:
            operation = session.get(Operation, operation_id)
            if operation is None or operation.state != "finished":
                raise ValueError("只能重新提交已经结束的任务")
            parameters = dict(operation.parameters)
            started = parameters.pop("started_artist_ids", None)
            if started is not None:
                parameters["artist_ids"] = started
            kind, label = operation.kind, operation.label
        return self.submit(kind, parameters, label + "（重新执行）")
