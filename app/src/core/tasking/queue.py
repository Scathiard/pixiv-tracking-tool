"""TaskQueue coordination facade composing scheduling, execution, recovery, and queries."""
from __future__ import annotations

import hashlib
import json
import threading
from collections import Counter

from sqlalchemy import select

from .. import diagnostics
from ..database import ArchiveDatabase
from ..models import Operation, OperationItem
from ..read_snapshot_cache import ReadSnapshotCache
from .contracts import ACTIVE, Handler, _TaskWakeSignal, _now, _task_event
from .execution import TaskExecutionMixin
from .queries import TaskQueriesMixin
from .recovery import TaskRecoveryMixin
from .scheduler import TaskSchedulerMixin


class TaskQueue(TaskSchedulerMixin, TaskExecutionMixin, TaskRecoveryMixin, TaskQueriesMixin):
    def __init__(
        self,
        database: ArchiveDatabase,
        handlers: dict[str, Handler],
        *,
        allowed_kinds=None,
        check_workers=1,
        on_idle_tick=None,
        on_check_finished=None,
    ):
        if check_workers not in (1, 2):
            raise ValueError("检查者数量只能为 1 或 2")
        self.database, self.handlers = database, handlers
        self.check_workers = check_workers
        self.allowed_kinds = allowed_kinds
        self._on_idle_tick = on_idle_tick
        self.on_check_finished = on_check_finished
        self._run_lock = threading.Lock()
        self._wake = _TaskWakeSignal()
        self._stop = threading.Event()
        self._thread = None
        self._threads = []
        self._planning = set()
        self._checking = set()
        self._check_turns = {}
        self._scheduler_lock = threading.Lock()
        self._maintenance_lock = threading.Lock()
        self._resources = set()
        self._accepting = True
        self.worker_error = None
        self.maintenance = None
        self.maintenance_error = None
        self._claim_sequence = 0
        self._round_admissions = 0
        self._candidate_after = {}
        self._candidate_epochs = {}
        self._operation_after = {}
        self._operation_epochs = {}
        self._pause_generation = 0
        self._pause_cache = None
        self._byte_attempts = {}
        self._byte_progress_generation = 0
        self._validated_phases = set()
        self._scan_context = threading.local()
        self._last_scan_more = False
        self._snapshot_data = ReadSnapshotCache(max_bytes=4 * 1024 * 1024)
        with self.database.read() as session:
            records = session.execute(select(Operation.id, Operation.pause_requested, Operation.result).where(Operation.state.in_(ACTIVE))).all()
            # Finished intermediates can still connect an active grandchild to
            # its paused ancestor. Restore only ancestors referenced by this graph.
            known = {ident for ident, _, _ in records}
            pending = {parent for _, _, result in records for parent in result.get("parent_operation_ids", [])} - known
            while pending:
                requested = list(pending)[:500]
                known.update(requested)
                pending.difference_update(requested)
                ancestors = session.execute(select(Operation.id, Operation.pause_requested, Operation.result)
                    .where(Operation.id.in_(requested))).all()
                records.extend(ancestors)
                pending.update(parent for _, _, result in ancestors for parent in result.get("parent_operation_ids", [])
                    if parent not in known)
        self._paused_operations = {ident for ident, paused, _ in records if paused}
        self._control_parents = {ident: result.get("parent_operation_ids", []) for ident, _, result in records}

    def enqueue_in_transaction(self, session, kind, parameters, label, source="manual", *, parent_id=None, specs=None):
        """Register metadata and its durable follow-up under the caller's transaction."""
        if kind not in self.handlers or source not in ("manual", "automatic", "maintenance"):
            raise ValueError("不支持的任务类型或来源")
        if kind == "reconcile" and source != "manual":
            raise ValueError("全库维护只允许手动启动")
        if not self._accepting and parent_id is None:
            raise RuntimeError("图库正在切换，暂时不能提交任务")
        # An automatic check has a separate deferred scheduling intent and
        # selection policy; a manual check must not consume that paused batch.
        canonical = json.dumps([kind, parameters], sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        legacy_key = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        automatic_check = kind == "check" and source == "automatic"
        key = hashlib.sha256((canonical + ":automatic-check").encode("utf-8")).hexdigest() if automatic_check else legacy_key
        statement = select(Operation).where(Operation.dedupe_key.in_((key, legacy_key)), Operation.state.in_(ACTIVE))
        if kind == "check":
            # Also distinguish existing unfinished records made with the former hash.
            statement = statement.where(Operation.source == "automatic" if automatic_check else Operation.source != "automatic")
        operation = session.scalar(statement)
        created = operation is None
        promoted = not created and source == "manual" and operation.source != "manual"
        if created:
            operation = Operation(kind=kind, parameters=parameters, source=source, label=label, dedupe_key=key)
            session.add(operation)
            session.flush()
            if specs is not None:
                self._set_operation_state(operation, "ready")
                operation.result = {"inventory_complete": True}
                self.materialize_in_transaction(session, operation.id, specs)
        elif source == "manual":
            operation.source = "manual"
            if promoted:
                operation.updated_at = _now()
        inherited_round = False
        if parent_id is not None:
            parent = session.get(Operation, parent_id)
            children = list(parent.result.get("child_operation_ids", []))
            if operation.id not in children:
                children.append(operation.id)
                parent.result = {**parent.result, "child_operation_ids": children}
            parents = list(operation.result.get("parent_operation_ids", []))
            if parent_id not in parents:
                parents.append(parent_id)
                operation.result = {**operation.result, "parent_operation_ids": parents}
                self._publish_controls_after_commit(session, parents=(operation.id, parents))
            inherited_round = operation.round_id is None and parent.round_id is not None
            operation.round_id = operation.round_id or parent.round_id
        if created or promoted or inherited_round:
            self._publish_controls_after_commit(session)
        _task_event("task.submit", operation.id, kind=kind, source=source, created=created,
            promoted=promoted, state=operation.state, persistence="transaction",
            parent_ref=diagnostics.task_ref(parent_id) if diagnostics.enabled() and parent_id is not None else None)
        return {"operation_id": operation.id, "created": created, "state": operation.state, "round_id": operation.round_id}

    def materialize_in_transaction(self, session, operation_id, specs):
        # Waiting lanes must see the committed manifest, not an early wake
        # before the caller's transaction has made its items visible.
        self._publish_controls_after_commit(session)
        specs = list(specs)
        if not specs:
            session.flush()
            return
        needed = {spec.key for spec in specs} | {key for spec in specs for key in spec.depends_on}
        existing = set()
        keys = list(needed)
        for offset in range(0, len(keys), 500):
            existing.update(session.scalars(select(OperationItem.item_key).where(
                OperationItem.operation_id == operation_id, OperationItem.item_key.in_(keys[offset:offset + 500]))))
        if all(spec.key in existing for spec in specs):
            session.flush()
            return
        position = self._max_item_position(session, operation_id)
        position = 0 if position is None else position + 1
        added = Counter()
        for spec in specs:
            if spec.key in existing:
                continue
            if any(key not in existing for key in spec.depends_on):
                raise ValueError("清单依赖顺序不合法")
            session.add(OperationItem(operation_id=operation_id, position=position, item_key=spec.key,
                kind=spec.kind, target=spec.target, phase=spec.phase, unit=spec.unit, depends_on=list(spec.depends_on),
                lane=self._lane(spec)))
            existing.add(spec.key)
            added[spec.phase + ":" + spec.unit] += 1
            position += 1
        session.flush()
        operation = session.get(Operation, operation_id)
        progress = dict(operation.result.get("step_progress", {}))
        for key, count in added.items():
            if key in progress:
                progress[key] = {**progress[key], "total": progress[key]["total"] + count}
        if added:
            operation.result = {**operation.result, "step_progress": progress}
        session.flush()

    def submit(self, kind: str, parameters: dict, label: str, source="manual") -> dict:
        with self.database.write() as session:
            return self.enqueue_in_transaction(session, kind, parameters, label, source)
