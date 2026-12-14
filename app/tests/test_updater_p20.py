"""Synthetic unit & contract tests for the in-app updater (P-20)."""
from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.core.database import ArchiveDatabase
from src.routes.update_api import create_update_router
from src.version import __version__
from src.updater import (
    AppUpdater,
    cleanup_stale_updates,
    current_release_version,
    execute_apply_plan,
    extract_expected_sha256,
    parse_version,
    select_release_candidate,
)


def _sample_releases(sha_stable: str, sha_test: str) -> list[dict]:
    return [
        {
            "tag_name": "v0.2.3-test.9",
            "name": "PixivTracker v0.2.3-test.9",
            "draft": True,
            "prerelease": True,
            "html_url": "https://github.com/Scathiard/pixiv-tracking-tool/releases/tag/v0.2.3-test.9",
            "body": f"- **SHA-256**: `{sha_test}`",
            "assets": [{
                "name": "PixivTracker_v0.2.3-test.9.exe",
                "browser_download_url": "https://example.invalid/draft.exe",
                "size": 100,
                "digest": f"sha256:{sha_test}",
            }],
        },
        {
            "tag_name": "v0.2.4-test.2",
            "name": "PixivTracker v0.2.4-test.2",
            "draft": False,
            "prerelease": True,
            "html_url": "https://github.com/Scathiard/pixiv-tracking-tool/releases/tag/v0.2.4-test.2",
            "body": f"Pre-release\n\n- **SHA-256**: `{sha_test}`",
            "assets": [{
                "name": "PixivTracker_v0.2.4-test.2.exe",
                "browser_download_url": "https://example.invalid/test2.exe",
                "size": 12,
                "digest": f"sha256:{sha_test}",
            }],
        },
        {
            "tag_name": "v0.2.3",
            "name": "PixivTracker v0.2.3",
            "draft": False,
            "prerelease": False,
            "html_url": "https://github.com/Scathiard/pixiv-tracking-tool/releases/tag/v0.2.3",
            "body": f"Stable\n\n- **SHA-256**: `{sha_stable}`",
            "assets": [{
                "name": "PixivTracker_v0.2.3.exe",
                "browser_download_url": "https://example.invalid/v023.exe",
                "size": 11,
                "digest": f"sha256:{sha_stable}",
            }],
        },
    ]


class _FakeStreamResponse:
    def __init__(self, payload: bytes):
        self.payload = payload
        self.headers = {"content-length": str(len(payload))}

    def raise_for_status(self):
        return None

    def iter_content(self, chunk_size=65536):
        for offset in range(0, len(self.payload), chunk_size):
            yield self.payload[offset:offset + chunk_size]


def test_version_ordering_and_sha_extraction():
    versions = ["0.2.2", "v0.2.3-test.1", "v0.2.3-test.2", "v0.2.3-test.10", "v0.2.3", "0.2.4-test.1"]
    parsed = [parse_version(v) for v in versions]
    assert parsed == sorted(parsed)
    assert all(item is not None for item in parsed)

    base = __version__.split("-test.", 1)[0]
    assert current_release_version(Path(f"C:/Apps/PixivTracker_v{base}-test.2.exe")) == f"{base}-test.2"
    assert current_release_version(Path("C:/Apps/PixivTracker_v0.0.1-test.2.exe")) == __version__

    sha = "a" * 64
    upper_sha = "A" * 64
    assert extract_expected_sha256({"digest": f"sha256:{sha}"}) == sha
    assert extract_expected_sha256({"digest": f"SHA256:{upper_sha} "}) == sha
    assert extract_expected_sha256({"digest": f"sha512:{sha}"}) is None
    assert extract_expected_sha256({"digest": "sha256:not-a-hash"}) is None
    assert extract_expected_sha256({}) is None


def test_channel_selection_filters_prerelease_and_drafts():
    sha = "c" * 64
    releases = _sample_releases(sha, sha)

    stable_pick = select_release_candidate(releases, current_version="0.2.2", channel="stable")
    assert stable_pick is not None
    assert stable_pick["tag"] == "v0.2.3"
    assert stable_pick["has_update"] is True
    assert stable_pick["prerelease"] is False

    test_pick = select_release_candidate(releases, current_version="0.2.3", channel="test")
    assert test_pick is not None
    assert test_pick["tag"] == "v0.2.4-test.2"
    assert test_pick["has_update"] is True
    assert test_pick["prerelease"] is True

    test_from_prerelease = select_release_candidate(
        [{"tag_name": "v0.2.3", "draft": False, "prerelease": False, "body": "",
          "assets": [{"name": "PixivTracker_v0.2.3.exe", "browser_download_url": "https://example.invalid/a.exe", "size": 5, "digest": f"sha256:{sha}"}]}],
        current_version="0.2.3-test.2",
        channel="test",
    )
    assert test_from_prerelease is not None and test_from_prerelease["has_update"] is True


def test_app_updater_download_verify_mismatch_and_api(tmp_path):
    payload = b"synthetic-exe-payload-v023"
    good_sha = hashlib.sha256(payload).hexdigest()
    bad_sha = "d" * 64

    db = ArchiveDatabase.create(tmp_path / "archive.db")
    try:
        updater = AppUpdater(
            db,
            tmp_path / "data",
            port_getter=lambda: 1919,
            shutdown_callback=lambda: None,
            fetch_releases_fn=lambda: _sample_releases(good_sha, good_sha),
            download_stream_fn=lambda url, cancel: _FakeStreamResponse(payload),
            supported_fn=lambda: (True, ""),
            current_exe=tmp_path / "PixivTracker_v0.2.2.exe",
            current_version_fn=lambda: "0.2.2",
        )
        assert updater.load_config()["auto_check"] is False
        assert updater.load_config()["channel"] == "stable"

        app = FastAPI()
        app.include_router(create_update_router(lambda: updater))
        with TestClient(app) as client:
            initial = client.get("/api/update").json()
            assert initial["config"]["auto_check"] is False

            checked = client.post("/api/update/check").json()
            assert checked["state"] == "available"
            assert checked["release"]["version"] == "0.2.3"

            dl = client.post("/api/update/download").json()
            assert dl["state"] in ("downloading", "verifying", "ready")

            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                snap = client.get("/api/update").json()
                if snap["state"] == "ready":
                    break
                time.sleep(0.05)
            assert snap["state"] == "ready"
            assert (tmp_path / "data" / "updates" / "v0.2.3" / "PixivTracker_v0.2.3.exe").read_bytes() == payload

            # Switch channel to test and simulate corrupt checksum
            updater.fetch_releases_fn = lambda: _sample_releases(bad_sha, bad_sha)
            client.patch("/api/update/config", json={"channel": "test", "auto_check": True, "check_interval_hours": 12})
            rechecked = client.post("/api/update/check").json()
            assert rechecked["release"]["version"] == "0.2.4-test.2"
            client.post("/api/update/download")

            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                snap = client.get("/api/update").json()
                if snap["state"] == "error":
                    break
                time.sleep(0.05)
            assert snap["state"] == "error"
            assert "SHA-256" in snap["error"]
            assert not (tmp_path / "data" / "updates" / "v0.2.4-test.2" / "PixivTracker_v0.2.4-test.2.exe.part").exists()
    finally:
        db.close()


def test_execute_apply_plan_success_recycles_old_and_rollback_preserves_old(tmp_path):
    install_dir = tmp_path / "install"
    install_dir.mkdir()
    old_exe = install_dir / "PixivTracker_v0.2.2.exe"
    old_exe.write_bytes(b"old-exe")
    staged_dir = tmp_path / "data" / "updates" / "v0.2.3"
    staged_dir.mkdir(parents=True)
    staged_exe = staged_dir / "PixivTracker_v0.2.3.exe"
    new_bytes = b"new-exe-v023"
    staged_exe.write_bytes(new_bytes)
    new_sha = hashlib.sha256(new_bytes).hexdigest()

    result_path = tmp_path / "data" / "updates" / "last-result.json"
    plan_path = tmp_path / "data" / "updates" / "apply-plan.json"
    plan_path.write_text("{}", encoding="utf-8")

    recycled: list[Path] = []
    launched: list[Path] = []

    class _DummyProc:
        def poll(self):
            return None

        def terminate(self):
            pass

        def wait(self, timeout=None):
            pass

    plan = {
        "old_pid": 999999,
        "old_exe": str(old_exe),
        "target_exe": str(install_dir / "PixivTracker_v0.2.3.exe"),
        "staged_exe": str(staged_exe),
        "expected_sha256": new_sha,
        "from_version": "0.2.2",
        "to_version": "0.2.3",
        "release_url": "https://example.invalid/v0.2.3",
        "port": 1919,
        "result_path": str(result_path),
        "plan_path": str(plan_path),
        "exit_timeout_seconds": 1.0,
        "health_timeout_seconds": 1.0,
    }

    rc = execute_apply_plan(
        plan,
        wait_pid_fn=lambda pid, timeout: True,
        launch_fn=lambda path: (launched.append(path), _DummyProc())[1],
        health_probe_fn=lambda port, timeout, proc=None: (True, ""),
        recycle_fn=lambda path: (recycled.append(path), path.unlink())[0] or True,
    )
    assert rc == 0
    assert (install_dir / "PixivTracker_v0.2.3.exe").read_bytes() == new_bytes
    assert recycled == [old_exe]
    assert launched == [install_dir / "PixivTracker_v0.2.3.exe"]
    assert json.loads(result_path.read_text(encoding="utf-8"))["status"] == "succeeded"

    cleanup_stale_updates(tmp_path / "data")
    assert result_path.exists()
    assert not staged_dir.exists()

    # Rollback scenario: failed health check restores & relaunches old_exe without recycling it
    old_exe.write_bytes(b"old-exe")
    (install_dir / "PixivTracker_v0.2.3.exe").unlink()
    staged_dir.mkdir(parents=True)
    staged_exe.write_bytes(new_bytes)
    recycled.clear()
    launched.clear()

    rc_fail = execute_apply_plan(
        plan,
        wait_pid_fn=lambda pid, timeout: True,
        launch_fn=lambda path: (launched.append(path), _DummyProc())[1],
        health_probe_fn=lambda port, timeout, proc=None: (False, "simulated crash"),
        recycle_fn=lambda path: recycled.append(path) or True,
    )
    assert rc_fail == 1
    assert old_exe.exists()
    assert not (install_dir / "PixivTracker_v0.2.3.exe").exists()
    assert recycled == []
    assert launched == [install_dir / "PixivTracker_v0.2.3.exe", old_exe]
    res = json.loads(result_path.read_text(encoding="utf-8"))
    assert res["status"] == "rolled_back"
    assert "simulated crash" in res["error"]
