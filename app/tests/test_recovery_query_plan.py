"""Startup recovery seeks each parent's state prefix; synthetic data only."""
import json

import pytest
from sqlalchemy import create_engine, event, insert, select

from src.core.database import ArchiveDatabase
from src.core.models import Base, Operation, OperationItem
from src.core.tasks import TaskQueue


@pytest.fixture
def recovery_case(tmp_path):
    database = ArchiveDatabase.create(tmp_path / "recovery.db")
    queue = TaskQueue(database, {})
    try:
        yield database, queue
    finally:
        queue.stop()
        database.close()


def test_empty_recovery_does_not_visit_settled_item_history(recovery_case):
    database, queue = recovery_case
    statements = []

    def capture(connection, cursor, statement, parameters, context, many):
        if statement.lstrip().startswith("SELECT operation_items."):
            statements.append((statement, parameters))

    event.listen(database.writer_engine, "before_cursor_execute", capture)
    try:
        queue.recover()
    finally:
        event.remove(database.writer_engine, "before_cursor_execute", capture)
    assert len(statements) == 1
    statement, parameters = statements[0]

    # Replay the actual startup SELECT against the same model indexes without
    # unrelated projection writes. This isolates historical-row visitation.
    engine = create_engine("sqlite://")
    try:
        Base.metadata.create_all(engine)
        with engine.begin() as connection:
            connection.execute(insert(Operation), [dict(id="finished", kind="verify",
                label="synthetic", dedupe_key="finished", state="finished")])
            connection.execute(insert(OperationItem), [dict(id=f"item-{i}",
                operation_id="finished", item_key=str(i), kind="verify", target={},
                phase="verifying", state="succeeded", position=i) for i in range(16000)])
        with engine.connect() as connection:
            driver = connection.connection.driver_connection
            plan = driver.execute("EXPLAIN QUERY PLAN " + statement, parameters).fetchall()
            steps = [0]

            def count_steps():
                steps[0] += 100
                return 0

            driver.set_progress_handler(count_steps, 100)
            try:
                assert driver.execute(statement, parameters).fetchall() == []
            finally:
                driver.set_progress_handler(None, 0)
        print(json.dumps(dict(history_items=16000, selected_items=0,
            vm_steps_floor=steps[0], plan=plan)))
        assert steps[0] < 2000, "empty recovery must seek states, not scan settled history"
    finally:
        engine.dispose()


@pytest.mark.parametrize("fail_after_item_flush", [False, True])
def test_recovery_preserves_finished_parents_and_atomic_retry(recovery_case, monkeypatch,
                                                            fail_after_item_flush):
    database, queue = recovery_case
    with database.write() as session:
        session.add_all([Operation(id=key, kind="verify", label=key, dedupe_key=key,
            state=state, result={"planning_complete": False})
            for key, state in (("finished", "finished"), ("active", "running"))])
        session.flush()
        session.add_all([OperationItem(id=key, operation_id=parent, item_key=key,
            kind="verify", target={}, phase="verifying", state=state, attempts=3,
            result={"checkpoint": "saved"}) for key, parent, state in (
                ("finished-running", "finished", "running"),
                ("active-running", "active", "running"),
                ("settled", "finished", "succeeded"),
                ("pending", "finished", "pending"))])

    if fail_after_item_flush:
        original = queue._set_operation_state

        def fail(operation, state):
            # The operation SELECT autoflushes the recovered items first.
            raise RuntimeError("synthetic recovery interruption")

        monkeypatch.setattr(queue, "_set_operation_state", fail)
        with pytest.raises(RuntimeError, match="synthetic recovery interruption"):
            queue.recover()
        with database.read() as session:
            assert session.get(OperationItem, "finished-running").state == "running"
            assert session.get(OperationItem, "active-running").state == "running"
            assert session.get(Operation, "active").state == "running"
        monkeypatch.setattr(queue, "_set_operation_state", original)

    observations = {}
    queue._recover_observed(observations)
    assert observations == dict(item_count=2, operation_count=1, automatic_check_count=0)
    with database.read() as session:
        assert session.get(Operation, "finished").state == "finished"
        assert session.get(Operation, "active").state == "planning"
        items = list(session.scalars(select(OperationItem).order_by(OperationItem.id)))
        assert {item.id: item.state for item in items} == {
            "finished-running": "pending", "active-running": "pending",
            "settled": "succeeded", "pending": "pending"}
        assert all(item.attempts == 3 and item.result == {"checkpoint": "saved"}
                   for item in items)
    queue._recover_observed(observations)
    assert observations["item_count"] == 0


def test_prune_history_bounds_finished_operations_and_preserves_incomplete_work_winners(recovery_case):
    from datetime import datetime, timedelta
    from src.core.models import Artist, Work
    from src.core.projection_maintenance import verify_projections

    database, queue = recovery_case
    base = datetime(2026, 10, 1)
    with database.write() as session:
        session.add(Artist(id=1, pixiv_user_id="10", name="artist"))
        # Work 1 is incomplete (page_count=2, 0 verified assets)
        session.add(Work(id=1, pixiv_illust_id="100", artist_id=1, title="incomplete", page_count=2))
        for i in range(70):
            stamp = base + timedelta(minutes=i)
            op_id = f"op-{i:03d}"
            session.add(
                Operation(
                    id=op_id,
                    kind="repair",
                    label=op_id,
                    dedupe_key=op_id,
                    state="finished",
                    created_at=stamp,
                    updated_at=stamp,
                    finished_at=stamp,
                )
            )
            session.flush()
            session.add(
                OperationItem(
                    id=f"item-{i:03d}",
                    operation_id=op_id,
                    item_key=f"item-{i:03d}",
                    kind="download",
                    target={"work_id": 1} if i == 0 else {},
                    phase="downloading",
                    state="failed" if i == 0 else "succeeded",
                    position=0,
                    result={"message": "network error"} if i == 0 else {},
                )
            )
    with database.write() as session:
        pruned = queue.prune_history(session, keep_finished=64, max_delete=16)
        assert pruned == 5  # 70 total - (64 recent + 1 protected incomplete-work failure winner op-000)
    with database.read() as session:
        verify_projections(session)
        assert session.get(Operation, "op-000") is not None
        assert session.get(Operation, "op-001") is None
        assert session.get(Operation, "op-069") is not None


def test_compact_bloated_task_history_truncates_and_preserves_projections(recovery_case):
    from datetime import datetime, timedelta
    from src.core.index_preparation import compact_bloated_task_history
    from src.core.models import Artist, PublicationJournal, Work
    from src.core.projection_maintenance import read_work_states, verify_projections

    db, _queue = recovery_case
    base = datetime(2026, 10, 1)
    with db.write() as session:
        session.add(Artist(id=1, pixiv_user_id="u_comp", name="artist_comp"))
        incomplete_work = Work(
            id=1,
            pixiv_illust_id="illust_comp_inc",
            artist_id=1,
            title="inc",
            type="illust",
            page_count=2,
        )
        session.add(incomplete_work)
        session.flush()

        for i in range(70):
            stamp = base + timedelta(minutes=i)
            op_id = f"op-{i:03d}"
            session.add(
                Operation(
                    id=op_id,
                    kind="repair",
                    source="manual",
                    dedupe_key=op_id,
                    label=op_id,
                    state="finished",
                    phase="done",
                    created_at=stamp,
                    updated_at=stamp,
                    finished_at=stamp,
                    result={"failed": 1, "outcome": "failed"} if i == 0 else {"succeeded": 5, "outcome": "succeeded"},
                )
            )
            session.flush()
            for item_idx in range(5):
                it_id = f"item-{i:03d}-{item_idx}"
                session.add(
                    OperationItem(
                        id=it_id,
                        operation_id=op_id,
                        item_key=it_id,
                        position=item_idx,
                        kind="download" if (i == 0 and item_idx == 0) else "discover_work",
                        target={"work_id": 1} if (i == 0 and item_idx == 0) else {"illust_id": it_id, "data": {"huge": "x" * 200}},
                        phase="downloading",
                        state="failed" if (i == 0 and item_idx == 0) else "succeeded",
                        result={"message": "network error"} if (i == 0 and item_idx == 0) else {},
                    )
                )
                session.flush()
                if item_idx == 0:
                    session.add(
                        PublicationJournal(
                            operation_item_id=it_id,
                            pixiv_illust_id="illust_comp_inc",
                            intent_revision=1,
                            action="publish",
                            staging_path=f"stg/{i}",
                            target_path=f"tgt/{i}",
                            step="committed",
                        )
                    )

    result = compact_bloated_task_history(db, keep_finished=10, item_threshold=50, vacuum=True)
    db.refresh_schema_contract_after_index_preparation()
    assert result is not None
    assert result["operations_after"] == 11
    assert result["items_after"] == 51

    with db.read() as session:
        verify_projections(session)
        work = session.get(Work, 1)
        states = read_work_states(session, [work])
        assert states[1]["processing"]["operation_id"] == "op-000"
