"""Source availability, local archive summary, and source overview endpoints."""
from __future__ import annotations

from sqlalchemy import and_, func, literal, or_, select
from sqlalchemy.orm import joinedload, load_only

from ..catalogue_revision import catalogue_revision
from ..models import ApplicationState, ArchiveIntent, Artist, Work
from ..source_status import ARTIST_PREFIX, availability_snapshot
from .gallery import media_url, remote_availability


class LibrarySourceOverviewMixin:
    def _artist_availability(self, session, artists):
        keys = {ARTIST_PREFIX + artist.pixiv_user_id: artist.id for artist in artists}
        if not keys:
            return {}
        return {keys[row.key]: availability_snapshot(row.value, self.account_id)
                for row in session.scalars(select(ApplicationState).where(ApplicationState.key.in_(keys)))}

    def _source_statement(self, kind):
        if kind == "works":
            statement = select(Work).where(~Work.pixiv_illust_id.in_(select(ArchiveIntent.pixiv_illust_id).where(
                ArchiveIntent.mode == "suppressed")))
            value = Work.source_metadata["remote_availability"]
        else:
            statement = select(Artist).join(ApplicationState,
                ApplicationState.key == literal(ARTIST_PREFIX) + Artist.pixiv_user_id)
            value = ApplicationState.value
        state = value["state"].as_string()
        scoped = value["account_id"].as_string()
        account_matches = literal(True) if self.account_id is None else or_(scoped.is_(None), scoped == str(self.account_id))
        deleted = and_(state == "deleted", value["confirmed"].as_boolean().is_(True),
                       value["deletion_evidence"].as_boolean().is_(True), account_matches)
        unavailable = and_(state.in_(("unavailable", "private", "deleted")), ~func.coalesce(deleted, False),
                           value["confirmed"].as_boolean().is_(True), value["policy"].as_string() == "source-v2", account_matches)
        return statement, deleted, unavailable

    @staticmethod
    def _local_work(work, assets, derivatives):
        assets = {(item.role, item.page_index): item for item in assets}
        derivatives = {(item.kind, item.page_index, item.spec_key): item for item in derivatives}
        required = [("ugoira_zip", 0), ("ugoira_timing", 0)] if work.type == "ugoira" else [("image", page) for page in range(work.page_count)]
        missing, unknown = [], False
        bad = ("missing", "failed", "invalid", "mismatch", "corrupt")
        for role, page in required:
            record = assets.get((role, page))
            if record is None or record.state in bad or not record.relative_path:
                label = f"第 {page + 1} 页原图" if role == "image" else "动图原包" if role == "ugoira_zip" else "动图播放时序"
                missing.append({"role": role, "page": page if role == "image" else None,
                                "label": label, "kind": "original"})
            elif record.state != "verified":
                unknown = True
        required_derivatives = [("thumbnail", 0, "v1", "缩略图")]
        if work.type == "ugoira":
            required_derivatives.append(("gif", 0, "v1", "动图预览"))
        for role, page, spec, label in required_derivatives:
            record = derivatives.get((role, page, spec))
            if record is None or record.state in bad or not record.relative_path:
                missing.append({"role": role, "page": None, "label": label, "kind": "derivative"})
            elif record.state != "verified":
                unknown = True
        if work.caption_state in ("unavailable", "missing", "failed"):
            missing.append({"role": "caption", "page": None, "label": "作品简介资料", "kind": "metadata"})
        elif work.caption_state not in ("available", "empty"):
            unknown = True
        return {"state": "incomplete" if missing else "unknown" if unknown else "complete", "missing": missing}

    @staticmethod
    def _artist_local_summaries(session, artists):
        from ..source_read_projection import artist_totals
        counts = artist_totals(session.connection(), [artist.id for artist in artists])
        result = {}
        for artist in artists:
            row = counts.get(artist.id, {})
            incomplete_count, unknown_count = row.get("incomplete", 0), row.get("unknown", 0)
            missing = []
            if incomplete_count:
                missing.append({"role": "saved_works", "page": None,
                    "label": f"{incomplete_count} 件已保存作品有本地缺项", "kind": "original"})
            if artist.avatar_url and not artist.avatar_path:
                missing.append({"role": "avatar", "page": None, "label": "画师头像缓存", "kind": "derivative"})
            unknown = bool(unknown_count or artist.profile_refreshed_at is None)
            result[artist.id] = {"work_count": row.get("total", 0), "incomplete_work_count": incomplete_count,
                "local": {"state": "incomplete" if missing else "unknown" if unknown else "complete", "missing": missing}}
        return result

    def source_overview(self, *, kind="works", group="all", offset=0, limit=50):
        from ..source_read_projection import counts as source_counts, page_ids, work_details
        if kind not in ("works", "artists") or group not in ("all", "deleted", "unavailable"):
            raise ValueError("来源一览筛选不合法")
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("来源一览分页不合法")
        with self.database.read() as session:
            counts = source_counts(session.connection(), self.account_id)
            ids = page_ids(session.connection(), kind=kind, group=group,
                account_id=self.account_id, offset=offset, limit=limit)
            total = counts[kind][group] if group != "all" else sum(counts[kind].values())
            if kind == "works":
                by_id = {work.id: work for work in session.scalars(select(Work).options(load_only(Work.id, Work.pixiv_illust_id, Work.title, Work.type, Work.page_count, Work.artist_id, raiseload=True), joinedload(Work.artist).load_only(Artist.name)).where(Work.id.in_(ids)))} if ids else {}
                works = [by_id[identity] for identity in ids]
                self._load_display_metadata(session, works)
                local = work_details(session.connection(), ids)
                items = [{"kind": "work", "id": work.id, "pixiv_id": work.pixiv_illust_id, "title": work.title,
                    "type": work.type, "page_count": work.page_count, "artist_id": work.artist_id,
                    "artist_name": work.artist.name, "availability": remote_availability(work, self.account_id),
                    "local": local[work.id]} for work in works]
            else:
                rows = list(session.execute(select(Artist, ApplicationState.value).join(ApplicationState,
                    ApplicationState.key == literal(ARTIST_PREFIX) + Artist.pixiv_user_id).where(Artist.id.in_(ids)))) if ids else []
                by_id = {artist.id: artist for artist, value in rows}
                artists = [by_id[identity] for identity in ids]
                availability = {artist.id: availability_snapshot(value, self.account_id) for artist, value in rows}
                local = self._artist_local_summaries(session, artists)
                items = [{"kind": "artist", "id": artist.id, "pixiv_id": artist.pixiv_user_id, "name": artist.name,
                    "avatar": media_url(artist.avatar_path), "availability": availability.get(artist.id),
                    **local[artist.id]} for artist in artists]
            return {"items": items, "total": total, "offset": offset, "limit": limit,
                    "counts": counts, "catalogue_revision": catalogue_revision(session)}
