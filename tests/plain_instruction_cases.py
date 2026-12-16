"""Plain-language instruction test list (COS instruction handling, Dec 15 2026).
Each case: (category, scene, spec, request, check). check(before_spec, plan) -> bool. Plan is render_edit.plan output."""
LAG = {"layout": "gulf_lagoon_pool"}
LAGF = {"layout": "none", "arrange": "manual", "ground": "turf", "items": []}

import sys as _s
import os as _o
_s.path.insert(0, _o.environ.get("ARCH_RENDER_PLUGIN_DIR") or "/workspace/arch-render-plugin")
from engine import scene_edit as _SE
SE_ITEMS = _SE.materialize("asset_stage", {"layout": "gulf_lagoon_pool"})["items"] + [{"id": "SE2", "x_ft": -30, "y_ft": 5, "rot_deg": 90}, {"id": "LW7", "x_ft": 0, "y_ft": -22}]
LAGF["items"] = SE_ITEMS
def S(p): return p["spec"]
def diff(b, p):
    a = S(p)
    return {k: (b.get(k), a.get(k)) for k in set(a) | set(b) if a.get(k) != b.get(k) and k != "items"}
def items(p): return S(p).get("items") or []
def n_id(p, ids): return sum(1 for x in items(p) if x["id"] in ids)
def changed(b, p, field, val=None):
    a = S(p)
    return a.get(field) != b.get(field) and (val is None or a.get(field) == val or (isinstance(val, (set, tuple, list)) and a.get(field) in val))
def color_is(b, p, field, names):
    v = str(S(p).get(field) or "").lower()
    return S(p).get(field) != b.get(field) and (any(n in v for n in names) or any(v == h for h in sum([HEXES.get(n, []) for n in names], [])))
HEXES = {"gray": ["#c4c6c4", "#8a8d90"], "grey": ["#c4c6c4", "#8a8d90"], "white": ["#f2f0ea"], "navy": ["#1f2c44"], "sage": ["#9aa88e"], "black": ["#1a1a1a"], "red": ["#b03a2e"]}
def tod(b, p, vals, word):
    return changed(b, p, "time_of_day", vals) or (b.get("time_of_day") in (vals if isinstance(vals, tuple) else (vals,)) and any(word in l for l in p["lines"]))
def denser(b, p):
    return changed(b, p, "grass_density", "high") or changed(b, p, "lawn_style", "grass_3d") or changed(b, p, "landscaping_density", "lush") or changed(b, p, "landscaping", "lush_gulf_coast")
def brighter(b, p):
    return (S(p).get("exposure_ev") or 0) > (b.get("exposure_ev") or 0) or (S(p).get("time_of_day") != b.get("time_of_day") and S(p).get("time_of_day") in ("midday", "morning")) or changed(b, p, "lighting_mood", "bright_coastal")
def darker(b, p):
    return (S(p).get("exposure_ev") or 0) < (b.get("exposure_ev") or 0) or (S(p).get("time_of_day") in ("dusk", "night") and b.get("time_of_day") not in ("dusk", "night"))
def wider(b, p):
    a = S(p)
    if a.get("lens_mm") and (b.get("lens_mm") or 24) and a.get("lens_mm") < (b.get("lens_mm") or 24): return True
    if a.get("camera_lens_mm") and a.get("camera_lens_mm") < (b.get("camera_lens_mm") or 99): return True
    return a.get("camera_preset") != b.get("camera_preset") and a.get("camera_preset") in ("street_elevation", "wide_doorway", "wide_corner", "pool_corner", "aerial_three_quarter", "auto_top")
def lower(b, p):
    a = S(p)
    return (a.get("eye_height_ft") is not None and a.get("eye_height_ft") <= 5.5 and a.get("eye_height_ft") != b.get("eye_height_ft")) or (a.get("camera_preset") == "eye_level_galley" and b.get("camera_preset") != "eye_level_galley")
def removed(ids):
    return lambda b, p: n_id(p, ids) < sum(1 for x in (b.get("items") or []) if x["id"] in ids) or (not p["lines"] and False)
def lights_off(b, p):
    return S(p).get("string_lights") is False and b.get("string_lights") or n_id(p, {"LW7"}) < sum(1 for x in (b.get("items") or []) if x["id"] == "LW7")
def added(ids):
    return lambda b, p: n_id(p, ids) > sum(1 for x in (b.get("items") or []) if x["id"] in ids)
def declined_plain(b, p):
    # can't be done: must not silently change things wrongly, and must say something plain (decline / note / unknown with guidance)
    return bool(p["declined"] or p["notes"] or p["unknown"]) and not diff(b, p)
FENCE = {"SE1", "SE2", "SE3", "SE4", "SE5", "MC23", "PP15"}

CASES = [
 # grass & landscaping density
 ("grass", "asset_stage", LAG, "grass too sparse", denser),
 ("grass", "asset_stage", LAG, "more grass", denser),
 ("grass", "asset_stage", LAG, "the grass is patchy", denser),
 ("grass", "asset_stage", LAG, "make the grass thicker", denser),
 ("grass", "exterior_gulf_coast", {}, "the lawn looks thin, can you fill it in", denser),
 ("grass", "backyard_pool", {}, "make the grass fuller and greener", denser),
 ("grass", "exterior_gulf_coast", {}, "mor grass plz", denser),
 ("grass", "asset_stage", LAG, "add more landscaping around the pool", denser),
 ("grass", "backyard_pool", {}, "the landscaping looks bare", lambda b, p: changed(b, p, "landscaping_density", "lush")),
 ("grass", "exterior_gulf_coast", {}, "more plants in front of the house", lambda b, p: changed(b, p, "landscaping", "lush_gulf_coast") or changed(b, p, "foundation_plantings", True) or denser(b, p)),
 # brightness / time of day
 ("light", "asset_stage", LAG, "make it brighter", brighter),
 ("light", "exterior_gulf_coast", {}, "too dark", brighter),
 ("light", "backyard_pool", {}, "the picture is too dark can you brighten it up", brighter),
 ("light", "interior_kitchen", {}, "it's kinda dark in here", brighter),
 ("light", "asset_stage", LAG, "make it darker", darker),
 ("light", "asset_stage", LAG, "golden hour", lambda b, p: tod(b, p, "golden_hour", "golden")),
 ("light", "exterior_gulf_coast", {}, "show it at golden hour please", lambda b, p: tod(b, p, "golden_hour", "golden")),
 ("light", "backyard_pool", {}, "make it look like sunset", lambda b, p: changed(b, p, "time_of_day", ("dusk", "golden_hour"))),
 ("light", "asset_stage", LAG, "make it look like evening", lambda b, p: tod(b, p, ("dusk", "golden_hour", "late_afternoon"), "dusk")),
 ("light", "exterior_gulf_coast", {}, "brighter, like a sunny midday", lambda b, p: changed(b, p, "time_of_day", "midday") or brighter(b, p)),
 # colors
 ("color", "exterior_gulf_coast", {}, "paint the siding light gray", lambda b, p: color_is(b, p, "siding_color", ["gray", "grey", "mist"])),
 ("color", "exterior_gulf_coast", {}, "make the siding navy blue", lambda b, p: color_is(b, p, "siding_color", ["navy", "1f2c44"])),
 ("color", "exterior_gulf_coast", {}, "change the trim to white", lambda b, p: color_is(b, p, "trim_color", ["white"])),
 ("color", "exterior_gulf_coast", {}, "make the trim black", lambda b, p: color_is(b, p, "trim_color", ["black", "1a1a1a"])),
 ("color", "exterior_gulf_coast", {}, "roof should be dark bronze", lambda b, p: changed(b, p, "roof_metal", ("dark_bronze", "bronze")) or color_is(b, p, "roof_color", ["bronze"])),
 ("color", "exterior_gulf_coast", {}, "paint the front door red", lambda b, p: color_is(b, p, "front_door_color", ["red", "b03a2e"])),
 ("color", "exterior_gulf_coast", {}, "make the shutters dark green", lambda b, p: color_is(b, p, "shutter_color", ["green", "2f4f32", "hunter"])),
 ("color", "interior_kitchen", {}, "make the cabinets sage green", lambda b, p: color_is(b, p, "cabinet_color", ["sage", "9aa88e"])),
 ("color", "interior_kitchen", {}, "cabinets in navy", lambda b, p: color_is(b, p, "cabinet_color", ["navy"])),
 ("color", "interior_living_room", {}, "make the sofa a cream color", lambda b, p: color_is(b, p, "sofa_color", ["cream", "efe6d2"])),
 ("color", "exterior_gulf_coast", {}, "change siding too light grey", lambda b, p: color_is(b, p, "siding_color", ["gray", "grey", "mist"])),
 # materials
 ("material", "exterior_gulf_coast", {}, "make it brick", lambda b, p: changed(b, p, "siding_style", "brick")),
 ("material", "exterior_gulf_coast", {}, "brick exterior", lambda b, p: changed(b, p, "siding_style", "brick")),
 ("material", "backyard_pool", {}, "change the pool deck to stone", lambda b, p: changed(b, p, "deck_material", ("flagstone", "travertine_pavers")) ),
 ("material", "exterior_gulf_coast", {}, "switch to a metal roof", lambda b, p: changed(b, p, "roof_material", "standing_seam_metal") or (b.get("roof_material", "standing_seam_metal") == "standing_seam_metal" and not diff(b, p) and bool(p["notes"]))),
 ("material", "exterior_gulf_coast", {}, "put shingles on the roof", lambda b, p: changed(b, p, "roof_material", "asphalt_shingle")),
 ("material", "interior_kitchen", {}, "change the floor to LVP", lambda b, p: changed(b, p, "floor_material", ("FL9", "FL1", "FL13")) or changed(b, p, "flooring")),
 ("material", "interior_bathroom", {}, "tile floor please", lambda b, p: changed(b, p, "flooring", ("large_format_tile", "marble_tile")) or changed(b, p, "floor_material", ("FL4", "FL5", "FL11", "FL12")) or any("tile" in l for l in p["lines"] + p["notes"])),
 ("material", "interior_kitchen", {}, "quartz countertops", lambda b, p: changed(b, p, "countertop", "quartz")),
 ("material", "interior_kitchen", {}, "make the counters butcher block", lambda b, p: changed(b, p, "countertop", "butcher_block")),
 # remove / add
 ("remove_add", "asset_stage", LAGF, "lose the fence", removed(FENCE)),
 ("remove_add", "asset_stage", LAGF, "get rid of the fence", removed(FENCE)),
 ("remove_add", "asset_stage", LAGF, "take out the string lights", removed({"LW7"})),
 ("remove_add", "backyard_pool", {"string_lights": True}, "no string lights", lights_off),
 ("remove_add", "asset_stage", LAG, "remove the banana plants", removed({"LP51"})),
 ("remove_add", "asset_stage", LAG, "add two more chaise lounges by the pool", added({"FR21"})),
 ("remove_add", "asset_stage", LAG, "add a pool deck chair", added({"FR21", "FR22"})),
 ("remove_add", "asset_stage", LAG, "add some plants by the pool", lambda b, p: sum(1 for x in items(p) if x["id"].startswith("LP")) > sum(1 for x in (b.get("items") or []) if x["id"].startswith("LP"))),
 ("remove_add", "asset_stage", LAG, "take away the umbrella", removed({"FR24"})),
 ("remove_add", "interior_kitchen", {}, "add some furniture", lambda b, p: changed(b, p, "staging_level", ("staged", "lived_in")) or any("staged" in n for n in p["notes"])),
 # camera
 ("camera", "asset_stage", LAG, "zoom out", wider),
 ("camera", "asset_stage", LAG, "zoom out a little so we can see more", wider),
 ("camera", "asset_stage", LAG, "lower the camera angle", lower),
 ("camera", "asset_stage", LAG, "show more of the yard", wider),
 ("camera", "exterior_gulf_coast", {}, "show more of the yard", wider),
 ("camera", "asset_stage", LAG, "back up the camera", wider),
 ("camera", "asset_stage", LAG, "can you zoom in on the pool", lambda b, p: (S(p).get("lens_mm") or 0) > (b.get("lens_mm") or 24)),
 # vague
 ("vague", "asset_stage", LAG, "looks fake", lambda b, p: bool(p["lines"] or p["declined"] or p["notes"])),
 ("vague", "asset_stage", LAG, "too busy", lambda b, p: bool(p["lines"]) or bool(diff(b, p)) or any(len(items(p)) < len(b.get("items") or []) for _ in [0])),
 ("vague", "exterior_gulf_coast", {}, "make it pop", lambda b, p: bool(p["lines"])),
 ("vague", "interior_living_room", {}, "make it cozier", lambda b, p: changed(b, p, "staging_level", "lived_in") or changed(b, p, "lighting_mood", "warm_evening") or changed(b, p, "fire", "lit")),
 ("vague", "exterior_gulf_coast", {}, "it looks bland", lambda b, p: bool(p["lines"])),
 # misspellings / dictation
 ("misspell", "asset_stage", LAG, "make it brite", brighter),
 ("misspell", "asset_stage", LAG, "golden our lighting", lambda b, p: tod(b, p, "golden_hour", "golden")),
 ("misspell", "asset_stage", LAGF, "loose the fence", removed(FENCE)),
 ("misspell", "exterior_gulf_coast", {}, "make the siding navy blew", lambda b, p: color_is(b, p, "siding_color", ["navy", "1f2c44"])),
 ("misspell", "asset_stage", LAG, "the grass is to sparse", denser),
 ("dictation", "asset_stage", LAG, "um can you like make the grass thicker please", denser),
 ("dictation", "exterior_gulf_coast", {}, "okay so I want the front door to be black", lambda b, p: color_is(b, p, "front_door_color", ["black", "1a1a1a"])),
 ("dictation", "asset_stage", LAG, "hey make it brighter period", brighter),
 ("dictation", "backyard_pool", {}, "can we see it at golden hour thanks", lambda b, p: tod(b, p, "golden_hour", "golden")),
 ("dictation", "asset_stage", LAG, "zoom out please and thank you", wider),
]
