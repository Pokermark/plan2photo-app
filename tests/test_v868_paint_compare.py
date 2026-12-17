"""v8.68.0: Compare paint colors - 2 or 3 paint colors x morning / noon / sunset as drafts, a labeled grid, tester draft limits
handled kindly, sun notes from the house's real direction. The render service is mocked; no real renders run. No email is sent."""
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import io

import pytest
from PIL import Image
from sqlalchemy import select

from backend import __version__
from backend import models as m
from backend.database import SessionLocal
from backend.services import paint_compare as pcm
from backend.services import rendering

from tests.test_phase35_rendering import PNG, login, a_job, FakeService  # noqa: F401
from tests.test_v830_tester_feedback import as_user, mk_tester

ROOT = Path(__file__).resolve().parent.parent
TWO = [{"wall": "SW 7029"}, {"wall": "BM HC-172", "trim": "SW 7006"}]


def finish_all():
    with SessionLocal() as s:
        for r in s.scalars(select(m.RenderJob)):
            if r.status != "succeeded":
                r.status, r.image_bytes, r.image_mime = "succeeded", PNG, "image/png"
        s.commit()


# ----------------------------------------------------------------------------- sun path
def test_sun_path_gulf_coast_december_and_june():
    az, el = pcm.sun_position(30.4, date(2026, 12, 16), 12.0)
    assert 175 <= az <= 185 and 34 <= el <= 38                 # low southern sun at noon in December
    az, el = pcm.sun_position(30.4, date(2026, 6, 21), 12.0)
    assert 80 <= el <= 85
    am_az, _ = pcm.sun_position(30.4, date(2026, 12, 16), 8.5)
    assert 110 <= am_az <= 140                                  # morning sun from the east-southeast
    h = pcm._sunset_hour(30.4, date(2026, 12, 16))
    az, el = pcm.sun_position(30.4, date(2026, 12, 16), h)
    assert 3.5 <= el <= 4.5 and 235 <= az <= 250                # setting in the southwest in December


def test_front_facing_notes():
    d = date(2026, 12, 16)
    west = pcm.sun_notes("W", 30.4, d)
    assert west["sunset"]["front"] == "sun" and west["morning"]["front"] == "shade"
    assert "sun on the front" in west["sunset"]["text"]
    east = pcm.sun_notes("E", 30.4, d)
    assert east["morning"]["front"] == "sun" and east["sunset"]["front"] == "shade"
    north = pcm.sun_notes("N", 30.4, d)
    assert north["noon"]["front"] == "shade"
    unknown = pcm.sun_notes(None, 30.4, d)
    assert "front" not in unknown["noon"] and unknown["noon"]["text"].startswith("Sun from the south")


def test_smaller_comparisons_offered_best_first():
    s = pcm._fits(3, ["morning", "noon", "sunset"], 5)
    assert s[0]["drafts"] <= 5 and s[0]["colors"] == 2 and len(s[0]["times"]) == 2
    assert any(x["colors"] == 3 and x["times"] == ["sunset"] for x in s)
    assert pcm._fits(2, ["morning", "noon", "sunset"], 0) == []
    one = pcm._fits(2, ["noon", "sunset"], 1)
    assert one and one[0]["times"] == ["sunset"] and one[0]["colors"] == 1


# ----------------------------------------------------------------------------- staff: queue, grid, finals untouched
def test_compare_queues_drafts_with_colors_and_times(login, monkeypatch):
    monkeypatch.setenv("ARCH_RENDER_API_KEY", "test-key")
    svc = FakeService(monkeypatch)
    pm = login("pm")
    jid = a_job(pm)["id"]
    pl = pm.post("/v1/paint-compare/plan", json={"job_id": jid, "scene_type": "exterior_gulf_coast", "colors": TWO, "front_faces": "W"})
    assert pl.status_code == 200, pl.text
    assert pl.json()["drafts_needed"] == 6 and pl.json()["fits"] is True and svc.posts() == []
    r = pm.post("/v1/paint-compare", json={"job_id": jid, "scene_type": "exterior_gulf_coast", "colors": TWO, "front_faces": "w",
                                           "options": {"camera_preset": "front_three_quarter", "siding_color": "sage", "_paint": {"x": 1}}})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["ok"] and d["queued"] == 6 and d["group"] and "6 drafts queued" in d["message"]
    posts = svc.posts()[-6:]
    assert [p["spec"]["time_of_day"] for p in posts] == ["morning", "midday", "golden_hour"] * 2
    assert {p["spec"]["siding_color"] for p in posts[:3]} == {"#D1CBC1"}
    assert {p["spec"]["siding_color"] for p in posts[3:]} == {"#CCC7B9"} and all("trim_color" in p["spec"] for p in posts[3:])
    assert all(p["spec"]["camera_preset"] == "front_three_quarter" for p in posts)
    assert not any(k.startswith("_") for p in posts for k in p["spec"])          # app-side tags never reach the service
    with SessionLocal() as s:
        rows = list(s.scalars(select(m.RenderJob).where(m.RenderJob.id.in_(d["render_ids"]))))
        assert {r.stage for r in rows} == {"draft"}
        assert all(r.options["_compare"]["group"] == d["group"] for r in rows)
        assert rows[0].options["_paint"] == {"siding_color": "SW 7029 Agreeable Gray"}
    g = pm.get(f"/v1/paint-compare/{d['group']}").json()
    assert g["times"] == ["morning", "noon", "sunset"] and len(g["rows"]) == 2 and g["finished"] is False
    assert g["rows"][0]["color"] == "SW 7029 Agreeable Gray"
    assert g["rows"][1]["color"].endswith("with SW 7006 Extra White trim")
    assert g["rows"][0]["cells"][2]["label"] == "SW 7029 Agreeable Gray, sunset"
    assert "sun on the front" in g["sun"][2] and "check a real paint chip" in g["note"]
    finish_all()
    g = pm.get(f"/v1/paint-compare/{d['group']}").json()
    assert g["finished"] and all(c["image_url"] for row in g["rows"] for c in row["cells"])
    png = pm.get(f"/v1/paint-compare/{d['group']}/grid.png?download=1")
    assert png.status_code == 200 and png.headers["content-type"] == "image/png" and "attachment" in png.headers["content-disposition"]
    im = Image.open(io.BytesIO(png.content))
    assert im.width > 3 * 480 and im.height > 2 * 270
    # a comparison draft approves to a final like any draft; the tag stays app-side
    fin = pm.post(f"/v1/renders/{d['render_ids'][0]}/approve")
    assert fin.status_code == 200, fin.text
    assert "_compare" not in svc.posts()[-1]["spec"] and fin.json()["stage"] == "final"


def test_compare_friendly_errors(login, monkeypatch):
    monkeypatch.setenv("ARCH_RENDER_API_KEY", "test-key")
    svc = FakeService(monkeypatch)
    pm = login("pm")
    jid = a_job(pm)["id"]
    base = {"job_id": jid, "scene_type": "exterior_gulf_coast"}
    r = pm.post("/v1/paint-compare", json={**base, "colors": [{"wall": "SW 5705"}, {"wall": "SW 7029"}]})
    assert r.status_code == 422 and "I couldn't find that color" in r.json()["detail"]
    r = pm.post("/v1/paint-compare", json={**base, "colors": [{"wall": "SW 7029"}] * 4})
    assert r.status_code == 422 and "up to 3 colors" in r.json()["detail"]
    r = pm.post("/v1/paint-compare", json={**base, "scene_type": "interior_kitchen", "colors": TWO})
    assert r.status_code == 422 and "outside views" in r.json()["detail"]
    r = pm.post("/v1/paint-compare", json={**base, "colors": TWO, "front_faces": "up"})
    assert r.status_code == 422 and "Front faces" in r.json()["detail"]
    r = pm.post("/v1/paint-compare", json={**base, "colors": [{"wall": "#123456"}, {"wall": "SW 7029"}], "times": ["sunset"]})
    assert r.status_code == 200 and r.json()["queued"] == 2
    assert svc.posts()[-2]["spec"]["siding_color"] == "#123456"
    assert pm.get("/v1/paint-compare/nope").status_code == 404


# ----------------------------------------------------------------------------- testers: draft limits, kind offers, isolation
def test_tester_over_limit_gets_kind_offer_and_nothing_queued(login, monkeypatch):
    monkeypatch.setenv("ARCH_RENDER_API_KEY", "test-key")
    svc = FakeService(monkeypatch)
    o = login("owner")
    t = mk_tester(o, "paint@example.com")
    c = as_user("paint@example.com", "Tester-Pass-1")
    p = c.post("/v1/tester/projects", json={"name": "Paint test"}).json()
    uid = t.get("user_id") or t.get("id")
    with SessionLocal() as db:
        u = db.scalar(select(m.UserAccount).where(m.UserAccount.username == "paint@example.com"))
        for _ in range(26):
            db.add(m.RenderUsage(company_id=u.company_id, user_id=u.id, kind="draft", created_at=datetime.now(timezone.utc) - timedelta(hours=1)))
        db.commit()
    body = {"job_id": p["id"], "scene_type": "exterior_gulf_coast", "colors": [{"wall": "SW 7029"}, {"wall": "SW 7036"}, {"wall": "SW 7015"}]}
    before = len(svc.posts())
    r = c.post("/v1/paint-compare", json=body)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["ok"] is False and d["fits"] is False and d["queued"] == 0 and d["drafts_left"] == 4
    assert d["message"].startswith("This comparison needs 9 drafts, and you have 4 left right now.")
    assert "How about" in d["message"] and "'Need more?'" in d["message"]
    assert d["suggestions"] and all(s["drafts"] <= 4 for s in d["suggestions"])
    assert len(svc.posts()) == before
    s0 = d["suggestions"][0]
    r = c.post("/v1/paint-compare", json={**body, "colors": body["colors"][:s0["colors"]], "times": s0["times"]})
    assert r.status_code == 200 and r.json()["ok"] and r.json()["queued"] == s0["drafts"]
    me = c.get("/v1/tester/me").json()
    assert me["finals_in_window"] == 0 and me["drafts_in_window"] == 26 + s0["drafts"]
    grp = r.json()["group"]
    assert c.get(f"/v1/paint-compare/{grp}").status_code == 200
    assert o.get(f"/v1/paint-compare/{grp}").status_code == 404          # company logins never reach a tester's renders
    page = c.get("/").text + c.get("/paint_compare.js").text
    assert "Calhoun" not in page and "calhoun" not in c.get("/paint_compare.js").text.lower()


# ----------------------------------------------------------------------------- frontend, version
def test_frontend_panel_and_shell():
    js = (ROOT / "frontend" / "paint_compare.js").read_text()
    assert "Compare paint colors" in js and "/v1/paint-compare" in js and "Which way does the front of the house face?" in js
    assert "Screen colors are close but not exact" in js and "Download the grid" in js
    assert "Calhoun" not in js
    assert '<script src="/paint_compare.js"></script>' in (ROOT / "frontend" / "index.html").read_text()
    assert '"/paint_compare.js"' in (ROOT / "frontend" / "sw.js").read_text()
    css = (ROOT / "frontend" / "styles.css").read_text()
    assert ".pcmpgrid" in css and "@media (max-width:600px)" in css


def test_version_and_notes():
    from fastapi.testclient import TestClient
    from backend.api.main import app
    assert __version__ == "8.70.0"
    with TestClient(app) as c:
        assert c.get("/health").json()["version"] == "8.70.0"
    assert 'version = "8.70.0"' in (ROOT / "pyproject.toml").read_text()
    assert 'const VERSION = "co-shell-v8.70.0"' in (ROOT / "frontend" / "sw.js").read_text()
    assert "## v8.68.0 - Compare paint colors" in (ROOT / "README.md").read_text()
    kb = (ROOT / "backend" / "knowledge" / "readme_features.md").read_text()
    assert "v8.68.0 - Compare paint colors" in kb
    assert "/v1/paint-compare" in (ROOT / "backend" / "knowledge" / "architecture.md").read_text()
