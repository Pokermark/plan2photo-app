"""Phase 38 Layers 2 and 3 (v8.25.0 / v8.26.1).

Layer 2 - a sketch, photo or PDF plan page (Rendering tab drag and drop / file or camera picker / instructions box, or attached in
Ask AI) is read by the app's own AI model into the Layer 1 fields; what was read and what was guessed is listed; the pictures are
kept as Job Photos; nothing renders until the person confirms the draft.
Layer 3 - what the render service can't build becomes a custom render request for Chief of Staff (requested -> in_progress ->
delivered). The app has no outbound email, so Chief of Staff polls GET /v1/custom-renders?status=open; an owner-only route
uploads the finished render into the job's photos.

The render service (rendering._call) and the AI provider (ai._http_post) are MOCKED."""
import base64
import io
import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.services import ai_assistant as ai
from backend.services import render_reference as rr
from backend.services import rendering
from tests.conftest import TINY_PNG_B64
from tests.test_phase38_freeform_render import FakeService, pm_session  # noqa: F401  (fixture re-export)

ROOT = Path(__file__).resolve().parent.parent
PW = {"owner": ("owner@demo.local", "Demo-Owner-2026"), "pm": ("pm@demo.local", "Demo-PM-2026"),
      "superintendent": ("super@demo.local", "Demo-Super-2026"), "field": ("field@demo.local", "Demo-Field-2026")}
PNG = base64.b64decode(TINY_PNG_B64)
READ = {"scene_type": "exterior_commercial",
        "options": {"building_type": "metal shop", "shop_width_ft": "40'", "shop_length_ft": 60, "roof_pitch": "6/12",
                    "facade_color": "sage green", "trim_color": "dark bronze", "roll_up_doors": 2},
        "read": ["width 40 ft (front dimension)", "length 60 ft (side dimension)", "roof 6/12 (note on the sketch)",
                 "2 roll-up doors on the gable end"],
        "guessed": ["eave height left at the standard 14 ft"], "unclear": ["window count"], "cannot_build": []}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k in ("XAI_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "ARCH_RENDER_URL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("ARCH_RENDER_API_KEY", "test-key")
    monkeypatch.setenv("XAI_API_KEY", "test-xai")
    rendering.clear_cache()


class FakeVision:
    def __init__(self, monkeypatch, reply=None):
        self.calls, self.reply = [], reply or READ
        monkeypatch.setattr(ai, "_http_post", self)

    def __call__(self, url, headers, payload, timeout=60):
        self.calls.append(payload)
        return {"choices": [{"message": {"content": "Here you go:\n" + json.dumps(self.reply)}}]}


@pytest.fixture()
def login(seeded, monkeypatch):
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "true")
    from backend.api.main import app
    clients = []

    def _login(role):
        c = TestClient(app)
        c.__enter__()
        clients.append(c)
        u, pw = PW[role]
        assert c.post("/v1/auth/login", json={"username": u, "password": pw}).status_code == 200
        return c
    yield _login
    for c in clients:
        c.__exit__(None, None, None)


def a_job(c):
    return c.get("/v1/jobs").json()[0]


def photos(c, job_id):
    r = c.get(f"/v1/job-photos?job_id={job_id}").json()
    return r["photos"] if isinstance(r, dict) else r


# ----------------------------------------------------------------------------- Layer 2
def test_sketch_is_read_into_fields_listed_and_kept_as_a_job_photo(login, monkeypatch):
    svc, vis = FakeService(monkeypatch), FakeVision(monkeypatch)
    pm = login("pm")
    job = a_job(pm)
    r = pm.post("/v1/renders/reference", data={"job_id": str(job["id"]), "instructions": "midday please"},
                files=[("files", ("sketch.png", PNG, "image/png"))])
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["scene_type"] == "exterior_commercial" and d["provider"] == "grok"
    assert d["options"]["building_type"] == "metal_shop" and d["options"]["shop_width_ft"] == 40.0
    assert d["options"]["roof_pitch"] == 6.0 and d["options"]["facade_color"] == "#9AA88E"
    assert d["read"][0].startswith("width 40 ft") and d["guessed"] == ["eave height left at the standard 14 ft"]
    assert d["unclear"] == ["window count"]
    for needle in ("Draft rendering (1280x720", "sage green", "width 40 ft (front dimension)", "eave height left"):
        assert needle in d["summary"], needle
    # the picture went to the model with vision, and the instructions with it
    msg = vis.calls[0]["messages"][0]["content"]
    assert msg[0]["type"] == "image_url" and msg[0]["image_url"]["url"].startswith("data:image/png;base64,")
    assert "midday please" in msg[-1]["text"]
    # kept the way the app keeps job pictures
    ref = d["references"][0]
    ph = [x for x in photos(pm, job["id"]) if x["id"] == ref["photo_id"]]
    assert ph and ph[0]["caption"].startswith("Rendering reference") and ph[0]["category"] == "other"
    assert pm.get(ref["image_url"]).status_code == 200
    assert svc.posts() == []                                                    # nothing rendered


def test_bad_values_are_dropped_with_a_note_not_the_whole_read(login, monkeypatch):
    FakeService(monkeypatch)
    bad = json.loads(json.dumps(READ)); bad["options"]["shop_width_ft"] = 9999; bad["options"]["facade_color"] = "plaid"
    FakeVision(monkeypatch, bad)
    pm = login("pm")
    d = pm.post("/v1/renders/reference", data={"job_id": str(a_job(pm)["id"])},
                files=[("files", ("s.png", PNG, "image/png"))]).json()
    assert d["options"]["roof_pitch"] == 6.0 and "facade_color" not in d["options"]
    assert d["options"]["shop_width_ft"] == 150.0                                 # held to the service's range, and said so
    assert any("150" in n for n in d["notes"]) and any("left out facade_color" in n for n in d["notes"])


def test_instructions_alone_work_and_nothing_at_all_is_refused(login, monkeypatch):
    FakeService(monkeypatch); vis = FakeVision(monkeypatch)
    pm = login("pm")
    jid = str(a_job(pm)["id"])
    d = pm.post("/v1/renders/reference", data={"job_id": jid, "instructions": "40 by 60 metal shop"}).json()
    assert d["options"]["building_type"] == "metal_shop" and d["references"] == []
    assert all(p["type"] == "text" for p in vis.calls[0]["messages"][0]["content"])
    r = pm.post("/v1/renders/reference", data={"job_id": jid})
    assert r.status_code in (400, 422) and "sketch" in r.text


def test_not_a_picture_is_refused(login, monkeypatch):
    FakeService(monkeypatch); FakeVision(monkeypatch)
    pm = login("pm")
    r = pm.post("/v1/renders/reference", data={"job_id": str(a_job(pm)["id"])},
                files=[("files", ("x.txt", b"hello there", "text/plain"))])
    assert r.status_code in (400, 413, 415, 422)


@pytest.mark.skipif(not shutil.which("pdftoppm"), reason="poppler-utils not installed here (it is in the Dockerfile)")
def test_pdf_plan_page_becomes_a_png_page(login, monkeypatch):
    from PIL import Image
    FakeService(monkeypatch); vis = FakeVision(monkeypatch)
    buf = io.BytesIO()
    Image.new("RGB", (300, 200), "white").save(buf, "PDF")
    pm = login("pm")
    d = pm.post("/v1/renders/reference", data={"job_id": str(a_job(pm)["id"])},
                files=[("files", ("plans.pdf", buf.getvalue(), "application/pdf"))]).json()
    assert d["references"][0]["kind"].startswith("plan page")
    assert vis.calls[0]["messages"][0]["content"][0]["image_url"]["url"].startswith("data:image/png;base64,")


def test_pdf_without_poppler_says_so(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    with pytest.raises(Exception) as e:
        rr.to_image("plans.pdf", b"%PDF-1.4 nothing")
    assert "PDF" in str(e.value)


def test_reading_follows_the_rendering_roles(login, monkeypatch):
    FakeService(monkeypatch); FakeVision(monkeypatch)
    for role in ("superintendent", "field"):
        c = login(role)
        jobs = c.get("/v1/jobs").json()
        jid = str(jobs[0]["id"]) if jobs else "1"
        assert c.post("/v1/renders/reference", data={"job_id": jid, "instructions": "a shop"}).status_code == 403, role


def test_frontend_has_drop_zone_picker_camera_instructions_and_chat_attach():
    html = (ROOT / "frontend" / "index.html").read_text()
    js = (ROOT / "frontend" / "rendering.js").read_text()
    dr = (ROOT / "frontend" / "ai_drawer.js").read_text()
    assert 'id="rnDrop"' in html and 'id="rnRefText"' in html and 'id="rnRefRead"' in html
    assert 'id="rnRefFiles" accept="image/*,application/pdf" multiple' in html
    assert 'accept="image/*" capture="environment"' in html
    assert 'id="aiAttach"' in html and 'data-perm="renders.create"' in html and 'id="aiAttachIn" accept="image/*,application/pdf"' in html
    assert '"drop"' in js and "/v1/renders/reference" in js and "Confirm &amp; make Draft" in js
    assert "/v1/renders/reference" in dr and "reference_photo_id" in dr
    assert "poppler-utils" in (ROOT / "Dockerfile").read_text()
    D = (ROOT / "frontend" / "i18n_dict.js").read_text()
    for en in ("Written instructions (optional)", "Read & fill the fields", "Confirm & make Draft", "Read from the picture",
               "Guessed - check these", "Custom render requests", "Send to Chief of Staff"):
        assert json.dumps(en, ensure_ascii=False) + ":" in D, en


# ----------------------------------------------------------------------------- Layer 3
def test_ai_offers_chief_of_staff_and_confirm_creates_the_request(pm_session, monkeypatch):
    FakeService(monkeypatch)
    s, p, job = pm_session
    assert "request_custom_render" in ai.tools_for(p)
    res = ai.run_tool(s, p, "grok", "request_custom_render", {
        "job_id": job.id, "title": "Shop with a cupola and a curved porch roof", "view": "front three-quarter",
        "scene_type": "exterior_commercial", "parameters": {"width": "40 ft", "walls": "sage green"},
        "cannot_build": ["cupola", "curved porch roof"], "notes": "client likes barn look"})
    s.commit()
    pa = res["pending"]
    for needle in ("Chief of Staff", "cupola; curved porch roof", "width: 40 ft", "front three-quarter", job.job_number):
        assert needle in (pa["detail"] or pa["summary"]), needle
    from backend import models as m
    assert s.scalars(select(m.CustomRenderRequest)).all() == []                  # nothing until Confirm
    out = ai.confirm_action(s, p, pa["action_id"], True)
    s.commit()
    r = out["result"]
    assert r["status"] == "requested" and r["channel"] == "ai" and r["cannot_build"] == ["cupola", "curved porch roof"]
    assert r["brief"]["job"]["id"] == job.id and r["brief"]["parameters"]["walls"] == "sage green"


def test_superintendent_and_field_have_no_custom_render_tool(seeded):
    from backend.auth import Principal
    for role in ("superintendent", "field"):
        p = Principal(kind="user", role=role, company_id=1, user_id=None, display_name=role,
                      permissions=frozenset({"renders.view"} if role == "superintendent" else set()))
        assert "request_custom_render" not in ai.tools_for(p)


def test_custom_request_lifecycle_polling_and_owner_only_delivery(login, monkeypatch):
    FakeService(monkeypatch); FakeVision(monkeypatch)
    pm, owner, sup = login("pm"), login("owner"), login("superintendent")
    job = a_job(pm)
    ref = pm.post("/v1/renders/reference", data={"job_id": str(job["id"])},
                  files=[("files", ("sketch.png", PNG, "image/png"))]).json()["references"][0]["photo_id"]
    r = pm.post("/v1/custom-renders", json={"job_id": job["id"], "title": "Shop with a cupola", "cannot_build": ["cupola"],
                                            "parameters": {"shop_width_ft": 40}, "reference_photo_ids": [ref, 999999]})
    assert r.status_code == 201, r.text
    c = r.json()
    assert c["status"] == "requested" and c["reference_photo_ids"] == [ref] and c["brief"]["reference_images"]
    rid = c["id"]
    lst = owner.get("/v1/custom-renders?status=open").json()
    assert [x["id"] for x in lst["requests"]] == [rid] and lst["open"] == 1 and "polling" in lst["notification"]
    assert sup.get("/v1/custom-renders?status=open").status_code == 200           # look-only can see
    assert sup.post("/v1/custom-renders", json={"job_id": job["id"], "title": "x"}).status_code == 403
    assert owner.patch(f"/v1/custom-renders/{rid}", json={"status": "in_progress", "note": "modeling now"}).json()["status"] == "in_progress"
    assert pm.post(f"/v1/custom-renders/{rid}/deliver", files={"image": ("done.png", PNG, "image/png")}).status_code == 403
    d = owner.post(f"/v1/custom-renders/{rid}/deliver", data={"note": "final"}, files={"image": ("done.png", PNG, "image/png")})
    assert d.status_code == 200, d.text
    d = d.json()
    assert d["status"] == "delivered" and d["delivered_photo_id"] and d["delivered_at"]
    ph = [x for x in photos(owner, job["id"]) if x["id"] == d["delivered_photo_id"]]
    assert ph and "custom" in ph[0]["caption"]
    assert owner.get("/v1/custom-renders?status=open").json()["requests"] == []
    assert owner.patch(f"/v1/custom-renders/{rid}", json={"status": "in_progress"}).status_code == 409


def test_service_key_polls_and_delivers(seeded, monkeypatch):
    FakeService(monkeypatch)
    monkeypatch.setenv("CONTRACTOR_OPS_API_KEY", "svc-test-key")
    from backend import models as m
    from backend.api.main import app
    from backend.database import SessionLocal
    s = SessionLocal()
    job = s.scalar(select(m.Job))
    cid, jid = job.company_id, job.id
    s.close()
    H = {"X-API-Key": "svc-test-key", "X-Company-Id": str(cid)}
    with TestClient(app) as c:
        rid = c.post("/v1/custom-renders", headers=H, json={"job_id": jid, "title": "Porch with curved roof"}).json()["id"]
        assert [x["id"] for x in c.get("/v1/custom-renders?status=open", headers=H).json()["requests"]] == [rid]
        assert c.get("/v1/custom-renders?status=open").status_code == 401 or c.get("/v1/custom-renders?status=open", headers={"X-API-Key": "nope", "X-Company-Id": str(cid)}).status_code == 401
        d = c.post(f"/v1/custom-renders/{rid}/deliver", headers=H, files={"image": ("done.png", PNG, "image/png")}).json()
        assert d["status"] == "delivered"


def test_rendering_tab_lists_requests_in_both_languages():
    js = (ROOT / "frontend" / "rendering.js").read_text()
    assert "/v1/custom-renders?status=all&job_id=" in js and '"/v1/custom-renders"' in js
    D = (ROOT / "frontend" / "i18n_dict.js").read_text()
    for en in ("In progress", "Delivered", "Requested", "No custom render requests for this job."):
        assert json.dumps(en) + ":" in D, en


def test_wall_color_the_model_reported_but_forgot_to_set_is_filled_in(login, monkeypatch):
    FakeService(monkeypatch)
    forgot = json.loads(json.dumps(READ))
    forgot["options"].pop("facade_color")
    forgot["colors"] = {"walls": "ocean blue", "roof": "galvalume", "trim": None}
    FakeVision(monkeypatch, forgot)
    pm = login("pm")
    d = pm.post("/v1/renders/reference", data={"job_id": str(a_job(pm)["id"])}, files=[("files", ("s.png", PNG, "image/png"))]).json()
    assert d["options"]["facade_color"] == "ocean_blue" and d["options"]["trim_color"] == "dark_bronze"      # trim stays as read
    assert d["options"].get("roof_color") == "galvalume"
