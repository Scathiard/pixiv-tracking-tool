"""Exercise the user-facing rating/scope contracts against the installed v0005 schema."""
import base64
import json
from datetime import datetime

from src.core.models import ApplicationState, Work
from test_cursor_api import cursor_api, read


def test_builtin_visibility_is_shared_and_independent_of_saved_scopes(cursor_api):
    client, runtime = cursor_api
    route = "/api/library/scopes"
    assert read(client, route) == {"items": [], "hidden_builtins": []}
    saved = client.post(route, json={"name": "测试收藏", "filters": {"favorites": True}}).json()["items"]
    both = ["recent", "favorites"]
    endpoint = route + "/builtins"
    response = client.put(endpoint, json={"hidden": ["favorites", "recent", "favorites"]})
    assert response.json() == {"hidden_builtins": both}
    with runtime.database.read() as session:
        assert session.get(ApplicationState, "cfg:hidden_builtin_scopes_v1").value == both
    for bad in (["all"], ["recent", "other"], "favorites", None):
        assert client.put(endpoint, json={"hidden": bad}).status_code == 422
    assert read(client, route) == {"items": saved, "hidden_builtins": both}
    for hidden in (["favorites"], []):
        assert client.put(endpoint, json={"hidden": hidden}).is_success
        assert read(client, route) == {"items": saved, "hidden_builtins": hidden}


def test_rating_cursor_ties_unrated_and_live_membership(cursor_api):
    client, runtime = cursor_api
    with runtime.database.write() as session:
        for work_id in (1, 2):
            session.get(Work, work_id).posted_at = datetime(2026, 2, 1)
    for work_id in (1, 2):
        assert client.post(f"/api/works/{work_id}/preferences", json={"rating": 5}).is_success
    for sort, ordered in (("rating_desc", [2, 1, 3]), ("rating_asc", [3, 1, 2])):
        query = {"sort": sort, "limit": 1}
        first = read(client, "/api/library/cursor", **query)
        second = read(client, "/api/library/cursor", cursor=first["next_cursor"], **query)
        third = read(client, "/api/library/cursor", cursor=second["next_cursor"], **query)
        assert [window["items"][0]["id"] for window in (first, second, third)] == ordered
        token = first["boundaries"][0]
        decoded = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
        assert isinstance(decoded["key"], str) and ":" in decoded["key"]
        back = read(client, "/api/library/cursor", cursor=third["boundaries"][0], direction="previous", **query)
        assert back["items"][0]["id"] == ordered[1]
    assert read(client, "/api/library/counts", ratings="0,4")["total"] == 1
    assert read(client, "/api/library/counts", ratings="")["total"] == 0
    assert client.get("/api/library/cursor?ratings=6").status_code == 422
    first = read(client, "/api/library/cursor", ratings="4,5", sort="rating_desc", limit=1)
    assert first["items"][0]["rating"] == 5
    token = first["next_cursor"]
    visit = client.post("/api/reading-sessions?ratings=4,5&sort=rating_desc").json()
    assert visit["total"] == 2
    feed = read(client, f"/api/reading-sessions/{visit['session_id']}/feed", mode="random", limit=4)
    assert all(page["work_id"] in (1, 2) and page["rating"] == 5 for page in feed["items"])
    assert client.post("/api/works/2/preferences", json={"rating": 0}).is_success
    changed = client.get("/api/library/cursor", params={"ratings": "4,5", "sort": "rating_desc", "cursor": token})
    assert changed.status_code == 409
    new_visit = client.post("/api/reading-sessions?ratings=4,5&sort=rating_desc").json()
    assert new_visit["total"] == 1
    assert read(client, "/api/library/counts", ratings="0")["total"] == 2
    assert read(client, "/api/works/2")["rating"] == 0


def test_saved_scopes_roundtrip_order_limits_and_isolation(cursor_api):
    client, runtime = cursor_api
    route = "/api/library/scopes"
    assert read(client, route)["items"] == []
    filters = {"ratings": [0, 5], "artist_ids_exclude": [8], "tags": ["A,B"], "sort": "rating_desc",
               "period": "custom", "posted_after": "2024-08-01", "tz_offset_minutes": -480}
    a = client.post(route, json={"name": "  图组  ", "filters": filters}).json()["item"]
    assert a["name"] == "图组" and all(a["filters"][k] == v for k, v in filters.items())
    b = client.post(route, json={"name": "临时", "filters": {}}).json()["item"]
    assert client.put(route + "/order", json={"ids": [a["id"], a["id"]]}).status_code == 409
    assert client.put(route + "/order", json={"ids": [b["id"], a["id"]]}).is_success
    assert client.post(route, json={**a, "name": "改名"}).is_success
    assert [v["name"] for v in read(client, route)["items"]] == ["临时", "改名"]
    assert client.delete(route + "/" + a["id"]).is_success
    assert client.post(route, json=a).status_code == 404
    for name in ("  ", "名" * 33):
        assert client.post(route, json={"name": name, "filters": {}}).status_code == 422
    with runtime.database.write() as session:
        record = session.get(ApplicationState, "cfg:saved_scopes_v1")
        assert [v["id"] for v in record.value] == [b["id"]]
        record.value = [dict(b, id=str(i)) for i in range(50)]
    assert client.post(route, json={"name": "第51项", "filters": {}}).status_code == 422
    assert read(client, "/api/library/cursor", limit=1)["items"]
