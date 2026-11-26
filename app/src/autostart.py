"""Current-user Windows startup entry for the packaged application only."""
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


def is_enabled():
    configured = _configured_path()
    return configured is not None and configured == Path(sys.executable).resolve()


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
        enabled = configured is not None and configured == Path(sys.executable).resolve()
        if supported and configured is not None and not enabled:
            reason = f"当前自启动指向其他路径（{configured}），开启后将更新为本程序"
    except OSError as exc:
        enabled = False
        reason = f"无法读取开机自启动设置：{exc}"
    return {"supported": supported, "enabled": enabled,
            "executable": str(Path(sys.executable).resolve()), "reason": reason}
