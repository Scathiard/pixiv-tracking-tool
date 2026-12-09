"""In-app update checking, channel selection, SHA-256 verification, and safe Windows EXE replacement."""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from .core.models import ApplicationState, utcnow
from .version import __version__

GITHUB_REPO = "Scathiard/pixiv-tracking-tool"
RELEASES_API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases?per_page=25"
APP_UPDATE_CFG_KEY = "cfg:app_update_v1"

ALLOWED_CHANNELS = ("stable", "test")
DEFAULT_CONFIG = {
    "auto_check": False,
    "check_interval_hours": 24,
    "channel": "stable",
    "last_checked_at": None,
}

_VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-test\.(\d+))?$", re.IGNORECASE)
_EXE_TEST_RE = re.compile(r"^PixivTracker_v(\d+\.\d+\.\d+)-test\.(\d+)$", re.IGNORECASE)
_ASSET_NAME_RE = re.compile(r"^PixivTracker_v.+\.exe$", re.IGNORECASE)
_DIGEST_RE = re.compile(r"^sha256:([0-9a-fA-F]{64})$", re.IGNORECASE)
_BODY_SHA_RE = re.compile(r"SHA-?256[^\r\n0-9a-fA-F]{0,24}([0-9a-fA-F]{64})", re.IGNORECASE)


def parse_version(raw: str | None) -> tuple[int, int, int, int, int] | None:
    """Parse `vX.Y.Z` or `vX.Y.Z-test.N` into a comparable tuple."""
    if not isinstance(raw, str):
        return None
    match = _VERSION_RE.match(raw.strip())
    if not match:
        return None
    major, minor, patch = int(match.group(1)), int(match.group(2)), int(match.group(3))
    test_num = match.group(4)
    if test_num is None:
        return (major, minor, patch, 1, 0)
    return (major, minor, patch, 0, int(test_num))


def current_release_version(executable: Path | None = None) -> str:
    """Resolve current version, preserving `-test.N` when running a named test EXE."""
    exe = executable or (Path(sys.executable) if getattr(sys, "frozen", False) else None)
    base = __version__.split("-test.", 1)[0]
    if exe is not None:
        match = _EXE_TEST_RE.match(exe.stem)
        if match and match.group(1) == base:
            return f"{base}-test.{int(match.group(2))}"
    return __version__


def extract_expected_sha256(asset: dict, body: str | None) -> str | None:
    """Read SHA-256 from GitHub asset digest and/or release body, rejecting mismatches."""
    digest_val = asset.get("digest")
    digest_sha = None
    if isinstance(digest_val, str):
        match = _DIGEST_RE.match(digest_val.strip())
        if match:
            digest_sha = match.group(1).lower()

    body_sha = None
    if isinstance(body, str):
        match = _BODY_SHA_RE.search(body)
        if match:
            body_sha = match.group(1).lower()

    if digest_sha and body_sha and digest_sha != body_sha:
        return None
    return digest_sha or body_sha


def _matching_exe_asset(release: dict) -> dict | None:
    for asset in release.get("assets") or ():
        name = asset.get("name") or ""
        url = asset.get("browser_download_url") or ""
        if _ASSET_NAME_RE.match(name) and url.startswith("https://"):
            return asset
    return None


def select_release_candidate(releases: list[dict], *, current_version: str, channel: str) -> dict | None:
    """Select the highest release matching `channel` and compare it against `current_version`."""
    if channel not in ALLOWED_CHANNELS:
        raise ValueError("更新通道仅支持 stable 或 test")
    current_tuple = parse_version(current_version)
    if current_tuple is None:
        raise ValueError(f"当前版本号格式无效: {current_version}")

    best_tuple = None
    best_payload = None
    for release in releases or ():
        if not isinstance(release, dict) or release.get("draft"):
            continue
        tag = str(release.get("tag_name") or "").strip()
        ver_tuple = parse_version(tag)
        if ver_tuple is None:
            continue
        is_prerelease = bool(release.get("prerelease")) or ver_tuple[3] == 0
        if channel == "stable" and is_prerelease:
            continue
        asset = _matching_exe_asset(release)
        if asset is None:
            continue
        if best_tuple is None or ver_tuple > best_tuple:
            best_tuple = ver_tuple
            sha256 = extract_expected_sha256(asset, release.get("body"))
            best_payload = {
                "tag": tag,
                "version": tag.lstrip("vV"),
                "prerelease": is_prerelease,
                "title": release.get("name") or tag,
                "body": release.get("body") or "",
                "html_url": release.get("html_url") or f"https://github.com/{GITHUB_REPO}/releases",
                "published_at": release.get("published_at"),
                "asset_name": asset.get("name"),
                "asset_url": asset.get("browser_download_url"),
                "asset_size": int(asset.get("size") or 0),
                "sha256": sha256,
                "has_update": ver_tuple > current_tuple,
            }
    return best_payload


def is_self_update_supported(argv: list[str] | None = None) -> tuple[bool, str]:
    args = sys.argv if argv is None else argv
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return False, "仅正式打包的 Windows 单文件 EXE 支持应用内自动替换"
    if "--offline" in args or "--smoke-test" in args:
        return False, "当前处于离线或校验模式，不支持应用内自动替换"
    return True, ""


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().lower()


def _same_path(left: Path, right: Path) -> bool:
    return os.path.normcase(str(left.resolve())) == os.path.normcase(str(right.resolve()))


def move_to_recycle_bin(path: Path) -> bool:
    """Send `path` to the Windows Recycle Bin; falls back to False if unavailable."""
    target = Path(path).resolve()
    if not target.exists():
        return True
    if sys.platform != "win32":
        return False
    from ctypes import wintypes

    class _SHFILEOPSTRUCTW(ctypes.Structure):
        if ctypes.sizeof(ctypes.c_void_p) == 4:
            _pack_ = 1
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", ctypes.c_ushort),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    FO_DELETE = 3
    FOF_SILENT = 0x0004
    FOF_NOCONFIRMATION = 0x0010
    FOF_ALLOWUNDO = 0x0040
    FOF_NOERRORUI = 0x0400

    op = _SHFILEOPSTRUCTW(
        hwnd=None,
        wFunc=FO_DELETE,
        pFrom=f"{target}\0\0",
        pTo=None,
        fFlags=FOF_SILENT | FOF_NOCONFIRMATION | FOF_ALLOWUNDO | FOF_NOERRORUI,
        fAnyOperationsAborted=False,
        hNameMappings=None,
        lpszProgressTitle=None,
    )
    rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    return rc == 0 and not op.fAnyOperationsAborted and not target.exists()


def _wait_pid_exit(pid: int, timeout: float) -> bool:
    if pid <= 0:
        return True
    if sys.platform == "win32":
        SYNCHRONIZE = 0x00100000
        WAIT_OBJECT_0 = 0
        WAIT_TIMEOUT = 0x00000102
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(SYNCHRONIZE, False, int(pid))
        if not handle:
            return True
        try:
            deadline = time.monotonic() + timeout
            while True:
                remaining_ms = max(1, int((deadline - time.monotonic()) * 1000))
                res = kernel32.WaitForSingleObject(handle, min(500, remaining_ms))
                if res == WAIT_OBJECT_0:
                    return True
                if res != WAIT_TIMEOUT or time.monotonic() >= deadline:
                    return False
        finally:
            kernel32.CloseHandle(handle)

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except OSError:
            return True
        time.sleep(0.1)
    return False


def _default_health_probe(port: int, timeout: float, proc=None) -> tuple[bool, str]:
    url = f"http://127.0.0.1:{int(port)}/api/settings"
    deadline = time.monotonic() + timeout
    last_error = "新版本服务未在预期时间内就绪"
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            return False, f"新版本启动后提前退出（退出码 {proc.returncode}）"
        try:
            resp = requests.get(url, timeout=1.5)
            if resp.status_code == 200:
                return True, ""
            last_error = f"健康检查返回异常状态码 HTTP {resp.status_code}"
        except requests.RequestException as exc:
            last_error = f"未能连接新版本服务：{exc}"
        time.sleep(0.35)
    return False, last_error


def _launch_detached(exe_path: Path):
    kwargs: dict = {"cwd": str(exe_path.parent), "close_fds": True}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    return subprocess.Popen([str(exe_path)], **kwargs)


def _write_json_atomic(path: Path, payload: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def cleanup_stale_updates(data_dir: Path):
    """Remove leftover staged update downloads and apply plans while preserving last-result."""
    updates_root = Path(data_dir) / "updates"
    if not updates_root.is_dir():
        return
    for entry in updates_root.iterdir():
        if entry.name == "last-result.json":
            continue
        try:
            if entry.is_dir():
                shutil.rmtree(entry, ignore_errors=True)
            else:
                entry.unlink(missing_ok=True)
        except OSError:
            pass


def execute_apply_plan(
    plan: dict,
    *,
    wait_pid_fn=_wait_pid_exit,
    health_probe_fn=_default_health_probe,
    launch_fn=_launch_detached,
    recycle_fn=move_to_recycle_bin,
) -> int:
    """Wait for old instance shutdown, atomically install verified EXE, verify health or rollback."""
    staged_exe = Path(plan["staged_exe"]).resolve()
    old_exe = Path(plan["old_exe"]).resolve()
    target_exe = Path(plan["target_exe"]).resolve()
    expected_sha = str(plan["expected_sha256"]).lower()
    result_path = Path(plan["result_path"]).resolve()
    plan_path = Path(plan["plan_path"]).resolve() if plan.get("plan_path") else None
    port = int(plan["port"])
    from_version = str(plan.get("from_version") or "")
    to_version = str(plan.get("to_version") or "")
    release_url = str(plan.get("release_url") or f"https://github.com/{GITHUB_REPO}/releases")
    old_pid = int(plan.get("old_pid") or 0)
    exit_timeout = float(plan.get("exit_timeout_seconds") or 25.0)
    health_timeout = float(plan.get("health_timeout_seconds") or 25.0)

    def finish(payload: dict, code: int) -> int:
        _write_json_atomic(result_path, payload)
        if plan_path is not None:
            try:
                plan_path.unlink(missing_ok=True)
            except OSError:
                pass
        return code

    if not staged_exe.is_file() or file_sha256(staged_exe) != expected_sha:
        return finish({
            "status": "rolled_back",
            "from_version": from_version,
            "failed_version": to_version,
            "error": "更新包 SHA-256 校验未通过，已中止替换",
            "release_url": release_url,
            "updated_at": utcnow().isoformat(),
        }, 1)

    if not wait_pid_fn(old_pid, exit_timeout):
        return finish({
            "status": "failed",
            "from_version": from_version,
            "failed_version": to_version,
            "error": "等待旧版本安全退出超时，原程序保持不变",
            "release_url": release_url,
            "updated_at": utcnow().isoformat(),
        }, 1)

    same_target = _same_path(old_exe, target_exe)
    backup_path = old_exe.with_name(f"{old_exe.name}.bak") if same_target else old_exe
    updating_path = target_exe.with_name(f"{target_exe.name}.updating")
    new_proc = None

    try:
        target_exe.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(staged_exe, updating_path)
        if file_sha256(updating_path) != expected_sha:
            raise OSError("写入目标目录后的文件校验和不一致")

        if same_target and old_exe.exists():
            # Keep a recoverable backup before replacing an identical filename.
            for attempt in range(10):
                try:
                    os.replace(old_exe, backup_path)
                    break
                except PermissionError:
                    if attempt == 9:
                        raise
                    time.sleep(0.2)

        os.replace(updating_path, target_exe)
        new_proc = launch_fn(target_exe)
        ok, reason = health_probe_fn(port, health_timeout, new_proc)
        if not ok:
            raise RuntimeError(reason or "新版本未通过启动健康检查")
    except Exception as exc:
        if new_proc is not None and new_proc.poll() is None:
            try:
                new_proc.terminate()
                new_proc.wait(timeout=5)
            except Exception:
                pass
        for candidate in (updating_path,):
            try:
                candidate.unlink(missing_ok=True)
            except OSError:
                pass
        if same_target:
            try:
                if backup_path.exists():
                    os.replace(backup_path, old_exe)
            except OSError:
                pass
        elif target_exe.exists():
            try:
                target_exe.unlink(missing_ok=True)
            except OSError:
                pass
        if old_exe.exists():
            try:
                launch_fn(old_exe)
            except Exception:
                pass
        return finish({
            "status": "rolled_back",
            "from_version": from_version,
            "failed_version": to_version,
            "error": str(exc),
            "release_url": release_url,
            "updated_at": utcnow().isoformat(),
        }, 1)

    recycled = False
    recycle_note = ""
    try:
        if backup_path.exists():
            recycled = bool(recycle_fn(backup_path))
            if not recycled:
                recycle_note = f"未能自动移入回收站，旧版本保留在 {backup_path.name}"
        else:
            recycled = True
    except Exception:
        recycle_note = f"移入回收站时发生异常，旧版本保留在 {backup_path.name}"

    return finish({
        "status": "succeeded",
        "from_version": from_version,
        "to_version": to_version,
        "old_recycled": recycled,
        "note": recycle_note,
        "updated_at": utcnow().isoformat(),
    }, 0)


def run_apply_update(argv: list[str]) -> int:
    manifest = None
    for index, arg in enumerate(argv):
        if arg == "--manifest" and index + 1 < len(argv):
            manifest = Path(argv[index + 1])
            break
    if manifest is None or not manifest.is_file():
        return 2
    plan = _read_json(manifest)
    if plan is None:
        return 2
    return execute_apply_plan(plan)


def _fetch_releases_github() -> list[dict]:
    resp = requests.get(
        RELEASES_API_URL,
        timeout=15,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"PixivTracker/{__version__}",
        },
    )
    resp.raise_for_status()
    data = resp.json()
    if not isinstance(data, list):
        raise ValueError("GitHub Releases 响应格式异常")
    return data


def _download_stream_requests(url: str, cancel_event: threading.Event):
    return requests.get(
        url,
        stream=True,
        timeout=(15, 30),
        headers={"User-Agent": f"PixivTracker/{__version__}"},
    )


class AppUpdater:
    """In-app update coordinator: config, checks, SHA-256 verified downloads, and safe handoff."""

    def __init__(
        self,
        database,
        data_dir: Path,
        *,
        port_getter,
        shutdown_callback,
        fetch_releases_fn=_fetch_releases_github,
        download_stream_fn=_download_stream_requests,
        supported_fn=is_self_update_supported,
        launch_helper_fn=None,
        current_exe: Path | None = None,
        current_version_fn=None,
    ):
        self.database = database
        self.data_dir = Path(data_dir)
        self.updates_dir = self.data_dir / "updates"
        self.result_path = self.updates_dir / "last-result.json"
        self.port_getter = port_getter
        self.shutdown_callback = shutdown_callback
        self.fetch_releases_fn = fetch_releases_fn
        self.download_stream_fn = download_stream_fn
        self.supported_fn = supported_fn
        self.launch_helper_fn = launch_helper_fn
        self.current_exe = current_exe
        self.current_version_fn = current_version_fn

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._download_cancel = threading.Event()
        self._state = "idle"
        self._error = ""
        self._release: dict | None = None
        self._staged_path: Path | None = None
        self._downloaded_bytes = 0
        self._total_bytes = 0
        self._download_thread: threading.Thread | None = None
        self._auto_thread: threading.Thread | None = None

    def _current_executable(self) -> Path:
        if self.current_exe is not None:
            return Path(self.current_exe).resolve()
        return Path(sys.executable).resolve()

    def _current_version(self) -> str:
        if self.current_version_fn is not None:
            return str(self.current_version_fn())
        return current_release_version(
            self._current_executable() if self.current_exe or getattr(sys, "frozen", False) else None
        )

    def load_config(self) -> dict:
        with self.database.read() as session:
            record = session.get(ApplicationState, APP_UPDATE_CFG_KEY)
            stored = record.value if record and isinstance(record.value, dict) else {}
        channel = stored.get("channel") if stored.get("channel") in ALLOWED_CHANNELS else DEFAULT_CONFIG["channel"]
        hours = stored.get("check_interval_hours")
        if type(hours) is not int or not 1 <= hours <= 720:
            hours = DEFAULT_CONFIG["check_interval_hours"]
        last_checked = stored.get("last_checked_at")
        if not isinstance(last_checked, str):
            last_checked = None
        return {
            "auto_check": bool(stored.get("auto_check", DEFAULT_CONFIG["auto_check"])),
            "check_interval_hours": hours,
            "channel": channel,
            "last_checked_at": last_checked,
        }

    def save_config(
        self,
        *,
        auto_check: bool | None = None,
        check_interval_hours: int | None = None,
        channel: str | None = None,
        last_checked_at: str | None = None,
    ) -> dict:
        with self._lock:
            current = self.load_config()
            if auto_check is not None:
                current["auto_check"] = bool(auto_check)
            if check_interval_hours is not None:
                if type(check_interval_hours) is not int or not 1 <= check_interval_hours <= 720:
                    raise ValueError("自动检查周期须在 1 到 720 小时之间")
                current["check_interval_hours"] = check_interval_hours
            if channel is not None:
                if channel not in ALLOWED_CHANNELS:
                    raise ValueError("更新通道仅支持 stable 或 test")
                if channel != current["channel"] and self._state not in ("downloading", "verifying", "applying"):
                    self._release = None
                    self._staged_path = None
                    self._downloaded_bytes = 0
                    self._total_bytes = 0
                    self._state = "idle"
                    self._error = ""
                current["channel"] = channel
            if last_checked_at is not None:
                current["last_checked_at"] = last_checked_at

            with self.database.write() as session:
                record = session.get(ApplicationState, APP_UPDATE_CFG_KEY)
                if record is None:
                    record = ApplicationState(key=APP_UPDATE_CFG_KEY)
                    session.add(record)
                record.value = dict(current)
            return current

    def snapshot(self) -> dict:
        supported, unsupported_reason = self.supported_fn()
        config = self.load_config()
        last_result = _read_json(self.result_path)
        current_ver = self._current_version()
        with self._lock:
            return {
                "current_version": current_ver,
                "supported": supported,
                "unsupported_reason": unsupported_reason,
                "config": config,
                "state": self._state,
                "error": self._error,
                "release": dict(self._release) if self._release else None,
                "progress": {
                    "downloaded_bytes": self._downloaded_bytes,
                    "total_bytes": self._total_bytes,
                },
                "last_result": last_result,
                "manual_releases_url": f"https://github.com/{GITHUB_REPO}/releases",
            }

    def check_now(self) -> dict:
        with self._lock:
            if self._state in ("downloading", "verifying", "applying"):
                return self.snapshot()
            config = self.load_config()
            self._state = "checking"
            self._error = ""

        current_ver = self._current_version()
        try:
            releases = self.fetch_releases_fn()
            candidate = select_release_candidate(
                releases,
                current_version=current_ver,
                channel=config["channel"],
            )
            checked_at = utcnow().isoformat()
            self.save_config(last_checked_at=checked_at)
            with self._lock:
                self._release = candidate
                self._staged_path = None
                self._downloaded_bytes = 0
                self._total_bytes = int(candidate["asset_size"]) if candidate else 0
                if candidate and candidate["has_update"]:
                    self._state = "available"
                else:
                    self._state = "up_to_date"
                self._error = ""
        except Exception as exc:
            with self._lock:
                self._state = "error"
                self._error = f"检查更新失败：{exc}"
        return self.snapshot()

    def start_download(self) -> dict:
        with self._lock:
            if self._state in ("downloading", "verifying", "applying"):
                return self.snapshot()
            release = self._release
            if not release or not release.get("has_update"):
                raise ValueError("当前没有可下载的新版本")
            expected_sha = release.get("sha256")
            if not expected_sha:
                raise ValueError("该版本缺少官方 SHA-256 校验值，请点击链接手动下载")
            self._download_cancel = threading.Event()
            cancel_event = self._download_cancel
            self._state = "downloading"
            self._error = ""
            self._downloaded_bytes = 0
            self._total_bytes = int(release.get("asset_size") or 0)
            self._staged_path = None

            thread = threading.Thread(
                target=self._run_download,
                args=(dict(release), cancel_event),
                name="app-update-download",
                daemon=True,
            )
            self._download_thread = thread
            thread.start()
        return self.snapshot()

    def _run_download(self, release: dict, cancel_event: threading.Event):
        tag_dir = self.updates_dir / str(release["tag"])
        final_path = tag_dir / str(release["asset_name"])
        part_path = tag_dir / f"{release['asset_name']}.part"
        try:
            tag_dir.mkdir(parents=True, exist_ok=True)
            response = self.download_stream_fn(str(release["asset_url"]), cancel_event)
            response.raise_for_status()
            header_total = response.headers.get("content-length") if hasattr(response, "headers") else None
            total = int(header_total) if header_total and str(header_total).isdigit() else int(release.get("asset_size") or 0)
            with self._lock:
                self._total_bytes = total

            hasher = hashlib.sha256()
            downloaded = 0
            with part_path.open("wb") as handle:
                for chunk in response.iter_content(chunk_size=128 * 1024):
                    if cancel_event.is_set() or self._stop_event.is_set():
                        raise RuntimeError("cancelled")
                    if not chunk:
                        continue
                    handle.write(chunk)
                    hasher.update(chunk)
                    downloaded += len(chunk)
                    with self._lock:
                        self._downloaded_bytes = downloaded

            if cancel_event.is_set() or self._stop_event.is_set():
                raise RuntimeError("cancelled")

            with self._lock:
                self._state = "verifying"

            actual_sha = hasher.hexdigest().lower()
            if actual_sha != str(release["sha256"]).lower():
                part_path.unlink(missing_ok=True)
                with self._lock:
                    self._state = "error"
                    self._error = "下载完成但 SHA-256 校验不匹配，已自动丢弃文件"
                    self._staged_path = None
                return

            os.replace(part_path, final_path)
            with self._lock:
                self._staged_path = final_path
                self._state = "ready"
                self._error = ""
        except Exception as exc:
            try:
                part_path.unlink(missing_ok=True)
            except OSError:
                pass
            with self._lock:
                if str(exc) == "cancelled" or cancel_event.is_set():
                    self._state = "available"
                    self._error = ""
                    self._downloaded_bytes = 0
                else:
                    self._state = "error"
                    self._error = f"下载更新失败：{exc}"

    def cancel_download(self) -> dict:
        with self._lock:
            if self._state in ("downloading", "verifying"):
                self._download_cancel.set()
        return self.snapshot()

    def apply_now(self) -> dict:
        supported, unsupported_reason = self.supported_fn()
        if not supported:
            raise ValueError(unsupported_reason)
        with self._lock:
            if self._state != "ready" or self._staged_path is None or not self._staged_path.is_file():
                raise ValueError("尚未就绪已校验的新版本安装包")
            if self._release is None or not self._release.get("sha256"):
                raise ValueError("缺少更新校验信息")
            old_exe = self._current_executable()
            target_exe = old_exe.parent / str(self._release["asset_name"])
            current_ver = self._current_version()
            plan_path = self.updates_dir / "apply-plan.json"
            plan = {
                "old_pid": os.getpid(),
                "old_exe": str(old_exe),
                "target_exe": str(target_exe),
                "staged_exe": str(self._staged_path),
                "expected_sha256": str(self._release["sha256"]).lower(),
                "from_version": current_ver,
                "to_version": str(self._release["version"]),
                "release_url": str(self._release["html_url"]),
                "port": int(self.port_getter()),
                "result_path": str(self.result_path),
                "plan_path": str(plan_path),
            }
            _write_json_atomic(plan_path, plan)

            if self.launch_helper_fn is not None:
                self.launch_helper_fn(self._staged_path, plan_path)
            else:
                kwargs: dict = {"cwd": str(self.data_dir), "close_fds": True}
                if sys.platform == "win32":
                    kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
                subprocess.Popen([str(self._staged_path), "--apply-update", "--manifest", str(plan_path)], **kwargs)

            self._state = "applying"
            self._error = ""

        # Delay shutdown slightly so the HTTP response flushes before sockets close.
        timer = threading.Timer(0.18, self.shutdown_callback)
        timer.daemon = True
        timer.start()
        return self.snapshot()

    def dismiss_last_result(self) -> dict:
        try:
            self.result_path.unlink(missing_ok=True)
        except OSError:
            pass
        return self.snapshot()

    def _auto_loop(self):
        while not self._stop_event.wait(60):
            try:
                config = self.load_config()
                if not config["auto_check"]:
                    continue
                with self._lock:
                    if self._state in ("checking", "downloading", "verifying", "ready", "applying"):
                        continue
                due = True
                if config["last_checked_at"]:
                    try:
                        last_dt = datetime.fromisoformat(config["last_checked_at"])
                        if last_dt.tzinfo is None:
                            last_dt = last_dt.replace(tzinfo=timezone.utc)
                        due = datetime.now(timezone.utc) - last_dt >= timedelta(hours=config["check_interval_hours"])
                    except ValueError:
                        due = True
                if due:
                    self.check_now()
            except Exception:
                pass

    def start_auto_check(self):
        with self._lock:
            if self._auto_thread is not None and self._auto_thread.is_alive():
                return
            self._stop_event.clear()
            self._auto_thread = threading.Thread(target=self._auto_loop, name="app-update-auto", daemon=True)
            self._auto_thread.start()

    def stop(self):
        self._stop_event.set()
        self._download_cancel.set()
