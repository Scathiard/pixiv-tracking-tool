"""Projection DDL installation, SQLite capture triggers, and schema validation."""
from __future__ import annotations

from functools import lru_cache
import re
from types import SimpleNamespace

from .. import normalized_task_projection as tasks
from .. import read_projection as store
from .cache import install_state_cache, invalidate_work_state_cache


def _queue(entity, expression, *, selection=None):
    if selection is not None:
        return f"INSERT OR IGNORE INTO read_model_dirty SELECT '{entity}',CAST({expression} AS TEXT) {selection};"
    return f"INSERT OR IGNORE INTO read_model_dirty SELECT '{entity}',CAST({expression} AS TEXT) WHERE {expression} IS NOT NULL;"


def _trigger(connection, name, table, event, body, *, when=None):
    connection.exec_driver_sql(
        f"CREATE TRIGGER {name} AFTER {event} ON {table} "
        + (f"WHEN {when} " if when else "")
        + f"BEGIN {body} END"
    )


def _source_triggers(connection):
    """Capture identities in SQL, so ORM, bulk statements and external writes agree."""
    for table in (
        "works",
        "work_revisions",
        "assets",
        "derivatives",
        "revision_assets",
        "revision_derivatives",
        "local_preferences",
        "remote_bookmarks",
        "archive_intents",
        "operations",
        "operation_items",
        "application_state",
        "work_tags",
    ):
        for action in ("INSERT", "UPDATE", "DELETE"):
            sides = ("NEW",) if action == "INSERT" else ("OLD",) if action == "DELETE" else ("OLD", "NEW")
            body = ""
            for side in sides:
                if table == "works":
                    body += _queue("work", f"{side}.id")
                    if action == "UPDATE":
                        body += _queue(
                            "resource_work",
                            f"{side}.id",
                            selection="WHERE OLD.id IS NOT NEW.id OR OLD.type IS NOT NEW.type OR OLD.page_count IS NOT NEW.page_count OR OLD.default_revision_id IS NOT NEW.default_revision_id",
                        )
                    else:
                        body += _queue("resource_work", f"{side}.id")
                elif table == "work_revisions":
                    body += _queue("revision", f"{side}.id")
                    body += _queue("lifecycle_revision", f"{side}.id")
                    body += _queue("work", "id", selection=f"FROM works WHERE default_revision_id={side}.id")
                elif table in ("local_preferences", "remote_bookmarks", "work_tags"):
                    body += _queue("work", f"{side}.work_id")
                elif table == "archive_intents":
                    body += _queue("work", "id", selection=f"FROM works WHERE pixiv_illust_id={side}.pixiv_illust_id")
                elif table == "operations":
                    body += _queue("operation", f"{side}.id")
                elif table == "operation_items":
                    body += _queue("item", f"{side}.id")
                    body += _queue("scope", f"{side}.operation_id")
                elif table == "application_state":
                    body += _queue(
                        "work",
                        f"CAST(substr({side}.key,18) AS INTEGER)",
                        selection=f"WHERE {side}.key LIKE 'maintenance_work:%'",
                    )
                elif table in ("revision_assets", "revision_derivatives"):
                    if table == "revision_assets":
                        body += _queue("revision", f"{side}.revision_id")
                    body += _queue("lifecycle_revision", f"{side}.revision_id")
                    body += _queue("work", "id", selection=f"FROM works WHERE default_revision_id={side}.revision_id")
                    body += _queue(
                        "resource_work",
                        "id",
                        selection=f"FROM works WHERE default_revision_id={side}.revision_id",
                    )
                else:
                    binding, physical = (
                        ("revision_assets", "asset_id")
                        if table == "assets"
                        else ("revision_derivatives", "derivative_id")
                    )
                    target = "asset_id" if table == "assets" else "record_id"
                    # Physical readiness changes update existing indexed slots
                    # by delta. Only identity/shape changes rebuild a scope.
                    structural_fields = (
                        ("id", "work_id", "revision_id", "role", "page_index")
                        if table == "assets"
                        else ("id", "work_id", "revision_id", "kind", "page_index", "spec_key")
                    )
                    structural = " OR ".join(f"OLD.{field} IS NOT NEW.{field}" for field in structural_fields)
                    structural_where = f"WHERE {structural}" if action == "UPDATE" else None
                    body += _queue("work", f"{side}.work_id")
                    body += _queue("resource_work", f"{side}.work_id", selection=structural_where)
                    if table == "assets":
                        # Every bound explicit archive really changes with its
                        # original file; derivative changes do not affect this
                        # archive-only pinned revision state.
                        body += _queue("revision", f"{side}.revision_id", selection=structural_where)
                        body += _queue(
                            "revision",
                            "revision_id",
                            selection=f"FROM {binding} WHERE {physical}={side}.id"
                            + (f" AND ({structural})" if action == "UPDATE" else ""),
                        )
                    body += _queue("lifecycle_revision", f"{side}.revision_id", selection=structural_where)
                    body += _queue(
                        "lifecycle_revision",
                        "revision_id",
                        selection=f"FROM {binding} WHERE {physical}={side}.id"
                        + (f" AND ({structural})" if action == "UPDATE" else ""),
                    )
                    current_users = (
                        f"FROM read_resource_facts INDEXED BY ix_read_resource_current_physical WHERE physical_id={side}.id AND substr(scope,1,5)='work:'"
                    )
                    body += _queue("work", "CAST(substr(scope,6) AS INTEGER)", selection=current_users)
                    body += _queue(
                        "resource_work",
                        "CAST(substr(scope,6) AS INTEGER)",
                        selection=current_users + (f" AND ({structural})" if action == "UPDATE" else ""),
                    )
                    if action == "UPDATE" and side == "NEW":
                        entity = "physical_asset" if table == "assets" else "physical_derivative"
                        body += _queue(
                            entity,
                            "NEW.id",
                            selection="WHERE OLD.state IS NOT NEW.state OR OLD.relative_path IS NOT NEW.relative_path",
                        )
                    task_selection = (
                        "FROM operation_items WHERE json_extract(target,'$.work_id') IS NULL AND "
                        + f"CAST(json_extract(target,'$.{target}') AS TEXT)={side}.id"
                    )
                    if action == "UPDATE":
                        task_selection += " AND (OLD.id IS NOT NEW.id OR OLD.work_id IS NOT NEW.work_id)"
                    body += _queue("item", "id", selection=task_selection)
            when = None
            if action == "UPDATE":
                fields = {
                    "operations": ("id", "kind", "state", "created_at", "updated_at"),
                    "operation_items": ("id", "operation_id", "state", "position", "kind"),
                    "assets": ("id", "work_id", "revision_id", "role", "page_index", "state", "relative_path"),
                    "derivatives": (
                        "id",
                        "work_id",
                        "revision_id",
                        "kind",
                        "page_index",
                        "spec_key",
                        "state",
                        "relative_path",
                    ),
                    "work_revisions": ("id", "work_id", "type", "page_count"),
                }.get(table)
                if fields:
                    expressions = [f"OLD.{name} IS NOT NEW.{name}" for name in fields]
                    if table == "operations":
                        expressions.append(
                            "json_extract(OLD.parameters,'$.work_ids') IS NOT json_extract(NEW.parameters,'$.work_ids')"
                        )
                    elif table == "operation_items":
                        expressions.extend(
                            f"json_extract(OLD.target,'$.{name}') IS NOT json_extract(NEW.target,'$.{name}')"
                            for name in ("work_id", "asset_id", "record_id")
                        )
                        expressions.append("json_extract(OLD.result,'$.message') IS NOT json_extract(NEW.result,'$.message')")
                    when = " OR ".join(expressions)
            _trigger(connection, f"read_capture_{table}_{action.lower()}", table, action, body, when=when)

    # Cursor/catalogue generation fences membership/order/filter changes only.
    # Download and task progress updates still refresh states atomically but do
    # not invalidate an otherwise stable browsing window.
    generation = _queue("generation", "'catalogue'")
    for table in ("works", "local_preferences", "remote_bookmarks", "archive_intents", "work_tags"):
        for action in ("INSERT", "DELETE"):
            _trigger(connection, f"read_generation_{table}_{action.lower()}", table, action, generation)
    shape = (
        "id",
        "pixiv_illust_id",
        "artist_id",
        "type",
        "page_count",
        "title",
        "posted_at",
        "downloaded_at",
        "time_basis",
        "default_revision_id",
    )
    _trigger(
        connection,
        "read_generation_works_update",
        "works",
        "UPDATE",
        generation,
        when=" OR ".join(f"OLD.{name} IS NOT NEW.{name}" for name in shape),
    )
    for table, columns in (
        ("local_preferences", ("work_id", "is_hidden")),
        ("remote_bookmarks", ("work_id", "value")),
        ("archive_intents", ("pixiv_illust_id", "mode")),
        ("work_tags", ("work_id", "tag")),
        ("artists", ("name",)),
    ):
        _trigger(
            connection,
            f"read_generation_{table}_update",
            table,
            "UPDATE",
            generation,
            when=" OR ".join(f"OLD.{name} IS NOT NEW.{name}" for name in columns),
        )


def install_projections(connection):
    """Install empty projections/triggers in an explicit new/candidate transaction."""
    from ..task_indexes import create_task_indexes
    from ..task_read_projection import install_task_read_projection
    from ..source_read_projection import install as install_source_projection
    from ..display_metadata import install as install_display_metadata
    from ..gallery_card_projection import install as install_gallery_cards

    invalidate_work_state_cache()
    store.install(connection)
    install_state_cache(connection)
    tasks.install(connection)
    create_task_indexes(connection)
    connection.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_bookmark_work_latest ON bookmark_operations(work_id,version DESC,created_at DESC,id DESC)"
    )
    connection.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_revision_visible_history ON work_revisions(work_id,state,ordinal DESC)")
    connection.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_revision_visible_order ON work_revisions(work_id,ordinal DESC) WHERE state != 'redundant'"
    )
    connection.exec_driver_sql(
        "CREATE INDEX ix_revision_selection ON work_revisions(work_id,(CASE WHEN state='complete' AND viewable=1 THEN 2 WHEN viewable=1 THEN 1 ELSE 0 END) DESC,ordinal DESC) WHERE state != 'redundant'"
    )
    _source_triggers(connection)
    install_task_read_projection(connection)
    install_source_projection(connection)
    install_display_metadata(connection)
    install_gallery_cards(connection)


def _normalized_ddl(statement):
    # Preserve SQL string literals/JSON paths while ignoring harmless token
    # spacing, keyword case, quoted identifiers and IF NOT EXISTS spelling.
    from ..index_preparation import _normalized_sql

    return tuple(_normalized_sql(statement))


@lru_cache(maxsize=1)
def _expected_projection_schema():
    """Generate the fixed contract with a recorder, never against a database."""
    class Recorder:
        connection = SimpleNamespace(driver_connection=SimpleNamespace(in_transaction=True))

        def __init__(self):
            self.statements = []

        def in_transaction(self):
            return True

        def exec_driver_sql(self, statement, *args):
            self.statements.append(statement)
            return self

        def scalars(self):
            return ()

    recorder = Recorder()
    install_projections(recorder)
    expected = {}
    for statement in recorder.statements:
        match = re.match(
            r"CREATE\s+(?:UNIQUE\s+)?(TABLE|INDEX|TRIGGER)\s+(?:IF\s+NOT\s+EXISTS\s+)?(\w+)",
            statement,
            re.IGNORECASE,
        )
        if match:
            expected[match.group(2).casefold()] = (match.group(1).casefold(), _normalized_ddl(statement))
    # Retain the old explicit startup preparation route for source task indexes.
    from ..task_indexes import TASK_INDEX_SQL

    for name, statement in TASK_INDEX_SQL.items():
        expected[name.casefold()] = ("index", _normalized_ddl(statement))
    return expected


def validate_projection_schema(connection):
    """Read-only schema-sized validation; reject same-name malformed objects."""
    expected = _expected_projection_schema()
    actual = {
        name.casefold(): (kind.casefold(), _normalized_ddl(statement))
        for name, kind, statement in connection.exec_driver_sql(
            "SELECT name,type,sql FROM sqlite_master WHERE type IN ('table','index','trigger') AND sql IS NOT NULL"
        )
    }
    from ..task_indexes import TASK_INDEX_SQL

    optional_missing = {name.casefold() for name in TASK_INDEX_SQL}
    for name, definition in expected.items():
        if name not in actual and name in optional_missing:
            continue
        if actual.get(name) != definition:
            raise store.ProjectionUnavailable(f"projection schema object is missing or incompatible: {name}")
    return {"objects": len(expected)}


__all__ = [
    "_expected_projection_schema",
    "_normalized_ddl",
    "_queue",
    "_source_triggers",
    "_trigger",
    "install_projections",
    "validate_projection_schema",
]
