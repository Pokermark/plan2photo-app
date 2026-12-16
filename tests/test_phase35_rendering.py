"""Phase 35 (v8.19.0): Rendering tab - drafts first, Full HD final only from an approved finished draft, dropdowns from the
render service's own presets, permissions (Save right), render log, job photos copy, optional Ask AI hook.

The render service is MOCKED here (rendering._call). Its presets are the real GET /v1/presets answer of the live
arch-render-plugin v0.3.0 service, saved on Dec 14, 2026 in tests/fixtures/render_presets_v0_3_0.json. No real renders run."""
import base64
import copy
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.services import ai_assistant as ai
from backend.services import operations as ops
from backend.services import rendering

PW = {"owner": ("owner@demo.local", "Demo-Owner-2026"), "pm": ("pm@demo.local", "Demo-PM-2026"),
      "bookkeeper": ("bookkeeper@demo.local", "Demo-Books-2026"), "superintendent": ("super@demo.local", "Demo-Super-2026"),
      "field": ("field@demo.local", "Demo-Field-2026")}
ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
PRESETS = json.loads((Path(__file__).parent / "fixtures" / "render_presets_v0_3_0.json").read_text())
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFBQIAX8jx0gAAAABJRU5ErkJggg==")


class FakeService:
    """Stands in for the arch-render-plugin API: records every call; statuses advance only when the test says so."""
    def __init__(self, monkeypatch, presets=None):
        self.calls, self.jobs, self.n, self.presets = [], {}, 0, presets or PRESETS
        self.fail_post = None
        monkeypatch.setattr(rendering, "_call", self)
        rendering.clear_cache()

    def __call__(self, method, path, payload=None, raw=False, timeout=30):
        self.calls.append((method, path, copy.deepcopy(payload)))
        if path == "/v1/presets":
            return copy.deepcopy(self.presets)
        if method == "POST" and path == "/v1/renders":
            if self.fail_post:
                raise self.fail_post
            self.n += 1
            jid = f"svc{self.n}"
            self.jobs[jid] = {"job_id": jid, "scene_type": payload["scene_type"], "status": "queued", "spec": payload["spec"]}
            return dict(self.jobs[jid])
        jid = path.split("/")[3]
        if jid not in self.jobs:
            raise ops.NotFoundError("gone")
        if raw:
            return (PNG, "image/png")
        return dict(self.jobs[jid])

    def posts(self):
        return [c[2] for c in self.calls if c[0] == "POST" and c[1] == "/v1/renders"]     # v8.24.0: not the spec check

    def set(self, jid, status, **kw):
        self.jobs[jid].update(status=status, **kw)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k in ("XAI_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "ARCH_RENDER_API_KEY", "ARCH_RENDER_URL"):
        monkeypatch.delenv(k, raising=False)
    rendering.clear_cache()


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


def a_job(client):
    return client.get("/v1/jobs").json()[0]


EXT = {"time_of_day": "golden_hour", "stories": "2", "double_gallery": "true", "house_width_ft": "44",
       "siding_color": "sage", "camera_preset": "front_three_quarter"}


def test_no_key_clear_message_and_nothing_sent(login, monkeypatch):
    svc = FakeService(monkeypatch)
    pm = login("pm")
    o = pm.get("/v1/renders/options").json()
    assert o["configured"] is False and o["ok"] is False and "ARCH_RENDER_API_KEY" in o["message"] and o["scenes"] == []
    r = pm.post("/v1/renders/draft", json={"job_id": a_job(pm)["id"], "scene_type": "exterior_gulf_coast"})
    assert r.status_code == 503 and "ARCH_RENDER_API_KEY" in r.json()["detail"] and "Nothing was rendered" in r.json()["detail"]
    assert svc.calls == []


def test_dropdowns_come_from_the_service_presets(login, monkeypatch):
    monkeypatch.setenv("ARCH_RENDER_API_KEY", "test-key")
    FakeService(monkeypatch)
    o = login("pm").get("/v1/renders/options").json()
    assert o["ok"] and {s["key"] for s in o["scenes"]} == set(PRESETS["scene_types"])
    ext = next(s for s in o["scenes"] if s["key"] == "exterior_gulf_coast")
    f = {x["name"]: x for x in ext["fields"]}
    assert [x["value"] for x in f["time_of_day"]["options"]] == PRESETS["scene_types"]["exterior_gulf_coast"]["options"]["time_of_day"]
    assert not {"resolution_x", "resolution_y", "samples", "device"} & set(f)          # the draft / final size is ours
    hw = PRESETS["scene_types"]["exterior_gulf_coast"]["json_schema"]["properties"]["house_width_ft"]
    assert f["house_width_ft"]["kind"] == "number" and (f["house_width_ft"]["min"], f["house_width_ft"]["max"]) == (hw["minimum"], hw["maximum"])
    assert f["siding_color"]["kind"] == "color" and {x["value"] for x in f["siding_color"]["options"]} == set(PRESETS["named_colors"])
    assert f["seed"]["label"] == "Variation number" and ext["label"] == "Exterior - Gulf Coast home"
    kit = {x["name"]: x for x in next(s for s in o["scenes"] if s["key"] == "interior_kitchen")["fields"]}
    names = PRESETS["curated_assets"]["lighting"] if "lighting" in PRESETS["curated_assets"] else {}
    if "LT1" in names:
        assert any(x["label"] == "LT1 - " + names["LT1"]["name"] for x in kit["pendant_asset"]["options"])
    assert o["stages"] == {"draft": "1280x720", "final": "1920x1080"} and o["not_supported"]


def test_draft_then_approved_final_only(login, monkeypatch):
    monkeypatch.setenv("ARCH_RENDER_API_KEY", "test-key")
    svc = FakeService(monkeypatch)
    pm = login("pm")
    job = a_job(pm)
    d = pm.post("/v1/renders/draft", json={"job_id": job["id"], "scene_type": "exterior_gulf_coast", "options": EXT, "note": "Front view for the owner"})
    assert d.status_code == 200, d.text
    d = d.json()
    sent = svc.posts()[0]
    assert sent["scene_type"] == "exterior_gulf_coast" and sent["sync"] is False
    spec = sent["spec"]
    assert (spec["resolution_x"], spec["resolution_y"], spec["samples"]) == (1280, 720, 16)
    assert "quality" not in spec and "adaptive_threshold" not in spec       # the live v0.3.0 schema has neither
    assert spec["stories"] == 2 and spec["double_gallery"] is True and spec["house_width_ft"] == 44 and spec["siding_color"] == "sage"
    assert d["stage"] == "draft" and d["status"] == "queued" and d["created_by"] and d["width"] == 1280
    # no final before the draft is finished and looked at
    assert pm.post(f"/v1/renders/{d['id']}/approve").status_code == 409
    svc.set("svc1", "running")
    assert pm.get(f"/v1/renders/{d['id']}").json()["status"] == "running"
    assert pm.get(f"/v1/renders/{d['id']}/image").status_code == 409
    svc.set("svc1", "succeeded", render_seconds=12.5)
    g = pm.get(f"/v1/renders/{d['id']}").json()
    assert g["status"] == "succeeded" and g["render_seconds"] == 12.5 and g["image_url"] and g["final"] is None
    img = pm.get(f"/v1/renders/{d['id']}/image?download=1")
    assert img.status_code == 200 and img.content == PNG and img.headers["content-disposition"].startswith("attachment")
    # approve -> final with the SAME options at Full HD
    f = pm.post(f"/v1/renders/{d['id']}/approve")
    assert f.status_code == 200, f.text
    f = f.json()
    fspec = svc.posts()[1]["spec"]
    assert (fspec["resolution_x"], fspec["resolution_y"], fspec["samples"]) == (1920, 1080, 128)
    assert {k: v for k, v in fspec.items() if k not in ("resolution_x", "resolution_y", "samples")} == \
           {k: v for k, v in spec.items() if k not in ("resolution_x", "resolution_y", "samples")}
    assert f["stage"] == "final" and f["draft_id"] == d["id"]
    assert pm.post(f"/v1/renders/{d['id']}/approve").status_code == 409          # one final per draft
    assert pm.post(f"/v1/renders/{f['id']}/approve").status_code == 422          # a final can't be approved again
    svc.set("svc2", "succeeded", render_seconds=301.0)
    lst = pm.get(f"/v1/renders?job_id={job['id']}").json()
    fin = next(r for r in lst["renders"] if r["stage"] == "final")
    assert fin["status"] == "succeeded" and fin["photo_id"] and lst["pending"] == 0
    drf = next(r for r in lst["renders"] if r["stage"] == "draft")
    assert drf["final"]["id"] == fin["id"] and drf["approved_by"]
    # the final is in the job's photos
    ph = pm.get(f"/v1/job-photos/{fin['photo_id']}/image")
    assert ph.status_code == 200 and ph.content == PNG
    # render log: who rendered what and when
    acts = [a["action"] for a in pm.get(f"/v1/renders/activity?job_id={job['id']}").json()]
    for a in ("render.draft", "render.done", "render.approve", "render.final", "render.saved"):
        assert a in acts, a
    assert all(a["actor"] for a in pm.get("/v1/renders/activity").json())


def test_bad_options_are_refused_before_anything_is_sent(login, monkeypatch):
    monkeypatch.setenv("ARCH_RENDER_API_KEY", "test-key")
    svc = FakeService(monkeypatch)
    pm = login("pm")
    jid = a_job(pm)["id"]
    for opts, msg in (({"time_of_day": "midnight"}, "pick one"), ({"house_width_ft": "500"}, "between"),
                      ({"pool": "yes"}, "not an option"), ({"siding_color": "plaid"}, "color")):
        r = pm.post("/v1/renders/draft", json={"job_id": jid, "scene_type": "exterior_gulf_coast", "options": opts})
        assert r.status_code == 422 and msg in r.json()["detail"], (opts, r.text)
    assert pm.post("/v1/renders/draft", json={"job_id": jid, "scene_type": "office_tower"}).status_code == 422
    assert svc.posts() == []
    svc.fail_post = ops.ValidationError("The render service refused these options: x")
    assert pm.post("/v1/renders/draft", json={"job_id": jid, "scene_type": "interior_kitchen"}).status_code == 422


def test_failed_and_lost_renders(login, monkeypatch):
    monkeypatch.setenv("ARCH_RENDER_API_KEY", "test-key")
    svc = FakeService(monkeypatch)
    pm = login("pm")
    jid = a_job(pm)["id"]
    d1 = pm.post("/v1/renders/draft", json={"job_id": jid, "scene_type": "interior_bathroom"}).json()
    svc.set("svc1", "failed", error="Blender crashed")
    g = pm.get(f"/v1/renders/{d1['id']}").json()
    assert g["status"] == "failed" and "Blender crashed" in g["error"]
    assert pm.post(f"/v1/renders/{d1['id']}/approve").status_code == 409
    d2 = pm.post("/v1/renders/draft", json={"job_id": jid, "scene_type": "interior_living_room"}).json()
    del svc.jobs["svc2"]                                                   # service redeployed and forgot it
    assert "lost" in pm.get(f"/v1/renders/{d2['id']}").json()["error"]
    assert "render.failed" in [a["action"] for a in pm.get("/v1/renders/activity").json()]


def test_newer_service_quality_field_is_used(login, monkeypatch):
    monkeypatch.setenv("ARCH_RENDER_API_KEY", "test-key")
    pre = copy.deepcopy(PRESETS)
    pre["scene_types"]["interior_kitchen"]["json_schema"]["properties"]["quality"] = {"type": "string", "enum": ["draft", "preview", "final"]}
    svc = FakeService(monkeypatch, pre)
    pm = login("pm")
    pm.post("/v1/renders/draft", json={"job_id": a_job(pm)["id"], "scene_type": "interior_kitchen", "options": {"quality": "final"}})
    assert svc.posts()[0]["spec"]["quality"] == "draft"                    # a user can't sneak a final in as a draft


def test_permissions_follow_security_groups(login, monkeypatch):
    monkeypatch.setenv("ARCH_RENDER_API_KEY", "test-key")
    FakeService(monkeypatch)
    sup, bk, pm, owner = login("superintendent"), login("bookkeeper"), login("pm"), login("owner")
    jid = a_job(owner)["id"]
    assert sup.get("/v1/renders").status_code == 200 and bk.get("/v1/renders").status_code == 200
    assert sup.post("/v1/renders/draft", json={"job_id": jid, "scene_type": "interior_kitchen"}).status_code == 403
    assert bk.post("/v1/renders/draft", json={"job_id": jid, "scene_type": "interior_kitchen"}).status_code == 403
    fld = login("field")
    assert fld.get("/v1/renders").status_code == 403
    assert pm.post("/v1/renders/draft", json={"job_id": jid, "scene_type": "interior_kitchen"}).status_code == 200
    g = next(x for x in owner.get("/v1/security").json()["groups"] if x.get("role_template") == "pm")
    assert owner.patch(f"/v1/security/groups/{g['id']}", json={"save": False}).status_code == 200
    pm2 = login("pm")
    assert pm2.post("/v1/renders/draft", json={"job_id": jid, "scene_type": "interior_kitchen"}).status_code == 403
    assert pm2.get("/v1/renders").status_code == 200                       # can still look
    assert owner.post("/v1/renders/draft", json={"job_id": jid, "scene_type": "interior_kitchen"}).status_code == 200


def test_ask_ai_can_only_propose_a_draft(login, monkeypatch):
    monkeypatch.setenv("ARCH_RENDER_API_KEY", "test-key")
    svc = FakeService(monkeypatch)
    pm = login("pm")
    from backend import models as m
    from backend.auth import Principal
    from backend.database import SessionLocal
    from backend.services import security
    with SessionLocal() as s:
        u = s.scalar(select(m.UserAccount).where(m.UserAccount.role == "pm"))
        p = Principal(kind="user", role="pm", company_id=u.company_id, user_id=u.id, display_name=u.display_name,
                      permissions=security.effective_permissions(s, u))
        assert {"render_options", "request_render_draft"} <= set(ai.tools_for(p))
        assert not [t for t in ai.TOOLS if "render" in t and "final" in t]          # no AI path to a final
        opts = ai.run_tool(s, p, "grok", "render_options", {"scene_type": "exterior_gulf_coast"})["result"]
        assert opts["connected"] and opts["scenes"][0]["options"]["time_of_day"] == PRESETS["scene_types"]["exterior_gulf_coast"]["options"]["time_of_day"]
        job = s.scalar(select(m.Job).where(m.Job.company_id == u.company_id))
        res = ai.run_tool(s, p, "grok", "request_render_draft", {"job": job.job_number, "scene_type": "exterior_gulf_coast",
                                                                    "options": {"time_of_day": "morning"}})
        s.commit()
        pa = res["pending"]
        card = pa.get("detail") or pa["summary"]                                   # v8.24.0: full card text in detail
        assert "Draft rendering (1280x720" in pa["summary"] and "Approve & make Final" in card and svc.posts() == []
    r = pm.post("/v1/ai/confirm", json={"action_id": pa["action_id"], "approve": True}).json()
    assert r["status"] == "executed" and svc.posts()[0]["spec"]["time_of_day"] == "morning"
    row = pm.get("/v1/renders").json()["renders"][0]
    assert row["channel"] == "ai" and row["stage"] == "draft"


def test_frontend_spanish_version_and_hook():
    js = (FRONTEND / "rendering.js").read_text()
    for needle in ("/v1/renders/options", "/v1/renders/draft", "/approve", "Make Draft", "Approve &amp; make Final", "/v1/renders/activity", "download_url"):
        assert needle in js or needle in (FRONTEND / "index.html").read_text(), needle
    html = (FRONTEND / "index.html").read_text()
    assert 'id="tab-rendering"' in html and 'data-perm="renders.view"' in html and "/rendering.js" in html
    sw = (FRONTEND / "sw.js").read_text()
    assert "co-shell-v8.66.0" in sw and '"/rendering.js"' in sw
    d = (FRONTEND / "i18n_dict.js").read_text()
    for en, es in (("Make Draft", "Hacer borrador"), ("Current draft", "Borrador actual"), ("Render log", "Registro de renderizados"),
                   ("✓ Approve & make Final", "✓ Aprobar y hacer versión final")):
        assert f'"{en}": "{es}"' in d
    from backend import __version__
    assert __version__ == "8.66.0"
    src = (ROOT / "backend" / "services" / "ai_assistant.py").read_text()
    assert "from . import ai_render" in src and "Nothing is registered for it yet" not in src
    from backend.services.security import ITEM_RIGHT
    assert ITEM_RIGHT["renders.create"] == "save" and ITEM_RIGHT["renders.view"] is None
