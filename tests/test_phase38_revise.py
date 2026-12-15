"""Phase 38 (v8.26.1): Revise draft - 'Changes to make' under Current draft (typed changes + optional marked-up photo -> a new draft)."""
import copy
import json
from pathlib import Path

import pytest

from backend import models as m
from backend.database import SessionLocal
from backend.services import render_params as rp
from backend.services import rendering
from tests import test_phase38_freeform_render as base
from tests.test_phase38_freeform_render import FakeService
from tests.test_phase38_layers23 import FakeVision, PNG, a_job, login  # noqa: F401

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k in ("XAI_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "ARCH_RENDER_URL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("ARCH_RENDER_API_KEY", "test-key")
    monkeypatch.setenv("XAI_API_KEY", "test-xai")
    rendering.clear_cache()


def _draft(c, jid, opts):
    r = c.post("/v1/renders/draft", json={"job_id": jid, "scene_type": "exterior_gulf_coast", "options": opts})
    assert r.status_code in (200, 201), r.text
    return r.json()


def test_revise_makes_a_new_draft_from_the_old_settings_plus_the_changes(login, monkeypatch):
    svc = FakeService(monkeypatch)
    vis = FakeVision(monkeypatch, {"options": {"roof_metal": "bronze", "time_of_day": "golden hour"},
                                   "changed": ["roof: darker (bronze)", "lighting: golden hour"], "cannot_build": ["palm trees on the street"], "unclear": []})
    pm = login("pm"); jid = a_job(pm)["id"]
    old = _draft(pm, jid, {"stories": "2"})
    r = pm.post(f"/v1/renders/{old['id']}/revise", data={"changes": "darker roof, golden hour, add palm trees on the street"})
    assert r.status_code == 200, r.text
    d = r.json()
    new = d["render"]
    assert new["id"] != old["id"] and new["stage"] == "draft" and d["revision_of"] == old["id"]
    assert new["options"]["roof_metal"] == "bronze" and new["options"].get("stories") in ("2", 2)       # old settings kept
    assert d["changed"][0].startswith("roof") and d["cannot_build"] == ["palm trees on the street"]
    assert new["note"].startswith(f"Revision of #{old['id']}: darker roof")
    ids = [x["id"] for x in pm.get(f"/v1/renders?job_id={jid}").json()["renders"]]
    assert old["id"] in ids and new["id"] in ids                                        # the earlier draft stays
    sent = vis.calls[0]["messages"][0]["content"][-1]["text"]
    assert "darker roof" in sent and "stories" in sent                                 # the current settings went along
    assert len(svc.posts()) == 2 and svc.posts()[1]["spec"]["quality"] == "draft"      # never a final


def test_marked_up_photo_is_saved_and_sent_and_needs_something(login, monkeypatch):
    FakeService(monkeypatch)
    vis = FakeVision(monkeypatch, {"options": {"time_of_day": "dusk"}, "changed": ["lighting: dusk"], "cannot_build": []})
    pm = login("pm"); jid = a_job(pm)["id"]
    old = _draft(pm, jid, {})
    assert pm.post(f"/v1/renders/{old['id']}/revise", data={"changes": ""}).status_code in (400, 422)
    r = pm.post(f"/v1/renders/{old['id']}/revise", data={"changes": ""}, files=[("files", ("marked.png", PNG, "image/png"))])
    assert r.status_code == 200, r.text
    ref = r.json()["references"][0]
    ph = pm.get(f"/v1/job-photos?job_id={jid}").json()
    ph = ph["photos"] if isinstance(ph, dict) else ph
    assert any(x["id"] == ref["photo_id"] and x["caption"].startswith("Rendering revision") for x in ph)
    assert vis.calls[0]["messages"][0]["content"][0]["type"] == "image_url"


def test_nothing_changeable_is_said_plainly_and_no_draft_is_made(login, monkeypatch):
    svc = FakeService(monkeypatch)
    FakeVision(monkeypatch, {"options": {}, "changed": [], "cannot_build": ["a cupola"]})
    pm = login("pm"); jid = a_job(pm)["id"]
    old = _draft(pm, jid, {})
    r = pm.post(f"/v1/renders/{old['id']}/revise", data={"changes": "add a cupola"})
    assert r.status_code in (400, 422) and "cupola" in r.text
    assert len(svc.posts()) == 1


def test_revise_follows_rendering_roles_and_company(login, monkeypatch):
    FakeService(monkeypatch); FakeVision(monkeypatch, {"options": {"time_of_day": "dusk"}, "changed": ["x"]})
    pm, sup = login("pm"), login("superintendent")
    old = _draft(pm, a_job(pm)["id"], {})
    assert sup.post(f"/v1/renders/{old['id']}/revise", data={"changes": "dusk"}).status_code == 403
    assert pm.post("/v1/renders/99999/revise", data={"changes": "dusk"}).status_code == 404


def _with_roof_material(monkeypatch):
    p = copy.deepcopy(base.PRESETS)
    props = p["scene_types"]["exterior_gulf_coast"]["json_schema"]["properties"]
    props["roof_material"] = {"default": "metal", "enum": ["metal", "architectural_asphalt_shingle"], "title": "Roof Material", "type": "string"}
    monkeypatch.setattr(base, "PRESETS", p)
    return p


@pytest.mark.parametrize("words", ["comp shingle", "composition shingles", "asphalt", "architectural shingle", "Comp Shingle roof"])
def test_comp_shingle_words_map_onto_the_roof_material_option_when_the_service_has_it(monkeypatch, words):
    p = _with_roof_material(monkeypatch)
    n = rp.normalize(p, "exterior_gulf_coast", {"roof_material": words})
    assert n["options"]["roof_material"] == "architectural_asphalt_shingle"
    assert rp.normalize(p, "exterior_gulf_coast", {"roof_material": "metal"})["options"]["roof_material"] == "metal"


def test_without_that_option_a_shingle_request_is_not_swapped_for_a_metal_color(login, monkeypatch):
    FakeService(monkeypatch)
    vis = FakeVision(monkeypatch, {"options": {}, "changed": [], "cannot_build": ["composition shingle roof (only metal roofs are offered)"]})
    pm = login("pm")
    old = _draft(pm, a_job(pm)["id"], {})
    r = pm.post(f"/v1/renders/{old['id']}/revise", data={"changes": "change roof to comp shingle"})
    assert r.status_code in (400, 422) and "shingle" in r.text
    assert "do NOT" in vis.calls[0]["messages"][0]["content"][-1]["text"]


def test_revise_box_is_under_current_draft_in_both_languages():
    js = (ROOT / "frontend" / "rendering.js").read_text()
    D = (ROOT / "frontend" / "i18n_dict.js").read_text()
    cur = js[js.index("function renderCurrent"):js.index("function renderGallery")]
    assert 'id="rnRevText"' in cur and "Changes to make" in cur and "Preview changes" in cur and "e.g. darker roof, add palm trees, make the door red" in cur
    assert 'id="rnRevFile"' in cur and "/revise" in js and "still in the Gallery" in cur
    for en in ("Changes to make", "Revise draft", "Preview changes", "📎 Attach a marked-up photo", "Revision started", "Draft revised"):
        assert json.dumps(en, ensure_ascii=False) + ":" in D, en


def test_reader_uses_grok_only_and_never_calls_claude(login, monkeypatch):
    from backend.services import ai_assistant as ai
    FakeService(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-claude")      # v8.26.1: Grok only - the Claude key is never used
    monkeypatch.setenv("XAI_API_KEY", "test-xai")
    seen = []

    def post(url, headers, payload, timeout=60):
        seen.append(url)
        if "anthropic" in url:
            raise ai.AIError("model retired (404)", 502)
        return {"choices": [{"message": {"content": json.dumps({"scene_type": "exterior_commercial", "options": {"building_type": "metal shop"}, "read": ["x"]})}}]}
    monkeypatch.setattr(ai, "_http_post", post)
    pm = login("pm")
    r = pm.post("/v1/renders/reference", data={"job_id": str(a_job(pm)["id"]), "provider": "claude", "instructions": "a metal shop"})
    assert r.status_code == 200, r.text
    assert r.json()["provider"] == "grok" and seen and not any("anthropic" in u for u in seen) and r.json()["options"]["building_type"] == "metal_shop"
    monkeypatch.delenv("XAI_API_KEY")                          # Grok missing: a clear error, no Claude fallback
    r = pm.post("/v1/renders/reference", data={"job_id": str(a_job(pm)["id"]), "provider": "claude", "instructions": "a metal shop"})
    assert r.status_code >= 400 and "Grok" in r.text and not any("anthropic" in u for u in seen)
