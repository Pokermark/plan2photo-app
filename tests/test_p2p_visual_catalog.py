"""Targeted tests for Plan2Photo Visual Asset Catalog Picker."""
from __future__ import annotations

import pathlib
import re

from fastapi.testclient import TestClient

from backend.services import p2p_catalog as cat_svc

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
FORBIDDEN_BRAND_RE = re.compile(r"\b(calhoun|sean\s+parker|hobbs)\b", re.I)


def _client(monkeypatch, mode: str = "plan2photo") -> TestClient:
    monkeypatch.setenv("APP_MODE", mode)
    from backend.api.main import app
    return TestClient(app)


def test_catalog_structure_and_thumbnails_exist():
    data = cat_svc.get_catalog()
    assert data["ok"] is True
    assert data["catalog_total"] >= 90
    assert data["total"] == data["catalog_total"]

    cat_ids = [c["id"] for c in data["categories"]]
    assert cat_ids == ["furniture", "plants", "kitchen_bath", "lighting", "exterior_finishes"]
    for c in data["categories"]:
        assert c["count"] >= 10, f"Category {c['id']} has too few items: {c['count']}"

    seen_ids = set()
    for it in data["items"]:
        assert it["id"] not in seen_ids, f"Duplicate item id: {it['id']}"
        seen_ids.add(it["id"])
        assert it["thumb"].startswith("/p2p-catalog/") and it["thumb"].endswith(".webp")
        disk_path = REPO_ROOT / "frontend" / it["thumb"].lstrip("/")
        assert disk_path.is_file(), f"Missing thumbnail file: {disk_path}"
        assert disk_path.stat().st_size > 200, f"Thumbnail looks blank/tiny: {disk_path}"


def test_pink_azalea_is_strictly_opt_in_and_off_by_default():
    data = cat_svc.get_catalog(category="plants")
    azaleas = [it for it in data["items"] if it["id"] == "lp2_pink_azalea"]
    assert len(azaleas) == 1
    lp2 = azaleas[0]
    assert lp2["opt_in"] is True
    assert lp2["default_enabled"] is False
    assert "opt-in" in lp2["label"].lower() or "opt-in" in lp2["subtitle"].lower()
    assert "off by default" in lp2["subtitle"].lower()


def test_catalog_endpoint_filters_and_thumbnail_serving(monkeypatch):
    client = _client(monkeypatch, "plan2photo")

    r = client.get("/v1/p2p/catalog")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["total"] == len(cat_svc.ITEMS)

    r_furn = client.get("/v1/p2p/catalog?category=furniture")
    assert r_furn.status_code == 200
    furn_items = r_furn.json()["items"]
    assert len(furn_items) >= 15
    assert all(it["category"] == "furniture" for it in furn_items)

    r_search = client.get("/v1/p2p/catalog?q=brass")
    assert r_search.status_code == 200
    assert len(r_search.json()["items"]) >= 3

    r_scene = client.get("/v1/p2p/catalog?scene=interior_bathroom")
    assert r_scene.status_code == 200
    assert all("interior_bathroom" in it["scenes"] for it in r_scene.json()["items"])

    # Static thumbnail serving must work without auth redirect (for both auth and /try)
    sample_thumb = furn_items[0]["thumb"]
    r_img = client.get(sample_thumb)
    assert r_img.status_code == 200
    assert "webp" in (r_img.headers.get("content-type") or "").lower()
    assert len(r_img.content) > 200


def test_catalog_endpoint_blocked_outside_plan2photo_mode(monkeypatch):
    client = _client(monkeypatch, "")
    r = client.get("/v1/p2p/catalog")
    assert r.status_code == 403


def test_main_page_and_option_sync_hooks(monkeypatch):
    monkeypatch.setenv("APP_MODE", "plan2photo")
    from backend.api import plan2photo as p2p
    html = p2p.main_page()
    assert "/p2p_catalog.css" in html
    assert "/p2p_catalog.js" in html

    js = (REPO_ROOT / "frontend" / "p2p_catalog.js").read_text(encoding="utf-8")
    assert "rnFields" in js
    assert "rnScene" in js
    assert "rnNoteIn" in js
    assert "CoRendering" in js and "applySettings" in js
    assert "/v1/p2p/catalog" in js


def test_zero_forbidden_brand_mentions():
    files = [
        REPO_ROOT / "backend" / "services" / "p2p_catalog.py",
        REPO_ROOT / "frontend" / "p2p_catalog.js",
        REPO_ROOT / "frontend" / "p2p_catalog.css",
    ]
    for fp in files:
        txt = fp.read_text(encoding="utf-8")
        m = FORBIDDEN_BRAND_RE.search(txt)
        assert m is None, f"Forbidden brand mention {m.group(0)!r} in {fp.name}"

    payload_text = str(cat_svc.get_catalog())
    m = FORBIDDEN_BRAND_RE.search(payload_text)
    assert m is None, f"Forbidden brand mention {m.group(0)!r} in catalog payload"
