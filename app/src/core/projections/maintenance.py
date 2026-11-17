"""Projection maintenance coordinator, explicit rebuild, and full verification."""
from __future__ import annotations

import sys

from sqlalchemy import select
from sqlalchemy.orm import load_only

from .. import diagnostics
from .. import normalized_task_projection as tasks
from .. import read_projection as store
from ..models import ArchiveIntent, LocalPreference, RemoteBookmark, Work, WorkRevision
from .archive_state import (
    _lifecycle_resources,
    _revision_resources,
    _work_resources,
    read_revision_state,
    read_work_states,
    reconcile_physical_resources,
    reconcile_revisions,
    reconcile_works,
)
from .cache import STATE_TABLES, invalidate_work_state_cache
from .schema import install_projections, validate_projection_schema
from .task_state import reconcile_item, reconcile_operation, reconcile_scope, reconcile_task_states


def _facade_callable(name, fallback):
    """Honor monkeypatches applied to the src.core.projection_maintenance facade."""
    facade = sys.modules.get("src.core.projection_maintenance")
    return getattr(facade, name, fallback) if facade is not None else fallback


def maintain_projections(session):
    """Consume this writer's trigger queue before commit; never commits itself."""
    from ..display_metadata import maintain as maintain_display_metadata
    from ..gallery_card_projection import reconcile_cards
    from ..source_read_projection import DIRTY_ENTITIES, maintain as maintain_source_projection

    with diagnostics.span("projection.flush"):
        session.flush()
    connection = session.connection()
    with diagnostics.span("projection.dirty") as detail:
        dirty = connection.exec_driver_sql("SELECT entity,identity FROM read_model_dirty").all()
        detail["count"] = len(dirty)
    if not dirty:
        return {"works": 0, "revisions": 0, "operations": 0, "items": 0}
    session.info["had_dirty_projections"] = True
    entities = {}
    for entity, identity in dirty:
        entities.setdefault(entity, set()).add(identity)
    allowed = {
        "work",
        "resource_work",
        "revision",
        "lifecycle_revision",
        "physical_asset",
        "physical_derivative",
        "operation",
        "item",
        "scope",
        "scope_definition",
        "generation",
        "task_status",
        "display_work",
        "display_revision",
        "card_work",
        "card_artist",
    } | DIRTY_ENTITIES
    if set(entities) - allowed:
        raise store.ProjectionUnavailable("unrecognized dirty source identity; explicit repair is required")
    if (
        set(entities) & {"generation", "resource_work", "physical_asset", "physical_derivative"}
        and not session.info.get("bookmark_only_write")
    ):
        session.info["media_access_invalidated"] = True
    works = {int(value) for value in entities.get("work", ())}
    task_works = set()
    operations = entities.get("operation", set())
    op_reconcile = _facade_callable("reconcile_operation", reconcile_operation)
    with diagnostics.span("projection.operations", count=len(operations)) as detail:
        for operation_id in sorted(operations):
            task_works.update(op_reconcile(connection, operation_id))
        detail["affected_count"] = len(task_works)
    item_reconcile = _facade_callable("reconcile_item", reconcile_item)
    with diagnostics.span("projection.items", count=len(entities.get("item", ()))):
        for item_id in sorted(entities.get("item", ())):
            task_works.update(item_reconcile(connection, item_id))
    scope_reconcile = _facade_callable("reconcile_scope", reconcile_scope)
    with diagnostics.span("projection.scopes", count=len(entities.get("scope", set()))):
        for operation_id in sorted(entities.get("scope", set())):
            task_works.update(scope_reconcile(connection, operation_id, membership_unchanged=True))
    resources = {int(value) for value in entities.get("resource_work", ())}
    for operation_id in sorted(entities.get("scope_definition", set())):
        tasks.reconcile_scope(connection, operation_id, membership_unchanged=False)
    phys_reconcile = _facade_callable("reconcile_physical_resources", reconcile_physical_resources)
    with diagnostics.span(
        "projection.physical",
        asset_count=len(entities.get("physical_asset", ())),
        derivative_count=len(entities.get("physical_derivative", ())),
    ) as detail:
        physical_works, physical_revisions = phys_reconcile(
            connection,
            entities.get("physical_asset", ()),
            entities.get("physical_derivative", ()),
        )
        detail.update(work_count=len(physical_works), revision_count=len(physical_revisions))
    works.update(physical_works)
    displays = (
        resources
        | {int(value) for value in entities.get("source_work", ())}
        | {int(value) for value in entities.get("display_work", ())}
    )
    works.update(resources)
    works.update(displays)
    works_reconcile = _facade_callable("reconcile_works", reconcile_works)
    with diagnostics.span(
        "projection.works", count=len(works), resource_count=len(resources), display_count=len(displays)
    ):
        works_reconcile(session, works, resource_ids=resources, display_ids=displays)
    _facade_callable("reconcile_task_states", reconcile_task_states)(connection, task_works - works)
    revision_resources = entities.get("revision", set())
    revisions = revision_resources | physical_revisions
    rev_reconcile = _facade_callable("reconcile_revisions", reconcile_revisions)
    with diagnostics.span("projection.revisions", count=len(revisions), resource_count=len(revision_resources)):
        rev_reconcile(session, revisions, resource_ids=revision_resources)
    with diagnostics.span(
        "projection.lifecycle", count=len(entities.get("lifecycle_revision", set()) - revision_resources)
    ):
        for revision_id in entities.get("lifecycle_revision", set()) - revision_resources:
            revision = session.scalar(
                select(WorkRevision)
                .where(WorkRevision.id == revision_id)
                .options(load_only(WorkRevision.id, WorkRevision.type, WorkRevision.page_count, raiseload=True))
            )
            if revision is not None:
                _lifecycle_resources(connection, revision)
    with diagnostics.span("projection.source", resource_count=len(resources)):
        maintain_source_projection(connection, work_ids=resources)
    with diagnostics.span("projection.display"):
        maintain_display_metadata(connection)
    card_ids = works | {int(value) for value in entities.get("card_work", ())}
    for artist_id in entities.get("card_artist", ()):
        card_ids.update(
            connection.exec_driver_sql(
                "SELECT work_id FROM read_gallery_cards WHERE artist_id=?", (int(artist_id),)
            ).scalars()
        )
    with diagnostics.span("projection.cards", count=len(card_ids)):
        reconcile_cards(connection, card_ids)
    # Delete precisely the captured identities after every reconciler succeeds.
    with diagnostics.span("projection.finalize", count=len(dirty)):
        connection.exec_driver_sql("DELETE FROM read_model_dirty")
        store.finish_verified_batch(connection, advance_generation="generation" in entities)
    if set(entities) & {
        "generation",
        "work",
        "resource_work",
        "source_work",
        "source_local_work",
        "source_artist",
        "display_work",
        "display_revision",
        "card_work",
        "card_artist",
    }:
        session.info["catalogue_data_changed"] = True
    if "generation" in entities and "catalogue_change_generation" in session.info:
        if session.info.get("bookmark_only_write") and set(entities) <= {"work", "generation", "card_work"}:
            old_gen = session.info["catalogue_change_generation"]
            connection.exec_driver_sql(
                "UPDATE application_state SET value=json_set(value,'$.generation',?) "
                "WHERE key='cache:tag_counts_v1' AND json_extract(value,'$.generation')=?",
                (old_gen + 1, old_gen),
            )
            session.info["tag_counts_preserved"] = True
        # Keep the original captured identities before task/artist expansion.
        # An artist-name-only change intentionally sends an empty work set:
        # complex filters still need to discard the previous generation.
        changed_ids = session.info.setdefault("catalogue_change_work_ids", set())
        for entity in ("work", "resource_work", "source_work", "display_work", "card_work"):
            changed_ids.update(int(value) for value in entities.get(entity, ()))
        session.info["catalogue_change_generation"] += 1
    return {
        "works": len(works | task_works),
        "revisions": len(revisions),
        "operations": len(operations),
        "items": len(entities.get("item", ())),
    }


def rebuild_projections(session):
    """Explicit candidate backfill/repair; source records remain untouched."""
    from ..display_metadata import rebuild as rebuild_display_metadata
    from ..gallery_card_projection import backfill as backfill_gallery_cards
    from ..source_read_projection import rebuild as rebuild_source_projection
    from ..task_read_projection import rebuild_task_read_projection

    _facade_callable("invalidate_work_state_cache", invalidate_work_state_cache)()
    session.info["media_access_invalidated"] = True
    session.flush()
    connection = session.connection()
    connection.exec_driver_sql("UPDATE read_model_meta SET ready=0 WHERE id=1")
    for table in (
        "read_resource_facts",
        "read_resource_totals",
        "read_work_order",
        "read_common_counts",
        "read_task_candidates",
        "read_operation_scope",
        "read_revision_lifecycle_facts",
        "read_revision_lifecycle_totals",
        *STATE_TABLES,
    ):
        connection.exec_driver_sql(f"DELETE FROM {table}")
    rebuild_task_read_projection(connection)
    tasks.backfill(connection)
    ids = list(session.scalars(select(Work.id).order_by(Work.id)))
    works_reconcile = _facade_callable("reconcile_works", reconcile_works)
    # Bounded batches avoid SQLite variable limits and large ORM retention.
    for start in range(0, len(ids), 200):
        works_reconcile(session, ids[start : start + 200])
    rev_reconcile = _facade_callable("reconcile_revisions", reconcile_revisions)
    rev_reconcile(session, session.scalars(select(WorkRevision.id)).all())
    rebuild_task_read_projection(connection)
    rebuild_source_projection(connection)
    rebuild_display_metadata(session)
    backfill_gallery_cards(connection)
    connection.exec_driver_sql("DELETE FROM read_model_dirty")
    store.finish_verified_batch(connection)
    return {
        "works": len(ids),
        "revisions": connection.exec_driver_sql("SELECT count(*) FROM read_revision_state").scalar(),
    }


def _verify_resource_scope(connection, scope, expected):
    actual = {}
    for row in connection.exec_driver_sql(
        "SELECT slot,physical_id,recorded,verified,missing,thumbnail,gif FROM read_resource_facts WHERE scope=?",
        (scope,),
    ):
        actual[row[0]] = (row[1], dict(zip(store._FIELDS, row[2:])))
    normalized = {
        slot: (physical, {key: values.get(key, 0) for key in store._FIELDS})
        for slot, (physical, values) in expected.items()
    }
    if actual != normalized:
        raise store.ProjectionUnavailable("resource source fact mismatch")


def _verify_tasks(connection):
    return tasks.verify(connection)


def verify_projections(session):
    """Explicit full candidate validation; this is never an ordinary read path."""
    from ..archive_state import raw_work_states
    from ..display_metadata import verify as verify_display_metadata
    from ..gallery_card_projection import verify as verify_gallery_cards
    from ..library import Library
    from ..revisions import revision_facts
    from ..source_read_projection import verify as verify_source_projection
    from ..task_read_projection import verify_task_read_projection

    _facade_callable("invalidate_work_state_cache", invalidate_work_state_cache)()
    connection = session.connection()
    _facade_callable("validate_projection_schema", validate_projection_schema)(connection)
    generation = store.require_ready(connection)
    # Empty source scopes may legitimately omit a totals row, but every
    # nonempty factual scope requires its aggregate. Check both directions:
    # beginning only from totals would overlook a deleted aggregate entirely.
    if connection.exec_driver_sql(
        """SELECT 1 FROM read_resource_facts f
        LEFT JOIN read_resource_totals t ON t.scope=f.scope
        WHERE t.scope IS NULL LIMIT 1"""
    ).first():
        raise store.ProjectionUnavailable("resource aggregate is missing")
    if connection.exec_driver_sql(
        """SELECT scope FROM
        (SELECT scope FROM read_resource_facts UNION SELECT scope FROM read_resource_totals)
        WHERE scope NOT IN
        (SELECT 'work:'||id FROM works UNION ALL SELECT 'revision:'||id FROM work_revisions)
        LIMIT 1"""
    ).first():
        raise store.ProjectionUnavailable("orphan resource scope")
    source_ids = set(session.scalars(select(Work.id)))
    projected_ids = set(connection.exec_driver_sql("SELECT work_id FROM read_work_state").scalars())
    ordered_ids = set(connection.exec_driver_sql("SELECT work_id FROM read_work_order").scalars())
    if source_ids != projected_ids or source_ids != ordered_ids:
        raise store.ProjectionUnavailable("work projection membership mismatch")
    revision_ids = set(session.scalars(select(WorkRevision.id)))
    if revision_ids != set(connection.exec_driver_sql("SELECT revision_id FROM read_revision_state").scalars()):
        raise store.ProjectionUnavailable("revision projection membership mismatch")
    if revision_ids != set(
        connection.exec_driver_sql("SELECT revision_id FROM read_revision_lifecycle_totals").scalars()
    ):
        raise store.ProjectionUnavailable("revision lifecycle membership mismatch")
    if connection.exec_driver_sql(
        "SELECT 1 FROM read_revision_lifecycle_facts WHERE revision_id NOT IN (SELECT id FROM work_revisions) LIMIT 1"
    ).first():
        raise store.ProjectionUnavailable("orphan revision lifecycle fact")
    # Compare archive/processing values to the independent source reader, which
    # retains the original JSON identity selection and winner semantics.
    hidden = set(session.scalars(select(LocalPreference.work_id).where(LocalPreference.is_hidden.is_(True))))
    favorites = set(session.scalars(select(RemoteBookmark.work_id).where(RemoteBookmark.value.is_(True))))
    suppressed = set(
        session.scalars(
            select(Work.id)
            .join(ArchiveIntent, ArchiveIntent.pixiv_illust_id == Work.pixiv_illust_id)
            .where(ArchiveIntent.mode == "suppressed")
        )
    )
    ids = sorted(source_ids)
    work_state_reader = _facade_callable("read_work_states", read_work_states)
    revision_state_reader = _facade_callable("read_revision_state", read_revision_state)
    for start in range(0, len(ids), 200):
        works = list(session.scalars(select(Work).where(Work.id.in_(ids[start : start + 200]))))
        expected, _ = raw_work_states(session, works)
        if expected != work_state_reader(session, works):
            raise store.ProjectionUnavailable("current work state mismatch")
        for work in works:
            expected_order = (
                work.posted_at.isoformat() if work.posted_at else "",
                int(work.id not in hidden and work.id not in suppressed),
                work.artist_id,
                work.type,
                int(work.id in favorites),
                connection.exec_driver_sql("SELECT lower(?)", (work.title,)).scalar(),
                work.downloaded_at.isoformat(),
            )
            actual_order = connection.exec_driver_sql(
                "SELECT order_key,visible,artist_id,work_type,favorite,title_key,added_key FROM read_work_order WHERE work_id=?",
                (work.id,),
            ).first()
            if tuple(actual_order) != expected_order:
                raise store.ProjectionUnavailable("work ordering/filter fact mismatch")
            _verify_resource_scope(connection, f"work:{work.id}", _work_resources(connection, work, dry_run=True))
    for revision in session.scalars(select(WorkRevision)):
        if Library._raw_revision_archive(session, revision) != revision_state_reader(session, revision.id):
            raise store.ProjectionUnavailable("revision archive state mismatch")
        _verify_resource_scope(
            connection, "revision:" + revision.id, _revision_resources(connection, revision, dry_run=True)
        )
        lifecycle = _lifecycle_resources(connection, revision, dry_run=True)
        actual_lifecycle = {
            row[0]: (row[1], tuple(row[2:]))
            for row in connection.exec_driver_sql(
                "SELECT slot,physical_id,verified,readable,gif FROM read_revision_lifecycle_facts WHERE revision_id=?",
                (revision.id,),
            )
        }
        if lifecycle != actual_lifecycle:
            raise store.ProjectionUnavailable("revision lifecycle source fact mismatch")
        expected_lifecycle_totals = tuple(sum(fact[1][index] for fact in lifecycle.values()) for index in range(3))
        actual_lifecycle_totals = tuple(
            connection.exec_driver_sql(
                "SELECT verified,readable,gif FROM read_revision_lifecycle_totals WHERE revision_id=?", (revision.id,)
            ).one()
        )
        if expected_lifecycle_totals != actual_lifecycle_totals:
            raise store.ProjectionUnavailable("revision lifecycle aggregate mismatch")
        total = 2 if revision.type == "ugoira" else revision.page_count
        complete = actual_lifecycle_totals[0] == total
        viewable = actual_lifecycle_totals[2 if revision.type == "ugoira" else 1] > 0
        if revision_facts(session, revision) != {
            "complete": complete,
            "viewable": viewable,
            "state": "complete" if complete else "partial" if viewable else "pending",
        }:
            raise store.ProjectionUnavailable("revision lifecycle oracle mismatch")
    _verify_tasks(connection)
    verify_task_read_projection(connection)
    verify_source_projection(connection)
    verify_display_metadata(session)
    mismatched = connection.exec_driver_sql(
        """SELECT t.scope FROM read_resource_totals t LEFT JOIN
        (SELECT scope,sum(recorded) recorded,sum(verified) verified,sum(missing) missing,sum(thumbnail) thumbnail,sum(gif) gif
         FROM read_resource_facts GROUP BY scope) f ON f.scope=t.scope
        WHERE t.recorded<>coalesce(f.recorded,0) OR t.verified<>coalesce(f.verified,0)
           OR t.missing<>coalesce(f.missing,0) OR t.thumbnail<>coalesce(f.thumbnail,0) OR t.gif<>coalesce(f.gif,0) LIMIT 1"""
    ).first()
    if mismatched:
        raise store.ProjectionUnavailable("resource aggregate mismatch")
    expected_counts = {
        "artists": connection.exec_driver_sql("SELECT count(*) FROM artists").scalar(),
        "visible": connection.exec_driver_sql("SELECT count(*) FROM read_work_order WHERE visible=1").scalar(),
        "favorite": connection.exec_driver_sql(
            "SELECT count(*) FROM read_work_order WHERE visible=1 AND favorite=1"
        ).scalar(),
    }
    for column, prefix in (("artist_id", "artist"), ("work_type", "type")):
        for key, count in connection.exec_driver_sql(
            f"SELECT {column},count(*) FROM read_work_order WHERE visible=1 GROUP BY {column}"
        ):
            expected_counts[f"{prefix}:{key}"] = count
    actual = dict(connection.exec_driver_sql("SELECT scope,value FROM read_common_counts").all())
    if any(actual.get(key, 0) != value for key, value in expected_counts.items()) or any(
        value != expected_counts.get(key, 0) for key, value in actual.items()
    ):
        raise store.ProjectionUnavailable("common count mismatch")
    verify_gallery_cards(connection)
    return {"works": len(source_ids), "revisions": len(revision_ids), "generation": generation}


__all__ = [
    "_verify_resource_scope",
    "_verify_tasks",
    "maintain_projections",
    "rebuild_projections",
    "verify_projections",
]
