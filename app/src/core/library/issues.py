"""Issue counts use narrow projections. Only the requested page loads cards and slots."""
import json

from sqlalchemy import select

from ..artist_tracking import artist_issues
from ..catalogue_revision import catalogue_revision
from ..gallery_card_projection import card_view, read_cards
from ..issues_config import EXEMPT_KEY, artist_notes, exempt_ids
from ..maintenance import LEDGER_PREFIX
from ..models import ApplicationState, Artist, TrackingPolicy
from ..source_read_projection import artist_totals, work_details
from .gallery import media_url


# Same account buckets as source_read_projection.page_ids. A work with intact
# originals but no preview can be both preserved and locally repairable.
_WORKS = """
WITH facts AS (
    SELECT l.work_id, l.artist_id, s.category,
           t.original_missing > 0 AS broken,
           t.original_missing = 0 AND t.original_verified >= t.artist_required AS intact,
           t.original_recorded < t.artist_required AS absent,
           t.thumbnail_healthy = 0 OR (t.artist_ugoira AND t.gif_healthy = 0) AS preview_gap,
           l.work_id IN (SELECT value FROM json_each(:exempt)) AS retained
    FROM read_source_local_totals t
    JOIN read_source_work_local l ON l.work_id=t.work_id AND l.included=1
    LEFT JOIN read_source_entries s ON s.kind='works' AND s.entity_id=l.work_id
        AND (:bucket IS NULL OR s.bucket IN ('null',:bucket))
), issues AS (
    SELECT work_id,artist_id,category,
           NOT retained AND ((category IS NULL AND (broken OR absent))
                              OR (intact AND preview_gap)) AS missing,
           category IS NOT NULL AND broken AND NOT retained AS partial,
           category IS NOT NULL AND broken AND retained AS partial_exempt,
           category IS NOT NULL AND intact AS preserved
    FROM facts
)
"""
_ARTISTS = """
WITH affected AS (
    SELECT entity_id AS id FROM read_source_entries
        WHERE kind='artists' AND (:bucket IS NULL OR bucket IN ('null',:bucket))
    UNION
    SELECT value FROM json_each(:tracked) WHERE EXISTS (SELECT 1 FROM artists WHERE id=value)
)
"""


def _parameters(session, account_id):
    issues = artist_issues(session)
    tracked = [int(key) for key, meta in issues.items()
               if meta.get("auto_paused") or meta.get("consecutive_unavailable", 0) > 0]
    return {"bucket": None if account_id is None else "text:" + str(account_id),
            "exempt": json.dumps(sorted(exempt_ids(session))), "tracked": json.dumps(tracked)}, issues


def _counts(connection, params):
    counts = dict(connection.exec_driver_sql(_WORKS + """
        SELECT count(*) FILTER (WHERE missing) missing,
               count(*) FILTER (WHERE partial) partial,
               count(*) FILTER (WHERE partial_exempt) partial_exempt,
               count(*) FILTER (WHERE preserved) preserved FROM issues
    """, params).mappings().one())
    counts["artists"] = connection.exec_driver_sql(_ARTISTS + "SELECT count(*) FROM affected", params).scalar_one()
    counts["attention_total"] = counts["missing"] + counts["partial"] + counts["artists"]
    return counts


def _works(session, ids, account_id):
    local = work_details(session.connection(), ids)
    cards = read_cards(session, ids)
    reasons = {key: value.get("reason") for key, value in session.execute(
        select(ApplicationState.key, ApplicationState.value).where(
            ApplicationState.key.in_([LEDGER_PREFIX + str(i) for i in ids])))}
    items = []
    for identity in ids:
        card = card_view(cards[identity], account_id)
        items.append({"kind": "work", **{key: card[key] for key in
            ("id", "pixiv_id", "artist_id", "artist_name", "title", "type", "page_count", "thumbnail", "availability")},
            "local": local[identity], "failure_reason": reasons.get(LEDGER_PREFIX + str(identity))})
    return items


def _artists(library, session, ids, issues, params):
    connection = session.connection()
    totals = artist_totals(connection, ids)
    partial = dict(connection.exec_driver_sql(_WORKS + """
        SELECT artist_id,count(*) FROM issues WHERE artist_id IN (SELECT value FROM json_each(:page))
        AND (partial OR partial_exempt) GROUP BY artist_id
    """, {**params, "page": json.dumps(ids)}).all())
    rows = session.execute(select(Artist, TrackingPolicy.mode).outerjoin(
        TrackingPolicy, TrackingPolicy.artist_id == Artist.id).where(Artist.id.in_(ids)))
    by_id = {artist.id: (artist, mode) for artist, mode in rows}
    availability = library._artist_availability(session, [row[0] for row in by_id.values()])
    notes = artist_notes(session)
    items = []
    for identity in ids:
        artist, mode = by_id[identity]
        meta = issues.get(str(identity), {})
        items.append({"kind": "artist", "id": identity, "pixiv_id": artist.pixiv_user_id,
            "name": artist.name, "avatar": media_url(artist.avatar_path), "mode": mode or "stopped",
            "work_count": totals.get(identity, {}).get("total", 0), "partial_count": partial.get(identity, 0),
            "availability": availability.get(identity), "auto_pause_reason": meta.get("pause_reason"),
            "consecutive_unavailable": meta.get("consecutive_unavailable", 0),
            "note": notes.get(str(identity), {}).get("note", "")})
    return items


def overview(library, tab=None, include_exempt=False, offset=0, limit=50):
    with library.database.read() as session:
        connection = session.connection()
        account = library.account_id
        params, issues = _parameters(session, account)
        counts = _counts(connection, params)
        result = {"counts": counts, "catalogue_revision": catalogue_revision(session)}
        if tab is None:
            return result
        params.update(limit=limit, offset=offset)
        if tab == "artists":
            sql = _ARTISTS + "SELECT id FROM affected ORDER BY id LIMIT :limit OFFSET :offset"
        else:
            if tab == "partial" and include_exempt:
                tab = "partial_exempt"
            if tab not in ("missing", "partial", "partial_exempt", "preserved"):
                raise ValueError("未知异常分类")
            sql = _WORKS + f"SELECT work_id FROM issues WHERE {tab} ORDER BY work_id DESC LIMIT :limit OFFSET :offset"
        ids = connection.exec_driver_sql(sql, params).scalars().all()
        items = []
        if ids:
            items = (_artists(library, session, ids, issues, params) if tab == "artists"
                     else _works(session, ids, account))
        return {**result, "items": items, "total": counts[tab], "offset": offset, "limit": limit}


def set_exempt(library, work_ids, exempt):
    with library.database.write() as session:
        saved = exempt_ids(session)
        if exempt:
            # Recheck inside the write transaction. A stale selection must not
            # silence a newly repaired, suppressed or still reachable work.
            params, _ = _parameters(session, library.account_id)
            eligible = session.connection().exec_driver_sql(_WORKS + """
                SELECT work_id FROM issues WHERE (partial OR partial_exempt)
                AND work_id IN (SELECT value FROM json_each(:ids))
            """, {**params, "ids": json.dumps(work_ids)}).scalars().all()
            if set(eligible) != set(work_ids):
                raise ValueError("所选作品的状态已变化，请刷新后重新选择残卷")
            saved.update(eligible)
        else:
            saved.difference_update(work_ids)
        session.merge(ApplicationState(key=EXEMPT_KEY, value={"work_ids": sorted(saved)}))
    return overview(library)
