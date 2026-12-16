"""v8.43.0 Plan from photos: plan JSON cleaning (measurements win, overlaps resolved, openings kept on walls), SVG + PNG drawing
with the disclaimer, room edits + redraw, render-spec handoff + plugin export, tester isolation + cap. Grok is mocked (no network)."""
from __future__ import annotations

import io

import pytest
from PIL import Image

from backend.services import plan_photos as svc
from tests.test_phase35_rendering import login, a_job  # noqa: F401
from tests.test_v830_tester_feedback import mk_tester, as_user

RAW = {"rooms": [{"name": "Living Room", "type": "living", "x": 0, "y": 0, "width": 16, "depth": 13, "basis": "scaled"},
                 {"name": "Kitchen", "type": "kitchen", "x": 15, "y": 0, "width": 12, "depth": 11},      # 1 ft overlap
                 {"name": "Bedroom", "type": "bedroom", "x": 0, "y": 13, "width": 12, "depth": 12},
                 {"name": "Bath", "type": "bathroom", "x": 12, "y": 13, "width": 8, "depth": 6}],
       "doors": [{"room": "Living Room", "wall": "S", "offset": 14, "width": 3, "to": "exterior"},
                 {"room": "bath", "wall": "w", "offset": 99, "width": 2.5}],
       "windows": [{"room": "Kitchen", "wall": "N", "offset": 4, "width": 3}, {"room": "Nowhere", "wall": "N"}],
       "fixtures": [{"room": "Kitchen", "type": "Sink", "wall": "N"}], "exterior": {"width_ft": 32, "depth_ft": 25},
       "notes": ["kitchen scaled from the range"], "unclear": []}


def _jpg(color=(180, 170, 160)):
    b = io.BytesIO()
    Image.new("RGB", (800, 600), color).save(b, "JPEG")
    return b.getvalue()


def test_measurements_parse_and_win():
    m = svc.parse_measurements("Living room 14x18, kitchen 12' 6\" x 13; master bedroom: 14 by 15 ft, ceiling 9 ft")
    assert m["ceiling_ft"] == 9.0
    assert {"name": "kitchen", "width": 12.5, "depth": 13.0} in m["rooms"] and len(m["rooms"]) == 3
    p = svc.clean_plan(RAW, "living room 14x18, ceiling 9 ft")
    lr = p["rooms"][0]
    assert (lr["width"], lr["depth"], lr["basis"]) == (18, 14, "measured")      # orientation kept (wider than deep)
    assert all(r["ceiling_ft"] == 9.0 for r in p["rooms"])
    assert p["disclaimer"] == "Approximate, not for construction"


def test_overlaps_resolved_openings_clamped_walls():
    p = svc.clean_plan(RAW)
    rs = p["rooms"]
    assert not any(svc._overlap(a, b) for i, a in enumerate(rs) for b in rs[i + 1:])
    bath_door = [d for d in p["doors"] if d["room"] == "r4"][0]
    assert bath_door["wall"] == "W" and bath_door["offset"] + bath_door["width"] <= 6.0
    assert len(p["windows"]) == 1 and p["fixtures"][0]["type"] == "sink"
    kinds = {w["kind"] for w in p["walls"]}
    assert kinds == {"interior", "exterior"}
    assert p["footprint"]["area_sqft"] == pytest.approx(16 * 13 + 12 * 11 + 12 * 12 + 8 * 6)


def test_drawings_have_disclaimer_labels_and_door_swings():
    p = svc.clean_plan(RAW)
    svg = svc.to_svg(p, "Test")
    assert "APPROXIMATE, NOT FOR CONSTRUCTION" in svg and "LIVING ROOM" in svg and "<path d=\"M" in svg
    assert "16'-0&quot;" in svg
    png = svc.to_png(p, "Test")
    im = Image.open(io.BytesIO(png))
    assert im.format == "PNG" and im.width >= 900


def test_edits_and_render_spec():
    p = svc.clean_plan(RAW)
    p2 = svc.apply_edits(p, [{"id": "r2", "name": "Kitchen / Dining", "width": 15}, {"id": "r4", "delete": True}])
    k = p2["rooms"][1]
    assert k["name"] == "Kitchen / Dining" and k["width"] == 15 and k["basis"] == "measured"
    assert len(p2["rooms"]) == 3 and not [d for d in p2["doors"] if d["room"] == "r4"]
    sp = svc.render_spec(p2, "r2")
    assert sp["scene_type"] == "interior_kitchen" and sp["options"]["room_width_ft"] == 15 and sp["options"]["room_depth_ft"] == 11
    ext = svc.render_spec(p2)
    assert ext["scene_type"] == "exterior_gulf_coast" and ext["options"]["house_width_ft"] == 32
    tiny = svc.apply_edits(p, [{"id": "r4", "width": 5, "depth": 5}])
    assert svc.render_spec(tiny, "r4")["clamped"]                                # under the renderer's 10 ft minimum -> noted
    ex = svc.export(p2)
    assert ex["render_requests"][-1]["scene_type"] == "exterior_gulf_coast"


@pytest.fixture()
def grok(monkeypatch):
    monkeypatch.setenv("PLAN_READING", "single")   # this test checks the one-call reading's cost
    calls = []
    monkeypatch.setattr(svc, "grok_available", lambda: True)

    def fake(prompt, images):
        calls.append((prompt, len(images)))
        return RAW, {"model": "grok-test", "tokens_in": 12000, "tokens_out": 3000}
    monkeypatch.setattr(svc, "_ask_grok", fake)
    return calls


def test_api_create_edit_draw_export(login, grok):
    o = login("owner")
    jid = a_job(o)["id"]
    assert o.get("/v1/plan-photos/options").json()["max_photos"] == 12
    r = o.post("/v1/plan-photos", data={"job_id": str(jid), "measurements": "living room 14x18", "name": "Smith house"},
               files=[("photos", ("a.jpg", _jpg(), "image/jpeg")), ("photos", ("b.jpg", _jpg((90, 90, 90)), "image/jpeg")),
                      ("sketch", ("s.jpg", _jpg((250, 250, 250)), "image/jpeg"))])
    assert r.status_code == 201, r.text
    d = r.json()
    assert d["photo_count"] == 2 and d["has_sketch"] and d["cost_usd"] == pytest.approx(0.081)
    assert grok[0][1] == 3 and "living room 14x18" in grok[0][0] and "hand sketch" in grok[0][0]
    assert o.get(d["png_url"]).headers["content-type"] == "image/png"
    assert "NOT FOR CONSTRUCTION" in o.get(d["svg_url"]).text
    e = o.patch(f"/v1/plan-photos/{d['id']}", json={"rooms": [{"id": "r3", "name": "Primary Bedroom", "width": 13}]})
    assert e.status_code == 200 and e.json()["plan"]["rooms"][2]["name"] == "Primary Bedroom" and e.json()["edits"] == 1
    sp = o.get(f"/v1/plan-photos/{d['id']}/render-spec?room=r2").json()
    assert sp["scene_type"] == "interior_kitchen" and sp["job_id"] == jid
    assert o.get(f"/v1/plan-photos/{d['id']}/export.json").json()["render_requests"]
    assert [x["id"] for x in o.get(f"/v1/plan-photos?job_id={jid}").json()["plans"]] == [d["id"]]
    too_many = [("photos", (f"{i}.jpg", _jpg(), "image/jpeg")) for i in range(13)]
    assert o.post("/v1/plan-photos", data={"job_id": str(jid)}, files=too_many).status_code in (400, 422)
    assert o.post("/v1/plan-photos", data={"job_id": str(jid)}).status_code in (400, 422)


def test_no_grok_key_clear_message(login, monkeypatch):
    monkeypatch.setattr(svc, "grok_available", lambda: False)
    o = login("owner")
    r = o.post("/v1/plan-photos", data={"job_id": str(a_job(o)["id"])}, files=[("photos", ("a.jpg", _jpg(), "image/jpeg"))])
    assert r.status_code == 503 and "XAI_API_KEY" in r.text


def test_testers_own_plans_only_and_cap(login, grok):
    o = login("owner")
    mk_tester(o, "designer9@example.com", cap=1)
    t = as_user("designer9@example.com", "Tester-Pass-1")
    proj = t.post("/v1/tester/projects", json={"name": "My test house"})
    assert proj.status_code == 201, proj.text
    pid = proj.json()["id"]
    company_job = a_job(o)["id"]
    # a tester can't use a company job
    assert t.post("/v1/plan-photos", data={"job_id": str(company_job)}, files=[("photos", ("a.jpg", _jpg(), "image/jpeg"))]).status_code in (403, 404)
    r = t.post("/v1/plan-photos", data={"job_id": str(pid)}, files=[("photos", ("a.jpg", _jpg(), "image/jpeg"))])
    assert r.status_code == 201, r.text
    tid = r.json()["id"]
    assert t.get("/v1/tester/me").json()["used"] == 1
    # v8.65.0: the monthly cap is no longer enforced; the rolling-window draft limit is
    r2 = t.post("/v1/plan-photos", data={"job_id": str(pid)}, files=[("photos", ("a.jpg", _jpg(), "image/jpeg"))])
    assert r2.status_code == 201, r2.text
    me_id = t.get("/v1/auth/me").json()
    uid = [x["id"] for x in o.get("/v1/render-feedback/testers").json()["testers"] if x["email"] == "designer9@example.com"][0]
    assert o.patch(f"/v1/render-feedback/testers/{uid}", json={"window_draft_cap": 2}).status_code == 200
    r3 = t.post("/v1/plan-photos", data={"job_id": str(pid)}, files=[("photos", ("a.jpg", _jpg(), "image/jpeg"))])
    assert r3.status_code == 409 and "Thanks for putting Plan2Photo through its paces!" in r3.text
    # company logins never see the tester's plan, the tester never sees company plans
    oc = o.post("/v1/plan-photos", data={"job_id": str(company_job)}, files=[("photos", ("a.jpg", _jpg(), "image/jpeg"))]).json()
    assert o.get(f"/v1/plan-photos/{tid}").status_code == 404
    assert t.get(f"/v1/plan-photos/{oc['id']}").status_code == 404
    assert sorted(x["id"] for x in t.get("/v1/plan-photos").json()["plans"]) == sorted([tid, r2.json()["id"]])
    assert tid not in [x["id"] for x in o.get("/v1/plan-photos").json()["plans"]]
    assert t.get("/v1/jobs").status_code == 403


def test_frontend_wired():
    from pathlib import Path
    fe = Path(__file__).resolve().parent.parent / "frontend"
    assert '<script src="/plan_photos.js"></script>' in (fe / "index.html").read_text()
    js = (fe / "plan_photos.js").read_text()
    assert "Plan from photos" in js and "/v1/plan-photos" in js and "render-spec" in js
    assert "window.RenderForm" in (fe / "rendering.js").read_text()
    assert '"/plan_photos.js"' in (fe / "sw.js").read_text()
