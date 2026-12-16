"""Plan from photos round 2: one symbol per doorway, exterior doors swing in, porches drawn open and moved to the front,
walls split at corners, old stored plans redrawn with the new rules."""
from __future__ import annotations

import copy
import io

from PIL import Image

from backend.services import plan_photos as svc

RAW = {"rooms": [{"name": "Entry Porch", "type": "porch", "x": 0, "y": 0, "width": 8, "depth": 6},
                 {"name": "Living Room", "type": "living", "x": 0, "y": 6, "width": 16, "depth": 14},
                 {"name": "Kitchen", "type": "kitchen", "x": 16, "y": 6, "width": 12, "depth": 14}],
       "doors": [{"room": "Entry Porch", "wall": "N", "offset": 2.5, "width": 3, "to": "Living Room"},
                 {"room": "Living Room", "wall": "S", "offset": 2.5, "width": 3, "to": "Entry Porch"},   # same doorway again
                 {"room": "Living Room", "wall": "E", "offset": 4, "width": 3, "to": "Kitchen"},
                 {"room": "Kitchen", "wall": "W", "offset": 4, "width": 3, "to": "Living Room"},         # same doorway again
                 {"room": "Entry Porch", "wall": "S", "offset": 2.5, "width": 3, "to": "exterior", "swing": "out"}],
       "windows": [{"room": "Living Room", "wall": "N", "offset": 6, "width": 4}]}


def test_one_symbol_per_doorway_and_exterior_doors_swing_in():
    p = svc.clean_plan(copy.deepcopy(RAW))
    assert len(p["doors"]) == 3
    ext = [d for d in p["doors"] if d.get("exterior")]
    assert len(ext) == 1 and ext[0]["swing"] == "in"


def test_porch_moves_to_front_and_open_edges_dashed():
    p = svc.clean_plan(copy.deepcopy(RAW))
    porch = p["rooms"][0]
    living = p["rooms"][1]
    assert porch["y"] >= living["y"] + living["depth"] - 0.01          # moved from the back to the front (south)
    kinds = [w["kind"] for w in p["walls"]]
    assert kinds.count("open") == 3                                    # three open porch sides
    svg = svc.to_svg(p, "t")
    assert 'stroke-dasharray="10 6"' in svg
    png = svc.to_png(p, "t")
    assert Image.open(io.BytesIO(png)).format == "PNG"
    # the part of the living room's front wall beside the porch stays a solid exterior wall
    south = living["y"] + living["depth"]
    beside = [w for w in p["walls"] if abs(w["y1"] - south) < 0.01 and abs(w["y2"] - south) < 0.01 and w["x1"] >= 8 - 0.01]
    assert beside and all(w["kind"] == "exterior" for w in beside)


def test_old_stored_plan_redrawn_with_new_rules():
    old = {"rooms": copy.deepcopy(RAW["rooms"]),
           "doors": [{"id": "d1", "room": "r1", "wall": "E", "offset": 6, "width": 3, "to": "Kitchen", "swing": "in", "hinge": "start"},
                     {"id": "d2", "room": "r2", "wall": "W", "offset": 6, "width": 3, "to": "Porch", "swing": "in", "hinge": "start"},
                     {"id": "d3", "room": "r1", "wall": "S", "offset": 2, "width": 3, "to": "exterior", "swing": "out", "hinge": "start"}],
           "windows": [], "fixtures": [], "exterior": {}, "notes": [], "unclear": []}
    # old plan 2 layout: porch r1 north, living r2 below... use ids as stored
    old["rooms"][0]["id"], old["rooms"][1]["id"], old["rooms"][2]["id"] = "r1", "r2", "r3"
    old["doors"] = [{"id": "d1", "room": "r1", "wall": "N", "offset": 2.5, "width": 3, "to": "Living Room", "swing": "in", "hinge": "start"},
                    {"id": "d2", "room": "r2", "wall": "E", "offset": 4, "width": 3, "to": "Kitchen", "swing": "in", "hinge": "start"},
                    {"id": "d3", "room": "r1", "wall": "S", "offset": 2.5, "width": 3, "to": "exterior", "swing": "out", "hinge": "start"}]
    d = svc.for_display(old)
    assert d["rooms"][0]["y"] >= d["rooms"][1]["y"] + d["rooms"][1]["depth"] - 0.01
    assert [x["swing"] for x in d["doors"] if x.get("exterior")] == ["in"]
    assert old["doors"][2]["swing"] == "out"                            # stored copy untouched
