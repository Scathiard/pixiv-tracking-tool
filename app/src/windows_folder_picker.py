"""System folder picker for the Windows computer hosting the application."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from pathlib import Path
import sys


def choose_directory(initial_dir: Path) -> str | None:
    if sys.platform != "win32":
        return None
    try:
        return _browse_windows(initial_dir)
    except (AttributeError, OSError):
        return None


def _browse_windows(initial_dir: Path) -> str | None:
    user = ctypes.WinDLL("user32")
    user.GetForegroundWindow.argtypes = []
    user.GetForegroundWindow.restype = wintypes.HWND
    if not user.GetForegroundWindow():
        return None

    shell = ctypes.WinDLL("shell32")
    com = ctypes.WinDLL("ole32")
    callback_type = ctypes.WINFUNCTYPE(
        ctypes.c_int, wintypes.HWND, wintypes.UINT, wintypes.LPARAM, wintypes.LPARAM
    )

    class BrowseInfo(ctypes.Structure):
        _fields_ = [
            ("owner", wintypes.HWND), ("root", ctypes.c_void_p), ("display_name", wintypes.LPWSTR),
            ("title", wintypes.LPCWSTR), ("flags", wintypes.UINT), ("callback", callback_type),
            ("data", wintypes.LPARAM), ("image_index", ctypes.c_int),
        ]

    user.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user.SendMessageW.restype = wintypes.LPARAM
    user.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                 ctypes.c_int, ctypes.c_int, wintypes.UINT]
    user.SetWindowPos.restype = wintypes.BOOL
    shell.SHBrowseForFolderW.argtypes = [ctypes.POINTER(BrowseInfo)]
    shell.SHBrowseForFolderW.restype = ctypes.c_void_p
    shell.SHGetPathFromIDListEx.argtypes = [ctypes.c_void_p, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
    shell.SHGetPathFromIDListEx.restype = wintypes.BOOL
    com.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    com.CoInitializeEx.restype = ctypes.c_long
    com.CoUninitialize.argtypes = []
    com.CoUninitialize.restype = None
    com.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    com.CoTaskMemFree.restype = None

    @callback_type
    def initialize(dialog, message, _parameter, data):
        if message == 1:  # BFFM_INITIALIZED
            user.SendMessageW(dialog, 0x467, 1, data)  # BFFM_SETSELECTIONW
            user.SetWindowPos(dialog, wintypes.HWND(-1), 0, 0, 0, 0, 0x3)  # TOPMOST, keep position and size
        return 0

    start = ctypes.create_unicode_buffer(str(initial_dir))
    display_name = ctypes.create_unicode_buffer(260)
    # Ownerless so that a request from the browser never makes another process modal.
    info = BrowseInfo(None, None, ctypes.cast(display_name, wintypes.LPWSTR), "选择数据存储目录",
                      0x41, initialize, ctypes.addressof(start), 0)  # filesystem folders, resizable dialog
    if com.CoInitializeEx(None, 2) < 0:  # COINIT_APARTMENTTHREADED
        return None
    try:
        item = shell.SHBrowseForFolderW(ctypes.byref(info))
        if not item:
            return None
        try:
            path = ctypes.create_unicode_buffer(32768)
            if shell.SHGetPathFromIDListEx(item, path, len(path), 0):
                return path.value or None
            return None
        finally:
            com.CoTaskMemFree(item)
    finally:
        com.CoUninitialize()
