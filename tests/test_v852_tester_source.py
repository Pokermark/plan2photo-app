"""v8.54.0: the page and files a tester (or other outside login) receives contain no Calhoun name, logo file
reference or hidden company-screen text. Staff still get the full page with the Calhoun & Co logo."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

import pytest


@pytest.fixture
def login(seeded, monkeypatch):
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "true")
    from fastapi.testclient import TestClient
    from backend.api.main import app
    clients = []

    def _login(role):
        c = TestClient(app)
        c.__enter__()
        clients.append(c)
        u, pw = {"owner": ("owner@demo.local", "Demo-Owner-2026")}[role]
        assert c.post("/v1/auth/login", json={"username": u, "password": pw}).status_code == 200
        return c

    yield _login
    for c in clients:
        c.__exit__(None, None, None)



def _mk_tester(owner, email="tester-src-test@example.com", pw="Tester-Pass-1"):
    r = owner.post("/v1/render-feedback/testers", json={"email": email, "name": "Src tester", "password": pw})
    assert r.status_code == 201, r.text
    return email, pw


def _as(email, pw, monkeypatch):
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "true")
    from fastapi.testclient import TestClient
    from backend.api.main import app
    c = TestClient(app)
    c.__enter__()
    assert c.post("/v1/auth/login", json={"username": email, "password": pw}).status_code == 200
    return c


def test_tester_locked_out_of_contractor_ops_pages(login, monkeypatch):
    """v8.54.0 (Mark): testers get no Contractor Ops pages for now, Field, legal and docs pages included."""
    owner = login("owner")
    email, pw = _mk_tester(owner)
    c = _as(email, pw, monkeypatch)
    try:
        for page in ("/", "/index.html", "/launch", "/field", "/field/", "/field.html", "/field.js", "/field_i18n.js",
                     "/sw.js", "/app.js", "/calhoun-logo.svg", "/eula", "/privacy", "/docs", "/manifest.webmanifest"):
            r = c.get(page)
            assert r.status_code == 403, (page, r.status_code)
            assert "calhoun" not in r.text.lower(), page
            assert "Plan2Photo" in r.text, page
    finally:
        c.__exit__(None, None, None)


def test_staff_page_still_has_logo_and_company_screens(login, monkeypatch):
    owner = login("owner")
    for page in ("/", "/launch"):
        html = owner.get(page).text
        assert 'src="/calhoun-logo.svg"' in html
        assert 'id="tab-setup"' in html and "/calhoun_screen_logo.js" in html
    assert owner.get("/calhoun-logo.svg").status_code == 200


def test_tester_login_reloads_to_get_filtered_page():
    js = (ROOT / "frontend" / "app.js").read_text()
    assert '["tester", "subcontractor", "customer"].indexOf(j.user.role) >= 0) { location.reload(); return; }' in js
