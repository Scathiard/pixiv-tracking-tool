"""Task projection reconciliation helpers and direct-candidate contracts."""
from __future__ import annotations

import math
from types import SimpleNamespace

from .. import normalized_task_projection as tasks
from .. import read_projection as store

ACTIVE = ("queued", "planning", "ready", "running", "interrupted")
LOCAL_KINDS = ("check", "metadata", "repair", "verify", "backfill", "thumbnails", "reconcile", "compare")


def _candidate_values(operation, item, *, concern):
    active = operation["state"] in ACTIVE and item["state"] in ("pending", "running")
    priority = 0 if active and item["state"] == "running" else 1 if active else 2
    payload = {
        "operation_id": operation["id"],
        "operation_state": operation["state"],
        "item_state": item["state"],
        "reason": item.get("reason"),
        "concern": concern,
    }
    return dict(
        priority=priority,
        created_at=operation["created_at"] or "",
        updated_at=operation["updated_at"] or "",
        failure_priority=0 if item["state"] in ("failed", "not_executed") else 1,
        position=item["position"],
        operation_id=operation["id"],
        item_id=item.get("id") or "",
        payload=payload,
    )


_DIRECT_SQL = """
SELECT i.id,i.operation_id,i.state,i.position,i.kind,
       json_extract(i.target,'$.work_id') AS explicit_work,
       CAST(json_extract(i.target,'$.asset_id') AS TEXT) AS asset_id,
       CAST(json_extract(i.target,'$.record_id') AS TEXT) AS record_id,
       coalesce(json_extract(i.target,'$.work_id'),a.work_id,d.work_id) AS resolved_work,
       typeof(coalesce(json_extract(i.target,'$.work_id'),a.work_id,d.work_id)) AS resolved_type,
       json_extract(i.result,'$.message') AS reason
FROM operation_items i
LEFT JOIN assets a ON json_extract(i.target,'$.work_id') IS NULL
 AND a.id=CAST(json_extract(i.target,'$.asset_id') AS TEXT)
LEFT JOIN derivatives d ON json_extract(i.target,'$.work_id') IS NULL AND a.work_id IS NULL
 AND d.id=CAST(json_extract(i.target,'$.record_id') AS TEXT)
WHERE {predicate} ORDER BY i.id
"""


def _operation(connection, operation_id):
    return connection.exec_driver_sql(
        "SELECT id,kind,state,created_at,updated_at,parameters,json_type(parameters,'$.work_ids') AS scope_type FROM operations WHERE id=?",
        (operation_id,),
    ).mappings().first()


def _direct_candidate(connection, row, operation, *, dry_run=False):
    # The old direct query compared JSON values to INTEGER bind values without
    # casting. JSON strings (even '1') must not become explicit work identities.
    identity = row["resolved_work"]
    if (
        row["resolved_type"] not in ("integer", "real")
        or identity is None
        or not math.isfinite(identity)
        or int(identity) != identity
        or not -(2**63) <= identity < 2**63
    ):
        return None
    identity = int(identity)
    concern = (
        "original"
        if row["asset_id"] is not None or row["kind"] == "ugoira_pair"
        else "local"
        if row["record_id"] is not None
        or operation["kind"] == "thumbnails"
        or row["kind"] in ("gif", "thumbnail", "verify_derivative")
        else "work"
    )
    if dry_run:
        return identity, "item:" + row["id"], _candidate_values(operation, row, concern=concern)
    raise RuntimeError("direct task candidates must use normalized transactional maintenance")


def reconcile_item(connection, item_id):
    return tasks.reconcile_item(connection, item_id)


def _scope_values(connection, operation_id, *, members=None):
    operation = _operation(connection, operation_id)
    if operation is None or operation["kind"] not in LOCAL_KINDS or operation["scope_type"] is None:
        return set(), None
    # Keep CAST semantics of json_each, including scalar/object legacy values.
    if members is None:
        members = set(
            connection.exec_driver_sql(
                "SELECT DISTINCT CAST(value AS INTEGER) FROM operations,json_each(operations.parameters,'$.work_ids') WHERE operations.id=? AND CAST(value AS INTEGER) IS NOT NULL",
                (operation_id,),
            ).scalars()
        )
    if not members:
        return members, None
    item = connection.exec_driver_sql(
        """SELECT id,state,position,json_extract(result,'$.message') AS reason
        FROM operation_items INDEXED BY ix_items_target_scope WHERE operation_id=?
        AND json_extract(target,'$.work_id') IS NULL
        AND CAST(json_extract(target,'$.asset_id') AS TEXT) IS NULL
        AND CAST(json_extract(target,'$.record_id') AS TEXT) IS NULL
        ORDER BY CASE WHEN ? AND state='running' THEN 0 WHEN ? AND state='pending' THEN 1 ELSE 2 END,
            CASE WHEN state IN ('failed','not_executed') THEN 0 ELSE 1 END,position,id LIMIT 1""",
        (operation_id, int(operation["state"] in ACTIVE), int(operation["state"] in ACTIVE)),
    ).mappings().first()
    if item is None:
        any_item = connection.exec_driver_sql(
            "SELECT 1 FROM operation_items WHERE operation_id=? LIMIT 1", (operation_id,)
        ).first()
        if operation["state"] not in ACTIVE or any_item:
            return members, None
        item = {"id": None, "state": "pending", "position": 0, "reason": None}
    return members, _candidate_values(
        operation,
        item,
        concern="local" if operation["kind"] == "thumbnails" else "work",
    )


def reconcile_scope(connection, operation_id, *, membership_unchanged=False):
    return tasks.reconcile_scope(connection, operation_id, membership_unchanged=membership_unchanged)


def reconcile_operation(connection, operation_id):
    return tasks.reconcile_operation(connection, operation_id)


def _histories(connection, work_ids):
    result = {}
    for work_id in work_ids:
        winner = store.task_winner(connection, work_id, check_ready=False)
        if winner is not None:
            result[work_id] = SimpleNamespace(**winner["payload"])
    return result


def reconcile_task_states(connection, work_ids):
    """Task facts are combined at read time; resource/source caches stay separate."""
    return None


__all__ = [
    "ACTIVE",
    "LOCAL_KINDS",
    "_DIRECT_SQL",
    "_candidate_values",
    "_direct_candidate",
    "_histories",
    "_operation",
    "_scope_values",
    "reconcile_item",
    "reconcile_operation",
    "reconcile_scope",
    "reconcile_task_states",
]
