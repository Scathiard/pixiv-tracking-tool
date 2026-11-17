"""Compatibility facade for persisted operations and fixed queue rounds."""
from __future__ import annotations

from ..request_policy import AccountChanged, RequestDeferred, ShutdownRequested, TaskRemoteRetry
from . import task_read_projection as task_reads
from .models import utcnow
from .tasking.contracts import (
    ACTIVE,
    SETTLED,
    ConnectionRequired,
    Handler,
    ItemResult,
    ItemSpec,
    ManualPauseRequested,
    PlanBatch,
    TaskContext,
    _SOURCE_RESULT,
    _TaskWakeSignal,
    _planning_wait,
    _task_event,
    _task_span,
    outcome,
    safe_failure,
)
from .tasking.queue import TaskQueue

__all__ = [
    "ACTIVE",
    "SETTLED",
    "AccountChanged",
    "ConnectionRequired",
    "Handler",
    "ItemResult",
    "ItemSpec",
    "ManualPauseRequested",
    "PlanBatch",
    "RequestDeferred",
    "ShutdownRequested",
    "TaskContext",
    "TaskQueue",
    "TaskRemoteRetry",
    "_SOURCE_RESULT",
    "_TaskWakeSignal",
    "_planning_wait",
    "_task_event",
    "_task_span",
    "outcome",
    "safe_failure",
    "task_reads",
    "utcnow",
]
