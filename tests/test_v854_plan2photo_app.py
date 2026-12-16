"""v8.54.0: Plan2Photo app mode. With APP_MODE unset (the Contractor Ops service) nothing changes; with APP_MODE=plan2photo
only the Plan2Photo sign-in / sign-up / reset pages and the Rendering, Photo mode and Plan from photos screen are served."""
import re

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(seeded, monkeypatch):
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "true")
    from backend.api.main import app
    with TestClient(app) as c:
        yield c


def test_contractor_ops_unchanged_without_app_mode(client, monkeypatch):
    monkeypatch.delenv("APP_MODE", raising=False)
    assert client.get("/signin").status_code == 404
    assert client.get("/signup").status_code == 404
    assert client.post("/v1/p2p/signup", json={"email": "x@example.com", "password": "Passw0rd-123"}).status_code == 403
    home = client.get("/")
    assert home.status_code == 200 and "calhoun" in home.text.lower() and 'id="tab-setup"' in home.text
    assert client.get("/eula").status_code == 200 and client.get("/field").status_code == 200


def test_plan2photo_pages_signup_and_main_screen(client, monkeypatch):
    monkeypatch.setenv("APP_MODE", "plan2photo")
    monkeypatch.setenv("PLAN2PHOTO_SIGNUP", "open")
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/signin"
    for p in ("/signin", "/signup", "/reset", "/terms", "/privacy"):
        page = client.get(p)
        assert page.status_code == 200 and "Plan2Photo" in page.text and "calhoun" not in page.text.lower(), p
    assert "DRAFT for Mark" in client.get("/terms").text and "DRAFT for Mark" in client.get("/privacy").text
    for p in ("/field", "/eula", "/docs", "/calhoun-logo.svg", "/launch"):
        assert client.get(p).status_code == 404, p
    assert "plan2photo-v1" in client.get("/sw.js").text          # v8.61.0: Plan2Photo's own service worker
    s = client.post("/v1/p2p/signup", json={"email": "cust-p2p@example.com", "password": "Cust-Pass-123", "name": "C"})
    assert s.status_code == 201, s.text
    assert client.post("/v1/p2p/signup", json={"email": "cust-p2p@example.com", "password": "Cust-Pass-123"}).status_code == 409
    assert client.post("/v1/auth/login", json={"username": "cust-p2p@example.com", "password": "Cust-Pass-123"}).status_code == 200
    home = client.get("/")
    assert home.status_code == 200 and "calhoun" not in home.text.lower() and "contractor ops" not in home.text.lower()
    assert re.findall(r'<section id="(tab-[a-z]+)"', home.text) == ["tab-rendering"]
    for src in set(re.findall(r'<script src="(/[^"]+)"', home.text)):
        body = client.get(src)
        assert body.status_code == 200 and "calhoun" not in body.text.lower(), src
    assert client.get("/v1/tester/me").json()["monthly_cap"] == 3
    assert client.get("/v1/jobs").status_code == 403                   # no Contractor Ops data, ever
    assert client.get("/v1/employees").status_code == 403
    rr = client.post("/v1/p2p/reset-request", json={"email": "cust-p2p@example.com"}).json()
    assert rr["ok"] and "token" not in rr


def test_plan2photo_refuses_staff_logins(client, monkeypatch):
    monkeypatch.setenv("APP_MODE", "plan2photo")
    assert client.post("/v1/auth/login", json={"username": "owner@demo.local", "password": "Demo-Owner-2026"}).status_code == 200
    r = client.get("/")
    assert r.status_code == 403 and "calhoun" not in r.text.lower()
    assert client.get("/v1/jobs").status_code == 403


def test_migration_dry_run_then_apply_keeps_password(seeded, tmp_path, monkeypatch):
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from backend import auth, models as m
    from backend.database import Base, SessionLocal
    from scripts import migrate_testers_to_plan2photo as mig
    db = SessionLocal()
    owner = db.scalar(select(m.UserAccount).where(m.UserAccount.role == "owner"))
    u = auth.create_user(db, owner.company_id, username="mig-tester@example.com", password="Tester-Pass-1", role="tester")
    db.add(m.TesterProfile(user_id=u.id, company_id=owner.company_id, monthly_cap=60, notes="pilot", created_by="test"))
    db.commit()
    db.close()
    te = mig._engine(f"sqlite:///{tmp_path / 'p2p.db'}")
    Base.metadata.create_all(te)
    with SessionLocal() as s, Session(te) as t:
        rows = mig.plan(s, t)
        assert [r["email"] for r in rows if r["action"] == "copy"] == ["mig-tester@example.com"]
        assert t.scalar(select(m.UserAccount)) is None                     # dry run wrote nothing
        assert mig.apply(t, rows) == 1
        nu = t.scalar(select(m.UserAccount).where(m.UserAccount.username == "mig-tester@example.com"))
        assert nu.role == "tester" and auth.verify_password("Tester-Pass-1", nu.password_hash)
        assert t.scalar(select(m.TesterProfile).where(m.TesterProfile.user_id == nu.id)).monthly_cap == 60
        assert all(r["action"] != "copy" for r in mig.plan(s, t))          # running again copies nothing


def test_plan2photo_signups_closed_by_default_and_account_kind(client, monkeypatch):
    """Until Mark decides, public sign-ups are closed; the chip label comes from /v1/p2p/me."""
    from backend.api import plan2photo as p2p
    monkeypatch.setenv("APP_MODE", "plan2photo")
    monkeypatch.delenv("PLAN2PHOTO_SIGNUP", raising=False)
    page = client.get("/signup")
    assert page.status_code == 200 and "invite-only" in page.text and "Create your account" not in page.text
    assert client.post("/v1/p2p/signup", json={"email": "closed@example.com", "password": "Cust-Pass-123"}).status_code == 403
    assert client.get("/v1/p2p/me").status_code == 401
    from backend.database import SessionLocal
    db = SessionLocal()
    try:
        p2p.create_account(db, email="cust-kind@example.com", password="Cust-Pass-123", name="C", kind="customer")
        p2p.create_account(db, email="test-kind@example.com", password="Test-Pass-123", name="T", kind="tester")
        db.commit()
    finally:
        db.close()
    assert client.post("/v1/auth/login", json={"username": "cust-kind@example.com", "password": "Cust-Pass-123"}).status_code == 200
    assert client.get("/v1/p2p/me").json() == {"kind": "customer"}
    assert "/v1/p2p/me" in client.get("/").text
    client.post("/v1/auth/logout")
    assert client.post("/v1/auth/login", json={"username": "test-kind@example.com", "password": "Test-Pass-123"}).status_code == 200
    assert client.get("/v1/p2p/me").json() == {"kind": "tester"}


def test_plan2photo_signin_hides_create_account_while_signups_closed(client, monkeypatch):
    monkeypatch.setenv("APP_MODE", "plan2photo")
    monkeypatch.delenv("PLAN2PHOTO_SIGNUP", raising=False)
    page = client.get("/signin")
    assert page.status_code == 200 and "Create an account" not in page.text and "Forgot password?" in page.text
    monkeypatch.setenv("PLAN2PHOTO_SIGNUP", "closed")
    assert "Create an account" not in client.get("/signin").text
    monkeypatch.setenv("PLAN2PHOTO_SIGNUP", "open")
    assert "Create an account" in client.get("/signin").text
