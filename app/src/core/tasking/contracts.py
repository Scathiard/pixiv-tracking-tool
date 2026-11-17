"""Task protocols, durable contracts, telemetry helpers, and wake/cancellation primitives."""
from __future__ import annotations

import logging
import re
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from ...request_policy import AccountChanged, RequestDeferred, ShutdownRequested, TaskRemoteRetry
from .. import diagnostics
from ..models import Operation, utcnow

log = logging.getLogger("src.core.tasks")
SETTLED = ("succeeded", "failed", "skipped", "not_executed")
ACTIVE = ("queued", "planning", "ready", "running", "interrupted")
_SOURCE_RESULT = object()


def _now():
    """Resolve utcnow through the compatibility tasks facade for deterministic test patches."""
    if __package__:
        parent_pkg = __package__.rsplit(".", 1)[0]
        tasks_mod = sys.modules.get(f"{parent_pkg}.tasks")
        if tasks_mod is not None:
            fn = getattr(tasks_mod, "utcnow", None)
            if callable(fn):
                return fn()
    return utcnow()


def _task_event(event, operation_id=None, item_id=None, **fields):
    if diagnostics.enabled():
        diagnostics.emit(event, operation_ref=diagnostics.task_ref(operation_id) if operation_id is not None else None,
            item_ref=diagnostics.task_ref(item_id) if item_id is not None else None, **fields)


@contextmanager
def _task_span(event, operation_id, item_id=None, **fields):
    if not diagnostics.enabled():
        yield {}
        return
    with diagnostics.span(event, operation_ref=diagnostics.task_ref(operation_id),
            item_ref=diagnostics.task_ref(item_id) if item_id is not None else None, **fields) as observation:
        yield observation


def _planning_wait(value):
    # Diagnostic decoding must never change how an existing deferred plan runs.
    try:
        return max(0, (datetime.fromisoformat(value) - _now()).total_seconds())
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class ItemSpec:
    key: str
    kind: str
    target: dict
    phase: str
    unit: str = "items"
    depends_on: tuple[str, ...] = ()


@dataclass(frozen=True)
class ItemResult:
    state: str = "succeeded"
    detail: dict = field(default_factory=dict)


class Handler(Protocol):
    def plan(self, parameters: dict, context: TaskContext) -> list[ItemSpec]: ...
    def execute(self, item: ItemSpec, context: TaskContext) -> ItemResult: ...


def outcome(counts: dict) -> str:
    total = sum(counts.get(state, 0) for state in SETTLED)
    if not total:
        return "empty"
    if counts.get("failed") or counts.get("not_executed"):
        return "partial_failure" if counts.get("succeeded") or counts.get("skipped") else "failed"
    return "succeeded"


def safe_failure(exc: Exception) -> dict:
    # Requests exception strings can contain URLs or authorization-related data.
    # Domain messages are supplied as explicit ItemResult details, not arbitrary exception reprs.
    failure = {"code": type(exc).__name__, "message": getattr(exc, "user_message", "此项未完成，请重试")}
    status = getattr(exc, "status", None)
    if type(status) is int and 100 <= status <= 599:
        failure["status"] = status
    retry_after = getattr(exc, "retry_after", None)
    if type(retry_after) in (int, float) and 0 <= retry_after <= 86400:
        failure["retry_after"] = retry_after
    retryable = getattr(exc, "retryable", None)
    if type(retryable) is bool:
        failure["retryable"] = retryable
    code = getattr(exc, "failure_code", None)
    if isinstance(code, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", code):
        failure["failure_code"] = code
    return failure


@dataclass(frozen=True)
class PlanBatch:
    specs: list[ItemSpec]
    cursor: dict = field(default_factory=dict)
    complete: bool = True


class ManualPauseRequested(BaseException):
    """Yield at a safe checkpoint without classifying control as failure."""


class ConnectionRequired(BaseException):
    """Keep remote work pending while its runtime has no connected client."""


class TaskContext:
    def __init__(self, queue, operation_id: str, item_id: str | None = None, *, kind=None, byte_token=None):
        self.queue, self.operation_id, self.item_id = queue, operation_id, item_id
        self.kind = kind
        self._byte_token = byte_token
        self.requests_sent = 0

    def mark_remote_attempt(self):
        self.requests_sent += 1
        _task_event("task.remote_attempt", self.operation_id, self.item_id, requests_sent=self.requests_sent)

    def report(self, phase: str, done: int, total: int | None, unit: str, detail: str):
        self.checkpoint()
        if done < 0 or total is not None and (total < 0 or done > total):
            raise ValueError("进度计数超出清单范围")
        with self.queue.database.write() as session:
            operation = session.get(Operation, self.operation_id)
            operation.phase, operation.phase_done, operation.phase_total = phase, done, total
            operation.phase_unit, operation.detail = unit, detail
            snapshots = dict(operation.result.get("phase_snapshots", {}))
            snapshots[phase + ":" + unit] = {"phase": phase, "unit": unit, "done": done, "total": total}
            operation.result = {**operation.result, "phase_snapshots": snapshots}

    def checkpoint_parameters(self, parameters: dict):
        """Freeze a started automatic batch's artist selection before network I/O."""
        self.checkpoint()
        with self.queue.database.write() as session:
            session.get(Operation, self.operation_id).parameters = parameters

    def report_step(self, phase, unit):
        self.checkpoint()
        with self.queue.database.write() as session:
            operation = session.get(Operation, self.operation_id)
            self.queue._report_step_in_transaction(session, operation, phase, unit)
        with self.queue._scheduler_lock:
            self.queue._validated_phases.add((self.operation_id, phase + ":" + unit))

    def report_bytes(self, done: int, total: int | None):
        self.checkpoint()
        try:
            self.queue._record_byte_progress(self.item_id, self._byte_token, done, total)
        except Exception as exc:
            # A display failure must not lose an otherwise valid download or
            # its publication/settlement. Control exceptions above still yield.
            log.warning("task_byte_progress operation=%s error=%s", self.operation_id, type(exc).__name__)

    def detail(self, text):
        self.checkpoint()
        with self.queue.database.write() as session:
            operation = session.get(Operation, self.operation_id)
            operation.detail = text

    def checkpoint(self):
        if self.queue._stop.is_set():
            _task_event('task.checkpoint_rejected', self.operation_id, self.item_id, reason='shutdown')
            raise ShutdownRequested()
        if self.queue.operation_paused(self.operation_id):
            _task_event('task.checkpoint_rejected', self.operation_id, self.item_id, reason='manual_pause')
            raise ManualPauseRequested()
        if self.kind is not None and not self.queue.kind_allowed(self.kind):
            _task_event('task.checkpoint_rejected', self.operation_id, self.item_id, reason='connection_required')
            raise ConnectionRequired()
        guard = getattr(self, "remote_guard", None)
        if guard is not None:
            guard()


class _TaskWakeSignal:
    """Broadcast changes without one worker consuming another worker's wakeup."""
    def __init__(self):
        self._condition = threading.Condition()
        self._generation = 0
        self._flag = False
        self._retry_at = None

    def snapshot(self):
        with self._condition:
            return self._generation

    def set(self):
        with self._condition:
            self._generation += 1
            self._flag = True
            self._condition.notify_all()

    def is_set(self):
        with self._condition:
            return self._flag

    def schedule(self, seconds):
        due = time.monotonic() + max(0, seconds)
        with self._condition:
            if self._retry_at is None or due < self._retry_at:
                self._retry_at = due
                self._condition.notify_all()

    def wait_since(self, generation, timeout):
        until = time.monotonic() + timeout
        with self._condition:
            while self._generation == generation:
                now = time.monotonic()
                if self._retry_at is not None and self._retry_at <= now:
                    self._retry_at = None
                    self._generation += 1
                    self._condition.notify_all()
                    return
                if now >= until:
                    return
                deadline = min(until, self._retry_at) if self._retry_at is not None else until
                self._condition.wait(deadline - now)


__all__ = [
    "SETTLED",
    "ACTIVE",
    "_SOURCE_RESULT",
    "_now",
    "_task_event",
    "_task_span",
    "_planning_wait",
    "ItemSpec",
    "ItemResult",
    "Handler",
    "PlanBatch",
    "outcome",
    "safe_failure",
    "ManualPauseRequested",
    "ConnectionRequired",
    "ShutdownRequested",
    "AccountChanged",
    "RequestDeferred",
    "TaskRemoteRetry",
    "TaskContext",
    "_TaskWakeSignal",
]
