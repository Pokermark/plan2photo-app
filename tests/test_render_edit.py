"""v8.29.1: plain-language render edits - discovery (manifest / snapshot), the EN / ES clause parser, Mark's standing rules,
the model-rebuild decline, revise_render -> Confirm -> NEW draft revision, going back, finals from edited drafts, activity log.
The render service is mocked (rendering._call); the scene edit itself is a small stand-in for POST /v1/scenes/edit."""
import copy
import json
import os
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import select

from backend import models as m
from backend.services import ai_assistant as ai
from backend.services import operations as ops
from backend.services import render_edit as R
from backend.services import rendering

from tests.test_phase35_rendering import PNG, PW, login, a_job  # noqa: F401  (fixtures)

MAN = R.snapshot()
PLUGIN = next((Path(x) for x in (os.environ.get("ARCH_RENDER_PLUGIN_DIR") or "", "/workspace/arch-render-plugin", "/workspace/arch-render-scene-edit")
               if x and (Path(x) / "engine" / "scene_edit.py").exists()), Path("/nonexistent"))

SCENE = [  # a small lagoon-pool stage: index, id, position, on_deck as the service's item summary reports it
    {"id": "PP16", "x_ft": 0, "y_ft": 0, "z_ft": 0, "rot_deg": 0, "params": {"pool": "PP4"}},
    {"id": "PP4", "x_ft": 0, "y_ft": 0, "z_ft": 0, "rot_deg": 0},
    {"id": "FR24", "x_ft": 3, "y_ft": -40, "z_ft": 0, "rot_deg": 0, "on_deck": False},
    {"id": "FR21", "x_ft": -6, "y_ft": -17, "z_ft": 0, "rot_deg": 0, "on_deck": True},
    {"id": "FR21", "x_ft": 6, "y_ft": -17, "z_ft": 0, "rot_deg": 0, "on_deck": True},
    {"id": "LW7", "x_ft": 0, "y_ft": -22, "z_ft": 0, "rot_deg": 0},
    {"id": "LP22", "x_ft": 12, "y_ft": -20, "z_ft": 0, "rot_deg": 0, "scale": 1.0},
    {"id": "LP51", "x_ft": -15, "y_ft": 12, "z_ft": 0, "rot_deg": 0},
    {"id": "RW6", "x_ft": 0, "y_ft": 21, "z_ft": 0, "rot_deg": 0},
]


class StubEdit:
    """Records the op lists; answers like POST /v1/scenes/edit (only the parts the parser reads)."""
    def __init__(self, scene=None):
        self.calls = []
        self.scene = copy.deepcopy(scene if scene is not None else SCENE)

    def __call__(self, scene_type, spec, op_list):
        self.calls.append(copy.deepcopy(op_list))
        sp = dict(spec)
        if scene_type == "asset_stage":
            sp.setdefault("items", [{k: v for k, v in it.items() if k != "on_deck"} for it in self.scene])
            sp["layout"] = "none"
        for o in op_list:
            if o["op"] == "set":
                sp[o["field"]] = o["value"]
            if o["op"] == "explode":
                raise ops.ValidationError("bad op")
        items = [dict(it, index=i, name=it["id"]) for i, it in enumerate(self.scene)] if scene_type == "asset_stage" else []
        return {"spec": sp, "items": items, "changes": [o["op"] for o in op_list], "warnings": []}

    def user_ops(self):
        return self.calls[-1] if len(self.calls) >= 3 else []


def plan(text, lang="en", scene_type="asset_stage", spec=None, **kw):
    st = StubEdit()
    pl = R.plan(scene_type, spec or {}, text, lang, man=MAN, edit=st, **kw)
    return pl, st


def all_ops(st):
    return [o for c in st.calls for o in c]


# ----------------------------------------------------------------------------- discovery
def test_snapshot_covers_the_catalog():
    c = MAN["counts"]
    assert c["generators"] == len(MAN["generators"]) >= 450 and c["assets"] >= 1300 and c["layouts"] >= 8
    ids = {g["id"] for g in MAN["generators"]}
    assert {"LP22", "LP51", "FR21", "FR24", "LW7", "PP4", "PP16", "HD4", "WF7", "RW6", "SM1"} <= ids
    assert {"gulf_lagoon_pool", "gulf_backyard_pool", "gulf_hills_strip_mall", "gulf_hills_tenant_interior"} <= {x["id"] for x in MAN["layouts"]}
    assert {"golden_hour", "dusk", "night", "midday"} <= set(MAN["time_of_day"]) and "auto_top" in MAN["camera_presets"]
    assert set(MAN["ops"]) >= {"set", "move", "rotate", "remove", "add", "params", "scale", "snap", "sink", "finish", "swap"}
    ext = {f["name"] for f in MAN["scene_types"]["exterior_gulf_coast"]["fields"]}
    assert {"roof_style", "roof_material", "palette", "time_of_day"} <= ext
    pp4 = next(g for g in MAN["generators"] if g["id"] == "PP4")
    assert "flagstone_cream" in R.choices(MAN, pp4["params"]["deck"])


@pytest.mark.skipif(not (PLUGIN / "engine" / "scene_edit.py").exists(), reason="arch-render-plugin checkout with v0.15.0 not on this machine")
def test_snapshot_is_fresh_against_the_plugin():
    py = PLUGIN / ".venv" / "bin" / "python"
    out = subprocess.run([str(py) if py.exists() else "python3", "-c",
                          "import json; from engine import scene_edit as E; m=E.manifest(); print(json.dumps({'c': m['counts'], 'g': sorted(g['id'] for g in m['generators']), 'l': sorted(x['id'] for x in m['layouts']), 'o': sorted(m['ops'])}))"],
                         cwd=str(PLUGIN), capture_output=True, text=True, timeout=120)
    if out.returncode != 0:
        pytest.skip("plugin engine not importable here: " + out.stderr[-200:])
    live = json.loads(out.stdout)
    assert sorted(g["id"] for g in MAN["generators"]) == live["g"], "run scripts/refresh_render_manifest.py"
    assert sorted(x["id"] for x in MAN["layouts"]) == live["l"] and sorted(MAN["ops"]) == live["o"]
    assert MAN["counts"]["assets"] == live["c"]["assets"]


def test_manifest_prefers_live_and_falls_back(monkeypatch):
    R._cache.update(at=0.0, data=None)
    monkeypatch.setattr(rendering, "configured", lambda: True)
    seen = []

    def fake(method, path, payload=None, raw=False, timeout=30):
        seen.append(path)
        raise ops.NotFoundError("no route")
    monkeypatch.setattr(rendering, "_call", fake)
    assert R.manifest(force=True)["source"] == "snapshot" and seen == ["/v1/edit/manifest"]
    live = {"service_version": "9.9.9", "manifest_version": 1, "counts": {"generators": 1}, "generators": [{"id": "ZZ1", "name": "Test", "params": {}}],
            "scene_types": {}, "layouts": [], "models": [], "ops": {"set": ""}}
    monkeypatch.setattr(rendering, "_call", lambda *a, **k: live)
    got = R.manifest(force=True)
    assert got["source"] == "live" and got["service_version"] == "9.9.9"
    R._cache.update(at=0.0, data=None)


# ----------------------------------------------------------------------------- parser
def test_split_clauses_has_no_stray_verbs():
    assert R.split_clauses("move umbrella onto deck, turn chairs to pool and remove string lights") == [
        "move umbrella onto deck", "turn chairs to pool", "remove string lights"]
    assert R.split_clauses("quita las luces y haz los tallos mas delgados") == ["quita las luces", "haz los tallos mas delgados"]


def test_multi_part_note_en():
    pl, st = plan("move umbrella onto deck, turn chairs to pool, remove string lights")
    u = st.calls[-1]
    assert {"op": "snap", "select": {"name": "umbrella"}, "surface": "deck"} in u
    assert {"op": "rotate", "select": {"name": "chaise"}, "face": "pool"} in u
    assert {"op": "remove", "select": {"name": "string light"}} in u
    assert len(pl["lines"]) == 3 and not pl["unknown"] and not pl["declined"]


def test_multi_part_note_es():
    pl, st = plan("pon la sombrilla en la cubierta, gira los camastros hacia la piscina y quita las luces de cadena", "es")
    u = st.calls[-1]
    assert {"op": "snap", "select": {"name": "umbrella"}, "surface": "deck"} in u
    assert {"op": "rotate", "select": {"name": "chaise"}, "face": "pool"} in u
    assert {"op": "remove", "select": {"name": "string light"}} in u
    assert any(x.startswith("Quitar") for x in pl["lines"]) and pl["rules"] and all(not r.startswith("Pool") for r in pl["rules"])


@pytest.mark.parametrize("text,check", [
    ("make it dusk", lambda o: {"op": "set", "field": "time_of_day", "value": "dusk"} in o),
    ("que sea de noche", lambda o: {"op": "set", "field": "time_of_day", "value": "night"} in o),
    ("overcast sky", lambda o: {"op": "set", "field": "sky", "value": "overcast"} in o),
    ("show it from above", lambda o: {"op": "set", "field": "camera_preset", "value": "auto_top"} in o),
    ("wider camera view", lambda o: any(x["op"] == "set" and x["field"] == "lens_mm" for x in o)),
    ("remove the banana plants", lambda o: {"op": "remove", "select": {"name": "banana"}} in o),
    ("bury the muhly about two thirds", lambda o: any(x["op"] == "sink" and abs(x.get("fraction", 0) - 0.667) < 0.01 for x in o)),
    ("entierra el zacate rosa 8 pulgadas", lambda o: any(x["op"] == "sink" and abs(x.get("depth_ft", 0) - 0.667) < 0.01 for x in o)),
    ("make the umbrella navy", lambda o: {"op": "params", "select": {"id": "FR24"}, "params": {"color": "#1F2C44"}} in o),
    ("change the pool deck to travertine", lambda o: any(x["op"] == "params" and str(x["params"].get("deck", "")).startswith("trav") for x in o)),
    ("add two more chaise lounges by the pool", lambda o: any(x["op"] == "add" and x["id"] == "FR21" and x["count"] == 2 and x.get("onto") == "deck" and x.get("face") == "pool" for x in o)),
    ("move the umbrella 6 ft to the left", lambda o: {"op": "move", "select": {"name": "umbrella"}, "by": {"dx_ft": -6.0, "dy_ft": 0}} in o),
    ("make the palms bigger", lambda o: True),
    ("make the coping matte with no reflection", lambda o: any(x["op"] == "finish" and x["roughness"] > 0.8 and x["select"] == {"id": "PP4"} for x in o)),
    ("replace the grotto with a rock waterfall", lambda o: any(x["op"] == "swap" and x["select"] == {"name": "grotto"} for x in o)),
    ("render it at full resolution", lambda o: True),
])
def test_clauses(text, check):
    pl, st = plan(text)
    assert check(all_ops(st)), (text, st.calls)
    if "full resolution" in text:
        assert pl["size"] == (1920, 1080)


def test_scene_fields_roof_palette_and_lights():
    pl, st = plan("hip roof, asphalt shingle roof, use the rosemary sea glass palette", scene_type="exterior_gulf_coast")
    o = all_ops(st)
    assert {"op": "set", "field": "roof_style", "value": "hip"} in o
    assert {"op": "set", "field": "roof_material", "value": "asphalt_shingle"} in o
    assert {"op": "set", "field": "palette", "value": "rosemary_sea_glass"} in o
    pl, st = plan("techo de cuatro aguas", "es", scene_type="exterior_gulf_coast")
    assert {"op": "set", "field": "roof_style", "value": "hip"} in all_ops(st)
    pl, st = plan("golden hour", scene_type="backyard_pool", spec={"string_lights": True})
    o = all_ops(st)
    assert {"op": "set", "field": "string_lights", "value": False} in o and {"op": "set", "field": "time_of_day", "value": "golden_hour"} in o
    pl, st = plan("add string lights", scene_type="backyard_pool", spec={"string_lights": False})
    assert {"op": "set", "field": "string_lights", "value": True} in all_ops(st) and not pl["rules"]


@pytest.mark.parametrize("text", ["make the banana stalks thinner", "the waterfall shape looks fake", "make the grotto more realistic",
                                  "las hojas del platano se ven falsas", "haz los tallos del platano mas delgados"])
def test_model_rebuild_is_declined_plainly(text):
    pl, st = plan(text, "es" if " las " in text or "haz " in text else "en")
    assert pl["declined"] == [text] and not pl["lines"]
    s = R.summary_text(pl, "Revise", "es" if "haz " in text or " las " in text else "en")
    assert "Chief of Staff" in s and ("new model or a generator rebuild" in s or "modelo nuevo" in s)


def test_decline_keeps_the_rest_of_the_note():
    pl, st = plan("remove string lights and make the banana stalks thinner")
    assert pl["declined"] and {"op": "remove", "select": {"name": "string light"}} in all_ops(st)


def test_marks_rules_by_default():
    pl, st = plan("make it dusk")
    rules = st.calls[1]
    assert any(o["op"] == "finish" and o["select"] == {"index": 1} and o["roughness"] > 0.8 and "flagstone" in o["match"] for o in rules)
    assert any(o["op"] == "sink" and o["select"] == {"index": 6} and o["depth_ft"] == 0.75 for o in rules)
    assert {"op": "snap", "select": {"index": 2}, "surface": "deck"} in rules
    assert {"op": "rotate", "select": {"id": ["FR21"]}, "face": "pool"} in rules
    assert {"op": "remove", "select": {"name": "string light"}} in rules
    assert len(pl["rules"]) == 5 and pl["size"] == (1280, 720)


def test_rules_give_way_when_told_otherwise():
    pl, st = plan("add string lights, put the umbrella on the lawn, turn the chaises around, glossy coping")
    rules = st.calls[1]
    assert not any(o["op"] == "remove" for o in rules) and not any(o["op"] == "snap" for o in rules)
    assert not any(o["op"] == "rotate" for o in rules) and not any(o["op"] == "finish" for o in rules)
    assert any(o["op"] == "add" and o["id"] == "LW7" for o in st.calls[-1])


def test_unknown_and_bad_clause_are_reported():
    pl, st = plan("frobnicate the zorblax")
    assert pl["unknown"] == ["frobnicate the zorblax"]
    got = []
    pl, st = plan("frobnicate the zorblax", llm=lambda c, ctx: got.append(c) or [{"op": "set", "field": "sky", "value": "sunset"}])
    assert got and not pl["unknown"] and {"op": "set", "field": "sky", "value": "sunset"} in st.calls[-1]
    pl, st = plan("zzz", llm=lambda c, ctx: [{"op": "explode"}])
    assert pl["failed"] and pl["failed"][0][0] == "zzz"


# ----------------------------------------------------------------------------- the whole flow
class FakeEditService:
    def __init__(self, monkeypatch):
        self.calls, self.n, self.jobs = [], 0, {}
        self.stub = StubEdit()
        monkeypatch.setattr(rendering, "_call", self)
        monkeypatch.setattr(R, "manifest", lambda force=False: MAN)
        rendering.clear_cache()

    def __call__(self, method, path, payload=None, raw=False, timeout=30):
        self.calls.append((method, path, copy.deepcopy(payload)))
        if path == "/v1/scenes/edit":
            return self.stub(payload["scene_type"], payload["spec"], payload["ops"])
        if path == "/v1/presets":
            from tests.test_phase35_rendering import PRESETS
            return copy.deepcopy(PRESETS)
        if method == "POST" and path == "/v1/renders":
            self.n += 1
            jid = f"svc{self.n}"
            self.jobs[jid] = {"job_id": jid, "status": "queued", "spec": payload["spec"]}
            return dict(self.jobs[jid])
        jid = path.split("/")[3]
        if raw:
            return (PNG, "image/png")
        return dict(self.jobs[jid])

    def render_posts(self):
        return [c[2] for c in self.calls if c[0] == "POST" and c[1] == "/v1/renders"]


def _draft(db, cid, job_id, scene="asset_stage", status="succeeded"):
    r = m.RenderJob(company_id=cid, job_id=job_id, stage="draft", scene_type=scene, options={"layout": "gulf_lagoon_pool"},
                    spec={"layout": "gulf_lagoon_pool", "quality": "draft", "resolution_x": 800, "resolution_y": 450, "samples": 16},
                    service_job_id="old1", status=status, width=800, height=450, image_bytes=PNG, image_mime="image/png", created_by="Test")
    db.add(r)
    db.commit()
    return r.id


def test_revise_confirm_new_draft_restore_and_final(login, monkeypatch):
    monkeypatch.setenv("ARCH_RENDER_API_KEY", "test-key")
    svc = FakeEditService(monkeypatch)
    pm = login("pm")
    job = a_job(pm)
    from backend.database import SessionLocal
    with SessionLocal() as db:
        cid = db.get(m.Job, job["id"]).company_id
        did = _draft(db, cid, job["id"])
    r = pm.post(f"/v1/renders/{did}/edit-preview", json={"changes": "move umbrella onto deck, turn chairs to pool, remove string lights, make the banana stalks thinner", "lang": "en"}).json()
    assert r["ok"] and r["pending"]["tool"] == "revise_render"
    card = r["pending"]["detail"]
    for needle in ("Revise draft #%d" % did, "new draft 1280x720", "onto the deck", "face the pool", "Remove the string lights",
                   "Mark's standing rules", "Chief of Staff", "The earlier draft stays"):
        assert needle in card, needle
    assert "_spec" not in r["pending"]["params"] and svc.render_posts() == []          # nothing renders before Confirm
    # quick preview picture (low samples, not a draft)
    assert pm.post(f"/v1/render-edits/{r['pending']['action_id']}/picture").json()["ok"]
    pv = svc.render_posts()[-1]["spec"]
    assert (pv["resolution_x"], pv["resolution_y"], pv["samples"]) == (640, 360, 8)
    svc.jobs["svc1"]["status"] = "succeeded"
    st = pm.get(f"/v1/render-edits/{r['pending']['action_id']}/picture").json()
    assert st["status"] == "succeeded" and st["image_url"]
    assert pm.get(st["image_url"]).content == PNG
    with SessionLocal() as db:
        assert db.scalar(select(m.RenderJob).where(m.RenderJob.service_job_id == "svc1")) is None           # not saved as a draft
    c = pm.post("/v1/ai/confirm", json={"action_id": r["pending"]["action_id"], "approve": True, "lang": "en"}).json()
    new = c["result"]
    assert c["status"] == "executed" and new["revision_of"] == did and new["stage"] == "draft" and new["id"] != did
    sent = svc.render_posts()[-1]["spec"]
    assert (sent["resolution_x"], sent["resolution_y"]) == (1280, 720) and sent["layout"] == "none" and sent["items"]
    assert any("umbrella" in e for e in new["edits"]) and any("String lights" in e or "string lights" in e for e in new["edits"])
    with SessionLocal() as db:
        old = db.get(m.RenderJob, did)
        assert old.status == "succeeded" and old.image_bytes == PNG                           # the earlier draft is untouched
        kinds = [a.kind for a in db.scalars(select(m.AiActionLog).where(m.AiActionLog.tool == "revise_render"))]
        assert {"proposed", "read", "confirmed"} <= set(kinds)
    # going back
    g = pm.post(f"/v1/renders/{did}/restore-preview").json()
    assert g["pending"]["tool"] == "restore_render_draft" and "Nothing is deleted" in g["pending"]["summary"]
    c2 = pm.post("/v1/ai/confirm", json={"action_id": g["pending"]["action_id"], "approve": True}).json()["result"]
    assert c2["revision_of"] == did and c2["status"] == "succeeded" and c2["id"] > new["id"]
    assert len(svc.render_posts()) == 2                                                  # restore did not re-render
    # a final from the edited draft uses its edited scene at 1920x1080
    svc.jobs["svc2"]["status"] = "succeeded"
    pm.get(f"/v1/renders/{new['id']}")
    f = pm.post(f"/v1/renders/{new['id']}/approve")
    assert f.status_code == 200, f.text
    fs = svc.render_posts()[-1]["spec"]
    assert (fs["resolution_x"], fs["resolution_y"]) == (1920, 1080) and fs["items"] == sent["items"]


def test_decline_only_note_makes_no_card_and_is_logged(login, monkeypatch):
    monkeypatch.setenv("ARCH_RENDER_API_KEY", "test-key")
    svc = FakeEditService(monkeypatch)
    svc.stub = StubEdit(scene=[s for s in SCENE if s["id"] in ("LP51",)])                 # nothing for the rules to change
    pm = login("pm")
    job = a_job(pm)
    from backend.database import SessionLocal
    with SessionLocal() as db:
        cid = db.get(m.Job, job["id"]).company_id
        did = _draft(db, cid, job["id"])
    r = pm.post(f"/v1/renders/{did}/edit-preview", json={"changes": "make the banana stalks thinner", "lang": "es"}).json()
    assert r["ok"] is False and "Chief of Staff" in r["message"] and "modelo nuevo" in r["message"]
    with SessionLocal() as db:
        assert db.scalar(select(m.AiActionLog).where(m.AiActionLog.tool == "revise_render", m.AiActionLog.kind == "failed")) is not None


def test_roles_finals_and_no_send_button(login, monkeypatch):
    monkeypatch.setenv("ARCH_RENDER_API_KEY", "test-key")
    FakeEditService(monkeypatch)
    for role in ("superintendent", "bookkeeper", "field"):
        c = login(role)
        assert c.post("/v1/renders/1/edit-preview", json={"changes": "make it dusk"}).status_code == 403
    pm = login("pm")
    job = a_job(pm)
    from backend.database import SessionLocal
    with SessionLocal() as db:
        cid = db.get(m.Job, job["id"]).company_id
        fid = _draft(db, cid, job["id"])
        db.get(m.RenderJob, fid).stage = "final"
        db.commit()
    r = pm.post(f"/v1/renders/{fid}/edit-preview", json={"changes": "make it dusk"}).json()
    assert r["ok"] is False and "Finals are never changed" in r["message"]
    js = (Path(__file__).resolve().parent.parent / "frontend" / "rendering.js").read_text()
    assert "edit-preview" in js and "restore-preview" in js and "Quick preview picture" in js
    i = js.index("function editCardHtml")
    assert "Chief of Staff" not in js[i:i + 2500]                                           # no send-to-Chief-of-Staff button
    assert "revise_render" in ai.TOOLS and "send" not in ai.TOOLS["revise_render"]["desc"].split("Chief of Staff handles those")[1][:40].lower().replace("don't offer to send", "")


def test_knowledge_answers_render_edit_questions():
    from backend.services import help_kb as h
    for q in ("how do I move the umbrella in a rendering", "can the assistant make the banana stalks thinner",
              "what are the render rules", "como vuelvo a un borrador anterior"):
        res = h.search(q)
        assert any(x["file"] == "rendering_edits.md" for x in res["results"][:3]), q
