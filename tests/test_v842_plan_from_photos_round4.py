"""Plan from photos round 4: size priors, deterministic layout (close gaps, attach detached parts), entry hall not
treated as a hall."""
from __future__ import annotations

import copy

from backend.services import plan_photos as svc


def test_size_priors_clamp_unless_measured():
    rooms = [{"name": "Kitchen", "type": "kitchen", "width": 19, "depth": 6, "basis": "scaled"},
             {"name": "Hall", "type": "hall", "width": 7, "depth": 20, "basis": "estimated"},
             {"name": "Entry Hall", "type": "entry", "width": 8, "depth": 10, "basis": "estimated"},
             {"name": "Bath", "type": "bathroom", "width": 12, "depth": 12, "basis": "measured"}]
    svc.apply_size_priors(rooms)
    assert rooms[0]["width"] == 14 and rooms[0]["depth"] == 7
    assert rooms[1]["width"] == 5
    assert rooms[2]["width"] == 8                      # an entry hall is not a hallway
    assert rooms[3]["width"] == 12                     # measured sizes are never clamped


RAW = {"rooms": [{"name": "Living Room", "type": "living", "x": 0, "y": 0, "width": 16, "depth": 14},
                 {"name": "Kitchen", "type": "kitchen", "x": 20, "y": 0, "width": 10, "depth": 14},      # 4 ft gap
                 {"name": "Hall", "type": "hall", "x": 34, "y": 0, "width": 4, "depth": 14},            # detached
                 {"name": "Bedroom", "type": "bedroom", "x": 38, "y": 0, "width": 12, "depth": 14}],
       "doors": [{"room": "Living Room", "wall": "E", "offset": 5, "width": 3, "to": "Kitchen"},
                 {"room": "Hall", "wall": "E", "offset": 5, "width": 3, "to": "Bedroom"},
                 {"room": "Hall", "wall": "W", "offset": 5, "width": 3, "to": "Kitchen"}]}


def test_layout_closes_gaps_and_attaches_detached_parts(monkeypatch):
    monkeypatch.setattr(svc, "LAYOUT_TIDY", False)
    before = svc.clean_plan(copy.deepcopy(RAW))
    assert len(svc._components(before["rooms"])) > 1
    monkeypatch.setattr(svc, "LAYOUT_TIDY", True)
    after = svc.clean_plan(copy.deepcopy(RAW))
    rooms = after["rooms"]
    assert len(svc._components(rooms)) == 1
    assert not [(a["name"], b["name"]) for i, a in enumerate(rooms) for b in rooms[i + 1:] if svc._overlap(a, b)]
    by = {r["name"]: r for r in rooms}
    assert abs(by["Kitchen"]["x"] - (by["Living Room"]["x"] + by["Living Room"]["width"])) < 0.1


def test_layout_off_switch(monkeypatch):
    monkeypatch.setattr(svc, "LAYOUT_TIDY", False)
    assert svc.LAYOUT_TIDY in (True, False)
    p = svc.clean_plan(copy.deepcopy(RAW))
    assert not any(n.startswith("Layout:") for n in p["notes"])
