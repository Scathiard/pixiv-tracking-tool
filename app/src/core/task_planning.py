"""Compatibility facade for bounded catalogue and remote-page planning steps."""
from __future__ import annotations

from .tasking.planning import (
    ARTIST_BATCH,
    CHECK_ARTIST_BATCH,
    OBSERVATION_BATCH,
    WORK_BATCH,
    _ScopedContext,
    _page,
    _reconcile_plan_batch,
    _remote_generation,
    _reserve_observations,
    execute,
    plan_batch,
)

__all__ = [
    "ARTIST_BATCH",
    "CHECK_ARTIST_BATCH",
    "OBSERVATION_BATCH",
    "WORK_BATCH",
    "_ScopedContext",
    "_page",
    "_reconcile_plan_batch",
    "_remote_generation",
    "_reserve_observations",
    "execute",
    "plan_batch",
]
