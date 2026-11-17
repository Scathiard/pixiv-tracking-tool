"""Work observation, revision recording, bookmark reservation, and remote discovery facts."""
from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timezone

from sqlalchemy import select

from ..catalogue_revision import bump_catalogue_revision
from ..media import InvalidMedia
from ..models import (
    ApplicationState,
    ArchiveIntent,
    Artist,
    Asset,
    Derivative,
    LocalPreference,
    Operation,
    RemoteBookmark,
    RevisionAsset,
    RevisionDerivative,
    TrackingPolicy,
    Work,
    WorkRevision,
    WorkTag,
    utcnow,
)
from ..read_control import LocalReadError
from ..revisions import ensure_legacy_revision, latest_revision, observe_revision, refresh_revision, revision_assets
from ..tag_translations import merge_tag_translations, stored_translations
from ..tasking.contracts import ItemSpec, TaskRemoteRetry


class WorkMetadataConflict(InvalidMedia):
    failure_code = "work_metadata_conflict"
    retryable = False


def _pkg_callable(name, fallback):
    pkg = sys.modules.get(__package__)
    return getattr(pkg, name, fallback) if pkg is not None else fallback


class ArchiveObservationMixin:
    def _assets_statement(self, session, work_id, revision_id=None):
        revision = session.get(WorkRevision, revision_id) if revision_id else latest_revision(session, work_id)
        if revision:
            return select(Asset).join(RevisionAsset, RevisionAsset.asset_id == Asset.id).where(RevisionAsset.revision_id == revision.id)
        return select(Asset).where(Asset.work_id == work_id)

    def _derivatives_statement(self, session, work_id, revision_id=None):
        revision = session.get(WorkRevision, revision_id) if revision_id else latest_revision(session, work_id)
        if revision:
            return select(Derivative).join(RevisionDerivative, RevisionDerivative.derivative_id == Derivative.id).where(RevisionDerivative.revision_id == revision.id)
        return select(Derivative).where(Derivative.work_id == work_id)

    def _bookmark_account(self):
        if self.bookmarks is None:
            return None
        try:
            return self.client.get_account_id()
        except Exception:
            # An unknown account must not turn a metadata field into a fact.
            return None

    def _bookmark_scope(self, artist_id):
        if self.bookmarks is None:
            return {}, None
        account = self._bookmark_account()
        if account is None:
            return {}, None
        with self.database.read() as session:
            works = list(session.execute(select(Work.id, Work.pixiv_illust_id).where(
                Work.artist_id == artist_id, ~Work.pixiv_illust_id.in_(select(ArchiveIntent.pixiv_illust_id).where(
                    ArchiveIntent.mode == "suppressed")))))
        versions = self.bookmarks.begin_observations([row.id for row in works])
        return {row.pixiv_illust_id: versions.get(row.id) for row in works}, account

    def _source_scope(self, artist_id, account):
        """Reserve only anomalous existing source records before listing I/O."""
        if self.source_status is None:
            return {}
        with self.database.read() as session:
            records = list(session.execute(select(Work.id, Work.pixiv_illust_id, ArchiveIntent.revision).join(
                ArchiveIntent, ArchiveIntent.pixiv_illust_id == Work.pixiv_illust_id).where(
                Work.artist_id == artist_id, ArchiveIntent.mode == "keep",
                Work.source_metadata["remote_availability"]["state"].as_string().in_(("unavailable", "private", "deleted")))))
        versions = self.source_status.begin_many("work", [row.id for row in records], account)
        return {row.pixiv_illust_id: {"work_id": row.id, "revision": row.revision,
            "version": versions.get(row.id)} for row in records}

    def _apply_bookmark(self, work_id, data, version, account):
        if work_id is not None and account is not None and self._bookmark_account() == account:
            return self.bookmarks.apply_observation(work_id, data.get("is_bookmarked"), account, version)
        return False

    def _begin_work_observation(self, work_id, account):
        """One short reservation transaction before remote work starts."""
        account_context = self.bookmarks._account_context() if self.bookmarks else None
        with self.database.write() as session:
            bookmark_version = (self.bookmarks._begin_observations(session, [work_id]).get(work_id)
                if account is not None else None)
            source_version = self.source_status._begin(session, "work", work_id, account) if self.source_status else None
            work = session.get(Work, work_id)
            intent = session.get(ArchiveIntent, work.pixiv_illust_id) if work else None
            revision = intent.revision if intent else None
        return bookmark_version, source_version, revision, account_context

    def _save_work_observation(self, artist_id, data, *, work_id, revision, bookmark_version,
            source_version, account, account_context, metadata=None, compare_content=False,
            source_account=..., context=None, metadata_error=None, incremental=False):
        # Credential resolution may wait or contact Pixiv: finish it before the
        # writer. Inside the transaction only the existing memory context is read.
        if self._bookmark_account() != account:
            return None
        if source_account is ...:
            source_account = account
        source_current = (not self.source_status or self.source_status.remote is None
            or self.source_status.account_context() == source_account)
        fresh = False
        with self.database.write() as session:
            if self.bookmarks and self.bookmarks._account_context() != account_context:
                return None
            if incremental:
                # A manual import or recovery may have registered this candidate
                # after page capture. Do not refresh it or count it twice.
                existing_id = session.scalar(select(Work.id).where(Work.pixiv_illust_id == str(data["illust_id"])))
                if existing_id is not None:
                    return existing_id
                from ..incremental_check import freeze_bootstrap
                freeze_bootstrap(session, artist_id, data.get("type"))
            result = self._save_remote_work_in_session(session, artist_id, data, metadata=metadata,
                context=context, metadata_error=metadata_error,
                expected_work_id=work_id, expected_revision=revision,
                expected_source_version=source_version, compare_content=compare_content, account_id=account)
            if result is None:
                return None
            if self.source_status:
                if source_current and source_version is not None:
                    self.source_status._apply_available(session, "work", result, data, source_version, source_account)
            else:
                self._record_availability_in_session(session, result, "available", None, account)
            if self.bookmarks and account is not None:
                if work_id is None and type(data.get("is_bookmarked")) is bool:
                    # Newly created works already received their metadata fact
                    # above. Publish exactly that committed version afterwards.
                    bookmark_version = session.get(RemoteBookmark, result).version
                    fresh = True
                else:
                    fresh = self.bookmarks._apply_observation(session, result,
                        data.get("is_bookmarked"), account, bookmark_version)
            if incremental:
                from ..incremental_check import registered
                registered(session, context)
        # Never publish a fact from a rolled-back transaction or another account
        # epoch. A newer bookmark version remains protected by _mark_fresh.
        if fresh:
            self.bookmarks._mark_fresh(result, bookmark_version, account,
                expected_context=account_context)
        return result

    def _refresh_work(self, artist_id, remote_id, work_id):
        account = self._bookmark_account()
        version, source_version, revision, account_context = self._begin_work_observation(work_id, account)
        data = None
        try:
            data = self.client.get_illust_detail(remote_id)
            if str(data.get("illust_id", "")) != str(remote_id):
                from ..source_status import SourceIdentityMismatch
                raise SourceIdentityMismatch()
            result = self._save_work_observation(artist_id, data, work_id=work_id,
                revision=revision, source_version=source_version, bookmark_version=version,
                account=account, account_context=account_context)
        except (Exception, TaskRemoteRetry) as exc:
            inner = exc.error if isinstance(exc, TaskRemoteRetry) else exc
            if isinstance(inner, LocalReadError):
                raise inner from exc
            # A valid source can disagree with the retained local page count.
            # Keep that positive fact without replacing any archived pages.
            if (isinstance(inner, WorkMetadataConflict) and isinstance(data, dict)
                    and str(data.get("illust_id", "")) == str(remote_id)):
                if self.source_status:
                    if self._bookmark_account() == account:
                        self.source_status.apply_available("work", work_id, data, source_version, account)
                else:
                    self._record_availability(work_id, "available", None)
            elif self.source_status:
                if self._bookmark_account() == account:
                    self.source_status.apply_failure("work", work_id, inner, source_version, account)
            elif getattr(inner, "failure_code", None) in ("work_unavailable", "work_private"):
                state = "private" if inner.failure_code == "work_private" else "unavailable"
                reason = ("主站提示作品不可公开获取，已有存档保留" if state == "private" else
                          "主站暂时无法获取此作品，尚不能确认是否删除；已有存档保留")
                self._record_availability(work_id, state, reason)
            raise
        return result

    def _record_availability(self, work_id, state, reason):
        if work_id is None:
            return
        account = self._bookmark_account()
        with self.database.write() as session:
            self._record_availability_in_session(session, work_id, state, reason, account)

    def _record_availability_in_session(self, session, work_id, state, reason, account):
        work = session.get(Work, work_id)
        if work is not None:
            prior = (work.source_metadata or {}).get("remote_availability", {})
            changed = (prior.get("state"), prior.get("reason")) != (state, reason)
            work.source_metadata = {**(work.source_metadata or {}), "remote_availability": {
                "state": state, "checked_at": utcnow().replace(tzinfo=timezone.utc).isoformat(),
                "reason": reason, "confirmed": True, "policy": "source-v2",
                "account_id": account}}
            if changed:
                bump_catalogue_revision(session)

    def _clear_remote_attention_if_complete(self, work_id):
        with self.database.read() as session:
            setting = session.get(ApplicationState, f"maintenance_work:{work_id}")
            if setting is None or not isinstance(setting.value, dict):
                return
            remote = setting.value.get("tracks", {}).get("remote")
            if not (remote and remote.get("status") in ("attention", "waiting") and
                    remote.get("failure_code") != "work_metadata_conflict"):
                return
            missing = session.scalar(select(Asset.id).where(Asset.work_id == work_id,
                Asset.state.in_(("missing", "failed", "invalid", "mismatch", "source_changed"))).limit(1))
            if missing:
                return
        with self.database.write() as session:
            missing = session.scalar(select(Asset.id).where(Asset.work_id == work_id,
                Asset.state.in_(("missing", "failed", "invalid", "mismatch", "source_changed"))).limit(1))
            setting = session.get(ApplicationState, f"maintenance_work:{work_id}")
            if missing or setting is None or not isinstance(setting.value, dict):
                return
            ledger = dict(setting.value)
            tracks = {name: dict(value) for name, value in ledger.get("tracks", {}).items()}
            remote = tracks.get("remote")
            if (remote and remote.get("status") in ("attention", "waiting") and
                    remote.get("failure_code") != "work_metadata_conflict"):
                remote.update(status="ready", next_retry_at=None, reason=None,
                              failure_code=None, http_status=None)
                from ..maintenance import _project
                setting.value = _project({**ledger, "tracks": tracks})

    def _resume_ugoira_attention(self, work_id):
        with self.database.write() as session:
            setting = session.get(ApplicationState, f"maintenance_work:{work_id}")
            if setting is None or not isinstance(setting.value, dict):
                return
            ledger = dict(setting.value)
            tracks = {name: dict(value) for name, value in ledger.get("tracks", {}).items()}
            remote = tracks.get("remote")
            if (remote and remote.get("status") == "attention" and
                    remote.get("failure_code") == "ugoira_metadata_unavailable"):
                remote.update(status="waiting", next_retry_at=None, reason="动图资料已恢复，等待继续补齐",
                              failure_code=None, http_status=None)
                from ..maintenance import _project
                setting.value = _project({**ledger, "tracks": tracks})

    def _artist_ids(self, parameters, context):
        if "started_artist_ids" in parameters:
            return parameters["started_artist_ids"]
        if "artist_ids" in parameters:
            result = sorted(set(parameters["artist_ids"]))
        else:
            with self.database.read() as session:
                operation = session.get(Operation, context.operation_id)
                modes = (("active",) if operation.source == "automatic" else
                         ("active", "paused", "stopped") if self.kind == "bookmarks" else ("active", "paused"))
                result = list(session.scalars(select(Artist.id).join(TrackingPolicy).where(
                    TrackingPolicy.mode.in_(modes)).order_by(Artist.id)))
        context.checkpoint_parameters({**parameters, "started_artist_ids": result})
        return result

    def _save_remote_work(self, artist_id, data, *, context=None, metadata=None, metadata_error=None, expected_work_id=None, expected_revision=None, expected_source_version=None, compare_content=False):
        account_id = self._bookmark_account()
        with self.database.write() as session:
            return self._save_remote_work_in_session(session, artist_id, data, context=context,
                metadata=metadata, metadata_error=metadata_error, expected_work_id=expected_work_id,
                expected_revision=expected_revision, expected_source_version=expected_source_version,
                compare_content=compare_content, account_id=account_id)

    def _save_remote_work_in_session(self, session, artist_id, data, *, context=None, metadata=None, metadata_error=None, expected_work_id=None, expected_revision=None, expected_source_version=None, compare_content=False, account_id=None):
        remote_id = str(data["illust_id"])
        if not remote_id.isdigit() or data.get("type") not in ("illust", "manga", "ugoira"):
            raise ValueError("无效作品信息")
        count = int(data["page_count"])
        if count <= 0:
            raise ValueError("无效页数")
        raw_urls = data.get("urls") or []
        if any(
            isinstance(u, dict) and any(
                isinstance(v, str) and ("s.pximg.net" in v or "/common/images/limit_" in v)
                for v in u.values()
            )
            for u in raw_urls
        ):
            raise ValueError("拒绝保存主站受限占位图")
        intent = session.get(ArchiveIntent, remote_id)
        if intent and intent.mode == "suppressed":
            return None
        if intent is None:
            intent = ArchiveIntent(pixiv_illust_id=remote_id)
            session.add(intent)
        work = session.scalar(select(Work).where(Work.pixiv_illust_id == remote_id))
        if expected_work_id is not None and (work is None or work.id != expected_work_id or
                intent.mode != "keep" or intent.revision != expected_revision):
            return None
        if expected_source_version is not None and (work is None or
                (work.source_metadata or {}).get("remote_availability", {}).get("version") != expected_source_version):
            return None
        if work and work.artist_id != artist_id:
            raise WorkMetadataConflict("主站画师身份与本地作品不一致；已有存档保留")
        if work is None:
            posted = datetime.fromisoformat(data["posted_at"]) if data.get("posted_at") else None
            work = Work(pixiv_illust_id=remote_id, artist_id=artist_id, title=data["title"],
                type=data["type"], page_count=count, caption="", caption_state="unknown",
                posted_at=posted.astimezone(timezone.utc).replace(tzinfo=None) if posted and posted.tzinfo else posted,
                time_basis="utc" if posted and posted.tzinfo else "unknown", source_metadata={})
            bookmark_value = data.get("is_bookmarked")
            work.preference = LocalPreference()
            work.bookmark = (RemoteBookmark(value=bookmark_value, confirmed_at=utcnow(),
                source="metadata", account_id=str(account_id), version=1)
                if type(bookmark_value) is bool and account_id else RemoteBookmark())
            session.add(work); session.flush()
        else:
            ensure_legacy_revision(session, work)
        availability = (work.source_metadata or {}).get("remote_availability")
        if not self.source_status or availability is None:
            availability = {"state": "available", "confirmed": True,
                "checked_at": utcnow().replace(tzinfo=timezone.utc).isoformat(), "reason": None,
                "policy": "source-v2", "account_id": account_id}
        source = {**(work.source_metadata or {}), "urls": data.get("urls", []), "remote_availability": availability}
        source = merge_tag_translations(source, data.get("tag_details"),
            checked_at=utcnow().replace(tzinfo=timezone.utc).isoformat())
        # Pending updates belonged to mutable 0002 records. Revision references
        # now preserve their originals; new records carry their own source.
        pending_source_change = bool(source.pop("source_updates", None))
        if metadata is not None and data["type"] == "ugoira":
            source["ugoira_source"] = {"zip_url": metadata.get("zip_urls", {}).get("original") or metadata.get("zip_urls", {}).get("medium"),
                "timing_url": f"https://app-api.pixiv.net/v1/ugoira/metadata?illust_id={remote_id}",
                "frames": metadata["frames"]}
        previous = latest_revision(session, work.id)
        caption = data.get("caption") if data.get("caption") is not None else previous.caption if previous else work.caption
        snapshot = dict(title=data["title"], type=data["type"], page_count=count,
            caption=caption, caption_state=("available" if caption else "empty") if data.get("caption") is not None else previous.caption_state if previous else work.caption_state,
            tags=sorted({tag for tag in data.get("tags", previous.tags if previous else []) if isinstance(tag, str)}), source_metadata=source)
        revision, changed = observe_revision(session, work, snapshot,
            compare_content=compare_content or pending_source_change)
        # Work is a current-source search projection, never the reader's media snapshot.
        work.title, work.type, work.page_count = snapshot["title"], snapshot["type"], count
        work.caption, work.caption_state = snapshot["caption"], snapshot["caption_state"]
        # An unchanged immutable revision can carry an older availability
        # snapshot. Its projection must retain this observation's reservation.
        work.source_metadata = {**revision.source_metadata, "remote_availability": availability}
        existing_tags = {tag.tag: tag for tag in work.tags}
        work.tags = [existing_tags[tag] if tag in existing_tags else WorkTag(tag=tag) for tag in snapshot["tags"]]
        from ..library import update_tag_translation_cache
        update_tag_translation_cache(session, self.database, stored_translations(source), work.id)
        work.bookmark_count, work.view_count = data.get("bookmark_count"), data.get("view_count")
        if data.get("x_restrict") is not None:
            work.x_restrict, work.restriction_verified = data["x_restrict"], True
        if work.bookmark is None:
            work.bookmark = RemoteBookmark()
        session.flush()
        refresh_revision(session, revision)
        if changed:
            bump_catalogue_revision(session)
        if context is not None:
            specs = self._discovery_specs(session, work, metadata)
            if metadata_error:
                specs.append(ItemSpec(f"remote-error-{work.id}", "error", {**metadata_error, "work_id": work.id}, "downloading", "assets"))
            if specs:
                parent = session.get(Operation, context.operation_id)
                requests = [{"asset_id": spec.target["asset_id"], "requested_url": spec.target.get("requested_url"),
                    "expected_fingerprint": spec.target.get("expected_fingerprint"), "revision": spec.target.get("revision"),
                    "work_revision_id": revision.id} for spec in specs if spec.target.get("asset_id")]
                context.queue.enqueue_in_transaction(session, "repair", {"work_ids": [work.id], "asset_requests": requests},
                    f"保存 {work.title}", parent.source, parent_id=context.operation_id, specs=specs)
        return work.id

    @staticmethod
    def _timing_fingerprint(metadata):
        return hashlib.sha256(json.dumps({"frames": metadata["frames"]}, ensure_ascii=False).encode("utf-8")).hexdigest()

    def _remember_timing_source(self, session, work, metadata):
        previous = latest_revision(session, work.id)
        if previous is None:
            previous = ensure_legacy_revision(session, work)
        source = {**(previous.source_metadata or {}), "ugoira_source": {
            "zip_url": metadata.get("zip_urls", {}).get("original") or metadata.get("zip_urls", {}).get("medium"),
            "timing_url": f"https://app-api.pixiv.net/v1/ugoira/metadata?illust_id={work.pixiv_illust_id}",
            "frames": metadata["frames"]}}
        snapshot = {key: getattr(previous, key) for key in ("title", "caption", "caption_state", "type", "page_count", "tags")}
        pending_change = bool(source.pop("source_updates", None))
        revision, _ = observe_revision(session, work, {**snapshot, "source_metadata": source}, compare_content=pending_change)
        work.source_metadata = {**(work.source_metadata or {}), "ugoira_source": source["ugoira_source"], "source_updates": {}}
        for asset in revision_assets(session, revision):
            if not asset.source_url:
                asset.source_url = source["ugoira_source"]["zip_url"] if asset.role == "ugoira_zip" else source["ugoira_source"]["timing_url"]
