"""Archive task item execution: downloads, derivative generation, verification, and metadata sync."""
from __future__ import annotations

import json

from sqlalchemy import select

from ..catalogue_revision import bump_catalogue_revision
from ..media import CARD_MOTION_SPEC, InvalidMedia, SuppressedWork, build_card_motion, build_gif, build_thumbnail, contained_path, verify_media
from ..models import ArchiveIntent, Artist, Asset, Derivative, RevisionAsset, RevisionDerivative, Work, WorkRevision, utcnow
from ..read_control import LocalReadError
from ..revisions import bind_derivative, latest_revision, refresh_for_record
from ..tasking.contracts import ItemResult
from .observation import _pkg_callable


class ArchiveExecutionMixin:
    def _ensure_derivative(self, work_id, kind, spec_key="v1", revision_id=None, for_rebuild=False):
        with self.database.write() as session:
            record = session.scalar(self._derivatives_statement(session, work_id, revision_id).where(
                Derivative.kind == kind, Derivative.page_index == 0, Derivative.spec_key == spec_key))
            work_revision = session.get(WorkRevision, revision_id) if revision_id else latest_revision(session, work_id)
            if record is None or for_rebuild and work_revision and record.revision_id != work_revision.id:
                work_revision = session.get(WorkRevision, revision_id) if revision_id else latest_revision(session, work_id)
                record = Derivative(work_id=work_id, revision_id=work_revision.id if work_revision else None, kind=kind, spec_key=spec_key)
                session.add(record)
                session.flush()
                if work_revision:
                    bind_derivative(session, work_revision, record)
            return record.id

    def _derivative_usable(self, record, role, force=False):
        if not record or not record.relative_path:
            return False
        source_version = self._source_version(record)
        if record.spec_key == CARD_MOTION_SPEC and (not source_version or not record.source_version):
            return False
        if record.source_version and source_version and source_version != record.source_version:
            with self.database.write() as session:
                stored = session.get(Derivative, record.id)
                if stored is None:
                    return False
                stored.state, stored.error = "outdated", "输入文件已改变，等待重建预览"
                bump_catalogue_revision(session)
            return False
        try:
            path = contained_path(self.publisher.root, record.relative_path)
            stat = path.stat()
            if (not force and record.state == "verified" and stat.st_size > 0 and
                    (stat.st_size, stat.st_mtime_ns, stat.st_ino) == (record.byte_size, record.file_mtime_ns, record.file_identity)):
                return True
            verified = _pkg_callable("verify_media", verify_media)(path, role)
            if (record.state == "verified" and record.error is None and record.verified_at is not None
                    and (record.byte_size, record.sha256, record.width, record.height, record.file_mtime_ns, record.file_identity)
                    == (verified.byte_size, verified.sha256, verified.width, verified.height, stat.st_mtime_ns, stat.st_ino)):
                return True
            with self.database.write() as session:
                stored = session.get(Derivative, record.id)
                if stored is None:
                    return False
                stored.state, stored.error = "verified", None
                stored.width, stored.height = verified.width, verified.height
                stored.byte_size, stored.sha256, stored.verified_at = verified.byte_size, verified.sha256, utcnow()
                stored.file_mtime_ns, stored.file_identity = stat.st_mtime_ns, stat.st_ino
                refresh_for_record(session, stored)
                bump_catalogue_revision(session)
            return True
        except (InvalidMedia, OSError, ValueError):
            with self.database.write() as session:
                stored = session.get(Derivative, record.id)
                if stored is None:
                    return False
                stored.state, stored.error = "invalid", "预览文件缺失或损坏，可以重建"
                refresh_for_record(session, stored)
                bump_catalogue_revision(session)
            return False

    def execute(self, item, context):
        if item.kind in ("discover_page", "discover_work", "bookmark_page", "bookmark_finalize", "bookmark_artist"):
            from ..task_planning import execute
            return execute(self, item, context)
        if item.kind == "checked":
            return ItemResult()
        if item.kind == "verify_asset":
            with self.database.read() as session:
                record = session.get(Asset, item.target["asset_id"])
                work = session.get(Work, item.target["work_id"])
                intent = session.get(ArchiveIntent, work.pixiv_illust_id) if work else None
                if record is None or intent is None or intent.mode != "keep" or intent.revision != item.target["revision"]:
                    return ItemResult("skipped", {"message": "保存决定已改变"})
            valid = self._inspect_asset(record, force=True)
            if valid:
                self._clear_remote_attention_if_complete(item.target["work_id"])
            return ItemResult("succeeded" if valid else "failed", {"message": "原件核验完成"})
        if item.kind == "verify_derivative":
            with self.database.read() as session:
                work = session.get(Work, item.target["work_id"])
                intent = session.get(ArchiveIntent, work.pixiv_illust_id) if work else None
                if intent is None or intent.mode != "keep" or intent.revision != item.target["revision"]:
                    return ItemResult("skipped", {"message": "保存决定已改变"})
                record = session.get(Derivative, item.target["record_id"]) if item.target.get("record_id") else None
            return ItemResult("succeeded" if self._derivative_usable(record, item.target["role"]) else "failed", {"message": "预览核验完成" if record else "缺少动图预览"})
        if item.kind in ("metadata_artist", "metadata_work", "bookmark_artist"):
            return self._execute_metadata(item)
        if item.kind == "delete":
            state = self.publisher.finish_deletion(item.target["journal_id"])
            return ItemResult("succeeded" if state == "committed" else "skipped")
        if item.kind == "error":
            return ItemResult("failed", item.target)
        if item.kind == "skip":
            return ItemResult("skipped", item.target)
        if item.kind == "ugoira_pair":
            with self.database.read() as session:
                work = session.get(Work, item.target["work_id"])
                intent = session.get(ArchiveIntent, work.pixiv_illust_id) if work else None
                if intent is None or intent.mode != "keep" or intent.revision != item.target["revision"]:
                    return ItemResult("skipped", {"message": "保存决定已改变"})
            self._verify_pair(item.target["work_id"], item.target.get("work_revision_id"))
            return ItemResult()
        target = item.target
        derivative = item.kind in ("gif", "thumbnail")
        record_id = target["record_id"] if derivative else target["asset_id"]
        with self.database.read() as session:
            record = session.get(Derivative if derivative else Asset, record_id)
            if record is None:
                return ItemResult("skipped", {"message": "作品已删除，此项不再执行"})
            work = session.get(Work, record.work_id)
            work_revision_id = target.get("work_revision_id")
            if work_revision_id:
                snapshot = session.get(WorkRevision, work_revision_id)
                binding_type = RevisionDerivative if derivative else RevisionAsset
                binding_column = binding_type.derivative_id if derivative else binding_type.asset_id
                bound = session.scalar(select(binding_column).where(binding_type.revision_id == work_revision_id,
                    binding_column == record.id).limit(1))
                if snapshot is None or snapshot.work_id != record.work_id or bound is None:
                    return ItemResult("skipped", {"message": "版本与媒体引用不匹配，此项不再发布"})
            intent = session.get(ArchiveIntent, work.pixiv_illust_id) if work else None
            if intent is None or intent.mode != "keep" or intent.revision != target["revision"]:
                return ItemResult("skipped", {"message": "保存决定已改变，此项不再执行"})
        requested_url = target.get("requested_url", target.get("url"))
        update = (work.source_metadata or {}).get("source_updates", {}).get(record_id)
        if requested_url and record.source_url and requested_url != record.source_url:
            return ItemResult("skipped", {"message": "来源已再次更新，此旧任务不再发布"})
        if not derivative and not update and self._inspect_asset(record):
            return ItemResult(detail={"message": "原件已核验，无需再次下载"})
        if derivative and not target.get("force") and self._derivative_usable(record, item.kind):
            return ItemResult(detail={"message": "预览已核验，无需再次生成"})
        relative, staged = self.publisher.staging()
        source_version = None
        prepared = False
        try:
            if item.kind == "download":
                self.downloader.download(target["url"], staged, context.report_bytes)
                verified = _pkg_callable("verify_media", verify_media)(staged, record.role)
            elif item.kind == "timing":
                with staged.open("x", encoding="utf-8") as output:
                    json.dump({"frames": target["frames"]}, output, ensure_ascii=False)
                verified = _pkg_callable("verify_media", verify_media)(staged, "ugoira_timing")
            else:
                with self.database.read() as session:
                    if item.kind == "gif":
                        assets = {asset.role: asset for asset in session.scalars(self._assets_statement(session, work.id, target.get("work_revision_id") or record.revision_id))}
                        if any(role not in assets or assets[role].state != "verified" for role in ("ugoira_zip", "ugoira_timing")):
                            raise InvalidMedia("缺少已核验的动图原包或播放时序")
                        source = contained_path(self.publisher.root, assets["ugoira_zip"].relative_path)
                        timing = contained_path(self.publisher.root, assets["ugoira_timing"].relative_path)
                    elif (session.get(WorkRevision, target.get("work_revision_id") or record.revision_id).type if target.get("work_revision_id") or record.revision_id else work.type) == "ugoira":
                        preview = session.scalar(self._derivatives_statement(session, work.id, target.get("work_revision_id") or record.revision_id).where(Derivative.kind == "gif", Derivative.spec_key == "v1"))
                        if preview is None or not preview.relative_path:
                            raise InvalidMedia("缺少动图预览，无法生成缩略图")
                        source = contained_path(self.publisher.root, preview.relative_path)
                    else:
                        original = session.scalar(self._assets_statement(session, work.id, target.get("work_revision_id") or record.revision_id).where(Asset.role == "image", Asset.page_index == 0))
                        if original is None or not original.relative_path:
                            raise InvalidMedia("缺少第一张原件，无法生成缩略图")
                        source = contained_path(self.publisher.root, original.relative_path)
                if record.spec_key == CARD_MOTION_SPEC:
                    if not self._derivative_usable(preview, "gif"):
                        raise InvalidMedia("缺少已核验的本地 GIF，无法生成卡片预览")
                    source_version = self._source_version(record)
                    source_stat = source.stat()
                    fingerprint = (source_stat.st_size, source_stat.st_mtime_ns, source_stat.st_ino)
                    verified = _pkg_callable("build_card_motion", build_card_motion)(source, staged, checkpoint=context.checkpoint)
                    current = source.stat()
                    if fingerprint != (current.st_size, current.st_mtime_ns, current.st_ino) or source_version != self._source_version(record):
                        raise InvalidMedia("生成期间本地 GIF 已改变，等待重建卡片预览")
                    context.checkpoint()
                else:
                    verified = build_gif(source, timing, staged, checkpoint=context.checkpoint) if item.kind == "gif" else build_thumbnail(source, staged, checkpoint=context.checkpoint)
            journal_id = self.publisher.prepare(record_id, relative, target["path"], verified,
                derivative=derivative, item_id=context.item_id, expected_revision=target["revision"],
                source_version=(source_version or self._source_version(record)) if derivative else None, requested_url=requested_url, expected_source_fingerprint=target.get("expected_fingerprint"))
            prepared = True
            state = self.publisher.publish(journal_id)
            if state == "committed" and not derivative:
                self._clear_remote_attention_if_complete(work.id)
            return ItemResult("succeeded" if state == "committed" else "skipped")
        except SuppressedWork:
            return ItemResult("skipped", {"message": "作品已删除，旧任务不再发布文件"})
        except Exception as exc:
            if isinstance(exc, LocalReadError):
                raise
            from ..tasking.contracts import safe_failure
            with self.database.write() as session:
                stored = session.get(Derivative if derivative else Asset, record_id)
                if stored is not None:
                    if not derivative and stored.state in ("verified", "unknown", "source_changed") and stored.relative_path:
                        owner = session.get(Work, stored.work_id)
                        updates = dict((owner.source_metadata or {}).get("source_updates", {}))
                        if requested_url and (not updates.get(record_id) or updates[record_id].get("requested_url") == requested_url):
                            updates[record_id] = {**updates.get(record_id, {}), "requested_url": requested_url, "reason": safe_failure(exc)["message"]}
                            owner.source_metadata = {**owner.source_metadata, "source_updates": updates}
                    else:
                        stored.state, stored.error = "failed", safe_failure(exc)["message"]
                    refresh_for_record(session, stored)
                    bump_catalogue_revision(session)
            raise
        finally:
            if not prepared:
                staged.unlink(missing_ok=True)

    def _execute_metadata(self, item):
        if item.kind == "metadata_work":
            with self.database.read() as session:
                work = session.get(Work, item.target["work_id"])
                intent = session.get(ArchiveIntent, work.pixiv_illust_id) if work else None
                if work is None or intent is None or intent.mode == "suppressed":
                    return ItemResult("skipped", {"message": "作品已删除，不再刷新信息"})
                artist_id, remote_id = work.artist_id, work.pixiv_illust_id
            result = self._refresh_work(artist_id, remote_id, item.target["work_id"])
            return ItemResult("succeeded" if result else "skipped")
        artist_id = item.target["artist_id"]
        with self.database.read() as session:
            artist = session.get(Artist, artist_id)
            if artist is None:
                return ItemResult("skipped", {"message": "画师记录不存在"})
            remote_id = artist.pixiv_user_id
        if item.kind == "metadata_artist":
            if self.profiles is not None:
                self.profiles.refresh(artist_id)
            else:
                data = self.client.get_artist_detail(remote_id)
                with self.database.write() as session:
                    artist = session.get(Artist, artist_id)
                    artist.name, artist.account, artist.avatar_url = data["name"], data.get("account"), data.get("avatar_url")
        else:
            versions, account = self._bookmark_scope(artist_id)
            if account is None:
                return ItemResult("failed", {"message": "无法核实当前账号，已保留最近收藏缓存"})
            remaining, confirmed, unknown, superseded = set(versions), 0, 0, 0
            for data in self.client.get_all_artist_illusts(remote_id):
                remote_work_id = str(data["illust_id"])
                if remote_work_id not in remaining:
                    continue
                remaining.remove(remote_work_id)
                if versions[remote_work_id] is None:
                    superseded += 1
                    continue
                if type(data.get("is_bookmarked")) is not bool:
                    unknown += 1
                    continue
                with self.database.read() as session:
                    work_id = session.scalar(select(Work.id).where(Work.pixiv_illust_id == remote_work_id))
                if self._apply_bookmark(work_id, data, versions[remote_work_id], account):
                    confirmed += 1
                else:
                    superseded += 1
            unknown += len(remaining)
            detail = {"confirmed_works": confirmed, "unconfirmed_works": unknown,
                      "superseded_works": superseded}
            if unknown:
                return ItemResult("failed", {**detail, "message": f"已核实 {confirmed} 件；{unknown} 件未取得明确的主站状态，已保留缓存"})
            return ItemResult("succeeded" if confirmed else "skipped", detail)
        return ItemResult()
