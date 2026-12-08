"""Synthetic API contract tests for ordinary detail random neighbors."""
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.core.models import Artist, Work
from src.core.runtime import Runtime
from src.routes.archive_api import create_router


def _seed_runtime(tmp_path, count=3):
    runtime = Runtime(tmp_path / "archive.db", tmp_path / "images", create=True)
    with runtime.database.write() as session:
        artist = Artist(id=1, pixiv_user_id="10", name="Synthetic")
        for idx in range(1, count + 1):
            session.add(Work(id=idx, pixiv_illust_id=str(100 + idx), artist=artist,
                             title=f"Work {idx}", page_count=1))
    return runtime


def test_random_session_neighbors_round_boundaries_and_wrap(tmp_path):
    runtime = _seed_runtime(tmp_path, count=4)
    app = FastAPI()
    app.include_router(create_router(lambda: runtime))
    try:
        with TestClient(app) as client:
            visit = client.post("/api/reading-sessions").json()
            sid = visit["session_id"]
            assert visit["total"] == 4

            # Read round 0 entry 0..3 via entry endpoint to discover exact random permutation.
            order_r0 = [client.get(f"/api/reading-sessions/{sid}/entry",
                                   params={"index": i, "mode": "random", "round": 0}).json()["work_id"]
                        for i in range(4)]
            order_r1 = [client.get(f"/api/reading-sessions/{sid}/entry",
                                   params={"index": i, "mode": "random", "round": 1}).json()["work_id"]
                        for i in range(4)]

            start = client.get(f"/api/reading-sessions/{sid}/neighbors",
                               params={"work_id": order_r0[0], "mode": "random", "round": 0}).json()
            assert start["work_index"] == 0 and start["round"] == 0 and start["total"] == 4
            assert start["previous"] is None
            assert start["next"]["work_id"] == order_r0[1] and start["next"]["round"] == 0

            end_r0 = client.get(f"/api/reading-sessions/{sid}/neighbors",
                                params={"work_id": order_r0[-1], "mode": "random", "round": 0}).json()
            assert end_r0["work_index"] == 3
            assert end_r0["previous"]["work_id"] == order_r0[-2]
            assert end_r0["next"]["work_id"] == order_r1[0]
            assert end_r0["next"]["work_index"] == 0 and end_r0["next"]["round"] == 1

            start_r1 = client.get(f"/api/reading-sessions/{sid}/neighbors",
                                  params={"work_id": order_r1[0], "mode": "random", "round": 1}).json()
            assert start_r1["previous"]["work_id"] == order_r0[-1]
            assert start_r1["previous"]["work_index"] == 3 and start_r1["previous"]["round"] == 0
    finally:
        runtime.close()


def test_random_session_neighbors_single_work_and_excluded_410(tmp_path):
    runtime = _seed_runtime(tmp_path, count=1)
    app = FastAPI()
    app.include_router(create_router(lambda: runtime))
    try:
        with TestClient(app) as client:
            sid = client.post("/api/reading-sessions").json()["session_id"]
            single = client.get(f"/api/reading-sessions/{sid}/neighbors",
                                params={"work_id": 1, "mode": "random", "round": 0}).json()
            assert single["total"] == 1 and single["previous"] is None and single["next"] is None

            assert client.post(f"/api/reading-sessions/{sid}/exclude/1").status_code == 200
            assert client.get(f"/api/reading-sessions/{sid}/neighbors",
                              params={"work_id": 1, "mode": "random", "round": 0}).status_code == 410
            assert client.get("/api/reading-sessions/missing/neighbors",
                              params={"work_id": 1, "mode": "random", "round": 0}).status_code == 410
    finally:
        runtime.close()
