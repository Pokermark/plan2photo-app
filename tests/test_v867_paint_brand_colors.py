"""v8.67.0: paint brand colors (Sherwin-Williams, Benjamin Moore, Behr) in color fields, plain-language render edits,
the Rendering tab and Photo mode. The render service is mocked; the color lists are the static file in backend/assets."""
import json
from pathlib import Path

import pytest

from backend.services import operations as ops
from backend.services import paint_colors as pc
from backend.services import render_edit as R
from backend.services import render_params as rp
from backend.services import rendering

from tests.test_phase35_rendering import PW, login, a_job, FakeService  # noqa: F401

ROOT = Path(__file__).resolve().parent.parent
MAN = R.snapshot()


def stub(scene_type, spec, op_list):
    sp = dict(spec)
    for o in op_list:
        if o["op"] == "set":
            sp[o["field"]] = o["value"]
    return {"spec": sp, "items": [], "changes": [], "warnings": []}


# ----------------------------------------------------------------------------- parsing
@pytest.mark.parametrize("q,label,hexv", [
    ("SW 7029", "SW 7029 Agreeable Gray", "#D1CBC1"),
    ("Sherwin-Williams 7029", "SW 7029 Agreeable Gray", "#D1CBC1"),
    ("sherwin williams #7029", "SW 7029 Agreeable Gray", "#D1CBC1"),
    ("SW Agreeable Gray", "SW 7029 Agreeable Gray", "#D1CBC1"),
    ("sw agreeable grey", "SW 7029 Agreeable Gray", "#D1CBC1"),
    ("BM HC-172", "BM HC-172 Revere", "#CCC7B9"),
    ("Benjamin Moore HC 172", "BM HC-172 Revere", "#CCC7B9"),
    ("BM Revere Pewter", "BM HC-172 Revere", "#CCC7B9"),
    ("HC-172", "BM HC-172 Revere", "#CCC7B9"),
    ("Behr N520-1", "Behr N520-1 White Metal", "#D4DEDE"),
    ("Behr Silver Drop", "Behr 790C-2 Silver Drop", "#DDE3D7"),
])
def test_lookup_finds_brand_colors(q, label, hexv):
    r = pc.lookup(q)
    assert r and r["status"] == "found", (q, r)
    assert r["label"] == label and r["hex"] == hexv


@pytest.mark.parametrize("q", ["sherwin williams #5705", "SW 5705", "SW Not A Real Color Xyz", "BM HC-9999"])
def test_unknown_brand_color_is_not_guessed(q):
    r = pc.lookup(q)
    assert r and r["status"] == "not_found"
    assert "I couldn't find that color" in r["message"] or "More than one" in r["message"]


@pytest.mark.parametrize("q", ["navy", "sage green", "#D1CBC1", "white", "dark bronze"])
def test_plain_colors_are_left_alone(q):
    assert pc.lookup(q) is None


def test_resolve_color_uses_brand_hex_and_label():
    val, note, words = rp.resolve_color("SW 7029", {})
    assert val == "#D1CBC1" and words.startswith("SW 7029 Agreeable Gray")
    with pytest.raises(ops.ValidationError) as e:
        rp.resolve_color("sherwin williams #5705", {})
    assert "I couldn't find that color" in str(e.value)
    assert rp.resolve_color("navy", {})[0].upper() == "#1F2C44"


def test_normalize_keeps_brand_label():
    raw = rendering_presets()
    n = rp.normalize(raw, "exterior_gulf_coast", {"siding_color": "SW Agreeable Gray", "trim_color": "white"})
    assert n["options"]["siding_color"] == "#D1CBC1"
    assert n["options"]["_paint"] == {"siding_color": "SW 7029 Agreeable Gray"}
    assert "SW 7029 Agreeable Gray" in n["shown"]["siding_color"]


def rendering_presets():
    return json.loads((ROOT / "tests" / "fixtures" / "render_presets_v0_3_0.json").read_text())


# ----------------------------------------------------------------------------- plain-language edits
@pytest.mark.parametrize("text,field,hexv,label", [
    ("make the siding Sherwin-Williams 7029", "siding_color", "#D1CBC1", "SW 7029 Agreeable Gray"),
    ("change the trim to SW agreeable gray", "trim_color", "#D1CBC1", "SW 7029 Agreeable Gray"),
    ("paint the walls BM Revere Pewter", "siding_color", "#CCC7B9", "BM HC-172 Revere"),
    ("front door Behr N520-1", "front_door_color", "#D4DEDE", "Behr N520-1 White Metal"),
    ("siding HC-172", "siding_color", "#CCC7B9", "BM HC-172 Revere"),
])
def test_plain_edit_brand_color(text, field, hexv, label):
    pl = R.plan("exterior_gulf_coast", {"siding_color": "white"}, text, "en", man=MAN, edit=stub, llm=None)
    assert pl["spec"].get(field) == hexv, pl
    assert any(label in ln for ln in pl["lines"]), pl["lines"]


def test_plain_edit_unknown_brand_color_says_not_found():
    pl = R.plan("exterior_gulf_coast", {"siding_color": "white"}, "make the trim sherwin williams #5705", "en", man=MAN, edit=stub, llm=None)
    assert pl["spec"].get("trim_color") in (None, "") and pl["spec"]["siding_color"] == "white"
    assert any("I couldn't find that color" in n for n in pl["notes"]), pl


def test_plain_edit_normal_color_unchanged():
    pl = R.plan("exterior_gulf_coast", {"siding_color": "white"}, "make the siding navy", "en", man=MAN, edit=stub, llm=None)
    assert pl["spec"]["siding_color"] == "#1F2C44"


# ----------------------------------------------------------------------------- Rendering tab API
def test_draft_with_brand_color_stores_hex_and_label(login, monkeypatch):
    monkeypatch.setenv("ARCH_RENDER_API_KEY", "test-key")
    svc = FakeService(monkeypatch)
    pm = login("pm")
    jid = a_job(pm)["id"]
    r = pm.post("/v1/renders/draft", json={"job_id": jid, "scene_type": "exterior_gulf_coast",
                                           "options": {"siding_color": "SW 7029", "trim_color": "sage"}})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["options"]["siding_color"] == "#D1CBC1"
    assert d["options"]["_paint"] == {"siding_color": "SW 7029 Agreeable Gray"}
    sent = svc.posts()[-1]["spec"]
    assert sent["siding_color"] == "#D1CBC1" and "_paint" not in sent


def test_draft_unknown_brand_color_friendly_error(login, monkeypatch):
    monkeypatch.setenv("ARCH_RENDER_API_KEY", "test-key")
    svc = FakeService(monkeypatch)
    pm = login("pm")
    jid = a_job(pm)["id"]
    r = pm.post("/v1/renders/draft", json={"job_id": jid, "scene_type": "exterior_gulf_coast", "options": {"siding_color": "SW 5705"}})
    assert r.status_code == 422 and "I couldn't find that color" in r.json()["detail"]
    assert svc.posts() == []


def test_paint_color_search_endpoint(login):
    pm = login("pm")
    r = pm.get("/v1/paint-colors", params={"q": "SW 7029"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["results"][0]["label"] == "SW 7029 Agreeable Gray" and d["results"][0]["hex"] == "#D1CBC1"
    assert d["note"] == "Screen colors are close but not exact. Always check a real paint chip."
    assert d["counts"]["sherwin_williams"] >= 1500 and d["counts"]["benjamin_moore"] >= 3000 and d["counts"]["behr"] >= 4000
    d = pm.get("/v1/paint-colors", params={"q": "agreeable"}).json()
    assert any(x["code"] == "7029" for x in d["results"])
    d = pm.get("/v1/paint-colors", params={"q": "sherwin williams #5705"}).json()
    assert d["results"] == [] and "I couldn't find that color" in d["match"]["message"]


def test_frontend_has_paint_search_and_note():
    js = (ROOT / "frontend" / "rendering.js").read_text()
    pm = (ROOT / "frontend" / "photo_mode.js").read_text()
    for s in (js, pm):
        assert "/v1/paint-colors" in s
        assert "Screen colors are close but not exact. Always check a real paint chip." in s
    assert "Calhoun" not in pc.NOTE


def test_data_sources_recorded():
    txt = (ROOT / "backend" / "assets" / "PAINT_COLORS_README.md").read_text()
    assert "colornerd" in txt and "MIT" in txt
    assert pc.counts() == {"sherwin_williams": 1526, "benjamin_moore": 3907, "behr": 4658}
