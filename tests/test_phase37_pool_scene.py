"""Phase 37 (v8.21.0): Backyard pool & landscape scene in the Rendering tab.

The render service is MOCKED (rendering._call). Its presets are the GET /v1/presets answer of arch-render-plugin v0.5.0
(the real answer of the live service right after the v0.5.0 deploy), saved on Dec 14, 2026 in tests/fixtures/render_presets_v0_5_0.json. No real renders run."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from backend.services import rendering
from test_phase35_rendering import FakeService, a_job, login  # noqa: F401  (login is a pytest fixture)

ROOT = Path(__file__).resolve().parent.parent
PRESETS5 = json.loads((Path(__file__).parent / "fixtures" / "render_presets_v0_5_0.json").read_text())
POOL = PRESETS5["scene_types"]["backyard_pool"]


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k in ("XAI_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "ARCH_RENDER_API_KEY", "ARCH_RENDER_URL"):
        monkeypatch.delenv(k, raising=False)
    rendering.clear_cache()


def _pool_scene(client):
    o = client.get("/v1/renders/options").json()
    assert o["ok"], o
    return o, next(s for s in o["scenes"] if s["key"] == "backyard_pool")


def test_pool_scene_dropdowns_and_groups(login, monkeypatch):
    monkeypatch.setenv("ARCH_RENDER_API_KEY", "test-key")
    FakeService(monkeypatch, presets=PRESETS5)
    o, pool = _pool_scene(login("pm"))
    assert {s["key"] for s in o["scenes"]} == set(PRESETS5["scene_types"])
    assert pool["label"] == "Backyard - Pool & landscape" and pool["kind"] == "exterior"
    f = {x["name"]: x for x in pool["fields"]}
    for name in ("pool_shape", "pool_feature", "interior_finish", "waterline_tile", "coping", "deck_material",
                 "rock_feature", "retaining_wall", "landscaping_density", "bed_cover", "time_of_day", "camera_preset"):
        assert [x["value"] for x in f[name]["options"]] == POOL["options"][name], name
    assert {x["value"] for x in f["pool_shape"]["options"]} == {"rectangle", "freeform", "l_shape"}
    assert {x["value"] for x in f["rock_feature"]["options"]} >= {"boulders", "rock_waterfall", "grotto"}
    assert f["pool_feature"]["label"] == "Spa / tanning ledge" and f["rock_feature"]["label"] == "Rocks / grotto"
    groups = {name: x["group"] for name, x in f.items()}
    assert groups["pool_shape"] == groups["coping"] == groups["pool_length_ft"] == "Pool"
    assert groups["deck_material"] == groups["retaining_wall"] == groups["deck_width_ft"] == "Hardscape & rocks"
    assert groups["landscaping_density"] == groups["bed_cover"] == "Landscaping"
    assert groups["time_of_day"] == groups["camera_preset"] == "Camera & light"
    order = [x["group"] for x in pool["fields"]]
    assert order.index("Pool") < order.index("Hardscape & rocks") < order.index("Landscaping") < order.index("Camera & light")
    pl = POOL["json_schema"]["properties"]["pool_length_ft"]
    assert f["pool_length_ft"]["kind"] == "number" and (f["pool_length_ft"]["min"], f["pool_length_ft"]["max"]) == (pl["minimum"], pl["maximum"])
    assert not {"resolution_x", "resolution_y", "samples", "device"} & set(f)
    assert any("backyard pool scene" in n for n in o["not_supported"])
    # the older exterior scene keeps its own groups
    ext = {x["name"]: x for x in next(s for s in o["scenes"] if s["key"] == "exterior_gulf_coast")["fields"]}
    assert ext["time_of_day"]["group"] == "Camera & light" and "Pool" not in {x["group"] for x in ext.values()}


def test_pool_draft_sends_the_picked_options_at_draft_size(login, monkeypatch):
    monkeypatch.setenv("ARCH_RENDER_API_KEY", "test-key")
    svc = FakeService(monkeypatch, presets=PRESETS5)
    pm = login("pm")
    opts = {"pool_shape": "l_shape", "pool_feature": "spa_and_ledge", "rock_feature": "grotto", "retaining_wall": "stacked_stone",
            "deck_material": "travertine_pavers", "bed_cover": "pine_straw", "landscaping_density": "lush", "time_of_day": "dusk"}
    d = pm.post("/v1/renders/draft", json={"job_id": a_job(pm)["id"], "scene_type": "backyard_pool", "options": opts})
    assert d.status_code == 200, d.text
    sent = svc.posts()[0]
    assert sent["scene_type"] == "backyard_pool"
    spec = sent["spec"]
    assert (spec["resolution_x"], spec["resolution_y"]) == (800, 450)
    for k, v in opts.items():
        assert spec[k] == v, k


def test_pool_bad_options_refused_before_sending(login, monkeypatch):
    monkeypatch.setenv("ARCH_RENDER_API_KEY", "test-key")
    svc = FakeService(monkeypatch, presets=PRESETS5)
    pm = login("pm")
    jid = a_job(pm)["id"]
    for opts in ({"pool_shape": "kidney"}, {"rock_feature": "volcano"}, {"bed_cover": "astroturf"}):
        r = pm.post("/v1/renders/draft", json={"job_id": jid, "scene_type": "backyard_pool", "options": opts})
        assert r.status_code == 422 and "pick one" in r.json()["detail"], (opts, r.text)
    assert svc.posts() == []


def test_pool_spanish_labels():
    d = (ROOT / "frontend" / "i18n_dict.js").read_text()
    for en, es in (("Backyard - Pool & landscape", "Patio - piscina y paisajismo"), ("Pool", "Piscina"),
                   ("Hardscape & rocks", "Pisos exteriores y rocas"), ("Grotto", "Gruta"), ("Pine straw", "Paja de pino"),
                   ("Retaining wall", "Muro de contención")):
        assert f'"{en}": "{es}"' in d
    assert d.count('"Low":') == 1 and d.count('"High":') == 1 and d.count('"Lawn style":') == 1
