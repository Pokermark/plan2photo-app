"""Phase 38 (v8.26.0): color swatches on the Rendering tab (service hex first, name table second, accessible picker)."""
import copy
import json
from pathlib import Path

import pytest

from backend.services import rendering
from tests import test_phase38_freeform_render as base

ROOT = Path(__file__).resolve().parent.parent


def _fields(raw, scene):
    return {f["name"]: f for f in rendering._fields(raw["scene_types"][scene], raw)}


def test_every_named_color_has_a_swatch_and_service_hex_wins():
    raw = copy.deepcopy(base.PRESETS)
    f = _fields(raw, "exterior_commercial")["roof_color"]
    assert len(f["options"]) == len(raw["named_colors"]) and all(o.get("hex", "").startswith("#") for o in f["options"])
    sage = next(o for o in f["options"] if o["value"] == "sage")
    assert sage["hex"] == raw["named_colors"]["sage"].upper() and sage["swatch"] is None
    raw["named_colors"]["sage"] = {"hex": "#112233", "swatch": "https://cdn.example.com/sage.png"}      # the service may send more
    sage = next(o for o in _fields(raw, "exterior_commercial")["roof_color"]["options"] if o["value"] == "sage")
    assert sage["hex"] == "#112233" and sage["swatch"] == "https://cdn.example.com/sage.png"
    raw["swatches"] = {"navy": {"thumbnail": "javascript:alert(1)", "hex": "#00AA00"}}                    # unsafe image is dropped
    navy = next(o for o in _fields(raw, "exterior_commercial")["roof_color"]["options"] if o["value"] == "navy")
    assert navy["hex"] == "#00AA00" and navy["swatch"] is None


def test_fallback_name_table_covers_preset_only_choices_but_not_plain_lists():
    raw = copy.deepcopy(base.PRESETS)
    roof = _fields(raw, "exterior_gulf_coast")["roof_metal"]
    assert {o["value"]: o["hex"] for o in roof["options"]} == {"standing_seam_charcoal": "#3A3D40", "galvalume": "#B7BBBC", "bronze": "#5A4632"}
    assert all("hex" not in o for o in _fields(raw, "exterior_gulf_coast")["roof_style"]["options"])      # gable / hip: no swatch
    assert all(o["hex"] for o in _fields(raw, "exterior_commercial")["facade"]["options"])
    raw["named_colors"]["natural_oak"] = "oak"                                                           # a texture alias still gets a chip
    oak = next(o for o in _fields(raw, "exterior_commercial")["roof_color"]["options"] if o["value"] == "natural_oak")
    assert oak["hex"] == "#B08A5B"


def test_options_route_carries_the_swatches(monkeypatch):
    base.FakeService(monkeypatch)
    monkeypatch.setenv("ARCH_RENDER_API_KEY", "k")
    o = rendering.options()
    sc = next(s for s in o["scenes"] if s["key"] == "exterior_gulf_coast")
    siding = next(f for f in sc["fields"] if f["name"] == "siding_color")
    assert siding["kind"] == "color" and all(x.get("hex") for x in siding["options"])


def test_frontend_swatch_picker_is_accessible_and_touch_friendly():
    js = (ROOT / "frontend" / "rendering.js").read_text()
    css = (ROOT / "frontend" / "styles.css").read_text()
    for needle in ('class="swpick"', 'aria-haspopup="listbox"', 'aria-expanded', 'role="listbox"', 'role="option"', 'aria-selected',
                   'aria-labelledby', '"ArrowDown"', '"Escape"', '"Home"', '"End"', 'class="swnative" hidden', "data-f=", "swchip"):
        assert needle in js, needle
    assert "min-height:44px" in css and "outline:3px solid" in css and ".swlist[hidden]{display:none}" in css
    sw = css[css.index("/* v8.26.0: color swatch picker"):]
    import re
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", sw)                                                      # theme variables only
    assert "javascript:" not in js
