import json
import time

import pytest
from sqlalchemy import event, insert, select

from src.core.database import ArchiveDatabase
from src.core.models import Operation, OperationItem, TaskRound, utcnow
from src.core.runtime import Runtime, _startup_phase
from src.core.tasks import TaskQueue


def item(ident, operation_id, state):
    return dict(id=ident, operation_id=operation_id, item_key=ident,
                position=0, kind="verify", target={}, phase="checking", unit="items",
                depends_on=[], state=state, result={})


@pytest.mark.parametrize("parent_state,planning_complete,frozen,expected", [
    ("finished", True, False, "finished"),
    ("running", True, False, "planning"),
    ("interrupted", True, True, "ready"),
    ("planning", False, True, "planning"),
])
def test_recovery_keeps_parent_rules_and_resets_running_items(tmp_path, parent_state,
                                                            planning_complete, frozen, expected):
    db = ArchiveDatabase.create(tmp_path / "archive.db")
    queue = TaskQueue(db, {})
    try:
        with db.write() as session:
            round_record = TaskRound(id="round", state="running", frozen_at=utcnow() if frozen else None)
            session.add(round_record)
            session.flush()
            session.add(Operation(id="parent", round_id="round", kind="verify", label="synthetic", dedupe_key="synthetic",
                                  state=parent_state, result={"planning_complete": planning_complete}))
            session.flush()
            session.execute(insert(OperationItem), [item("running", "parent", "running"),
                                                   item("settled", "parent", "succeeded")])
        queue.recover()
        queue.recover()  # Reopening an already recovered queue is idempotent.
        with db.read() as session:
            assert session.get(OperationItem, "running").state == "pending"
            assert session.get(OperationItem, "settled").state == "succeeded"
            assert session.get(Operation, "parent").state == expected
    finally:
        db.close()


@pytest.mark.parametrize("running_count", [0, 2])
def test_recovery_reads_history_through_covering_index(tmp_path, running_count):
    db = ArchiveDatabase.create(tmp_path / "archive.db")
    queue = TaskQueue(db, {})
    try:
        with db.write() as session:
            session.add(Operation(id="history", kind="verify", label="synthetic", dedupe_key="synthetic", state="finished"))
            session.flush()
            rows = [item(f"history-{number}", "history", "succeeded") for number in range(4000)]
            for row in rows:
                row["target"] = {"synthetic_padding": "x" * 8192}
            rows.extend(item(f"running-{number}", "history", "running") for number in range(running_count))
            session.execute(insert(OperationItem), rows)
        statements = []
        def capture(connection, cursor, statement, parameters, context, many):
            if "operation_items.rowid IN" in statement:
                statements.append((statement, parameters))
        event.listen(db.writer_engine, "before_cursor_execute", capture)
        began = time.perf_counter()
        queue.recover()
        new_seconds = time.perf_counter() - began
        event.remove(db.writer_engine, "before_cursor_execute", capture)
        assert len(statements) == 1
        with db.writer_engine.connect() as connection:
            sql, params = statements[0]
            plan = [row[3] for row in connection.exec_driver_sql("EXPLAIN QUERY PLAN " + sql, params)]
            assert any("USING INTEGER PRIMARY KEY" in step for step in plan), plan
            assert any("COVERING INDEX" in step for step in plan), plan
            assert "SCAN operation_items" not in plan
            began = time.perf_counter()
            connection.exec_driver_sql("SELECT * FROM operation_items WHERE state='running'").fetchall()
            old_seconds = time.perf_counter() - began
        with db.read() as session:
            assert list(session.scalars(select(OperationItem.id).where(OperationItem.state == "running"))) == []
            assert session.get(Operation, "history").state == "finished"
        print(json.dumps(dict(rows=4000, running_count=running_count, plan=plan,
                              recovery_seconds=new_seconds, baseline_empty_select_seconds=old_seconds)))
    finally:
        db.close()


def test_synthetic_runtime_start_logs_stages_and_closes(tmp_path, capsys):
    runtime = Runtime(tmp_path / "archive.db", tmp_path / "images", create=True)
    try:
        runtime.start()
        assert runtime._started
    finally:
        assert runtime.close(timeout=10)
    output = capsys.readouterr().out
    for phase in ("database_open", "query_indexes", "wal_start", "publication_recovery",
                  "bookmark_start", "task_recovery", "workers_start"):
        assert f"startup phase={phase} state=begin" in output
        assert f"startup phase={phase} state=ok elapsed_ms=" in output


def test_startup_phase_records_failure_without_swallowing_it(capsys):
    with pytest.raises(ValueError):
        with _startup_phase("synthetic_failure"):
            raise ValueError("synthetic")
    assert "startup phase=synthetic_failure state=error elapsed_ms=" in capsys.readouterr().out


def test_recovery_failure_rolls_back_running_items_and_parent(tmp_path):
    db = ArchiveDatabase.create(tmp_path / "archive.db")
    queue = TaskQueue(db, {})
    try:
        with db.write() as session:
            session.add(Operation(id="parent", kind="verify", label="synthetic", dedupe_key="synthetic",
                                  state="running", detail="original"))
            session.flush()
            session.execute(insert(OperationItem), [item("running", "parent", "running")])
        def fail_update(connection, cursor, statement, parameters, context, many):
            if statement.startswith("UPDATE operation_items"):
                raise ValueError("synthetic write failure")
        event.listen(db.writer_engine, "before_cursor_execute", fail_update)
        try:
            with pytest.raises(ValueError, match="synthetic write failure"):
                queue.recover()
        finally:
            event.remove(db.writer_engine, "before_cursor_execute", fail_update)
        with db.read() as session:
            assert session.get(OperationItem, "running").state == "running"
            parent = session.get(Operation, "parent")
            assert parent.state == "running" and parent.detail == "original"
        queue.recover()
        with db.read() as session:
            assert session.get(OperationItem, "running").state == "pending"
            assert session.get(Operation, "parent").state == "planning"
    finally:
        db.close()


def test_synthetic_http_startup_becomes_ready_without_remote(tmp_path):
    from fastapi.testclient import TestClient
    from src.web import create_app

    runtime = Runtime(tmp_path / "archive.db", tmp_path / "images", create=True)
    application = create_app(runtime_factory=lambda: runtime, authenticate=False, schedule=False)
    began = time.perf_counter()
    with TestClient(application, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        response = client.get("/api/startup")
        assert response.status_code == 200
        assert response.json()["state"] == "ready"
        assert runtime.client is None
        print(json.dumps({"synthetic_http_ready_seconds": time.perf_counter() - began}))
    assert runtime._closed
