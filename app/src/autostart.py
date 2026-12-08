"""Current-user Windows startup entry for the packaged application only."""
import os
import sys
from pathlib import Path

try:
    import winreg
except ImportError:
    winreg = None

_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_VALUE_NAME = "PixivTracker"


def is_supported():
    return (sys.platform == "win32" and bool(getattr(sys, "frozen", False))
            and "--offline" not in sys.argv and "--smoke-test" not in sys.argv)


def _configured_path():
    if winreg is None:
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_READ) as key:
            value, _ = winreg.QueryValueEx(key, _VALUE_NAME)
    except FileNotFoundError:
        return None
    return Path(value.strip().strip('"')).resolve() if isinstance(value, str) and value.strip() else None


def _same_path(left: Path, right: Path) -> bool:
    return os.path.normcase(str(left.resolve())) == os.path.normcase(str(right.resolve()))


def _is_same_install_pixiv_exe(configured: Path, current: Path) -> bool:
    return (
        configured.suffix.lower() == ".exe"
        and current.suffix.lower() == ".exe"
        and configured.name.lower().startswith("pixivtracker")
        and current.name.lower().startswith("pixivtracker")
        and os.path.normcase(str(configured.parent.resolve())) == os.path.normcase(str(current.parent.resolve()))
        and not _same_path(configured, current)
    )


def is_enabled():
    configured = _configured_path()
    return configured is not None and _same_path(configured, Path(sys.executable))


def set_enabled(enabled: bool):
    # An offline or source instance must never change the installed startup entry.
    if not is_supported():
        raise ValueError("仅正式打包 EXE 实例支持设置开机自启动")
    if enabled:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, _VALUE_NAME, 0, winreg.REG_SZ, f'"{Path(sys.executable).resolve()}"')
    else:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, _VALUE_NAME)
        except FileNotFoundError:
            pass


def status():
    supported = is_supported()
    reason = "" if supported else "仅正式打包 EXE 实例支持设置开机自启动"
    try:
        configured = _configured_path() if supported else None
        enabled = configured is not None and _same_path(configured, Path(sys.executable))
        if supported and configured is not None and not enabled:
            reason = f"当前自启动指向其他路径（{configured}），开启后将更新为本程序"
    except OSError as exc:
        enabled = False
        reason = f"无法读取开机自启动设置：{exc}"
    return {"supported": supported, "enabled": enabled,
            "executable": str(Path(sys.executable).resolve()), "reason": reason}


def reconcile_on_startup():
    """Keep an existing same-directory startup entry pointed at this upgraded EXE."""
    if not is_supported():
        return {"action": "unsupported"}
    current = Path(sys.executable).resolve()
    try:
        configured = _configured_path()
    except OSError as exc:
        return {"action": "error", "reason": str(exc)}
    if configured is None:
        return {"action": "disabled"}
    if _same_path(configured, current):
        return {"action": "unchanged", "executable": str(current)}
    if _is_same_install_pixiv_exe(configured, current):
        try:
            set_enabled(True)
        except OSError as exc:
            return {"action": "error", "reason": str(exc)}
        return {"action": "updated", "previous": str(configured), "executable": str(current)}
    return {"action": "other_directory", "configured": str(configured)}
