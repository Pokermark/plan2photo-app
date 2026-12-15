"""Phase 38 (v8.26.1): Color scheme picker (palettes fill every color at once) + 'suggest colors from a photo'."""
import copy
import json
import re
from pathlib import Path

import pytest

from backend.services import color_schemes as cs
from backend.services import rendering
from tests import test_phase38_freeform_render as base
from tests.test_phase38_layers23 import FakeVision, PNG, a_job, login  # noqa: F401

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k in ("XAI_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "ARCH_RENDER_URL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("ARCH_RENDER_API_KEY", "test-key")
    monkeypatch.setenv("XAI_API_KEY", "test-xai")
    rendering.clear_cache()


def _scene(raw, key):
    return rendering._fields(raw["scene_types"][key], raw)


def test_built_in_schemes_fill_every_color_field_of_each_scene_and_are_valid():
    raw = copy.deepcopy(base.PRESETS)
    for key in ("exterior_commercial", "exterior_gulf_coast", "interior_commercial", "interior_kitchen", "interior_living_room"):
        fields = _scene(raw, key)
        sch = cs.schemes_for(key, fields, raw)
        assert len(sch) >= 6, key
        names = {f["name"] for f in fields}
        for s in sch:
            assert s["label"] and s["style"] and 1 <= len(s["swatches"]) <= 6 and s["source"] == "built-in"
            assert set(s["values"]) <= names, (key, s["key"])
    # the commercial exterior gets roof, wall, trim and accent surfaces in one go
    s = cs.schemes_for("exterior_commercial", _scene(raw, "exterior_commercial"), raw)[0]
    assert {"roof_color", "facade_color", "trim_color", "awning_color", "wainscot_color"} <= set(s["values"])
    # a preset-only metal roof (home exterior) gets the nearest preset
    g = cs.schemes_for("exterior_gulf_coast", _scene(raw, "exterior_gulf_coast"), raw)[0]
    assert g["values"]["roof_metal"] in ("standing_seam_charcoal", "galvalume", "bronze") and {"siding_color", "trim_color"} <= set(g["values"])
    assert cs.schemes_for("backyard_pool", _scene(raw, "backyard_pool"), raw) == []


def test_service_palettes_win_and_are_used_when_present_and_names_resolve():
    raw = copy.deepcopy(base.PRESETS)
    raw["color_schemes"] = {
        "gulf_dusk": {"label": "Gulf dusk", "style": "coastal", "colors": {"body": "#445566", "trim": "polar_white", "roof": "#222222", "door": "#AA0000"}},
        "list_form": {"name": "From a list", "colors": ["#112233", "#EEEEEE", "#333333", "#CC8800"]},
        "pool_only": {"label": "Pool only", "scenes": ["backyard_pool"], "colors": {"body": "#000000"}},
        "bad": {"label": "Bad", "colors": {"body": "not a color"}}}
    sch = cs.schemes_for("exterior_commercial", _scene(raw, "exterior_commercial"), raw)
    keys = [s["key"] for s in sch]
    assert keys[:2] == ["svc-gulf_dusk", "svc-list_form"] and "svc-pool_only" not in keys and "svc-bad" not in keys
    assert sch[0]["values"]["facade_color"] == "#445566" and sch[0]["values"]["trim_color"] == "#F0F0EA" and sch[0]["source"] == "service"
    assert sch[1]["values"]["roof_color"] == "#333333" and sch[1]["label"] == "From a list"
    assert any(k == "coastal_classic" for k in keys)                                  # built-ins still follow


def test_options_carry_schemes_per_scene(monkeypatch):
    base.FakeService(monkeypatch)
    o = rendering.options()
    for s in o["scenes"]:
        assert "schemes" in s
    assert next(s for s in o["scenes"] if s["key"] == "exterior_commercial")["schemes"]


def test_scheme_values_are_accepted_by_the_service_normalizer():
    from backend.services import render_params as rp
    raw = copy.deepcopy(base.PRESETS)
    sch = cs.schemes_for("exterior_commercial", _scene(raw, "exterior_commercial"), raw)[0]
    out = rp.normalize(raw, "exterior_commercial", {"building_type": "metal_shop", **sch["values"]})
    assert out["options"]["facade_color"].startswith("#") and not out["dropped"]   # roof / trim / wainscot belong to the metal shop


def test_photo_suggestion_returns_only_color_fields_and_says_what_drove_it(login, monkeypatch):
    base.FakeService(monkeypatch)
    vis = FakeVision(monkeypatch, {"scene_type": "exterior_commercial",
                                   "options": {"facade_color": "sage green", "trim_color": "#3B3129", "roof_color": "galvalume", "shop_width_ft": 99, "roll_up_doors": 3},
                                   "read": ["red brick stays; green complements it"], "guessed": ["roof stays light"]})
    pm = login("pm"); jid = a_job(pm)["id"]
    r = pm.post("/v1/renders/reference", data={"job_id": str(jid), "scene_type": "exterior_commercial", "suggest_colors": "1", "instructions": "Suggest a color scheme"},
                files=[("files", ("house.png", PNG, "image/png"))])
    assert r.status_code == 200, r.text
    d = r.json()
    assert set(d["options"]) <= {"facade_color", "trim_color", "roof_color"} and d["options"]["facade_color"] == "#9AA88E"
    assert d["read"] == ["red brick stays; green complements it"]
    assert "COLOR SCHEME MODE" in vis.calls[0]["messages"][0]["content"][-1]["text"]
    r2 = pm.post("/v1/renders/reference", data={"job_id": str(jid), "scene_type": "exterior_commercial", "instructions": "x"},
                 files=[("files", ("house.png", PNG, "image/png"))])
    assert "COLOR SCHEME MODE" not in vis.calls[1]["messages"][0]["content"][-1]["text"]      # only when asked


def test_frontend_color_scheme_picker_and_spanish():
    js = (ROOT / "frontend" / "rendering.js").read_text()
    ai = (ROOT / "frontend" / "ai_drawer.js").read_text()
    css = (ROOT / "frontend" / "styles.css").read_text()
    D = (ROOT / "frontend" / "i18n_dict.js").read_text()
    for needle in ("<legend>Color scheme</legend>", 'class="rnscheme"', 'class="rnstyle"', "aria-pressed", 'aria-label="Filter by style"', "rnstrip",
                   "R.scheme = x.key", "Object.assign({}, collect(), x.values)", 'id="rnSuggestFile"', 'fd.append("suggest_colors", "1")'):
        assert needle in js, needle
    assert js.index("schemeBox(sc) +") < js.index("Object.keys(groups).map")                 # above the individual colors
    assert 'fd.append("suggest_colors", "1")' in ai
    blk = css[css.index("/* v8.26.0: Color scheme picker"):]
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", blk) and "min-height:40px" in blk and "outline:3px solid" in blk
    for en in ("Color scheme", "Pick a scheme to fill every color at once. You can still change any single color below.", "Coastal classic",
               "Industrial slate", "Suggested from your photo", "Why these colors", "All", "Coastal"):
        assert json.dumps(en, ensure_ascii=False) + ":" in D, en
