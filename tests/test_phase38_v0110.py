"""Phase 38 (v8.26.1): render service v0.11.0 - roof material (standing seam metal / asphalt shingle), roof metal and shingle
colors, shutter / front door / accent / sign band colors with the service's own swatches, and the 28 service palettes
(harmonious / complementary / contrasting / monochrome) in the Color scheme picker. Presets saved from the live service."""
import copy
import json
import re
from pathlib import Path

from backend.services import color_schemes as cs
from backend.services import render_params as rp
from backend.services import rendering

ROOT = Path(__file__).resolve().parent.parent
P11 = json.loads((Path(__file__).parent / "fixtures" / "render_presets_v0_11_0.json").read_text())


def _fields(scene):
    return rendering._fields(P11["scene_types"][scene], P11)


def _f(scene, name):
    return next(f for f in _fields(scene) if f["name"] == name)


def test_roof_material_offers_metal_and_asphalt_shingle():
    f = _f("exterior_gulf_coast", "roof_material")
    assert [o["value"] for o in f["options"]] == ["standing_seam_metal", "asphalt_shingle"]
    for words in ("comp shingle", "composition shingle", "asphalt shingle"):
        assert rp.normalize(P11, "exterior_gulf_coast", {"roof_material": words})["options"]["roof_material"] == "asphalt_shingle"
    assert rp.normalize(P11, "exterior_gulf_coast", {"roof_shingle_color": "weathered wood"})["options"]["roof_shingle_color"] == "weathered_wood"


def test_roof_and_new_color_fields_carry_the_service_swatches():
    for scene, name, n in (("exterior_gulf_coast", "roof_shingle_color", 12), ("exterior_gulf_coast", "siding_color", 49)):
        f = _f(scene, name)
        assert sum(1 for o in f["options"] if o.get("swatch") or o.get("hex")) >= n, name
    metal = _f("exterior_gulf_coast", "roof_metal")
    assert sum(1 for o in metal["options"] if o.get("swatch") or o.get("hex")) >= 12
    for name in ("shutter_color", "front_door_color", "accent_color"):
        f = _f("exterior_gulf_coast", name)
        assert f["kind"] == "color" and f["options"][0]["value"] is None
        assert sum(1 for o in f["options"] if o.get("swatch") or o.get("hex")) >= 49
    sb = _f("exterior_commercial", "sign_band_color")
    assert sb["kind"] == "color" and sum(1 for o in sb["options"] if o.get("swatch") or o.get("hex")) >= 49
    assert not any(f["name"] == "palette" for f in _fields("exterior_gulf_coast"))       # palettes live in the picker, not a dropdown


def test_service_palettes_become_picker_cards_with_scheme_types():
    for scene in ("exterior_gulf_coast", "exterior_commercial"):
        sch = [x for x in cs.schemes_for(scene, _fields(scene), P11) if x["source"] == "service"]
        assert len(sch) == 28, scene
        kinds = {x["scheme"] for x in sch}
        assert {"harmonious", "complementary", "contrasting"} <= kinds
        for x in sch:
            assert x["values"] and x["swatches"]
            rendering.clean_options(P11, scene, copy.deepcopy(x["values"])) if hasattr(rendering, "clean_options") else None


def test_frontend_palette_filters_and_spanish():
    js = (ROOT / "frontend" / "rendering.js").read_text()
    D = (ROOT / "frontend" / "i18n_dict.js").read_text()
    for needle in ('class="rnkind"', 'data-kind=', "Filter by color scheme type"):
        assert needle in js, needle
    for en in ("All schemes", "Harmonious", "Complementary", "Contrasting", "Monochrome"):
        assert json.dumps(en) + ":" in D, en
