"""v8.61.0: Plan2Photo installable PWA (own manifest, icons, service worker) and the install welcome screen."""
import json

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(seeded, monkeypatch):
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "true")
    from backend.api.main import app
    with TestClient(app) as c:
        yield c


def test_plan2photo_manifest_icons_and_service_worker(client, monkeypatch):
    monkeypatch.setenv("APP_MODE", "plan2photo")
    r = client.get("/p2p.webmanifest")
    assert r.status_code == 200 and "manifest" in r.headers["content-type"]
    mf = json.loads(r.text)
    assert mf["name"] == "Plan2Photo" and mf["short_name"] == "Plan2Photo"
    assert mf["start_url"].startswith("/") and mf["scope"] == "/" and mf["display"] == "standalone"
    sizes = {i["sizes"] for i in mf["icons"]}
    assert {"192x192", "512x512"} <= sizes
    for i in mf["icons"]:
        assert i["src"].startswith("/p2p-icons/")
        img = client.get(i["src"])
        assert img.status_code == 200 and img.headers["content-type"] == "image/png"
    assert "calhoun" not in r.text.lower() and "contractor" not in r.text.lower()
    sw = client.get("/sw.js")
    assert sw.status_code == 200 and "plan2photo" in sw.text and "addEventListener(\"fetch\"" in sw.text
    assert "co-shell" not in sw.text
    assert client.get("/manifest.webmanifest").status_code == 404
    for page in ("/signin", "/reset"):
        html = client.get(page).text
        assert 'href="/p2p.webmanifest"' in html and "/p2p-icons/icon-192.png" in html and "/icons/icon-192.png" not in html
        assert "serviceWorker" in html


def test_contractor_ops_manifest_unchanged(client, monkeypatch):
    monkeypatch.delenv("APP_MODE", raising=False)
    mf = client.get("/manifest.webmanifest")
    assert mf.status_code == 200 and "Contractor Ops" in mf.text
    assert "plan2photo-v1" not in client.get("/sw.js").text
    assert client.get("/welcome").status_code in (200, 404)


def test_welcome_install_screen_and_invite_redirect(client, monkeypatch):
    from backend.api import plan2photo as p2p
    monkeypatch.setenv("APP_MODE", "plan2photo")
    assert client.get("/welcome", follow_redirects=False).headers["location"] == "/signin"
    from backend.database import SessionLocal
    db = SessionLocal()
    try:
        u = p2p.create_account(db, email="pwa@example.com", password=None, name="P", kind="customer", monthly_cap=3)
        path = p2p._new_set_password_link(db, u, "test")
        db.commit()
    finally:
        db.close()
    assert 'location.href="/welcome"' in client.get(path).text
    token = path.split("token=", 1)[1]
    r = client.post("/v1/auth/accept-invite", json={"token": token, "password": "Pwa-Pass-1234"})
    assert r.status_code == 200 and "co_session" in r.cookies
    w = client.get("/welcome")
    assert w.status_code == 200
    for marker in ("Welcome, install Plan2Photo", "Install Plan2Photo", "Continue in browser", "beforeinstallprompt",
                   "Add to Home Screen", "Add to Home screen", "install icon", "Open app"):
        assert marker in w.text, marker
    assert client.get("/").status_code == 200          # signed in, no second login
    assert "p2pInstallTip" in client.get("/p2p_polish.js").text
