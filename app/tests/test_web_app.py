"""Fetch installed app resources through the normal HTTP boundary, without starting a library."""
from io import BytesIO

from fastapi.testclient import TestClient
from PIL import Image

from src.web import create_app


def test_install_manifest_and_brand_icons():
    app = create_app(authenticate=False, schedule=False)
    client = TestClient(app, base_url="http://localhost", client=("127.0.0.1", 51234))
    response = client.get("/manifest.webmanifest")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/manifest+json"
    assert response.headers["cache-control"] == "no-cache"
    manifest = response.json()
    assert manifest["id"] == manifest["scope"] == manifest["start_url"] == "/"
    assert manifest["display"] == "standalone"
    assert manifest["name"] == manifest["short_name"] == "PixivTracker"
    assert manifest["theme_color"] == manifest["background_color"] == "#222426"
    icons = {icon["src"]: icon for icon in manifest["icons"]}
    assert set(icons) == {"/static/pwa-192.png", "/static/pwa-512.png", "/static/pwa-maskable-512.png"}
    assert icons["/static/pwa-maskable-512.png"]["purpose"] == "maskable"
    for path in [*icons, "/apple-touch-icon.png"]:
        response = client.get(path)
        assert response.status_code == 200
        assert response.headers["content-type"] == "image/png"
        size = 180 if path == "/apple-touch-icon.png" else 192 if "192" in path else 512
        if path in icons:
            assert icons[path]["sizes"] == f"{size}x{size}"
            assert icons[path]["type"] == "image/png"
        with Image.open(BytesIO(response.content)) as icon:
            assert icon.format == "PNG" and icon.size == (size, size)
            if "maskable" in path:
                assert icon.getpixel((0, 0)) == (34, 36, 38)
            if size == 180:
                assert icon.mode == "RGB" and icon.getpixel((0, 0)) != (0, 0, 0)
    assert client.get("/manifest.webmanifest", headers={"Host": "invalid.example"}).status_code == 400
