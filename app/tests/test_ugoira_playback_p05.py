"""Synthetic API contract tests for ugoira frame manifest & zip endpoint (P-05)."""
import io
import json
import zipfile

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from src.core.models import ArchiveIntent, Artist, Asset, Derivative, RevisionAsset, RevisionDerivative, Work, WorkRevision
from src.core.runtime import Runtime
from src.routes.archive_api import create_router


def _make_png_bytes(color):
    buf = io.BytesIO()
    Image.new("RGB", (12, 8), color).save(buf, format="PNG")
    return buf.getvalue()


def _make_gif_bytes():
    buf = io.BytesIO()
    frames = [Image.new("RGB", (12, 8), (255, 0, 0)), Image.new("RGB", (12, 8), (0, 255, 0))]
    frames[0].save(buf, format="GIF", save_all=True, append_images=frames[1:], duration=60, loop=0)
    return buf.getvalue()


def _seed_ugoira_runtime(tmp_path):
    runtime = Runtime(tmp_path / "archive.db", tmp_path / "images", create=True)
    images = runtime.images

    # 1. Complete ugoira with ZIP + timing + gif
    artist_dir = images / "10_synthetic"
    artist_dir.mkdir(parents=True, exist_ok=True)
    zip_rel = "10_synthetic/200_ugoira.zip"
    timing_rel = "10_synthetic/200_timing.json"
    gif_rel = "10_synthetic/200_ugoira.gif"
    with zipfile.ZipFile(images / zip_rel, "w") as zf:
        zf.writestr("000000.png", _make_png_bytes((255, 0, 0)))
        zf.writestr("000001.png", _make_png_bytes((0, 0, 255)))
    (images / timing_rel).write_text(
        json.dumps({"frames": [{"file": "000000.png", "delay": 50}, {"file": "000001.png", "delay": 90}]}),
        encoding="utf-8",
    )
    (images / gif_rel).write_bytes(_make_gif_bytes())

    # 2. Legacy GIF-only ugoira (no zip / timing)
    legacy_gif_rel = "10_synthetic/201_ugoira.gif"
    (images / legacy_gif_rel).write_bytes(_make_gif_bytes())

    with runtime.database.write() as session:
        artist = Artist(id=1, pixiv_user_id="10", name="Synthetic")
        session.add(artist)

        w_zip = Work(id=1, pixiv_illust_id="200", artist=artist, title="Full Ugoira", type="ugoira", page_count=1)
        w_gif = Work(id=2, pixiv_illust_id="201", artist=artist, title="Legacy GIF", type="ugoira", page_count=1)
        w_ill = Work(id=3, pixiv_illust_id="202", artist=artist, title="Static Illust", type="illust", page_count=1)
        w_sup = Work(id=4, pixiv_illust_id="203", artist=artist, title="Suppressed", type="ugoira", page_count=1)
        session.add_all([w_zip, w_gif, w_ill, w_sup, ArchiveIntent(pixiv_illust_id="203", mode="suppressed")])
        session.flush()

        rev_zip = WorkRevision(id="rev-200", work_id=1, ordinal=1, title="Full Ugoira", type="ugoira", page_count=1, source_signature="sig-200", state="verified")
        rev_gif = WorkRevision(id="rev-201", work_id=2, ordinal=1, title="Legacy GIF", type="ugoira", page_count=1, source_signature="sig-201", state="verified")
        session.add_all([rev_zip, rev_gif])
        session.flush()

        w_zip.default_revision_id = rev_zip.id
        w_zip.latest_revision_id = rev_zip.id
        w_gif.default_revision_id = rev_gif.id
        w_gif.latest_revision_id = rev_gif.id

        a_zip = Asset(id="a-200-zip", work_id=1, revision_id=rev_zip.id, role="ugoira_zip", page_index=0, relative_path=zip_rel, state="verified")
        a_tim = Asset(id="a-200-tim", work_id=1, revision_id=rev_zip.id, role="ugoira_timing", page_index=0, relative_path=timing_rel, state="verified")
        d_gif = Derivative(id="d-200-gif", work_id=1, revision_id=rev_zip.id, kind="gif", page_index=0, spec_key="v1", relative_path=gif_rel, width=12, height=8, state="verified")
        d_leg = Derivative(id="d-201-gif", work_id=2, revision_id=rev_gif.id, kind="gif", page_index=0, spec_key="v1", relative_path=legacy_gif_rel, width=12, height=8, state="verified")
        session.add_all([a_zip, a_tim, d_gif, d_leg])
        session.flush()
        session.add_all([
            RevisionAsset(revision_id=rev_zip.id, asset_id=a_zip.id, role="ugoira_zip", page_index=0),
            RevisionAsset(revision_id=rev_zip.id, asset_id=a_tim.id, role="ugoira_timing", page_index=0),
            RevisionDerivative(revision_id=rev_zip.id, derivative_id=d_gif.id, kind="gif", page_index=0, spec_key="v1"),
            RevisionDerivative(revision_id=rev_gif.id, derivative_id=d_leg.id, kind="gif", page_index=0, spec_key="v1"),
        ])
    return runtime


def test_ugoira_endpoint_serves_zip_manifest_gif_fallback_and_errors(tmp_path):
    runtime = _seed_ugoira_runtime(tmp_path)
    app = FastAPI()
    app.include_router(create_router(lambda: runtime))
    try:
        with TestClient(app) as client:
            full = client.get("/api/works/1/ugoira")
            assert full.status_code == 200
            body = full.json()
            assert body["mode"] == "zip"
            assert body["zip_url"] == "/images/10_synthetic/200_ugoira.zip"
            assert body["gif_url"] == "/images/10_synthetic/200_ugoira.gif"
            assert body["frames"] == [{"file": "000000.png", "delay": 50}, {"file": "000001.png", "delay": 90}]
            assert body["width"] == 12 and body["height"] == 8

            zip_resp = client.get(body["zip_url"])
            assert zip_resp.status_code == 200
            assert zip_resp.headers["content-type"].startswith("application/zip")

            legacy = client.get("/api/works/2/ugoira")
            assert legacy.status_code == 200
            assert legacy.json()["mode"] == "gif_only"
            assert legacy.json()["zip_url"] is None
            assert legacy.json()["frames"] == []
            assert legacy.json()["gif_url"] == "/images/10_synthetic/201_ugoira.gif"

            assert client.get("/api/works/3/ugoira").status_code == 400
            assert client.get("/api/works/4/ugoira").status_code == 404
            assert client.get("/api/works/999/ugoira").status_code == 404
    finally:
        runtime.close()
