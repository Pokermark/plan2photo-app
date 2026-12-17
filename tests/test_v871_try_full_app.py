"""v8.71.1 Plan2Photo free try = the full app in preview mode (hidden guest login)."""
import io
import json
from pathlib import Path

import pytest
from PIL import Image

from backend.services import rendering
from backend.services import try_guest as gs
from tests.test_v869_try_free import FakeRender, _png  # noqa: F401


@pytest.fixture()
def p2p(client, monkeypatch):
    monkeypatch.setenv("APP_MODE", "plan2photo")
    monkeypatch.setenv("ARCH_RENDER_API_KEY", "test-key")
    for k in ("TRY_DAILY_CAP", "TRY_PER_VISITOR_DAY", "TRY_ENABLED"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(__import__("backend.services.try_free", fromlist=["x"]), "RATE_SECONDS", 0)
    return client


def _guest(c):
    r = c.get("/try", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    return c


def _project(c):
    r = c.post("/v1/tester/projects", json={"name": "Free preview"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_try_opens_full_app_with_banner(p2p, monkeypatch):
    FakeRender(monkeypatch)
    _guest(p2p)
    r = p2p.get("/")
    assert r.status_code == 200 and 'id="p2pFreeBar"' in r.text
    assert "try every feature of the full Plan2Photo" in r.text
    assert 'id="tab-rendering"' in r.text
    low = r.text.lower()
    for bad in ("calhoun", "sean parker", "hobbs"):
        assert bad not in low, bad
    o = p2p.get("/v1/renders/options").json()
    assert o.get("scenes"), o


def test_guest_renders_are_preview_size_and_watermarked_never_clean(p2p, monkeypatch):
    fake = FakeRender(monkeypatch)
    _guest(p2p)
    jid = _project(p2p)
    r = p2p.post("/v1/renders/draft", json={"job_id": jid, "scene_type": "exterior_gulf_coast", "options": {}})
    assert r.status_code == 200, r.text
    spec = fake.posts[-1]["spec"]
    assert (spec["resolution_x"], spec["resolution_y"], spec["samples"]) == (960, 540, 12)
    rid = r.json()["id"]
    lst = p2p.get(f"/v1/renders?job_id={jid}").json()
    assert lst["renders"][0]["status"] == "succeeded"
    img = p2p.get(f"/v1/renders/{rid}/image?download=1")
    assert img.status_code == 200 and img.headers.get("x-plan2photo-watermarked") == "1"
    assert "attachment" not in img.headers.get("content-disposition", "")
    from tests.test_v869_try_free import CLEAN
    assert img.content != CLEAN
    got = Image.open(io.BytesIO(img.content)).convert("RGB")
    assert len(set(got.getdata())) > 3


def test_guest_cannot_make_finals_or_save(p2p, monkeypatch):
    FakeRender(monkeypatch)
    _guest(p2p)
    jid = _project(p2p)
    rid = p2p.post("/v1/renders/draft", json={"job_id": jid, "scene_type": "exterior_gulf_coast", "options": {}}).json()["id"]
    p2p.get(f"/v1/renders?job_id={jid}")
    a = p2p.post(f"/v1/renders/{rid}/approve")
    assert a.status_code == 403 and "waiting list" in a.json()["detail"]
    assert p2p.post("/v1/custom-renders", json={"job_id": jid}).status_code == 403


def test_guest_daily_limit_counts_and_refunds_failures(p2p, monkeypatch):
    FakeRender(monkeypatch)
    monkeypatch.setenv("TRY_PER_VISITOR_DAY", "2")
    _guest(p2p)
    jid = _project(p2p)
    bad = p2p.post("/v1/renders/draft", json={"job_id": jid, "scene_type": "no_such_scene", "options": {}})
    assert bad.status_code >= 400
    for _ in range(2):
        p2p.get(f"/v1/renders?job_id={jid}")
        r = p2p.post("/v1/renders/draft", json={"job_id": jid, "scene_type": "exterior_gulf_coast", "options": {}})
        assert r.status_code == 200, r.text
    p2p.get(f"/v1/renders?job_id={jid}")
    r = p2p.post("/v1/renders/draft", json={"job_id": jid, "scene_type": "exterior_gulf_coast", "options": {}})
    assert r.status_code == 429 and r.json()["reason"] == "visitor_limit" and r.json()["free_try"]


def test_guest_global_cap(p2p, monkeypatch):
    FakeRender(monkeypatch)
    monkeypatch.setenv("TRY_DAILY_CAP", "1")
    _guest(p2p)
    jid = _project(p2p)
    assert p2p.post("/v1/renders/draft", json={"job_id": jid, "scene_type": "exterior_gulf_coast", "options": {}}).status_code == 200
    p2p.get(f"/v1/renders?job_id={jid}")
    r = p2p.post("/v1/renders/draft", json={"job_id": jid, "scene_type": "exterior_gulf_coast", "options": {}})
    assert r.status_code == 429 and r.json()["reason"] == "global_cap"


def test_shrink_helpers():
    out = gs.shrink_render_payload({"spec": {"resolution_x": 1920, "resolution_y": 1080, "samples": 128}})
    assert out["spec"]["resolution_x"] == 960 and out["spec"]["samples"] == 12
    ph = gs.shrink_photo_body({"input": {"size": "2048*1152"}})
    w, h = map(int, ph["input"]["size"].split("*"))
    assert max(w, h) <= 960
    svg = gs.watermark_svg(b'<svg xmlns="http://www.w3.org/2000/svg" width="800" height="600"><rect/></svg>')
    assert b"Plan2Photo" in svg


def test_signed_in_accounts_unaffected(p2p, monkeypatch):
    fake = FakeRender(monkeypatch)
    monkeypatch.setenv("PLAN2PHOTO_SIGNUP", "open")
    assert p2p.post("/v1/p2p/signup", json={"email": "cust871@example.com", "password": "Cust-Pass-123"}).status_code == 201
    assert p2p.post("/v1/auth/login", json={"username": "cust871@example.com", "password": "Cust-Pass-123"}).status_code == 200
    jid = _project(p2p)
    r = p2p.post("/v1/renders/draft", json={"job_id": jid, "scene_type": "exterior_gulf_coast", "options": {}})
    assert r.status_code == 200, r.text
    spec = fake.posts[-1]["spec"]
    assert (spec["resolution_x"], spec["resolution_y"]) == (1280, 720)


def test_guest_can_load_app_scripts_and_styles(p2p, monkeypatch):
    FakeRender(monkeypatch)
    _guest(p2p)
    html = p2p.get("/").text
    import re
    srcs = set(re.findall(r'<script src="(/[^"]+)"', html)) | set(re.findall(r'<link[^>]+href="(/[^"]+\.css)"', html))
    assert "/app.js" in srcs
    for s in sorted(srcs):
        assert p2p.get(s).status_code == 200, s


def test_guest_banner_script_closes_properly(p2p, monkeypatch):
    """v8.71.1: a literal backslash-slash before the closing script tag left the banner script open, so the page never started."""
    FakeRender(monkeypatch)
    _guest(p2p)
    html = p2p.get("/").text
    assert "<\/script>" not in html
    assert "Free preview" in html
    assert "guests cannot make finals" in html
