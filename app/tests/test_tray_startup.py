"""Exercise the real tray callback and menu without creating a Windows icon."""
from unittest.mock import Mock

import run
from src import config, single_instance, tray, web


def test_service_ready_stays_in_tray(monkeypatch):
    instance, icon, shutdown = Mock(), Mock(), Mock()
    shutdown.wait.return_value = False
    shutdown.is_set.return_value = True
    icon.run.side_effect = lambda: icon._shutdown_complete.wait(3)
    monkeypatch.setattr(tray, "_redirect_stdio", Mock())
    monkeypatch.setattr(tray, "_create_icon", lambda: icon)
    monkeypatch.setattr(tray.autostart, "reconcile_on_startup", lambda: {})
    monkeypatch.setattr(tray.lifecycle, "emit", Mock())
    monkeypatch.setattr(tray, "_open_gallery", Mock())
    monkeypatch.setattr(web, "_shutdown_requested", shutdown)
    monkeypatch.setattr(web, "request_shutdown", Mock())
    monkeypatch.setattr(web, "main", lambda *, offline, ready_callback: ready_callback())

    assert tray.run_tray(instance=instance) == 0
    tray.lifecycle.emit.assert_any_call("service_ready", port=config.PORT, offline=False)
    instance.mark_ready.assert_called_once_with(f"http://localhost:{config.PORT}")
    tray._open_gallery.assert_not_called()


def test_manual_tray_entries(monkeypatch):
    monkeypatch.setattr(tray.pystray, "Icon", lambda name, image, title, menu: menu)
    monkeypatch.setattr(tray.webbrowser, "open_new", Mock())
    monkeypatch.setattr(config, "LISTENING_PORT", 1919)
    menu = tray._create_icon()
    gallery, settings = menu.items[:2]
    assert gallery.default and gallery.text == "打开 Pixiv 画廊"
    assert settings.text == "设置"
    gallery(None)
    tray.webbrowser.open_new.assert_called_once_with("http://localhost:1919")
    settings(None)
    tray.webbrowser.open_new.assert_called_with("http://localhost:1919/settings")


def test_second_launch_opens_existing_instance(monkeypatch):
    instance = Mock()
    instance.acquire.return_value = False
    instance.existing_url.return_value = "http://localhost:12345"
    monkeypatch.setattr(single_instance, "ApplicationInstance", lambda: instance)
    monkeypatch.setattr(tray.webbrowser, "open_new", Mock())
    assert run.main() == 0
    tray.webbrowser.open_new.assert_called_once_with(instance.existing_url.return_value)
