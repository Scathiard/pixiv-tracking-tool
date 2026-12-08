"""Startup settings tests use an in-memory winreg replacement exclusively."""
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from src import autostart
from src.core.database import ArchiveDatabase
from src.routes import settings_api


class FakeRegistry:
    HKEY_CURRENT_USER = 'HKCU'
    KEY_READ, KEY_SET_VALUE, REG_SZ = 1, 2, 3

    def __init__(self):
        self.values, self.writes = {}, []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def OpenKey(self, root, key, reserved, access):
        assert root == self.HKEY_CURRENT_USER
        assert key == r'Software\Microsoft\Windows\CurrentVersion\Run'
        return self

    CreateKeyEx = OpenKey

    def QueryValueEx(self, key, name):
        assert key is self and name == 'PixivTracker'
        if name not in self.values:
            raise FileNotFoundError(name)
        return self.values[name], self.REG_SZ

    def SetValueEx(self, key, name, reserved, kind, value):
        assert key is self and name == 'PixivTracker' and kind == self.REG_SZ
        self.values[name] = value
        self.writes.append(('set', value))

    def DeleteValue(self, key, name):
        assert key is self and name == 'PixivTracker'
        self.writes.append(('delete', name))
        if name not in self.values:
            raise FileNotFoundError(name)
        del self.values[name]


@pytest.fixture
def startup(monkeypatch, tmp_path):
    registry = FakeRegistry()
    process = SimpleNamespace(platform='win32', frozen=True, argv=['tracker.exe'],
                              executable=str(tmp_path / 'folder with spaces' / 'tracker.exe'))
    monkeypatch.setattr(autostart, 'winreg', registry)
    monkeypatch.setattr(autostart, 'sys', process)
    return registry, process


def test_startup_current_executable_and_idempotent_disable(startup):
    registry, process = startup
    assert autostart.is_supported() and not autostart.is_enabled()
    autostart.set_enabled(True)
    assert registry.values['PixivTracker'] == f'"{Path(process.executable).resolve()}"'
    assert autostart.is_enabled()
    registry.values['PixivTracker'] = '"C:/different/tracker.exe"'
    assert not autostart.is_enabled()
    autostart.set_enabled(False)
    autostart.set_enabled(False)
    assert not autostart.is_enabled()


@pytest.mark.parametrize('mode', ['source', 'offline', 'nonwindows'])
def test_unsupported_instance_never_mutates_startup(startup, mode):
    registry, process = startup
    if mode == 'source':
        process.frozen = False
    elif mode == 'offline':
        process.argv.append('--offline')
    else:
        process.platform = 'linux'
    assert not autostart.status()['supported']
    assert autostart.status()['reason']
    for enabled in (True, False):
        with pytest.raises(ValueError):
            autostart.set_enabled(enabled)
    assert not registry.writes


def test_settings_startup_reads_and_writes_are_outside_database_sessions(startup, monkeypatch, tmp_path):
    database = ArchiveDatabase.create(tmp_path / 'startup.db')
    runtime = SimpleNamespace(database=database, client=None,
                              queue=SimpleNamespace(automatic_paused=lambda: False))
    monkeypatch.setattr(settings_api, 'lan_addresses', lambda port: [])
    original_status, original_set = autostart.status, autostart.set_enabled

    def status():
        assert database.engine.pool.checkedout() == 0
        return original_status()

    def set_enabled(enabled):
        assert database.engine.pool.checkedout() == 0
        original_set(enabled)

    monkeypatch.setattr(autostart, 'status', status)
    monkeypatch.setattr(autostart, 'set_enabled', set_enabled)
    app = FastAPI()
    app.include_router(settings_api.create_settings_router(lambda: runtime))
    try:
        with TestClient(app) as client:
            assert client.get('/api/settings').json()['autostart']['enabled'] is False
            response = client.post('/api/settings', json={'autostart': True})
            assert response.status_code == 200 and response.json()['autostart']['enabled'] is True
            autostart.set_enabled(False)  # A simulated tray click is visible to settings.
            assert client.get('/api/settings').json()['autostart']['enabled'] is False
            assert client.patch('/api/settings', json={'autostart': True}).json()['autostart']['enabled'] is True
            startup[1].argv.append('--offline')
            assert client.patch('/api/settings', json={'autostart': False}).status_code == 422
    finally:
        database.close()


def test_reconcile_on_startup_updates_same_directory_version_and_respects_boundaries(startup, tmp_path):
    registry, process = startup
    install_dir = tmp_path / 'folder with spaces'
    old_exe = install_dir / 'PixivTracker_v0.2.1-test.5.exe'
    new_exe = install_dir / 'PixivTracker_v0.2.2-test.1.exe'
    process.executable = str(new_exe)

    # Disabled stays disabled with zero writes.
    assert autostart.reconcile_on_startup()['action'] == 'disabled'
    assert not registry.writes

    # Different directory is never hijacked.
    other_dir = tmp_path / 'other-install' / 'PixivTracker_v0.2.1.exe'
    registry.values['PixivTracker'] = f'"{other_dir}"'
    assert autostart.reconcile_on_startup()['action'] == 'other_directory'
    assert not registry.writes

    # Non-PixivTracker filename in same directory is never hijacked.
    unrelated = install_dir / 'HelperTool.exe'
    registry.values['PixivTracker'] = f'"{unrelated}"'
    assert autostart.reconcile_on_startup()['action'] == 'other_directory'
    assert not registry.writes

    # Same directory upgraded PixivTracker*.exe is seamlessly updated.
    registry.values['PixivTracker'] = f'"{old_exe}"'
    updated = autostart.reconcile_on_startup()
    assert updated['action'] == 'updated'
    assert registry.values['PixivTracker'] == f'"{new_exe.resolve()}"'
    assert autostart.is_enabled()

    # Drive-letter case differences are treated as unchanged.
    upper_current = str(new_exe.resolve())
    lower_drive = upper_current[0].lower() + upper_current[1:]
    registry.values['PixivTracker'] = f'"{lower_drive}"'
    registry.writes.clear()
    assert autostart.reconcile_on_startup()['action'] == 'unchanged'
    assert autostart.is_enabled()
    assert not registry.writes


@pytest.mark.parametrize('mode', ['source', 'offline', 'smoke', 'nonwindows'])
def test_reconcile_on_startup_never_mutates_unsupported_modes(startup, tmp_path, mode):
    registry, process = startup
    install_dir = tmp_path / 'folder with spaces'
    registry.values['PixivTracker'] = f'"{install_dir / "PixivTracker_v0.2.1.exe"}"'
    process.executable = str(install_dir / 'PixivTracker_v0.2.2.exe')
    if mode == 'source':
        process.frozen = False
    elif mode == 'offline':
        process.argv.append('--offline')
    elif mode == 'smoke':
        process.argv.append('--smoke-test')
    else:
        process.platform = 'linux'
    assert autostart.reconcile_on_startup()['action'] == 'unsupported'
    assert not registry.writes
