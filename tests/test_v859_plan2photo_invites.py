"""v8.59.0: staff-only Plan2Photo invites inside Contractor Ops (server-to-server to the Plan2Photo service),
account list + deactivate, and the Plan2Photo health app name."""
import pytest
from fastapi.testclient import TestClient

PW = {"owner": ("owner@demo.local", "Demo-Owner-2026"), "pm": ("pm@demo.local", "Demo-PM-2026"),
      "field": ("field@demo.local", "Demo-Field-2026")}
SECRET = "test-internal-secret-not-real"


@pytest.fixture
def client(seeded, monkeypatch):
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "true")
    from backend.api.main import app
    with TestClient(app) as c:
        yield c


def login(client, role):
    u, pw = PW[role]
    assert client.post("/v1/auth/login", json={"username": u, "password": pw}).status_code == 200
    return client


def test_health_app_name(client, monkeypatch):
    monkeypatch.delenv("APP_MODE", raising=False)
    assert client.get("/health").json()["app"] == "contractor-ops"
    monkeypatch.setenv("APP_MODE", "plan2photo")
    assert client.get("/health").json()["app"] == "plan2photo"


def test_internal_routes_need_shared_secret(client, monkeypatch):
    monkeypatch.setenv("APP_MODE", "plan2photo")
    monkeypatch.setenv("PLAN2PHOTO_INTERNAL_SECRET", SECRET)
    body = {"email": "inv1@example.com", "kind": "customer", "monthly_cap": 3}
    assert client.post("/v1/p2p/internal/invite", json=body).status_code == 403
    assert client.post("/v1/p2p/internal/invite", json=body, headers={"X-Plan2Photo-Internal": "wrong"}).status_code == 403
    monkeypatch.delenv("PLAN2PHOTO_INTERNAL_SECRET")
    assert client.post("/v1/p2p/internal/invite", json=body, headers={"X-Plan2Photo-Internal": ""}).status_code == 403
    monkeypatch.setenv("PLAN2PHOTO_INTERNAL_SECRET", SECRET)
    monkeypatch.delenv("APP_MODE")
    # Contractor Ops itself never serves the internal routes
    assert client.post("/v1/p2p/internal/invite", json=body, headers={"X-Plan2Photo-Internal": SECRET}).status_code == 403


def test_invite_link_sets_password_once_and_deactivate(client, monkeypatch):
    monkeypatch.setenv("APP_MODE", "plan2photo")
    monkeypatch.setenv("PLAN2PHOTO_INTERNAL_SECRET", SECRET)
    h = {"X-Plan2Photo-Internal": SECRET}
    r = client.post("/v1/p2p/internal/invite", json={"email": "Inv2@example.com", "kind": "customer", "monthly_cap": 3}, headers=h)
    assert r.status_code == 201, r.text
    d = r.json()
    assert d["email"] == "inv2@example.com" and d["set_password_path"].startswith("/reset?token=")
    assert client.post("/v1/p2p/internal/invite", json={"email": "inv2@example.com"}, headers=h).status_code == 409
    token = d["set_password_path"].split("token=", 1)[1]
    assert client.get("/reset?token=" + token).status_code == 200
    # nobody knows the random first password
    assert client.post("/v1/auth/login", json={"username": "inv2@example.com", "password": "whatever-123"}).status_code == 401
    assert client.post("/v1/auth/accept-invite", json={"token": token, "password": "Invited-Pass-123"}).status_code == 200
    assert client.post("/v1/auth/accept-invite", json={"token": token, "password": "Another-Pass-123"}).status_code in (400, 404, 410)
    assert client.post("/v1/auth/login", json={"username": "inv2@example.com", "password": "Invited-Pass-123"}).status_code == 200
    assert client.get("/v1/p2p/me").json() == {"kind": "customer"}
    client.post("/v1/auth/logout")
    rows = client.get("/v1/p2p/internal/accounts", headers=h).json()["accounts"]
    me = [a for a in rows if a["email"] == "inv2@example.com"][0]
    assert me["kind"] == "customer" and me["monthly_cap"] == 3 and me["active"] and me["password_set"]
    assert client.post(f"/v1/p2p/internal/accounts/{me['id']}/active", json={"active": False}, headers=h).json()["active"] is False
    assert client.post("/v1/auth/login", json={"username": "inv2@example.com", "password": "Invited-Pass-123"}).status_code in (401, 403)


def test_staff_routes_roles_confirm_and_forwarding(client, monkeypatch):
    from backend.api import plan2photo as p2p
    monkeypatch.delenv("APP_MODE", raising=False)
    calls = []

    def fake(method, path, payload=None):
        calls.append((method, path, payload))
        if path.endswith("/invite") or path.endswith("/link"):
            return {"ok": True, "email": "x@example.com", "set_password_path": "/reset?token=abc"}
        return {"accounts": []}
    monkeypatch.setattr(p2p, "_p2p_call", fake)
    monkeypatch.setenv("PLAN2PHOTO_SERVICE_URL", "https://p2p.example.test")
    assert client.get("/v1/plan2photo-admin/accounts").status_code == 401
    login(client, "field")
    assert client.get("/v1/plan2photo-admin/accounts").status_code == 403
    client.post("/v1/auth/logout")
    login(client, "pm")
    assert client.get("/v1/plan2photo-admin/accounts").status_code == 200
    assert client.post("/v1/plan2photo-admin/invite", json={"email": "x@example.com", "kind": "tester"}).status_code == 400
    r = client.post("/v1/plan2photo-admin/invite", json={"email": "x@example.com", "kind": "tester", "monthly_cap": 5, "confirm": True})
    assert r.status_code == 201, r.text
    assert r.json()["set_password_url"] == "https://p2p.example.test/reset?token=abc" and r.json()["emailed"] is False
    assert calls[-1][2]["kind"] == "tester" and calls[-1][2]["monthly_cap"] == 5
    assert client.post("/v1/plan2photo-admin/accounts/1/active", json={"active": False}).status_code == 400
    assert client.post("/v1/plan2photo-admin/accounts/1/active", json={"active": False, "confirm": True}).status_code == 200
    assert client.post("/v1/plan2photo-admin/accounts/1/link", json={"confirm": True}).json()["set_password_url"].endswith("token=abc")
    client.post("/v1/auth/logout")
    monkeypatch.setenv("APP_MODE", "plan2photo")
    assert client.get("/v1/plan2photo-admin/accounts").status_code in (401, 404)   # the Plan2Photo service never serves the staff routes


def test_staff_panel_markup_and_confirm():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent / "frontend"
    html = (root / "index.html").read_text()
    js = (root / "p2p_admin.js").read_text()
    assert 'id="p2pAdminPanel"' in html and 'src="/p2p_admin.js"' in html
    assert js.count("confirm(") >= 3 and "confirm: true" in js
