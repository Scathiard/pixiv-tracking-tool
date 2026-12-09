"""Reading manifests, revision windows, detail views, and neighbor resolution."""
from __future__ import annotations

from contextlib import nullcontext
from pathlib import PurePosixPath

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import joinedload, load_only

from ..archive_state import work_states
from ..media import InvalidMedia, contained_path, read_timing
from ..models import (
    ArchiveIntent,
    Artist,
    Asset,
    LocalPreference,
    RevisionAsset,
    Work,
    WorkRevision,
)
from ..read_control import current_read
from ..revision_views import apply_snapshot, media_maps, selected_snapshots
from .gallery import LibraryFilter, media_url, readable_page_url, remote_availability


class LibraryReadingMixin:
    def reading_manifest(self, filters=LibraryFilter(), *, ceiling=None):
        with self.database.read() as session:
            return self._reading_manifest(session, filters, ceiling)

    def reading_manifest_snapshot(self, filters, *, ceiling=None):
        """Complex scopes keep their existing SQL semantics and snapshot fence."""
        from ..read_projection import session_generation
        with self.database.read() as session:
            return session_generation(session), self._reading_manifest(session, filters, ceiling)

    def reading_basis(self, work_ids=None):
        """Read only ordering and shape fields, then release the SQL snapshot.

        Full startup scans each narrow source once. Updates use primary-key
        lookups, including absent IDs so deleted members can be removed.
        """
        from ..read_projection import ProjectionUnavailable, session_generation
        with self.database.read() as session:
            generation = session_generation(session)
            connection = session.connection()
            order_sql = ("SELECT work_id,visible,artist_id,work_type,favorite,"
                         "order_key,title_key,added_key FROM read_work_order")
            shape_sql = "SELECT id,default_revision_id,type,page_count FROM works"
            if work_ids is None:
                orders = connection.exec_driver_sql(order_sql).all()
                shapes = connection.exec_driver_sql(
                    shape_sql + " INDEXED BY ix_works_settings_shape").all()
            else:
                ids = tuple(work_ids)
                orders, shapes = [], []
                for offset in range(0, len(ids), 400):
                    batch = ids[offset:offset + 400]
                    marks = ",".join("?" for _ in batch)
                    orders.extend(connection.exec_driver_sql(
                        order_sql + f" WHERE work_id IN ({marks})", batch).all())
                    shapes.extend(connection.exec_driver_sql(
                        shape_sql + f" WHERE id IN ({marks})", batch).all())
        # No sorting or object construction while holding a read connection.
        shape_map = {row[0]: row for row in shapes}
        result = {}
        budget = current_read.get()
        for index, row in enumerate(orders):
            if budget is not None and index % 256 == 0:
                budget.checkpoint()
            shape = shape_map.get(row[0])
            if shape is None:
                raise ProjectionUnavailable("阅读范围投影与作品记录不一致")
            result[row[0]] = (*row, shape[1], 1 if shape[2] == "ugoira" else max(1, shape[3]))
        return generation, result

    def _reading_manifest(self, session, filters, ceiling):
        ceiling = ceiling if ceiling is not None else session.scalar(select(func.max(Work.id))) or 0
        if self._fast_scope(filters) is not None or self._order_projection_applicable(filters):
            # Preserve the session's sequential contract without following
            # the sort index back to every wide source Work row.
            ordered_ids, boundary = [], None
            while True:
                rows = self._seek_rows(session, filters, ceiling, boundary=boundary, limit=480)
                ordered_ids.extend(row[0] for row in rows)
                if len(rows) < 480:
                    break
                boundary = rows[-1]
            if not ordered_ids:
                return []
            selected = set(ordered_ids)
            # INTEGER PRIMARY KEY is the implicit rowid stored in this
            # existing covering index. Scan it once, not once per ID batch.
            shapes = {row[0]: {"work_id": row[0], "revision_id": row[1],
                "page_count": 1 if row[2] == "ugoira" else max(1, row[3])}
                for row in session.connection().exec_driver_sql(
                    "SELECT id,default_revision_id,type,page_count FROM works "
                    "INDEXED BY ix_works_settings_shape WHERE id<=?", (ceiling,))
                if row[0] in selected}
            if len(shapes) != len(ordered_ids):
                from ..read_projection import ProjectionUnavailable
                raise ProjectionUnavailable("阅读范围投影与作品记录不一致")
            return [shapes[identity] for identity in ordered_ids]
        pages = case((Work.type == "ugoira", 1), else_=Work.page_count)
        statement = self._statement(filters, ceiling).with_only_columns(Work.id,
            Work.default_revision_id, pages).order_by(*self._order(filters))
        return [{"work_id": row[0], "revision_id": row[1], "page_count": max(1, row[2])}
                for row in session.execute(statement)]

    @staticmethod
    def _revision_archive(session, snapshot):
        from ..projection_maintenance import read_revision_state
        return read_revision_state(session, snapshot.id)

    @staticmethod
    def _raw_revision_archive(session, snapshot):
        total = 2 if snapshot.type == "ugoira" else snapshot.page_count
        required = RevisionAsset.role.in_(("ugoira_zip", "ugoira_timing")) if snapshot.type == "ugoira" else and_(
            RevisionAsset.role == "image", RevisionAsset.page_index < snapshot.page_count)
        bad = or_(Asset.state.in_(("missing", "failed", "invalid", "mismatch", "corrupt")),
                  Asset.relative_path.is_(None), Asset.relative_path == "")
        count, verified, missing = session.execute(select(func.count(), func.sum(case((and_(Asset.state == "verified", ~bad), 1), else_=0)),
            func.sum(case((bad, 1), else_=0))).select_from(RevisionAsset).join(Asset, Asset.id == RevisionAsset.asset_id).where(
                RevisionAsset.revision_id == snapshot.id, required)).one()
        missing = (missing or 0) + max(0, total - count)
        verified = verified or 0
        unknown = max(0, total - verified - missing)
        return {"state": "partial" if missing else "unknown" if unknown else "complete",
                "total": total, "verified": verified, "missing": missing, "unknown": unknown}

    def reading_window(self, requests, *, _session=None, _bookmark_updates=None):
        """Materialize a bounded set of immutable-version image slots in batches."""
        if sum(request["page_limit"] for request in requests) > 120:
            raise ValueError("阅读窗口过大")
        ids = list({request["work_id"] for request in requests})
        with nullcontext(_session) if _session is not None else self.database.read() as session:
            works = {work.id: work for work in session.scalars(select(Work).where(
                Work.id.in_(ids), ~select(ArchiveIntent.pixiv_illust_id).where(
                    ArchiveIntent.pixiv_illust_id == Work.pixiv_illust_id,
                    ArchiveIntent.mode == "suppressed").exists()).options(
                        load_only(Work.id, Work.pixiv_illust_id, Work.artist_id, Work.title, Work.type,
                            Work.page_count, Work.x_restrict, Work.default_revision_id, Work.latest_revision_id,
                            raiseload=True), selectinload_artist_name(),
                        joinedload(Work.bookmark), joinedload(Work.preference).load_only(LocalPreference.rating)))}
            self._load_display_metadata(session, works.values())
            explicit = {request["work_id"]: request["revision_id"] for request in requests}
            snapshots = selected_snapshots(session, works.values(), explicit, compact=True)
            ranges = {}
            for request in requests:
                start, end = request["page_offset"], request["page_offset"] + request["page_limit"]
                if request["work_id"] in ranges:
                    first, last = ranges[request["work_id"]]
                    start, end = min(first, start), max(last, end)
                ranges[request["work_id"]] = (start, end)
            assets, derived = media_maps(session, works.values(), snapshots, ranges=ranges)
            states, revision = work_states(session, works.values())
            operations = self._bookmark_operations(session, ids)
            views = {work.id: apply_snapshot({"title": work.title, "artist_id": work.artist_id,
                "artist_name": work.artist.name, "pixiv_id": work.pixiv_illust_id, "type": work.type,
                "page_count": work.page_count, "x_restrict": work.x_restrict, "rating": work.preference.rating if work.preference else 0,
                "bookmark": self._bookmark_view(work, operations.get(work.id)),
                "availability": remote_availability(work, self.account_id)}, work,
                snapshots.get(work.id), compact=True) for work in works.values()}
            items = []
            for request in requests:
                work = works.get(request["work_id"])
                if work is None:
                    continue
                snapshot = snapshots.get(work.id)
                if request["revision_id"] is not None and (snapshot is None or snapshot.id != request["revision_id"]):
                    continue
                view = views[work.id]
                count = 1 if view["type"] == "ugoira" else view["page_count"]
                state = states[work.id]
                if snapshot and snapshot.id != work.default_revision_id:
                    state = {**state, "archive": self._revision_archive(session, snapshot)}
                for page in range(request["page_offset"], min(count, request["page_offset"] + request["page_limit"])):
                    record = derived.get((work.id, "gif", 0, "v1")) if view["type"] == "ugoira" else assets.get((work.id, "image", page))
                    items.append({key: view[key] for key in ("title", "artist_id", "artist_name", "pixiv_id", "type", "x_restrict", "rating", "bookmark", "availability", "revision_id")} |
                        {"index": request["index"] + page - request["page_offset"], "work_id": work.id,
                         "work_index": request["work_index"], "page": page, "page_count": count,
                         "round": request["round"], "next_work_index": request["next_work_index"],
                         "previous_work_index": request["previous_work_index"], **state,
                         "src": readable_page_url(record, animation=view["type"] == "ugoira"),
                         "preview": self._page_preview(derived, work.id, page),
                         "width": record.width if record else None, "height": record.height if record else None,
                         "state": record.state if record else "missing"})
        if _bookmark_updates is not None:
            _bookmark_updates.append((items, list(works.values()), operations))
        else:
            self._refresh_bookmarks(items, works.values(), operations)
        return {"items": items, "catalogue_revision": revision}

    @staticmethod
    def _page_preview(derived, work_id, page):
        # Only page zero has a generated local thumbnail. Never present another
        # page's thumbnail as if it belonged to the requested image.
        thumb = derived.get((work_id, "thumbnail", 0, "v1")) if page == 0 else None
        return media_url(thumb.relative_path) if thumb and thumb.state == "verified" else None

    @staticmethod
    def _revision_page(session, work_id, *, before_ordinal=None, limit=100, default_revision_id=None):
        statement = select(WorkRevision.id, WorkRevision.ordinal, WorkRevision.created_at,
            WorkRevision.change_kind, WorkRevision.state, WorkRevision.page_count).where(
                WorkRevision.work_id == work_id, WorkRevision.state != "redundant")
        if before_ordinal is not None:
            statement = statement.where(WorkRevision.ordinal < before_ordinal)
        rows = list(session.execute(statement.order_by(WorkRevision.ordinal.desc()).limit(limit + 1)))
        has_more = len(rows) > limit
        rows = rows[:limit]
        return {"items": [{"id": row.id, "ordinal": row.ordinal, "created_at": row.created_at.isoformat(),
            "change_kind": row.change_kind, "state": row.state, "page_count": row.page_count,
            "current": row.id == default_revision_id} for row in rows], "has_more": has_more,
            "before": rows[-1].ordinal if rows and has_more else None}

    def revision_page(self, work_id, *, before_ordinal=None, limit=100):
        if type(limit) is not int or not 1 <= limit <= 100 or before_ordinal is not None and (
                type(before_ordinal) is not int or before_ordinal < 1):
            raise ValueError("版本分页范围不合法")
        with self.database.read() as session:
            work = session.get(Work, work_id, options=[load_only(Work.id, Work.pixiv_illust_id,
                Work.default_revision_id, raiseload=True)])
            if work is None or session.scalar(select(ArchiveIntent.mode).where(
                    ArchiveIntent.pixiv_illust_id == work.pixiv_illust_id)) == "suppressed":
                raise KeyError(work_id)
            return self._revision_page(session, work_id, before_ordinal=before_ordinal,
                limit=limit, default_revision_id=work.default_revision_id)

    def detail(self, work_id, *, page_offset=0, page_limit=100, revision_id=None):
        if page_offset < 0 or not 1 <= page_limit <= 200:
            raise ValueError("页面范围不合法")
        with self.database.read() as session:
            work = session.scalar(self._related(select(Work).where(Work.id == work_id,
                ~select(ArchiveIntent.pixiv_illust_id).where(ArchiveIntent.pixiv_illust_id == Work.pixiv_illust_id,
                    ArchiveIntent.mode == "suppressed").exists())))
            if work is None:
                raise KeyError(work_id)
            self._load_display_metadata(session, [work], detail=True)
            snapshots = selected_snapshots(session, [work], {work_id: revision_id} if revision_id else None, display=True)
            snapshot = snapshots.get(work_id)
            if revision_id is not None and (snapshot is None or snapshot.state == "redundant"):
                raise KeyError(revision_id)
            operations = self._bookmark_operations(session, [work.id])
            view = self._work_view(work, operations.get(work.id))
            apply_snapshot(view, work, snapshot)
            states, revision = work_states(session, [work])
            view.update(states[work_id])
            view["catalogue_revision"] = revision
            count = 1 if view["type"] == "ugoira" else view["page_count"]
            originals, derived = media_maps(session, [work], snapshots, ranges={work.id: (page_offset, page_offset + page_limit)})
            preview = derived.get((work_id, "gif", 0, "v1"))
            if snapshot is not None:
                view["archive"] = self._revision_archive(session, snapshot)
            versions = self._revision_page(session, work_id, default_revision_id=work.default_revision_id)
            view["revisions"] = versions["items"]
            # A pinned old/default revision remains selectable even when its
            # ordinal is older than the first history page.
            if snapshot is not None and snapshot.id not in {row["id"] for row in view["revisions"]}:
                view["revisions"].append({"id": snapshot.id, "ordinal": snapshot.ordinal,
                    "created_at": snapshot.created_at.isoformat(), "change_kind": snapshot.change_kind,
                    "state": snapshot.state, "page_count": snapshot.page_count,
                    "current": snapshot.id == work.default_revision_id})
            view["revisions_has_more"], view["revisions_before"] = versions["has_more"], versions["before"]
            view["pages"] = []
            for index in range(page_offset, min(count, page_offset + page_limit)):
                record = preview if view["type"] == "ugoira" else originals.get((work_id, "image", index))
                view["pages"].append({"index": index, "src": readable_page_url(record, animation=view["type"] == "ugoira"),
                    "preview": self._page_preview(derived, work_id, index),
                    "width": record.width if record else None, "height": record.height if record else None,
                    "state": record.state if record else "missing", "error": record.error if record else None})
            view["assets"] = [{"id": asset.id, "role": role, "page": page,
                               "state": asset.state, "error": asset.error} for (_, role, page), asset in originals.items()]
            alternates = [record for (_, kind, _, _), record in derived.items() if kind == "legacy_alternate"]
            variant_pages = sorted({record.page_index for record in alternates})
            variant_primaries = {page: record for (_, role, page), record in originals.items() if role == "image" and page in variant_pages}
            view["legacy_variants"] = []
            for index in variant_pages:
                primary = variant_primaries.get(index)
                files = []
                if primary and primary.relative_path:
                    files.append({"src": readable_page_url(primary),
                                  "name": PurePosixPath(primary.relative_path).name, "default": True})
                files.extend({"src": readable_page_url(record),
                              "name": PurePosixPath(record.relative_path).name, "default": False}
                             for record in alternates if record.page_index == index and record.relative_path)
                view["legacy_variants"].append({"page": index, "files": files})
            view["display_page_count"], view["has_more_pages"] = count, page_offset + len(view["pages"]) < count
        self._refresh_bookmarks([view], [work], operations)
        return view

    def ugoira(self, work_id, images_root, *, revision_id=None):
        """Return local ugoira ZIP URL and frame timings, falling back cleanly to GIF-only."""
        with self.database.read() as session:
            work = session.scalar(select(Work).where(Work.id == work_id,
                ~select(ArchiveIntent.pixiv_illust_id).where(ArchiveIntent.pixiv_illust_id == Work.pixiv_illust_id,
                    ArchiveIntent.mode == "suppressed").exists()))
            if work is None:
                raise KeyError(work_id)
            snapshots = selected_snapshots(session, [work], {work_id: revision_id} if revision_id else None)
            snapshot = snapshots.get(work_id)
            if revision_id is not None and (snapshot is None or snapshot.state == "redundant"):
                raise KeyError(revision_id)
            work_type = snapshot.type if snapshot is not None else work.type
            if work_type != "ugoira":
                raise ValueError("该作品不是动图")
            originals, derived = media_maps(session, [work], snapshots, ranges={work.id: (0, 1)})
            selected_revision_id = snapshot.id if snapshot is not None else None
            zip_asset = originals.get((work_id, "ugoira_zip", 0))
            timing_asset = originals.get((work_id, "ugoira_timing", 0))
            gif = derived.get((work_id, "gif", 0, "v1"))
            zip_rel = (zip_asset.relative_path if zip_asset and zip_asset.state == "verified"
                       and zip_asset.relative_path else None)
            timing_rel = (timing_asset.relative_path if timing_asset and timing_asset.state == "verified"
                          and timing_asset.relative_path else None)
            gif_url = readable_page_url(gif, animation=True)
            width = gif.width if gif else None
            height = gif.height if gif else None

        # Disk verification and timing JSON parsing stay outside the database read lock.
        if zip_rel and timing_rel:
            try:
                zip_path = contained_path(images_root, zip_rel)
                timing_path = contained_path(images_root, timing_rel)
                if zip_path.is_file() and timing_path.is_file():
                    frames = read_timing(timing_path)
                    return {
                        "work_id": work_id,
                        "revision_id": selected_revision_id,
                        "mode": "zip",
                        "zip_url": media_url(zip_rel),
                        "gif_url": gif_url,
                        "frames": frames,
                        "width": width,
                        "height": height,
                    }
            except (ValueError, OSError, InvalidMedia):
                pass
        return {
            "work_id": work_id,
            "revision_id": selected_revision_id,
            "mode": "gif_only",
            "zip_url": None,
            "gif_url": gif_url,
            "frames": [],
            "width": width,
            "height": height,
        }

    def neighbors(self, work_id, filters=LibraryFilter(), *, ceiling):
        with self.database.read() as session:
            statement = self._statement(filters, ceiling)
            ranked = statement.with_only_columns(Work.id,
                func.row_number().over(order_by=self._order(filters)).label("position")).subquery()
            position = session.scalar(select(ranked.c.position).where(ranked.c.id == work_id))
            if position is None:
                raise KeyError(work_id)
            nearby = dict(session.execute(select(ranked.c.position, ranked.c.id).where(
                ranked.c.position.in_((position - 1, position + 1)))).all())
            return {"previous": nearby.get(position - 1), "next": nearby.get(position + 1), "index": position - 1}

    def _page_ranges(self, filters, ceiling):
        pages = case((Work.type == "ugoira", 1), else_=Work.page_count)
        order = self._order(filters)
        return self._statement(filters, ceiling).with_only_columns(Work.id.label("work_id"),
            pages.label("page_count"), (func.row_number().over(order_by=order) - 1).label("work_index"),
            (func.sum(pages).over(order_by=order, rows=(None, 0)) - pages).label("page_start")).subquery()

    def locate(self, work_id, filters=LibraryFilter(), *, ceiling, page=0):
        """Resolve an identity anchor in the exact gallery/feed ordering."""
        with self.database.read() as session:
            ranges = self._page_ranges(filters, ceiling)
            row = session.execute(select(ranges).where(ranges.c.work_id == work_id)).mappings().first()
            if row is None:
                raise KeyError(work_id)
            page = max(0, min(page, row["page_count"] - 1))
            return {"work_id": work_id, "work_index": row["work_index"], "page": page,
                    "index": row["page_start"] + page, "next_work_index": row["page_start"] + row["page_count"]}

    def feed(self, filters=LibraryFilter(), *, offset=0, limit=48, ceiling=None):
        """Bounded image-page window, including missing pages and very long works.

        SQL computes ranges; neither all IDs nor all pages of one work are loaded
        into Python. The browser can slide this window across the whole library.
        """
        if offset < 0 or not 1 <= limit <= 120:
            raise ValueError("流式分页范围不合法")
        with self.database.read() as session:
            ceiling = ceiling if ceiling is not None else session.scalar(select(func.max(Work.id))) or 0
            ranges = self._page_ranges(filters, ceiling)
            total = session.scalar(select(func.max(ranges.c.page_start + ranges.c.page_count))) or 0
            rows = list(session.execute(select(ranges).where(ranges.c.page_start < offset + limit,
                ranges.c.page_start + ranges.c.page_count > offset).order_by(ranges.c.page_start)).mappings())
            ids = [row["work_id"] for row in rows]
            works = {work.id: work for work in session.scalars(select(Work).options(
                load_only(Work.id, Work.pixiv_illust_id, Work.artist_id, Work.title, Work.type, Work.page_count, Work.x_restrict,
                          Work.default_revision_id, Work.latest_revision_id, raiseload=True),
                joinedload(Work.artist).load_only(Artist.name), joinedload(Work.bookmark),
                joinedload(Work.preference).load_only(LocalPreference.rating)).where(Work.id.in_(ids)))}
            operations = self._bookmark_operations(session, ids)
            states, revision = work_states(session, works.values())
            self._load_display_metadata(session, works.values())
            bookmark_views = {work_id: self._bookmark_view(work, operations.get(work_id))
                              for work_id, work in works.items()}
            snapshots = selected_snapshots(session, works.values(), compact=True)
            originals, previews = media_maps(session, works.values(), snapshots, ranges={row["work_id"]:
                (max(0, offset - row["page_start"]), min(row["page_count"], offset + limit - row["page_start"])) for row in rows})
            items = []
            for row in rows:
                work = works[row["work_id"]]
                for page in range(max(0, offset - row["page_start"]), min(row["page_count"], offset + limit - row["page_start"])):
                    media = previews.get((work.id, "gif", 0, "v1")) if work.type == "ugoira" else originals.get((work.id, "image", page))
                    items.append({"index": row["page_start"] + page, "work_id": work.id, "work_index": row["work_index"],
                        "page": page, "page_count": row["page_count"], "title": work.title,
                        "revision_id": snapshots[work.id].id if work.id in snapshots else None,
                        "artist_name": work.artist.name, "artist_id": work.artist_id, "pixiv_id": work.pixiv_illust_id,
                        "type": work.type, "x_restrict": work.x_restrict,
                        "next_work_index": row["page_start"] + row["page_count"],
                        "bookmark": bookmark_views[work.id],
                        "rating": work.preference.rating if work.preference else 0,
                        "availability": remote_availability(work, self.account_id),
                        **states[work.id],
                        "src": readable_page_url(media, animation=work.type == "ugoira"),
                        "preview": self._page_preview(previews, work.id, page),
                        "width": media.width if media else None, "height": media.height if media else None,
                        "state": media.state if media else "missing"})
        self._refresh_bookmarks(items, works.values(), operations)
        return {"items": items, "total": total, "offset": offset, "ceiling": ceiling,
                "has_more": offset + len(items) < total, "catalogue_revision": revision}

    def missing_originals(self, offset=0, limit=100):
        with self.database.read() as session:
            latest_type = func.coalesce(WorkRevision.type, Work.type)
            bound = or_(and_(Work.latest_revision_id.is_(None), Asset.revision_id.is_(None)),
                select(RevisionAsset.asset_id).where(RevisionAsset.revision_id == Work.latest_revision_id,
                    RevisionAsset.asset_id == Asset.id).exists())
            gaps = select(Asset.id).where(Asset.work_id == Work.id, bound,
                Asset.role.in_(("ugoira_zip", "ugoira_timing")), Asset.state != "verified").exists()
            statement = self._statement(LibraryFilter(show_hidden=True), 2**63 - 1).outerjoin(
                WorkRevision, WorkRevision.id == Work.latest_revision_id).where(latest_type == "ugoira", gaps)
            works = list(session.scalars(self._related(statement).order_by(Work.id).offset(max(0, offset)).limit(min(max(1, limit), 100))))
            operations = self._bookmark_operations(session, [work.id for work in works])
            states, _ = work_states(session, works)
            self._load_display_metadata(session, works, detail=True)
            return [{**self._work_view(work, operations.get(work.id)), **states[work.id]} for work in works]


def selectinload_artist_name():
    return joinedload(Work.artist).load_only(Artist.name)
