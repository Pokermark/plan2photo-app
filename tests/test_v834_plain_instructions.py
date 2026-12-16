"""v8.39.0: plain-language render fix requests. 72 realistic tester requests (grass density, brightness, colors, materials,
remove / add, camera, vague notes, misspellings, phone dictation) planned against the REAL arch-render-plugin scene-edit engine.
Skipped when the plugin checkout isn't on this machine."""
import os
import sys
from pathlib import Path

import pytest

from backend.services import operations as ops
from backend.services import render_edit as R
from backend.services import render_edit_plain as P

PLUGIN = next((Path(x) for x in (os.environ.get("ARCH_RENDER_PLUGIN_DIR") or "", "/workspace/arch-render-plugin")
               if x and (Path(x) / "engine" / "scene_edit.py").exists()), None)
pytestmark = pytest.mark.skipif(PLUGIN is None, reason="arch-render-plugin checkout not available")


def _engine():
    if str(PLUGIN) not in sys.path:
        sys.path.insert(0, str(PLUGIN))
    try:
        from engine import scene_edit as SE
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"plugin engine not importable: {e}")
    return SE


def test_tidy_dictation_and_spelling():
    assert P.tidy("um can you like make the grass thicker please") == "make the grass thicker"
    assert P.tidy("hey make it brighter period") == "make it brighter"
    assert P.tidy("mor grass plz") == "more grass"
    assert P.tidy("make it brite") == "make it bright"
    assert P.tidy("golden our lighting") == "golden hour lighting"
    assert P.tidy("loose the fence") == "lose the fence"
    assert P.tidy("the grass is to sparse") == "the grass is too sparse"
    assert P.tidy("make the siding navy blew") == "make the siding navy blue"
    # ordinary requests are left alone
    assert P.tidy("move the umbrella onto the deck") == "move the umbrella onto the deck"
    assert P.tidy("remove string lights and make the grotto more realistic") == "remove string lights and make the grotto more realistic"


def _run(SE, st, spec, text):
    def edit(s, sp, o):
        try:
            return SE.apply(s, sp, o)
        except SE.EditError as e:
            raise ops.ValidationError(str(e))
    base = SE.apply(st, spec, [])["spec"]
    return base, R.plan(st, spec, text, "en", man=R.compact(SE.manifest()), edit=edit, llm=None)


def test_plain_instruction_hit_rate():
    SE = _engine()
    from tests import plain_instruction_cases as C
    fails = []
    for cat, st, spec, text, chk in C.CASES:
        base, pl = _run(SE, st, spec, text)
        if not chk(base, pl):
            fails.append((cat, text, pl["lines"], pl["notes"]))
    total = len(C.CASES)
    assert total >= 60
    # brick walls: only when the render service offers brick siding (plugin v0.17.0+); before that the reply says so plainly
    brick_ok = 0 if "brick" in (((SE.manifest()["scene_types"].get("exterior_gulf_coast") or {}).get("fields") and
                                 next((f.get("choices") or [] for f in SE.manifest()["scene_types"]["exterior_gulf_coast"]["fields"]
                                       if f["name"] == "siding_style"), [])) or []) else 2
    assert len(fails) <= brick_ok, fails
    assert total - len(fails) >= 0.9 * total, fails


def test_grass_density_without_rebuild_and_rules_kept():
    SE = _engine()
    base, pl = _run(SE, "asset_stage", {"layout": "gulf_lagoon_pool"}, "make the grass thicker")
    assert pl["spec"]["grass_density"] == "high" and not pl["declined"]
    assert pl["size"] == (1280, 720)
    items = pl["spec"]["items"]
    assert not any(x["id"] == "LW7" for x in items)                      # no string lights
    assert not any(x["id"] in ("SE1", "SE2", "SE3", "SE4", "SE5") for x in items)   # no fence
    muhly = [x for x in items if x["id"] == "LP22"]
    assert muhly and all(float(x.get("z_ft") or 0) < 0 for x in muhly)   # muhly buried


def test_cant_do_reply_is_plain():
    SE = _engine()
    _b, pl = _run(SE, "exterior_gulf_coast", {}, "make the banana stalks thinner")
    text = R.summary_text(pl, "Draft", "en")
    assert "needs a new model" in text
    _b, pl = _run(SE, "exterior_gulf_coast", {}, "add a swimming pool on the roof please thanks")
    text = R.summary_text(pl, "Draft", "en")
    assert "I can't do that one" in text or pl["lines"]
