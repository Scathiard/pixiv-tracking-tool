"""Work, revision, and physical resource projection reconciliation and state reads."""
from __future__ import annotations

import json
import time
from types import SimpleNamespace

from sqlalchemy import select
from sqlalchemy.orm import load_only
from sqlalchemy.orm.attributes import set_committed_value

from .. import diagnostics
from .. import normalized_task_projection as tasks
from .. import read_projection as store
from ..models import ArchiveIntent, LocalPreference, RemoteBookmark, Work, WorkRevision
from .cache import (
    _cached_task_winners,
    _read_cached_work_states,
    _write_cached_work_states,
    invalidate_work_state_cache,
)

BAD = ("missing", "failed", "invalid", "mismatch", "corrupt")


def _replace_resources(connection, scope, facts):
    """Resource fanout is bounded by the changed current/revision scope, not H."""
    existing = {
        row[0]: (row[1], tuple(row[2:]))
        for row in connection.exec_driver_sql(
            "SELECT slot,physical_id,recorded,verified,missing,thumbnail,gif FROM read_resource_facts WHERE scope=?",
            (scope,),
        )
    }
    for slot in existing.keys() - facts.keys():
        store.resource_fact(connection, scope, slot)
    for slot, (physical, values) in facts.items():
        normalized = tuple(values.get(key, 0) for key in store._FIELDS)
        if existing.get(slot) != (physical, normalized):
            store.resource_fact(connection, scope, slot, physical, **values)


def _asset_facts(rows):
    result = {}
    for row in rows:
        bad = row["state"] in BAD or not row["relative_path"]
        result[f"asset:{row['role']}:{row['page_index']}"] = (
            row["id"],
            {
                "recorded": 1,
                "verified": int(row["state"] == "verified" and bool(row["relative_path"])),
                "missing": int(bad),
            },
        )
    return result


def _derivative_values(row):
    """Retain eligible zero-readiness dependencies for future physical deltas."""
    thumbnail_slot = row["kind"] == "thumbnail" and row["page_index"] == 0 and row["spec_key"] == "v1"
    gif_slot = row["kind"] == "gif" and row["spec_key"] == "v1"
    if not thumbnail_slot and not gif_slot:
        return None
    return {
        "thumbnail": int(thumbnail_slot and row["state"] == "verified" and bool(row["relative_path"])),
        "gif": int(gif_slot and row["state"] in ("verified", "unknown") and bool(row["relative_path"])),
    }


def reconcile_physical_resources(connection, asset_ids=(), derivative_ids=()):
    """Update only affected physical slots; readiness writes never enumerate P.

    Reused files intentionally fan out to their actual dependent logical slots.
    Structural edits are separately captured for explicit scope replacement.
    """
    works, revisions = set(), set()
    for table, identities, prefix in (("assets", asset_ids, "asset:"), ("derivatives", derivative_ids, "derivative:")):
        columns = "state,relative_path" if table == "assets" else "kind,page_index,spec_key,state,relative_path"
        for identity in sorted(set(identities)):
            physical = connection.exec_driver_sql(
                f"SELECT {columns} FROM {table} WHERE id=?", (identity,)
            ).mappings().first()
            if physical is None:
                continue  # Deletions and identity edits rebuild captured scopes.
            _lifecycle_physical(connection, table, identity, physical)
            if table == "assets":
                values = {
                    "recorded": 1,
                    "verified": int(physical["state"] == "verified" and bool(physical["relative_path"])),
                    "missing": int(physical["state"] in BAD or not physical["relative_path"]),
                }
            else:
                values = _derivative_values(physical)
                if values is None:
                    continue
            expected = tuple(values.get(key, 0) for key in store._FIELDS)
            slots = connection.exec_driver_sql(
                "SELECT scope,slot,recorded,verified,missing,thumbnail,gif FROM read_resource_facts WHERE physical_id=? AND substr(slot,1,?)=?",
                (identity, len(prefix), prefix),
            ).all()
            for scope, slot, *old in slots:
                if not connection.exec_driver_sql("SELECT 1 FROM read_resource_totals WHERE scope=?", (scope,)).first():
                    raise store.ProjectionUnavailable("resource aggregate is missing; explicit repair is required")
                if tuple(old) != expected:
                    store.resource_fact(connection, scope, slot, identity, **values)
                if scope.startswith("work:"):
                    works.add(int(scope[5:]))
                elif scope.startswith("revision:"):
                    revisions.add(scope[9:])
    return works, revisions


def _lifecycle_fact(connection, revision_id, slot, physical_id=None, values=(0, 0, 0)):
    old = connection.exec_driver_sql(
        "SELECT verified,readable,gif FROM read_revision_lifecycle_facts WHERE revision_id=? AND slot=?",
        (revision_id, slot),
    ).first()
    previous = tuple(old) if old else (0, 0, 0)
    expected = values if physical_id is not None else (0, 0, 0)
    connection.exec_driver_sql("INSERT OR IGNORE INTO read_revision_lifecycle_totals(revision_id) VALUES(?)", (revision_id,))
    connection.exec_driver_sql(
        "UPDATE read_revision_lifecycle_totals SET verified=verified+?,readable=readable+?,gif=gif+? WHERE revision_id=?",
        (*[after - before for before, after in zip(previous, expected)], revision_id),
    )
    if physical_id is None:
        connection.exec_driver_sql(
            "DELETE FROM read_revision_lifecycle_facts WHERE revision_id=? AND slot=?", (revision_id, slot)
        )
    else:
        connection.exec_driver_sql(
            "INSERT INTO read_revision_lifecycle_facts VALUES(?,?,?,?,?,?) ON CONFLICT(revision_id,slot) DO UPDATE SET physical_id=excluded.physical_id,verified=excluded.verified,readable=excluded.readable,gif=excluded.gif",
            (revision_id, slot, physical_id, *expected),
        )


def _lifecycle_values(physical, *, derivative=False):
    present = bool(physical["relative_path"])
    verified = int(present and physical["state"] == "verified")
    readable = int(present and physical["state"] in ("verified", "unknown"))
    return (0, 0, readable) if derivative else (verified, readable, 0)


def _lifecycle_physical(connection, table, identity, physical):
    prefix = "asset:" if table == "assets" else "derivative:"
    expected = _lifecycle_values(physical, derivative=table == "derivatives")
    for revision_id, slot, verified, readable, gif in connection.exec_driver_sql(
        "SELECT revision_id,slot,verified,readable,gif FROM read_revision_lifecycle_facts WHERE physical_id=? AND substr(slot,1,?)=?",
        (identity, len(prefix), prefix),
    ).all():
        if not connection.exec_driver_sql(
            "SELECT 1 FROM read_revision_lifecycle_totals WHERE revision_id=?", (revision_id,)
        ).first():
            raise store.ProjectionUnavailable("revision lifecycle fact is missing; explicit repair is required")
        if (verified, readable, gif) != expected:
            _lifecycle_fact(connection, revision_id, slot, identity, expected)


def _lifecycle_resources(connection, revision, *, dry_run=False):
    required = "b.role IN ('ugoira_zip','ugoira_timing')" if revision.type == "ugoira" else "b.role='image' AND b.page_index<?"
    params = (revision.id,) if revision.type == "ugoira" else (revision.id, revision.page_count)
    facts = {
        f"asset:{row['role']}:{row['page_index']}": (row["id"], _lifecycle_values(row))
        for row in connection.exec_driver_sql(
            f"SELECT a.id,b.role,b.page_index,a.state,a.relative_path FROM revision_assets b JOIN assets a ON a.id=b.asset_id WHERE b.revision_id=? AND ({required})",
            params,
        ).mappings()
    }
    if revision.type == "ugoira":
        for row in connection.exec_driver_sql(
            "SELECT d.id,b.kind,b.page_index,b.spec_key,d.state,d.relative_path FROM revision_derivatives b JOIN derivatives d ON d.id=b.derivative_id WHERE b.revision_id=? AND b.kind='gif'",
            (revision.id,),
        ).mappings():
            facts[f"derivative:{row['kind']}:{row['page_index']}:{row['spec_key']}"] = (
                row["id"],
                _lifecycle_values(row, derivative=True),
            )
    if dry_run:
        return facts
    existing = {
        row[0]: (row[1], tuple(row[2:]))
        for row in connection.exec_driver_sql(
            "SELECT slot,physical_id,verified,readable,gif FROM read_revision_lifecycle_facts WHERE revision_id=?",
            (revision.id,),
        )
    }
    for slot in existing.keys() - facts.keys():
        _lifecycle_fact(connection, revision.id, slot)
    for slot, (physical, values) in facts.items():
        if existing.get(slot) != (physical, values):
            _lifecycle_fact(connection, revision.id, slot, physical, values)
    connection.exec_driver_sql("INSERT OR IGNORE INTO read_revision_lifecycle_totals(revision_id) VALUES(?)", (revision.id,))
    totals = tuple(sum(fact[1][index] for fact in facts.values()) for index in range(3))
    connection.exec_driver_sql(
        "UPDATE read_revision_lifecycle_totals SET verified=?,readable=?,gif=? WHERE revision_id=?",
        (*totals, revision.id),
    )
    connection.exec_driver_sql("DELETE FROM read_model_dirty WHERE entity='lifecycle_revision' AND identity=?", (revision.id,))


def cached_revision_facts(session, revision):
    """Same-writer lifecycle facts; structural changes explicitly refresh P."""
    connection = session.connection()
    pending = connection.exec_driver_sql(
        "SELECT 1 FROM read_model_dirty WHERE entity='lifecycle_revision' AND identity=?", (revision.id,)
    ).first()
    totals = connection.exec_driver_sql(
        "SELECT verified,readable,gif FROM read_revision_lifecycle_totals WHERE revision_id=?", (revision.id,)
    ).first()
    if pending:
        _lifecycle_resources(connection, revision)
        totals = connection.exec_driver_sql(
            "SELECT verified,readable,gif FROM read_revision_lifecycle_totals WHERE revision_id=?", (revision.id,)
        ).first()
    elif totals is None:
        raise store.ProjectionUnavailable("revision lifecycle fact is missing; explicit repair is required")
    expected = 2 if revision.type == "ugoira" else revision.page_count
    complete = totals[0] == expected
    viewable = totals[2] > 0 if revision.type == "ugoira" else totals[1] > 0
    return {"complete": complete, "viewable": viewable, "state": "complete" if complete else "partial" if viewable else "pending"}


def _work_resources(connection, work, *, dry_run=False):
    required = (
        "slot.role IN ('ugoira_zip','ugoira_timing') AND slot.page_index=0"
        if work.type == "ugoira"
        else "slot.role='image' AND slot.page_index<?"
    )
    params = (work.id,) if work.type == "ugoira" else (work.id, work.page_count)
    if work.default_revision_id is None:
        rows = connection.exec_driver_sql(
            f"SELECT slot.id,slot.role,slot.page_index,slot.state,slot.relative_path FROM assets slot WHERE slot.work_id=? AND slot.revision_id IS NULL AND ({required})",
            params,
        ).mappings()
        derivatives = connection.exec_driver_sql(
            "SELECT id,kind,page_index,spec_key,state,relative_path FROM derivatives WHERE work_id=? AND revision_id IS NULL",
            (work.id,),
        ).mappings()
    else:
        params = (work.default_revision_id,) if work.type == "ugoira" else (work.default_revision_id, work.page_count)
        rows = connection.exec_driver_sql(
            f"SELECT a.id,slot.role,slot.page_index,a.state,a.relative_path FROM revision_assets slot JOIN assets a ON a.id=slot.asset_id WHERE slot.revision_id=? AND ({required})",
            params,
        ).mappings()
        # Derivative readiness uses the physical file's shape and owner, while
        # original counts use logical binding shape, as in the legacy query.
        derivatives = connection.exec_driver_sql(
            "SELECT DISTINCT d.id,d.kind,d.page_index,d.spec_key,d.state,d.relative_path FROM revision_derivatives b JOIN derivatives d ON d.id=b.derivative_id WHERE b.revision_id=? AND d.work_id=?",
            (work.default_revision_id, work.id),
        ).mappings()
    facts = _asset_facts(rows)
    for row in derivatives:
        values = _derivative_values(row)
        if values is not None:
            facts["derivative:" + row["id"]] = (row["id"], values)
    if dry_run:
        return facts
    _replace_resources(connection, f"work:{work.id}", facts)


def _revision_resources(connection, revision, *, dry_run=False):
    required = (
        "slot.role IN ('ugoira_zip','ugoira_timing')"
        if revision.type == "ugoira"
        else "slot.role='image' AND slot.page_index<?"
    )
    params = (revision.id,) if revision.type == "ugoira" else (revision.id, revision.page_count)
    rows = connection.exec_driver_sql(
        f"SELECT a.id,slot.role,slot.page_index,a.state,a.relative_path FROM revision_assets slot JOIN assets a ON a.id=slot.asset_id WHERE slot.revision_id=? AND ({required})",
        params,
    ).mappings()
    facts = _asset_facts(rows)
    if dry_run:
        return facts
    _replace_resources(connection, "revision:" + revision.id, facts)
    if (
        connection.exec_driver_sql(
            "SELECT 1 FROM read_model_dirty WHERE entity='lifecycle_revision' AND identity=?", (revision.id,)
        ).first()
        or not connection.exec_driver_sql(
            "SELECT 1 FROM read_revision_lifecycle_totals WHERE revision_id=?", (revision.id,)
        ).first()
    ):
        _lifecycle_resources(connection, revision)


def _drop_scope(connection, scope):
    connection.exec_driver_sql("DELETE FROM read_resource_facts WHERE scope=?", (scope,))
    connection.exec_driver_sql("DELETE FROM read_resource_totals WHERE scope=?", (scope,))
    if scope.startswith("revision:"):
        connection.exec_driver_sql("DELETE FROM read_revision_lifecycle_facts WHERE revision_id=?", (scope[9:],))
        connection.exec_driver_sql("DELETE FROM read_revision_lifecycle_totals WHERE revision_id=?", (scope[9:],))


def _current_states(session, works, *, source_ids=None):
    from ..archive_state import _source_update

    connection = session.connection()
    result = {}
    for work in works.values():
        row = connection.exec_driver_sql(
            "SELECT recorded,verified,missing,thumbnail,gif FROM read_resource_totals WHERE scope=?",
            (f"work:{work.id}",),
        ).first()
        if row is None and connection.exec_driver_sql(
            "SELECT 1 FROM read_resource_facts WHERE scope=? LIMIT 1", (f"work:{work.id}",)
        ).first():
            raise store.ProjectionUnavailable("resource aggregate is missing; explicit repair is required")
        recorded, verified, bad, thumbnail, gif = tuple(row) if row else (0, 0, 0, 0, 0)
        total = 2 if work.type == "ugoira" else work.page_count
        missing = bad + max(0, total - recorded)
        unknown = total - verified - missing
        archive = {
            "state": "partial" if missing else "unknown" if unknown else "complete",
            "total": total,
            "verified": verified,
            "missing": missing,
            "unknown": unknown,
        }
        value = connection.exec_driver_sql(
            "SELECT value FROM application_state WHERE key=?", (f"maintenance_work:{work.id}",)
        ).scalar()
        value = json.loads(value) if value is not None else {}
        ledger = value if isinstance(value, dict) else {}
        if source_ids is None or work.id in source_ids:
            source_update = _source_update(work)
        else:
            previous = connection.exec_driver_sql(
                "SELECT value FROM read_work_state WHERE work_id=?", (work.id,)
            ).scalar()
            if previous is None:
                raise store.ProjectionUnavailable("current source state is missing; explicit repair is required")
            source_update = json.loads(previous)["source_update"]
        result[work.id] = {"archive": archive, "source_update": source_update}
    return result


def reconcile_works(session, work_ids, *, resource_ids=None, display_ids=None, raw_state_reader=None, raw_revision_reader=None):
    """Refresh K states; resource fanout only for captured resource/shape changes.

    Task and ledger changes use persistent totals and indexed winners. Explicit
    rebuild callers leave resource_ids unspecified to refresh all current scopes.
    """
    with diagnostics.span("projection.work.batch") as detail:
        ids = sorted(set(work_ids))
        detail["count"] = len(ids)
        if not ids:
            return
        if len(ids) > 200:
            for start in range(0, len(ids), 200):
                reconcile_works(
                    session,
                    ids[start : start + 200],
                    resource_ids=resource_ids,
                    display_ids=display_ids,
                    raw_state_reader=raw_state_reader,
                )
            return
        resources = set(ids) if resource_ids is None else resource_ids
        displays = set(ids) if display_ids is None else set(display_ids)
        detail.update(resource_count=len(resources), display_count=len(displays))
        connection = session.connection()
        fields = (
            Work.id,
            Work.pixiv_illust_id,
            Work.artist_id,
            Work.title,
            Work.type,
            Work.page_count,
            Work.posted_at,
            Work.downloaded_at,
            Work.default_revision_id,
            Work.latest_revision_id,
        )
        works = {
            work.id: work
            for work in session.scalars(
                select(Work)
                .where(Work.id.in_(ids))
                .options(load_only(*fields, raiseload=True))
                .execution_options(populate_existing=True)
            )
        }
        selected_source_ids = sorted(set(works) & displays)
        if selected_source_ids:
            with diagnostics.span("projection.work.display", count=len(selected_source_ids)):
                for work_id, metadata in session.execute(
                    select(Work.id, Work.source_metadata).where(Work.id.in_(selected_source_ids))
                ):
                    set_committed_value(works[work_id], "source_metadata", metadata)
        hidden = set(
            session.scalars(
                select(LocalPreference.work_id).where(
                    LocalPreference.work_id.in_(ids), LocalPreference.is_hidden.is_(True)
                )
            )
        )
        favorites = set(
            session.scalars(
                select(RemoteBookmark.work_id).where(
                    RemoteBookmark.work_id.in_(ids), RemoteBookmark.value.is_(True)
                )
            )
        )
        suppressed = set(
            session.scalars(
                select(Work.id)
                .join(ArchiveIntent, ArchiveIntent.pixiv_illust_id == Work.pixiv_illust_id)
                .where(Work.id.in_(ids), ArchiveIntent.mode == "suppressed")
            )
        )
        for work in works.values():
            if work.id in resources:
                with diagnostics.span("projection.work.resources", work=diagnostics.ref(work.id)):
                    _work_resources(connection, work)
        with diagnostics.span("projection.work.states", count=len(works)):
            states = _current_states(session, works, source_ids=displays)
        invalidate_work_state_cache(ids)
        for work_id in ids:
            work = works.get(work_id)
            if work is None:
                store.work_fact(connection, work_id)
                connection.exec_driver_sql("DELETE FROM read_work_state WHERE work_id=?", (work_id,))
                _drop_scope(connection, f"work:{work_id}")
                continue
            store.work_fact(
                connection,
                work.id,
                order_key=work.posted_at.isoformat() if work.posted_at else "",
                visible=work.id not in hidden and work.id not in suppressed,
                artist_id=work.artist_id,
                work_type=work.type,
                favorite=work.id in favorites,
                title=work.title,
                added_key=work.downloaded_at.isoformat(),
            )
            connection.exec_driver_sql(
                "INSERT INTO read_work_state VALUES(?,?) ON CONFLICT(work_id) DO UPDATE SET value=excluded.value",
                (work.id, json.dumps(states[work.id], ensure_ascii=False)),
            )


def reconcile_revisions(session, revision_ids, *, resource_ids=None, raw_revision_reader=None):
    with diagnostics.span("projection.revision.batch") as detail:
        connection = session.connection()
        resources = None if resource_ids is None else set(resource_ids)
        ids = sorted(set(revision_ids))
        detail.update(count=len(ids), resource_count=None if resources is None else len(resources))
        for revision_id in ids:
            statement = select(WorkRevision).where(WorkRevision.id == revision_id)
            if raw_revision_reader is None:
                statement = statement.options(
                    load_only(
                        WorkRevision.id,
                        WorkRevision.work_id,
                        WorkRevision.type,
                        WorkRevision.page_count,
                        raiseload=True,
                    )
                )
            revision = session.scalar(statement.execution_options(populate_existing=True))
            if revision is None:
                connection.exec_driver_sql("DELETE FROM read_revision_state WHERE revision_id=?", (revision_id,))
                _drop_scope(connection, "revision:" + revision_id)
                continue
            if resources is None or revision.id in resources:
                with diagnostics.span("projection.revision.resources", revision=diagnostics.ref(revision.id)):
                    _revision_resources(connection, revision)
            row = connection.exec_driver_sql(
                "SELECT recorded,verified,missing FROM read_resource_totals WHERE scope=?",
                ("revision:" + revision.id,),
            ).first()
            recorded, verified, bad = tuple(row) if row else (0, 0, 0)
            total = 2 if revision.type == "ugoira" else revision.page_count
            missing = bad + max(0, total - recorded)
            unknown = max(0, total - verified - missing)
            value = {
                "state": "partial" if missing else "unknown" if unknown else "complete",
                "total": total,
                "verified": verified,
                "missing": missing,
                "unknown": unknown,
            }
            if raw_revision_reader is not None:
                value = raw_revision_reader(session, revision)
            connection.exec_driver_sql(
                "INSERT INTO read_revision_state VALUES(?,?) ON CONFLICT(revision_id) DO UPDATE SET value=excluded.value",
                (revision.id, json.dumps(value, ensure_ascii=False)),
            )


def read_work_states(session, works):
    """Compose current parent state for only the requested Work identities."""
    from ..archive_state import _processing, _recovery

    works = list(works)
    connection = session.connection()
    store.session_generation(session)
    work_types = {work.id: getattr(work, "type", None) for work in works}
    ids = sorted(work_types)
    observing = diagnostics.enabled()
    use_cache = "read_projection_generation" in session.info and not observing
    bind_engine = getattr(session.bind, "engine", session.bind)
    db_key = (id(bind_engine), str(getattr(bind_engine, "url", getattr(session.bind, "url", ""))))
    result = {}
    idle = SimpleNamespace(item_state=None, operation_state=None, operation_id=None, reason=None, concern=None)
    for start in range(0, len(ids), 240):
        selected = ids[start : start + 240]
        snapshots = _read_cached_work_states(db_key, selected) if use_cache else {}
        missing = [work_id for work_id in selected if work_id not in snapshots]
        if missing:
            placeholders = ",".join("?" for _ in missing)
            need_work_type = any(not isinstance(work_types.get(work_id), str) for work_id in missing)
            with diagnostics.span("read.work_states.execute", selected_count=len(missing)):
                if need_work_type:
                    rows = connection.exec_driver_sql(
                        f"""SELECT s.work_id,s.value,o.work_type,r.thumbnail,r.gif,l.value
                    FROM read_work_state s JOIN read_work_order o ON o.work_id=s.work_id
                    LEFT JOIN read_resource_totals r ON r.scope='work:'||s.work_id
                    LEFT JOIN application_state l ON l.key='maintenance_work:'||s.work_id
                    WHERE s.work_id IN ({placeholders})""",
                        tuple(missing),
                    )
                else:
                    rows = connection.exec_driver_sql(
                        f"""SELECT s.work_id,s.value,NULL,r.thumbnail,r.gif,l.value
                    FROM read_work_state s
                    LEFT JOIN read_resource_totals r ON r.scope='work:'||s.work_id
                    LEFT JOIN application_state l ON l.key='maintenance_work:'||s.work_id
                    WHERE s.work_id IN ({placeholders})""",
                        tuple(missing),
                    )
            consumed, decode_seconds = 0, 0.0
            fetched_entries = {}
            with diagnostics.span("read.work_states.consume", selected_count=len(missing)) as observation:
                try:
                    for work_id, encoded, row_type, thumbnail, gif, ledger_value in rows:
                        consumed += 1
                        began = time.perf_counter() if observing else 0
                        try:
                            work_type = row_type if need_work_type else work_types[work_id]
                            value = json.loads(encoded)
                            ledger = json.loads(ledger_value) if ledger_value is not None else {}
                            ledger = ledger if isinstance(ledger, dict) else {}
                            local_gap = not thumbnail or (work_type == "ugoira" and not gif)
                            entry = (value, ledger, local_gap)
                            snapshots[work_id] = entry
                            fetched_entries[work_id] = entry
                        finally:
                            if observing:
                                decode_seconds += time.perf_counter() - began
                finally:
                    observation.update(row_count=consumed, decode_ms=decode_seconds * 1000)
            if use_cache and fetched_entries:
                _write_cached_work_states(db_key, fetched_entries)
        history_ids = {
            work_id
            for work_id, (value, _, local_gap) in snapshots.items()
            if value["archive"]["missing"] or local_gap or value["source_update"]["pending"]
        }
        # Historical failures only affect processing while a relevant gap
        # remains. Active work is still composed for every requested identity.
        if use_cache:
            task_winners = _cached_task_winners(session, connection, selected, history_ids)
        else:
            task_winners = tasks.winners(connection, selected, history_ids=history_ids)
        with diagnostics.span("read.work_states.assemble", selected_count=len(selected)):
            for work_id, (value, ledger, local_gap) in snapshots.items():
                archive, source_update = value["archive"], value["source_update"]
                winner = task_winners.get(work_id)
                history = SimpleNamespace(**winner["payload"]) if winner is not None else idle
                processing = _processing(
                    history,
                    ledger,
                    original_gap=bool(archive["missing"]),
                    local_gap=local_gap,
                    source_pending=source_update["pending"],
                )
                result[work_id] = {**value, "processing": processing, "recovery": _recovery(ledger, processing, archive)}
    if set(result) != set(ids):
        raise store.ProjectionUnavailable("work state is missing; explicit repair is required")
    return result


def read_revision_state(session, revision_id):
    connection = session.connection()
    store.session_generation(session)
    value = connection.exec_driver_sql(
        "SELECT value FROM read_revision_state WHERE revision_id=?", (revision_id,)
    ).scalar()
    if value is None:
        raise store.ProjectionUnavailable("revision state is missing; explicit repair is required")
    return json.loads(value)


__all__ = [
    "BAD",
    "_asset_facts",
    "_current_states",
    "_derivative_values",
    "_drop_scope",
    "_lifecycle_fact",
    "_lifecycle_physical",
    "_lifecycle_resources",
    "_lifecycle_values",
    "_replace_resources",
    "_revision_resources",
    "_work_resources",
    "cached_revision_facts",
    "read_revision_state",
    "read_work_states",
    "reconcile_physical_resources",
    "reconcile_revisions",
    "reconcile_works",
]
