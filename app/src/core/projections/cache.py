"""Thread-safe projection read caches and invalidation helpers."""
from __future__ import annotations

from collections import OrderedDict
from threading import Lock

from .. import normalized_task_projection as tasks

STATE_TABLES = ("read_work_state", "read_revision_state")

_HISTORY_WINNER_LOCK = Lock()
_HISTORY_WINNER_KEY = None
_HISTORY_WINNER_EPOCH = 0
_HISTORY_WINNER_MAP = {}

_WORK_STATE_LOCK = Lock()
_WORK_STATE_KEY = None
_WORK_STATE_MAP = OrderedDict()
_MAX_WORK_STATE_CACHE = 32768


def install_state_cache(connection):
    connection.exec_driver_sql("CREATE TABLE read_work_state (work_id INTEGER PRIMARY KEY, value TEXT NOT NULL)")
    connection.exec_driver_sql(
        "CREATE TABLE read_revision_state (revision_id TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID"
    )


def invalidate_work_state_cache(work_ids=None):
    with _WORK_STATE_LOCK:
        if work_ids is None:
            _WORK_STATE_MAP.clear()
        else:
            for work_id in work_ids:
                _WORK_STATE_MAP.pop(int(work_id), None)


def invalidate_history_winners(work_ids=None):
    global _HISTORY_WINNER_EPOCH, _HISTORY_WINNER_MAP
    with _HISTORY_WINNER_LOCK:
        if work_ids is None:
            _HISTORY_WINNER_EPOCH += 1
            _HISTORY_WINNER_MAP = {}
        else:
            for work_id in work_ids:
                _HISTORY_WINNER_MAP.pop(work_id, None)


def _cached_task_winners(session, connection, selected, history_ids):
    global _HISTORY_WINNER_KEY, _HISTORY_WINNER_MAP
    active = tasks._read_winners(connection, selected, active_only=True) if tasks.has_active_local(connection) else {}
    pending = [work_id for work_id in selected if work_id in history_ids and work_id not in active]
    if not pending:
        return active
    bind_engine = getattr(session.bind, "engine", session.bind)
    key = id(bind_engine)
    with _HISTORY_WINNER_LOCK:
        if _HISTORY_WINNER_KEY != key:
            _HISTORY_WINNER_KEY = key
            _HISTORY_WINNER_MAP = {}
        epoch = _HISTORY_WINNER_EPOCH
        cached = {work_id: _HISTORY_WINNER_MAP[work_id] for work_id in pending if work_id in _HISTORY_WINNER_MAP}
    uncached = [work_id for work_id in pending if work_id not in cached]
    if uncached:
        fetched = tasks._read_winners(connection, uncached, active_only=False)
        with _HISTORY_WINNER_LOCK:
            if _HISTORY_WINNER_KEY == key and _HISTORY_WINNER_EPOCH == epoch:
                for work_id in uncached:
                    _HISTORY_WINNER_MAP[work_id] = fetched.get(work_id)
        for work_id in uncached:
            cached[work_id] = fetched.get(work_id)
    result = dict(active)
    for work_id, winner in cached.items():
        if winner is not None:
            result[work_id] = winner
    return result


def _read_cached_work_states(db_key, selected):
    global _WORK_STATE_KEY
    snapshots = {}
    with _WORK_STATE_LOCK:
        if _WORK_STATE_KEY != db_key:
            _WORK_STATE_MAP.clear()
            _WORK_STATE_KEY = db_key
        for work_id in selected:
            entry = _WORK_STATE_MAP.get(work_id)
            if entry is not None:
                _WORK_STATE_MAP.move_to_end(work_id)
                snapshots[work_id] = entry
    return snapshots


def _write_cached_work_states(db_key, fetched_entries):
    with _WORK_STATE_LOCK:
        if _WORK_STATE_KEY == db_key:
            for work_id, entry in fetched_entries.items():
                _WORK_STATE_MAP[work_id] = entry
                _WORK_STATE_MAP.move_to_end(work_id)
            while len(_WORK_STATE_MAP) > _MAX_WORK_STATE_CACHE:
                _WORK_STATE_MAP.popitem(last=False)


__all__ = [
    "STATE_TABLES",
    "_HISTORY_WINNER_EPOCH",
    "_HISTORY_WINNER_KEY",
    "_HISTORY_WINNER_LOCK",
    "_HISTORY_WINNER_MAP",
    "_MAX_WORK_STATE_CACHE",
    "_WORK_STATE_KEY",
    "_WORK_STATE_LOCK",
    "_WORK_STATE_MAP",
    "_cached_task_winners",
    "_read_cached_work_states",
    "_write_cached_work_states",
    "install_state_cache",
    "invalidate_history_winners",
    "invalidate_work_state_cache",
]
