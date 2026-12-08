from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from src import windows_folder_picker as picker
from src.routes import archive_pages


@pytest.mark.parametrize("foreground,item,has_path,expected", [
    (0, 100, True, None),
    (10, 0, False, None),
    (10, 100, False, None),
    (10, 100, True, r"D:\资料\图库"),
])
def test_native_folder_picker_selection_cancellation_and_cleanup(monkeypatch, foreground, item, has_path, expected):
    events = []
    start = Path(r"D:\本地图库")

    def browse(info):
        record = info._obj
        assert record.flags & 1
        assert picker.ctypes.wstring_at(record.data) == str(start)
        return item

    def convert(_item, target, size, _options):
        assert size == len(target)
        target.value = r"D:\资料\图库"
        return has_path

    dlls = {
        "user32": SimpleNamespace(GetForegroundWindow=lambda: foreground,
                                  SendMessageW=lambda *args: 0, SetWindowPos=lambda *args: 0),
        "shell32": SimpleNamespace(SHBrowseForFolderW=browse, SHGetPathFromIDListEx=convert),
        "ole32": SimpleNamespace(CoInitializeEx=lambda _reserved, mode: events.append(("init", mode)) or 0,
                                 CoUninitialize=lambda: events.append(("uninit",)),
                                 CoTaskMemFree=lambda value: events.append(("free", value))),
    }
    if picker.sys.platform != "win32":
        monkeypatch.setattr(picker.ctypes, "WINFUNCTYPE", picker.ctypes.CFUNCTYPE, raising=False)
        monkeypatch.setattr(picker.sys, "platform", "win32")
    monkeypatch.setattr(picker.ctypes, "WinDLL", dlls.__getitem__, raising=False)
    assert picker.choose_directory(start) == expected
    assert events == ([] if not foreground else
                      [("init", 2), *(([("free", item)]) if item else []), ("uninit",)])


def test_archive_folder_route_returns_chosen_path_or_null(monkeypatch, tmp_path):
    app = FastAPI()
    app.include_router(archive_pages.create_pages(lambda: None, None, SimpleNamespace(DATA_ROOT=tmp_path)))
    results = iter((str(tmp_path / "chosen"), None))

    def select(initial):
        assert initial == tmp_path
        return next(results)

    monkeypatch.setattr(archive_pages, "choose_directory", select)
    with TestClient(app) as client:
        assert client.post("/settings/browse-path").json() == {"path": str(tmp_path / "chosen")}
        assert client.post("/settings/browse-path").json() == {"path": None}
