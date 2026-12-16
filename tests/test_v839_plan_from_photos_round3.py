"""Plan from photos round 3: overall-size scaling, carports drawn open, stuck overlaps cleared, multi-step reading
(inventory -> build -> verify) with a fallback to the one-call reading."""
from __future__ import annotations

import copy

import pytest

from backend.services import plan_photos as svc

HOUSE = {"rooms": [{"name": "Living Room", "type": "living", "x": 0, "y": 0, "width": 20, "depth": 16},
                   {"name": "Bedroom", "type": "bedroom", "x": 20, "y": 0, "width": 10, "depth": 16},
                   {"name": "Carport", "type": "garage", "x": 0, "y": 16, "width": 20, "depth": 10}],
         "doors": [{"room": "Living Room", "wall": "S", "offset": 4, "width": 3, "to": "Carport"}]}


def test_parse_overall():
    assert svc.parse_overall("overall width 40 ft")["single"] == 40
    assert svc.parse_overall("overall width 69'-2\"")["single"] == pytest.approx(69.17, abs=0.01)
    assert svc.parse_overall("overall depth 30")["depth"] == 30
    assert svc.parse_overall("overall 60x40") == {"width": 60, "depth": 40}
    assert not any(svc.parse_overall("living room 14x18, ceiling 9 ft").values())


def test_overall_width_scales_whole_plan_including_carport():
    base = svc.clean_plan(copy.deepcopy(HOUSE))
    p = svc.clean_plan(copy.deepcopy(HOUSE), "overall width 60 ft")
    assert p["footprint"]["width_ft"] == pytest.approx(60, abs=0.05)
    f = 60 / base["footprint"]["width_ft"]
    # round 5: when scaling up, rooms keep their drawn size (limited to typical sizes) instead of inflating
    assert p["rooms"][1]["width"] <= max(base["rooms"][1]["width"], 16) + 0.05
    assert any("scaled" in n for n in p["notes"])


def test_room_measurement_still_works_with_overall():
    p = svc.clean_plan(copy.deepcopy(HOUSE), "bedroom 12x14")
    bed = [r for r in p["rooms"] if r["name"] == "Bedroom"][0]
    assert sorted([bed["width"], bed["depth"]]) == [12, 14] and bed["basis"] == "measured"


def test_carport_is_open_with_dashed_edges():
    p = svc.clean_plan(copy.deepcopy(HOUSE))
    assert svc.is_open([r for r in p["rooms"] if r["name"] == "Carport"][0])
    assert any(w["kind"] == "open" for w in p["walls"])


def test_stuck_overlap_is_cleared():
    rooms = [{"name": "Kitchen", "x": 27, "y": 20, "width": 8, "depth": 14},
             {"name": "Entry", "x": 15, "y": 20, "width": 6, "depth": 6},
             {"name": "Carport", "x": 11, "y": 20, "width": 20, "depth": 12},
             {"name": "Bath", "x": 0, "y": 23, "width": 5, "depth": 8}]
    for r in rooms:
        r.update(id=r["name"], type="other")
    svc.resolve_overlaps(rooms)
    assert not [(a["name"], b["name"]) for i, a in enumerate(rooms) for b in rooms[i + 1:] if svc._overlap(a, b)]


def test_multi_step_reading_and_fallback(monkeypatch):
    calls = []

    def fake(prompt, images):
        calls.append(prompt[:40])
        if prompt.startswith("You are a residential draftsman studying"):
            return {"rooms": [{"name": "Living Room"}, {"name": "Bedroom"}]}, {"model": "g", "tokens_in": 100, "tokens_out": 10}
        if prompt.startswith("You are checking"):
            return {"ok": False, "problems": ["missing bedroom"], "plan": copy.deepcopy(HOUSE)}, {"model": "g", "tokens_in": 100, "tokens_out": 10}
        return {"rooms": HOUSE["rooms"][:2]}, {"model": "g", "tokens_in": 100, "tokens_out": 10}

    monkeypatch.setattr(svc, "_ask_grok", fake)
    monkeypatch.setattr(svc, "to_png", lambda plan, title="": b"png")
    monkeypatch.setattr(svc, "_small_jpeg", lambda b, long_side=1024: b)
    raw, usage, trace = svc.read_plan([b"a", b"b"], 2, "", False)
    assert [s["step"] for s in trace["steps"]] == ["inventory", "build", "verify"]
    assert usage["tokens_in"] == 300 and trace["verify_applied"] is True and len(raw["rooms"]) == 3
    monkeypatch.delenv("PLAN_READING", raising=False)
    assert svc.reading_mode() == "single"
    monkeypatch.setenv("PLAN_READING", "multi")
    assert svc.reading_mode() == "multi"
