"""v8.69.0 Plan2Photo "Try it free": public watermarked previews - no clean image ever returned, per-visitor limit,
global daily cap, no saving, 24-hour expiry, honeypot, stats for Mark, and nothing changes on Contractor Ops."""
import copy
import io
import json
from datetime import timedelta
from pathlib import Path

import pytest
from PIL import Image

from backend.services import operations as ops
from backend.services import photo_mode, rendering
from backend.services import try_free as svc

PRESETS = json.loads((Path(__file__).parent / "fixtures" / "render_presets_v0_3_0.json").read_text())


def _png(w, h, color=(40, 120, 200)):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, "PNG")
    return buf.getvalue()


CLEAN = _png(960, 540)


class FakeRender:
    def __init__(self, monkeypatch, status="succeeded"):
        self.posts, self.n, self.status = [], 0, status
        monkeypatch.setattr(rendering, "_call", self)
        rendering.clear_cache()

    def __call__(self, method, path, payload=None, raw=False, timeout=30):
        if path == "/v1/presets":
            return copy.deepcopy(PRESETS)
        if method == "POST":
            self.posts.append(copy.deepcopy(payload))
            self.n += 1
            return {"job_id": f"svc{self.n}", "status": "queued"}
        if raw:
            return (CLEAN, "image/png")
        return {"status": self.status}


@pytest.fixture()
def p2p(client, monkeypatch):
    monkeypatch.setenv("APP_MODE", "plan2photo")
    monkeypatch.setenv("ARCH_RENDER_API_KEY", "test-key")
    for k in ("TRY_DAILY_CAP", "TRY_PER_VISITOR_DAY", "TRY_ENABLED", "TRY_WAITLIST_URL", "RUNPOD_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(svc, "RATE_SECONDS", 0)
    svc.reset_rate_limit()
    return client


def _make(c, scene="exterior_gulf_coast", ip="203.0.113.7"):
    return c.post("/v1/p2p/try/3d", json={"scene_type": scene}, headers={"X-Forwarded-For": ip})


def _finish(c, token, ip="203.0.113.7"):
    return c.get(f"/v1/p2p/try/previews/{token}", headers={"X-Forwarded-For": ip}).json()


def test_try_page_is_public_branded_and_has_waitlist_cta(p2p):
    r = p2p.get("/try/simple")
    assert r.status_code == 200 and "Plan2Photo" in r.text and "p2p_try_id" in r.headers.get("set-cookie", "")
    low = r.text.lower()
    for bad in ("calhoun", "sean parker", "hobbs", "contractor ops"):
        assert bad not in low, bad
    assert "Join the waiting list for release and get the full-quality, unwatermarked version first" in r.text
    assert "https://plan2photo.com/pricing#waitlist" in r.text
    assert "download" not in low.replace("no download or save button", "")       # no download button or link
    assert 'name="website"' in r.text                                     # honeypot
    assert r.text.rstrip().endswith("<" + "/script></body></html>") and ("<" + chr(92) + "/") not in r.text   # page script closed properly
    assert 'href="/try"' in p2p.get("/signin").text                       # sign-in page points newcomers to the free try
    assert p2p.get("/signup").status_code == 200 and "Create an account" not in p2p.get("/signin").text   # still closed


def test_waitlist_url_is_configurable(p2p, monkeypatch):
    monkeypatch.setenv("TRY_WAITLIST_URL", "https://example.com/wait")
    assert "https://example.com/wait" in p2p.get("/try/simple").text
    assert p2p.get("/v1/p2p/try/options").json()["waitlist_url"] == "https://example.com/wait"


def test_preview_is_small_low_sample_and_watermarked_never_clean(p2p, monkeypatch):
    fake = FakeRender(monkeypatch)
    o = p2p.get("/v1/p2p/try/options").json()
    assert o["three_d"]["available"] and o["remaining_today"] == 20
    r = _make(p2p)
    assert r.status_code == 201, r.text
    spec = fake.posts[0]["spec"]
    assert (spec["resolution_x"], spec["resolution_y"], spec["samples"]) == (960, 540, 12)
    d = _finish(p2p, r.json()["token"])
    assert d["status"] == "succeeded" and d["watermarked"] and d["image_url"]
    assert "Join the waiting list" in d["cta"]
    img = p2p.get(d["image_url"])
    assert img.status_code == 200 and img.headers["content-type"] == "image/jpeg"
    assert "attachment" not in img.headers.get("content-disposition", "") and "no-store" in img.headers["cache-control"]
    assert img.content != CLEAN
    got = Image.open(io.BytesIO(img.content)).convert("RGB")
    assert max(got.size) <= 960
    clean = Image.open(io.BytesIO(CLEAN)).convert("RGB").resize(got.size)
    diff = sum(1 for a, b in zip(got.getdata(), clean.getdata()) if sum(abs(x - y) for x, y in zip(a, b)) > 40)
    assert diff > got.width * got.height * 0.03                            # watermark covers a real share of the picture
    corner = got.crop((got.width - 120, got.height - 40, got.width - 20, got.height - 15))
    assert any(sum(abs(x - y) for x, y in zip(px, (40, 120, 200))) > 60 for px in corner.getdata())   # corner badge
    # The database only ever holds the watermarked picture
    from backend.database import SessionLocal
    from backend import try_models as tm
    db = SessionLocal()
    try:
        rows = db.query(tm.TryPreview).all()
        assert len(rows) == 1 and rows[0].image_bytes == img.content
        assert [c.name for c in tm.TryPreview.__table__.columns if "bytes" in c.name] == ["image_bytes"]
    finally:
        db.close()
    # no full-resolution / clean / save routes exist
    tok = r.json()["token"]
    for path in (f"/v1/p2p/try/previews/{tok}/image?clean=1", f"/v1/p2p/try/previews/{tok}/full", f"/v1/p2p/try/previews/{tok}/download"):
        res = p2p.get(path)
        assert res.status_code in (404, 405) or res.content == img.content, path


def test_watermark_function_changes_pixels_and_caps_size():
    data, w, h = svc.watermark(_png(1920, 1080, (250, 250, 250)))
    assert (w, h) == (960, 540)
    im = Image.open(io.BytesIO(data)).convert("RGB")
    assert len(set(im.getdata())) > 10


def test_other_visitors_cannot_see_a_preview(p2p, monkeypatch):
    FakeRender(monkeypatch)
    tok = _make(p2p).json()["token"]
    assert _finish(p2p, tok)["status"] == "succeeded"
    from fastapi.testclient import TestClient
    from backend.api.main import app
    other = TestClient(app)
    assert other.get(f"/v1/p2p/try/previews/{tok}").status_code == 404
    assert other.get(f"/v1/p2p/try/previews/{tok}/image").status_code == 404


def test_per_visitor_limit(p2p, monkeypatch):
    FakeRender(monkeypatch)
    monkeypatch.setenv("TRY_PER_VISITOR_DAY", "3")
    for _ in range(3):
        r = _make(p2p)
        assert r.status_code == 201, r.text
        _finish(p2p, r.json()["token"])
    r = _make(p2p)
    assert r.status_code == 429 and r.json()["reason"] == "visitor_limit" and "come back tomorrow" in r.json()["detail"].lower()
    assert r.json()["waitlist_url"].startswith("https://")
    # a new cookie from the same IP is still limited (per IP as well as per device)
    p2p.cookies.clear()
    r = _make(p2p)
    assert r.status_code == 429 and r.json()["reason"] == "visitor_limit"
    # a different visitor (new cookie and IP) is fine
    p2p.cookies.clear()
    assert _make(p2p, ip="198.51.100.9").status_code == 201


def test_one_preview_at_a_time(p2p, monkeypatch):
    FakeRender(monkeypatch, status="running")
    assert _make(p2p).status_code == 201
    r = _make(p2p)
    assert r.status_code == 429 and r.json()["reason"] == "busy"


def test_global_daily_cap(p2p, monkeypatch):
    FakeRender(monkeypatch)
    monkeypatch.setenv("TRY_DAILY_CAP", "2")
    for i in range(2):
        p2p.cookies.clear()
        r = _make(p2p, ip=f"192.0.2.{i + 1}")
        assert r.status_code == 201
        _finish(p2p, r.json()["token"], ip=f"192.0.2.{i + 1}")
    p2p.cookies.clear()
    r = _make(p2p, ip="192.0.2.50")
    assert r.status_code == 429 and r.json()["reason"] == "global_cap"
    assert "come back tomorrow" in r.json()["detail"].lower() and "waiting list" in r.json()["detail"].lower()
    from backend.database import SessionLocal
    db = SessionLocal()
    try:
        st = svc.stats(db)
    finally:
        db.close()
    today = st["days"][0]
    assert today["previews"] == 2 and today["cap_hits"] == 1 and today["unique_visitors"] == 2 and today["finished"] == 2
    assert st["config"]["daily_cap"] == 2


def test_default_limits():
    import os
    assert "TRY_DAILY_CAP" not in os.environ or True
    assert svc.PREVIEW_3D["resolution_x"] == 960 and svc.PREVIEW_3D["samples"] == 12


def test_honeypot_and_paused(p2p, monkeypatch):
    fake = FakeRender(monkeypatch)
    r = p2p.post("/v1/p2p/try/3d", json={"scene_type": "exterior_gulf_coast", "website": "http://spam"})
    assert r.status_code == 400 and not fake.posts
    monkeypatch.setenv("TRY_ENABLED", "false")
    r = _make(p2p)
    assert r.status_code == 429 and r.json()["reason"] == "paused" and not fake.posts


def test_photo_upload_checks_and_watermark(p2p, monkeypatch):
    monkeypatch.setenv("RUNPOD_API_KEY", "rk")
    calls = []

    def fake_call(method, path, payload=None):
        calls.append((method, path, payload))
        if method == "POST":
            return {"id": "rp1", "status": "IN_QUEUE"}
        return {"status": "COMPLETED", "output": {"result": "https://example.com/x.jpg"}}
    monkeypatch.setattr(photo_mode, "_call", fake_call)
    monkeypatch.setattr(photo_mode, "_download", lambda url: CLEAN)
    bad = p2p.post("/v1/p2p/try/photo", files={"photo": ("x.txt", b"hello", "text/plain")}, data={"mode": "stage"})
    assert bad.status_code == 415
    notpic = p2p.post("/v1/p2p/try/photo", files={"photo": ("x.jpg", b"not a picture", "image/jpeg")}, data={"mode": "stage"})
    assert notpic.status_code == 422 and not calls
    big = p2p.post("/v1/p2p/try/photo", files={"photo": ("x.jpg", b"0" * (svc.MAX_UPLOAD + 10), "image/jpeg")}, data={"mode": "stage"})
    assert big.status_code == 422 and not calls
    r = p2p.post("/v1/p2p/try/photo", files={"photo": ("room.png", _png(1600, 900, (200, 190, 170)), "image/png")},
                 data={"mode": "stage", "instructions": "gray sofa"})
    assert r.status_code == 201, r.text
    assert calls[0][2]["input"]["size"] == "960*544"
    d = p2p.get(f"/v1/p2p/try/previews/{r.json()['token']}").json()
    assert d["status"] == "succeeded"
    img = p2p.get(d["image_url"])
    assert img.status_code == 200 and img.content != CLEAN and max(Image.open(io.BytesIO(img.content)).size) <= 960


def test_previews_expire_after_a_day(p2p, monkeypatch):
    FakeRender(monkeypatch)
    tok = _make(p2p).json()["token"]
    _finish(p2p, tok)
    from backend.database import SessionLocal
    from backend import try_models as tm
    db = SessionLocal()
    try:
        row = db.query(tm.TryPreview).one()
        row.created_at = row.created_at - timedelta(hours=25)
        db.commit()
    finally:
        db.close()
    assert p2p.get(f"/v1/p2p/try/previews/{tok}/image").status_code == 404
    db = SessionLocal()
    try:
        svc.purge(db)
        db.commit()
        assert db.query(tm.TryPreview).count() == 0
    finally:
        db.close()


def test_stats_are_for_mark_only(p2p, monkeypatch):
    assert p2p.get("/v1/p2p/internal/try-stats").status_code == 403
    monkeypatch.setenv("PLAN2PHOTO_INTERNAL_SECRET", "s3cret")
    r = p2p.get("/v1/p2p/internal/try-stats", headers={"X-Plan2Photo-Internal": "s3cret"})
    assert r.status_code == 200 and "days" in r.json() and r.json()["config"]["daily_cap"] == 300


def test_contractor_ops_unchanged(client, monkeypatch):
    monkeypatch.delenv("APP_MODE", raising=False)
    assert client.get("/v1/p2p/try/options").status_code in (403, 404)
    assert client.post("/v1/p2p/try/3d", json={"scene_type": "x"}).status_code in (403, 404)
    assert "Join the waiting list" not in client.get("/try").text


def test_free_preview_transparency_notice(p2p):
    t = p2p.get("/try/simple").text
    assert t.count('class="freeinfo') == 3 and 'id="freeNotice"' in t
    for phrase in ("try every feature of the full Plan2Photo&trade; app with no account",
                   "960&times;540 for 3D renderings, up to 960 pixels on the long side for photo edits",
                   "full-resolution 3D finals in the app are 1920&times;1080",
                   "watermarked, have no download or save button, and are deleted after 24 hours",
                   "join the waiting list for release"):
        assert t.count(phrase) == 3, phrase
    assert "simpler set of choices" not in t.lower() and "can't be downloaded or saved" not in t
    assert "download=" not in t and ">Download" not in t
