"""Startup recovery and persisted cursor positioning for TaskQueue."""
from __future__ import annotations

from sqlalchemy import and_, func, literal_column, or_, select, union_all

from ..models import Operation, OperationItem, TaskRound
from .contracts import ACTIVE, _now, _task_event, _task_span


class TaskRecoveryMixin:
    @classmethod
    def _max_item_position(cls, session, operation_id):
        # Position is the fourth index column, after state and lane. Seek the
        # end of each actual prefix instead of visiting all settled rows.
        states = cls._item_states(operation_id)
        first_lane = select(func.min(OperationItem.lane)).where(
            OperationItem.operation_id == operation_id,
            OperationItem.state == states.c.state).correlate(states).scalar_subquery()
        lanes = select(states.c.state, first_lane.label("lane")).where(
            states.c.state.is_not(None)).cte("item_lanes", recursive=True)
        next_lane = select(func.min(OperationItem.lane)).where(
            OperationItem.operation_id == operation_id, OperationItem.state == lanes.c.state,
            OperationItem.lane > lanes.c.lane).correlate(lanes).scalar_subquery()
        lanes = lanes.union_all(select(lanes.c.state, next_lane).where(lanes.c.lane.is_not(None)))
        null_position = select(func.max(OperationItem.position)).where(
            OperationItem.operation_id == operation_id, OperationItem.state == states.c.state,
            OperationItem.lane.is_(None)).correlate(states).scalar_subquery()
        lane_position = select(func.max(OperationItem.position)).where(
            OperationItem.operation_id == operation_id, OperationItem.state == states.c.state,
            OperationItem.lane == lanes.c.lane).correlate(lanes).scalar_subquery()
        positions = union_all(
            select(null_position.label("position")).select_from(states).where(states.c.state.is_not(None)),
            select(lane_position.label("position")).select_from(lanes).where(lanes.c.lane.is_not(None)),
        ).subquery()
        return session.scalar(select(func.max(positions.c.position)))

    def recover(self):
        """Call after filesystem journal recovery, before starting the sole worker."""
        with _task_span('task.recovery', None) as observation:
            return self._recover_observed(observation)

    def _recover_observed(self, observation):
        self._clear_byte_attempts()
        observation.update(item_count=0, operation_count=0, automatic_check_count=0)
        with self.database.write() as session:
            # State follows operation_id in the existing indexes. Supplying
            # every parent key makes SQLite seek each operation/state prefix;
            # state alone still scans the entire historical covering index.
            # Include finished parents too. Rowid stays in this transaction,
            # so only interrupted items need their full payload loaded.
            row_id = literal_column("operation_items.rowid")
            recent_finished = select(Operation.id).where(
                Operation.state == "finished", Operation.finished_at.is_not(None)
            ).order_by(Operation.finished_at.desc(), Operation.id.desc()).limit(16).subquery()
            candidate_operations = union_all(
                select(Operation.id).where(Operation.state.in_(ACTIVE)),
                select(Operation.id).where(Operation.state == "finished", Operation.finished_at.is_(None)),
                select(recent_finished.c.id),
            )
            running_ids = select(row_id).select_from(OperationItem).where(
                OperationItem.operation_id.in_(candidate_operations), OperationItem.state == "running")
            for item in session.scalars(select(OperationItem).where(row_id.in_(running_ids))):
                observation['item_count'] += 1
                item.state = "pending"
                _task_event("task.item_state", item.operation_id, item.id, old_state="running",
                    new_state="pending", reason="recovery", attempts=item.attempts, persistence="transaction")
            for operation in session.scalars(self._allowed_query(select(Operation).where(Operation.state.in_(("planning", "running", "interrupted"))))):
                observation['operation_count'] += 1
                round_record = session.get(TaskRound, operation.round_id) if operation.round_id else None
                self._set_operation_state(operation, "planning" if operation.result.get("planning_complete") is False else "ready" if round_record and round_record.frozen_at else "planning")
                operation.detail = "上次运行中断，正在核对并继续"
            recovered_at = _now()
            for operation in session.scalars(select(Operation).where(Operation.kind == "reconcile", Operation.state.in_(ACTIVE))):
                for item in session.scalars(select(OperationItem).where(
                        OperationItem.operation_id == operation.id,
                        OperationItem.kind == "reconcile_snapshot",
                        OperationItem.state == "pending",
                        or_(OperationItem.attempts > 0, OperationItem.not_before.is_not(None)))):
                    had_active_cooldown = item.attempts == 0 and item.not_before is not None and item.not_before > recovered_at
                    item.attempts = 0
                    if not had_active_cooldown:
                        item.not_before = None
                for item in session.scalars(select(OperationItem).where(
                        OperationItem.operation_id == operation.id,
                        or_(and_(OperationItem.kind == "reconcile_snapshot", OperationItem.state == "failed"),
                            and_(OperationItem.kind == "reconcile_prepare", OperationItem.state == "not_executed")))):
                    previous_state = item.state
                    item.state = "pending"
                    item.attempts = 0
                    item.not_before = None
                    self.record_settlement_in_transaction(session, item, previous_state)
                    progress = self._step_progress(session, operation, item.phase, item.unit)
                    if (operation.phase, operation.phase_unit) == (item.phase, item.unit):
                        operation.phase_done, operation.phase_total = progress["done"], progress["total"]
                    snapshots = dict(operation.result.get("phase_snapshots", {}))
                    snapshots[f"{item.phase}:{item.unit}"] = {"phase": item.phase, "unit": item.unit, **progress}
                    operation.result = {**operation.result, "phase_snapshots": snapshots}
            from ..incremental_check import resume_legacy
            for operation in session.scalars(select(Operation).where(
                    Operation.kind == "check", Operation.source == "automatic", Operation.state.in_(ACTIVE))):
                observation['automatic_check_count'] += 1
                resume_legacy(session, operation)
        self.worker_error = None
