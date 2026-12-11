"""Tag counts, translation caches, and background tag cache worker."""
from __future__ import annotations

import gzip
import json
import logging
from collections import OrderedDict
from dataclasses import replace
from datetime import datetime, timezone
from threading import Event, Lock, Thread

from sqlalchemy import event, func, select

from ..models import ApplicationState, Work, WorkTag
from ..read_control import ReadBudget, ReadCancelled, cache_after_read, current_read, track_read_stage
from ..read_snapshot_cache import ReadSnapshotCache
from ..tag_translations import tag_details
from .gallery import LibraryFilter

_TAG_CACHE_INIT = Lock()
_TAG_TRANSLATIONS_KEY = "cache:tag_translations_v1"
_TAG_COUNTS_KEY = "cache:tag_counts_v1"


def update_tag_translation_cache(session, database, records, ceiling):
    """Merge already validated positive observations in the archive transaction."""
    if not records:
        return
    row = session.get(ApplicationState, _TAG_TRANSLATIONS_KEY)
    value = row.value if row is not None and isinstance(row.value, dict) else {}
    merged = dict(value.get("records", {}))

    def stamp(record):
        try:
            checked = datetime.fromisoformat(record.get("checked_at", ""))
            return (checked.replace(tzinfo=timezone.utc) if checked.tzinfo is None else checked).timestamp()
        except (AttributeError, TypeError, ValueError, OverflowError, OSError):
            return float('-inf')

    changed = {name: record for name, record in records.items()
               if merged.get(name) != record and stamp(record) >= stamp(merged.get(name))}
    if not changed:
        return
    merged.update(changed)
    payload = {**value, "records": merged,
               "built_from_ceiling": max(value.get("built_from_ceiling", 0), ceiling),
               "complete": value.get("complete", False)}
    if row is None:
        session.add(ApplicationState(key=_TAG_TRANSLATIONS_KEY, value=payload))
    else:
        row.value = payload
    # Publish only after commit. A rolled-back observation cannot enter memory.
    event.listen(session, "after_commit", lambda committed: setattr(database, "_tag_translations_memo",
        (committed.info['catalogue_change_generation'], payload["records"], payload["complete"])), once=True)


class LibraryTagsMixin:
    def _tag_counts(self, session, filters, ceiling):
        from ..read_projection import session_generation
        normalized = replace(filters, as_of=None, sort="newest", tz_offset_minutes=0)
        if normalized in (LibraryFilter(), LibraryFilter(show_hidden=True)):
            raw = session.connection().exec_driver_sql(
                "SELECT value FROM application_state WHERE key=?", (_TAG_COUNTS_KEY,)).scalar()
            value = json.loads(raw) if raw is not None else {}
            requested_ceiling = (session.connection().exec_driver_sql(
                "SELECT id FROM works ORDER BY id DESC LIMIT 1").scalar() or 0) if ceiling is None else ceiling
            if value.get("generation") == session_generation(session) and value.get("ceiling") == requested_ceiling:
                counts = value.get("all" if filters.show_hidden else "visible")
                if isinstance(counts, dict):
                    return dict(counts)
            session.info["tag_cache_needs_build"] = True
        return self._tag_counts_scan(session, filters, ceiling)

    def _tag_counts_scan(self, session, filters, ceiling):
        normalized = replace(filters, as_of=None, sort="newest", tz_offset_minutes=0)
        if normalized in (LibraryFilter(show_hidden=True), LibraryFilter(show_hidden=False)):
            # The tag-only index cannot supply work_id for suppression checks:
            # scanning it caused a table lookup for every tag relation. Read
            # the narrow two-column table sequentially, then group/sort. The
            # (work_id, tag) primary key makes each row one work, not one page.
            # NOT INDEXED deliberately prevents that non-covering access path.
            statement = """SELECT t.tag, count(*) FROM work_tags t NOT INDEXED
                WHERE t.work_id NOT IN (SELECT w.id FROM archive_intents i
                    JOIN works w ON w.pixiv_illust_id=i.pixiv_illust_id
                    WHERE i.mode='suppressed')"""
            if not filters.show_hidden:
                statement += " AND t.work_id NOT IN (SELECT p.work_id FROM local_preferences p WHERE p.is_hidden=1)"
            parameters = ()
            if ceiling is not None:
                statement += " AND t.work_id<=?"
                parameters = (ceiling,)
            with track_read_stage("filter_tags"):
                return dict(session.connection().exec_driver_sql(
                    statement + " GROUP BY t.tag ORDER BY t.tag", parameters).all())
        else:
            ceiling = ceiling if ceiling is not None else session.scalar(select(Work.id).order_by(Work.id.desc()).limit(1)) or 0
            selected = self._statement(filters, ceiling, for_count=True).with_only_columns(Work.id)
            statement = select(WorkTag.tag, func.count()).where(WorkTag.work_id.in_(selected))
        with track_read_stage("filter_tags"):
            return dict(session.execute(statement.group_by(WorkTag.tag).order_by(WorkTag.tag)).all())

    def tags(self, filters=LibraryFilter(), *, ceiling=None):
        with self.database.read() as session:
            return list(self._tag_counts(session, filters, ceiling))

    def tag_catalogue(self, filters=LibraryFilter(), *, ceiling=None, gzip_json=False):
        """Current local choices and already stored Pixiv translations only."""
        filter_key = self.tag_catalogue_key(filters, ceiling)
        generation = getattr(self.database, '_catalogue_data_generation', self.database.reads.generation)
        with _TAG_CACHE_INIT:
            cache = getattr(self, '_tag_catalogue_data', None)
            if cache is None:
                cache = self._tag_catalogue_data = ReadSnapshotCache()
        with self.database.read() as session:
            account = self.account_id if filters.favorites else None
            key = (generation, session.info.get('read_projection_generation'), account, filter_key)
            # Read readiness and external schema/dirty checks remain per-call.
            cached = cache.get(key) if filter_key is not None else None
            if cached is not None:
                return cached if gzip_json else json.loads(gzip.decompress(cached))
            session.info['catalogue_data_generation'] = generation
            try:
                result = self._tag_catalogue_data_read(session, filters, ceiling, generation=generation)
            finally:
                session.info.pop('catalogue_data_generation', None)
                memo_candidate = session.info.pop('tag_translations_memo_candidate', None)
                needs_build = session.info.pop('tag_cache_needs_build', False)
        budget = current_read.get()
        if budget is not None:
            budget.checkpoint()
        body = None
        if filter_key is not None or gzip_json:
            raw = json.dumps(result, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
            body = gzip.compress(raw, compresslevel=5, mtime=0)

        def publish():
            current_gen = getattr(self.database, '_catalogue_data_generation', self.database.reads.generation)
            if current_gen == generation:
                if memo_candidate is not None:
                    self.database._tag_translations_memo = memo_candidate
                if filter_key is not None:
                    cache.put(key, body)

        cache_after_read(publish)
        if needs_build:
            cache_after_read(self.wake_tag_cache)
        return body if gzip_json else result

    @staticmethod
    def tag_catalogue_key(filters, ceiling=None):
        # Rolling dates remain uncached. as_of and ordering do not affect a
        # tag-membership query with no date/recent restriction.
        if filters.recent or filters.posted_after is not None or filters.posted_before is not None:
            return None
        selections = {name: tuple(sorted(set(value))) if value is not None else None
                      for name in ('artist_ids', 'artist_ids_exclude', 'tags', 'tags_exclude', 'types', 'ratings')
                      for value in (getattr(filters, name),)}
        tag_mode = filters.tag_mode if (filters.tags is not None or filters.tags_exclude is not None) else "any"
        return (replace(filters, **selections, tag_mode=tag_mode, as_of=None, sort='newest', tz_offset_minutes=0), ceiling)

    def _tag_catalogue_data_read(self, session, filters, ceiling, *, generation=None, return_memo=False):
        counts = self._tag_counts(session, filters, ceiling)
        from ..read_projection import session_generation
        projection = session_generation(session)
        memo = getattr(self.database, '_tag_translations_memo', None)
        if memo is not None and memo[0] == projection:
            records, ready = memo[1], memo[2]
        else:
            raw = session.connection().exec_driver_sql(
                "SELECT value FROM application_state WHERE key=?", (_TAG_TRANSLATIONS_KEY,)).scalar()
            value = json.loads(raw) if raw is not None else {}
            records = value.get("records", {})
            if not isinstance(records, dict):
                records = {}
            ready = value.get("complete", False)
            memo = (projection, records, ready)
            if ready:
                session.info['tag_translations_memo_candidate'] = memo
            if not value.get("complete", False):
                session.info["tag_cache_needs_build"] = True
        names = list(counts)
        payload = {"tags": names, "tag_counts": counts, "translations_pending": not ready, "tag_details": tag_details(
            [name for name in names if name in records], {"tag_translations": records})}
        return (payload, memo) if return_memo else payload

    def _build_tag_translations(self, session):
        """One background-only scan of the narrow current-work projection."""
        records = {}
        rows = session.connection().exec_driver_sql("""SELECT d.scope,d.translations
            FROM read_display_metadata d
            WHERE d.scope>='work:' AND d.scope<'work;'
              AND d.translations NOT IN ('null','{}')
              AND CAST(substr(d.scope,6) AS INTEGER) NOT IN (
                  SELECT w.id FROM archive_intents i
                  JOIN works w ON w.pixiv_illust_id=i.pixiv_illust_id
                  WHERE i.mode='suppressed'
              ) ORDER BY d.scope""")
        with track_read_stage('filter_translation_fetch'):
            values = rows.all()
        with track_read_stage('filter_translation_decode'):
            decoded = OrderedDict()
            timestamps = {}
            dates = {}
            for scope, payload in values:
                translations = decoded.get(payload)
                if translations is None:
                    translations = json.loads(payload)
                    if len(payload) <= 16384:
                        decoded[payload] = translations
                        if len(decoded) > 16384:
                            decoded.popitem(last=False)
                if not isinstance(translations, dict):
                    continue
                for name, record in translations.items():
                    if (not isinstance(record, dict)
                            or record.get("source") != "pixiv" or record.get("language") != "zh-cn"
                            or not isinstance(record.get("translated_name"), str)
                            or not record["translated_name"].strip()):
                        continue
                    raw_stamp = record.get('checked_at', '')
                    stamp = timestamps.get(raw_stamp) if isinstance(raw_stamp, str) else None
                    if stamp is None:
                        try:
                            checked = datetime.fromisoformat(raw_stamp)
                            checked = checked.replace(tzinfo=timezone.utc) if checked.tzinfo is None else checked
                            stamp = checked.timestamp()
                        except (TypeError, ValueError, OverflowError, OSError):
                            stamp = float('-inf')
                        if isinstance(raw_stamp, str):
                            if len(timestamps) >= 16384:
                                timestamps.clear()
                            timestamps[raw_stamp] = stamp
                    score = (stamp, scope)
                    if name not in dates or score > dates[name]:
                        records[name], dates[name] = record, score
        return records

    def refresh_tag_cache(self, *, force_translations=False):
        """Build missing snapshots outside GET and publish only the same generation."""
        from ..read_projection import session_generation
        with self.database.read() as session:
            generation = session_generation(session)
            ceiling = session.scalar(select(Work.id).order_by(Work.id.desc()).limit(1)) or 0
            translation_row = session.get(ApplicationState, _TAG_TRANSLATIONS_KEY)
            translations = translation_row.value if translation_row is not None else None
            previous_translations = translations
            count_row = session.get(ApplicationState, _TAG_COUNTS_KEY)
            counts = count_row.value if count_row is not None else None
            counts_ready = (isinstance(counts, dict) and counts.get("generation") == generation
                            and counts.get("ceiling") == ceiling)
            translations_ready = isinstance(translations, dict) and translations.get("complete", False)
            if counts_ready and translations_ready and not force_translations:
                return False
            rebuild_translations = not translations_ready or force_translations
            updates = {}
            if rebuild_translations:
                translations = {"records": self._build_tag_translations(session),
                                "built_from_ceiling": ceiling, "complete": True}
                updates[_TAG_TRANSLATIONS_KEY] = translations
            if not counts_ready:
                updates[_TAG_COUNTS_KEY] = {"generation": generation, "ceiling": ceiling,
                    "visible": self._tag_counts_scan(session, LibraryFilter(), ceiling),
                    "all": self._tag_counts_scan(session, LibraryFilter(show_hidden=True), ceiling)}
        budget = current_read.get()
        if budget is not None:
            budget.checkpoint()
        with self.database.write() as session:
            if session.info['catalogue_change_generation'] != generation:
                self.wake_tag_cache()
                return False
            for key, value in updates.items():
                row = session.get(ApplicationState, key)
                if key == _TAG_TRANSLATIONS_KEY and (row.value if row else None) != previous_translations:
                    # A translation-only commit can keep the same catalogue generation.
                    self.wake_tag_cache()
                    return False
                if row is None:
                    session.add(ApplicationState(key=key, value=value))
                else:
                    row.value = value
            if rebuild_translations:
                event.listen(session, "after_commit", lambda _: setattr(self.database,
                    "_tag_translations_memo", (generation, translations["records"], True)), once=True)
        # A GET before initial preparation may have cached untranslated choices.
        with _TAG_CACHE_INIT:
            self._tag_catalogue_data = ReadSnapshotCache()
        return True

    def wake_tag_cache(self):
        wake = getattr(self, '_tag_cache_wake', None)
        if wake is not None:
            wake.set()

    def start_tag_cache(self):
        """One optional background worker, shared by startup and first-use misses."""
        with _TAG_CACHE_INIT:
            if getattr(self, '_tag_cache_stopped', False):
                return
            if getattr(self, '_tag_cache_thread', None) is not None:
                self._tag_cache_wake.set()
                return
            self._tag_cache_stop = Event()
            self._tag_cache_wake = Event()
            self._tag_cache_wake.set()
            self._tag_cache_unsubscribe = self.database.subscribe_catalogue_changes(
                lambda *_: self._tag_cache_wake.set())
            self._tag_cache_thread = Thread(target=self._tag_cache_worker, name='tag-cache', daemon=True)
            self._tag_cache_thread.start()

    def _tag_cache_worker(self):
        while not self._tag_cache_stop.is_set():
            self._tag_cache_wake.wait()
            self._tag_cache_wake.clear()
            if self._tag_cache_stop.is_set():
                break
            budget = ReadBudget(lane='background')
            self._tag_cache_budget = budget
            token = current_read.set(budget)
            acquired = False
            try:
                self.database.reads.acquire_sync(budget)
                acquired = True
                self.refresh_tag_cache()
                # Prepare the filter drawer and default gallery response on this same worker.
                for show_hidden in (True, False):
                    self.tag_catalogue(LibraryFilter(show_hidden=show_hidden), gzip_json=True)
                    budget.publish_caches()
            except ReadCancelled:
                pass
            except Exception as exc:
                if not self._tag_cache_stop.is_set() and not self.database._closed:
                    logging.getLogger(__name__).warning('Tag snapshot preparation failed (%s)', type(exc).__name__)
            finally:
                current_read.reset(token)
                if acquired:
                    self.database.reads.release(budget.lane, budget)
                self._tag_cache_budget = None

    def request_tag_cache_stop(self):
        with _TAG_CACHE_INIT:
            self._tag_cache_stopped = True
            unsubscribe = getattr(self, '_tag_cache_unsubscribe', None)
            if unsubscribe is not None:
                unsubscribe()
            stop = getattr(self, '_tag_cache_stop', None)
            if stop is not None:
                stop.set()
                self._tag_cache_wake.set()
            budget = getattr(self, '_tag_cache_budget', None)
            if budget is not None:
                budget.cancel()

    def stop_tag_cache(self, timeout=None):
        self.request_tag_cache_stop()
        worker = getattr(self, '_tag_cache_thread', None)
        if worker is not None:
            worker.join(timeout)
        return worker is None or not worker.is_alive()
