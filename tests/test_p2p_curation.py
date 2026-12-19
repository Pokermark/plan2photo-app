"""Favorites and named room boards for Plan2Photo(TM). Signed-out callers get 401 and stay on localStorage."""
from fastapi.testclient import TestClient

from backend.services import p2p_curation as cur


def test_normalize_keeps_builtin_boards_and_drops_bad_ids():
    doc = cur.normalize({
        "favorites": ["sofa_1", "bad id", "sofa_1", "", "x" * 90],
        "collections": [
            {"id": "kitchen", "name": "Nope", "builtin": True, "item_ids": ["island_1", "bad id"]},
            {"id": "c_patio", "name": "  Patio Nook  ", "builtin": False, "item_ids": ["chair_1"]},
            {"id": "c_skip", "name": "", "builtin": False, "item_ids": ["chair_1"]},
        ],
    })
    assert doc["favorites"] == ["sofa_1"]
    names = [(c["id"], c["name"], c["builtin"], c["item_ids"]) for c in doc["collections"]]
    assert names[0] == ("kitchen", "Kitchen", True, ["island_1"])
    assert ("living_room", "Living Room", True, []) in names
    assert ("master_bath", "Master Bath", True, []) in names
    assert ("outdoor", "Outdoor", True, []) in names
    assert ("c_patio", "Patio Nook", False, ["chair_1"]) in names
    assert all(c[0] != "c_skip" for c in names)


def test_curation_requires_a_plan2photo_session(seeded, monkeypatch):
    monkeypatch.setenv("APP_MODE", "plan2photo")
    monkeypatch.setenv("PLAN2PHOTO_SIGNUP", "open")
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "true")
    from backend.api.main import app
    with TestClient(app) as client:
        assert client.get("/v1/p2p/curation").status_code == 401
        assert client.put("/v1/p2p/curation", json={"favorites": ["sofa_1"]}).status_code == 401

        assert client.post("/v1/auth/login", json={"username": "owner@demo.local", "password": "Demo-Owner-2026"}).status_code == 200
        assert client.get("/v1/p2p/curation").status_code == 403
        client.post("/v1/auth/logout")

        made = client.post("/v1/p2p/signup", json={"email": "curator@example.com", "password": "Curator-Pass-1", "name": "C"})
        assert made.status_code == 201, made.text
        assert client.post("/v1/auth/login", json={"username": "curator@example.com", "password": "Curator-Pass-1"}).status_code == 200

        empty = client.get("/v1/p2p/curation")
        assert empty.status_code == 200
        body = empty.json()
        assert body["ok"] is True
        assert body["user_id"]
        assert body["favorites"] == []
        assert [c["id"] for c in body["collections"][:4]] == ["kitchen", "living_room", "master_bath", "outdoor"]

        saved = client.put("/v1/p2p/curation", json={
            "favorites": ["sofa_1", "lamp_2"],
            "collections": [
                {"id": "kitchen", "name": "Kitchen", "builtin": True, "item_ids": ["island_1"]},
                {"id": "living_room", "name": "Living Room", "builtin": True, "item_ids": []},
                {"id": "master_bath", "name": "Master Bath", "builtin": True, "item_ids": []},
                {"id": "outdoor", "name": "Outdoor", "builtin": True, "item_ids": ["fern_1"]},
                {"id": "c_patio", "name": "Patio Nook", "builtin": False, "item_ids": ["chair_1", "chair_1"]},
            ],
        })
        assert saved.status_code == 200, saved.text
        again = client.get("/v1/p2p/curation").json()
        assert again["favorites"] == ["sofa_1", "lamp_2"]
        by_id = {c["id"]: c for c in again["collections"]}
        assert by_id["kitchen"]["item_ids"] == ["island_1"]
        assert by_id["outdoor"]["item_ids"] == ["fern_1"]
        assert by_id["c_patio"]["name"] == "Patio Nook"
        assert by_id["c_patio"]["item_ids"] == ["chair_1"]

        # Omitting a custom board deletes it. Omitting a built-in board brings it back empty.
        trimmed = client.put("/v1/p2p/curation", json={
            "favorites": ["sofa_1"],
            "collections": [{"id": "kitchen", "name": "Renamed", "builtin": True, "item_ids": ["island_1"]}],
        })
        assert trimmed.status_code == 200
        kept = {c["id"]: c for c in trimmed.json()["collections"]}
        assert "c_patio" not in kept
        assert kept["kitchen"]["name"] == "Kitchen"
        assert kept["kitchen"]["item_ids"] == ["island_1"]
        assert kept["living_room"]["item_ids"] == []


def test_curation_is_private_per_account(seeded, monkeypatch):
    monkeypatch.setenv("APP_MODE", "plan2photo")
    monkeypatch.setenv("PLAN2PHOTO_SIGNUP", "open")
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "true")
    from backend.api.main import app
    with TestClient(app) as a, TestClient(app) as b:
        assert a.post("/v1/p2p/signup", json={"email": "a-cur@example.com", "password": "Curator-Pass-1", "name": "A"}).status_code == 201
        assert b.post("/v1/p2p/signup", json={"email": "b-cur@example.com", "password": "Curator-Pass-1", "name": "B"}).status_code == 201
        assert a.post("/v1/auth/login", json={"username": "a-cur@example.com", "password": "Curator-Pass-1"}).status_code == 200
        assert b.post("/v1/auth/login", json={"username": "b-cur@example.com", "password": "Curator-Pass-1"}).status_code == 200
        assert a.put("/v1/p2p/curation", json={"favorites": ["sofa_1"], "collections": []}).status_code == 200
        assert b.put("/v1/p2p/curation", json={"favorites": ["chair_9"], "collections": [
            {"id": "c_nook", "name": "Nook", "builtin": False, "item_ids": ["chair_9"]}
        ]}).status_code == 200
        assert a.get("/v1/p2p/curation").json()["favorites"] == ["sofa_1"]
        assert b.get("/v1/p2p/curation").json()["favorites"] == ["chair_9"]
        assert "c_nook" not in {c["id"] for c in a.get("/v1/p2p/curation").json()["collections"]}


def test_curation_hidden_outside_plan2photo(seeded, monkeypatch):
    monkeypatch.delenv("APP_MODE", raising=False)
    from backend.api.main import app
    with TestClient(app) as client:
        assert client.get("/v1/p2p/curation").status_code == 403
