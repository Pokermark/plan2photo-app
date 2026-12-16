"""Phase 10 (v7.2.0): 4-digit clock PIN (hashed) + REQUIRED photo on clock-in and clock-out (JSON base64 or multipart),
DB-backed photos with RBAC'd serving endpoints, Setup > Users PIN management, startup migration, frontend wiring.
This module is excluded from conftest's automatic PIN/photo filler, so every rule is exercised explicitly."""
import base64
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

PW = {"owner": ("owner@demo.local", "Demo-Owner-2026"), "pm": ("pm@demo.local", "Demo-PM-2026"),
      "bookkeeper": ("bookkeeper@demo.local", "Demo-Books-2026"),
      "superintendent": ("super@demo.local", "Demo-Super-2026"), "field": ("field@demo.local", "Demo-Field-2026")}
PIN = "2468"                                            # test-only (conftest seeds every demo login with it)
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFBQIAX8jx0gAAAABJRU5ErkJggg==")
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01" + b"\x00" * 64 + b"\xff\xd9"
B64 = base64.b64encode(PNG).decode()
FRONTEND = Path(__file__).resolve().parent.parent / "frontend"


@pytest.fixture()
def login(seeded, monkeypatch):
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "true")
    from backend.api.main import app
    clients = []

    def _login(role):
        c = TestClient(app)
        c.__enter__()
        clients.append(c)
        u, pw = PW[role]
        assert c.post("/v1/auth/login", json={"username": u, "password": pw}).status_code == 200
        return c
    yield _login
    for c in clients:
        c.__exit__(None, None, None)


def jid(c):
    return c.get("/v1/jobs").json()[0]["id"]


def cin(c, job, **kw):
    return c.post("/v1/timeclock/clock-in", json={"job_id": job, "work_description": "framing walls", **kw})


def cout(c, **kw):
    return c.post("/v1/timeclock/clock-out", json=kw)


def user_id(c, username):
    return next(u["id"] for u in c.get("/v1/auth/users").json() if u["username"] == username)


# ----------------------------------------------------------------------------- PIN storage
def test_pin_hashing_and_validation():
    from backend import auth
    h = auth.hash_pin("1234")
    assert h.startswith("pbkdf2_sha256$") and "1234" not in h
    assert h != auth.hash_pin("1234")                     # per-record salt
    assert auth.verify_pin("1234", h) and not auth.verify_pin("4321", h) and not auth.verify_pin(None, h)
    assert not auth.verify_pin("1234", None) and not auth.verify_pin("12345", h)
    for bad in ("123", "12345", "abcd", "12a4", "", " 123", 1234):
        with pytest.raises(Exception):
            auth.hash_pin(bad)


def test_owner_sets_pin_never_returned(login):
    o = login("owner")
    fid = user_id(o, "field@demo.local")
    for bad in ("123", "12345", "abcd", "12 4"):
        assert o.post(f"/v1/auth/users/{fid}/clock-pin", json={"pin": bad}).status_code == 422, bad
    r = o.post(f"/v1/auth/users/{fid}/clock-pin", json={"pin": "9753"})
    assert r.status_code == 200 and r.json()["has_clock_pin"] is True
    assert "9753" not in r.text and "clock_pin_hash" not in r.text
    users = o.get("/v1/auth/users")
    assert "clock_pin_hash" not in users.text and all("has_clock_pin" in u for u in users.json())
    from backend import models as m
    from backend.database import SessionLocal
    with SessionLocal() as s:
        stored = s.get(m.UserAccount, fid).clock_pin_hash
        assert stored.startswith("pbkdf2_sha256$") and "9753" not in stored
        audit = s.scalars(select(m.AuditLog).where(m.AuditLog.action == "user.clock_pin_set")).all()
        assert audit and "9753" not in json.dumps([a.detail for a in audit])
    # alias route + clearing
    r = o.post(f"/v1/users/{fid}/clock-pin", json={"pin": None})
    assert r.status_code == 200 and r.json()["has_clock_pin"] is False


def test_pin_rbac(login):
    o, pm = login("owner"), login("pm")
    oid, fid = user_id(o, "owner@demo.local"), user_id(o, "field@demo.local")
    assert pm.post(f"/v1/auth/users/{fid}/clock-pin", json={"pin": "1111"}).status_code == 200      # PM may set crew PINs
    assert pm.post(f"/v1/auth/users/{oid}/clock-pin", json={"pin": "1111"}).status_code == 403      # never an owner's
    assert o.post(f"/v1/auth/users/{oid}/clock-pin", json={"pin": "1111"}).status_code == 200       # owner sets own
    for role in ("bookkeeper", "superintendent", "field"):
        assert login(role).post(f"/v1/auth/users/{fid}/clock-pin", json={"pin": "2222"}).status_code == 403, role


# ----------------------------------------------------------------------------- clock in / out enforcement
def test_clock_in_requires_pin_and_photo(login):
    f = login("field")
    job = jid(f)
    r = cin(f, job, photo_base64=B64)
    assert r.status_code == 400 and "4-digit" in r.json()["detail"]
    r = cin(f, job, pin="1111", photo_base64=B64)
    assert r.status_code == 400 and r.json()["detail"] == "Wrong clock PIN"
    r = cin(f, job, pin=PIN)
    assert r.status_code == 422 and r.json()["detail"] == "A clock-in photo is required"
    r = cin(f, job, pin=PIN, photo_base64=base64.b64encode(b"not an image at all").decode())
    assert r.status_code == 422 and "JPEG, PNG, WebP or GIF" in r.json()["detail"]
    assert f.get("/v1/timeclock/active").json()["active_punch"] is None          # nothing was created
    r = cin(f, job, pin=PIN, photo_base64="data:image/png;base64," + B64)
    assert r.status_code == 201, r.text
    pu = r.json()["punch"]
    assert pu["has_clock_in_photo"] and not pu["has_clock_out_photo"]
    assert pu["clock_in_photo_url"] == f"/v1/timeclock/punches/{pu['id']}/photo/in" and pu["clock_out_photo_url"] is None


def test_clock_out_requires_pin_and_photo(login):
    f = login("field")
    assert cin(f, jid(f), pin=PIN, photo_base64=B64).status_code == 201
    r = cout(f, photo_base64=B64)
    assert r.status_code == 400 and "4-digit" in r.json()["detail"]
    r = cout(f, pin="0000", photo_base64=B64)
    assert r.status_code == 400 and r.json()["detail"] == "Wrong clock PIN"
    r = cout(f, pin=PIN)
    assert r.status_code == 422 and r.json()["detail"] == "A clock-out photo is required"
    assert f.get("/v1/timeclock/active").json()["active_punch"] is not None       # still on the clock
    r = cout(f, pin=PIN, photo_base64=base64.b64encode(JPEG).decode())
    assert r.status_code == 200, r.text
    pu = r.json()["punch"]
    assert pu["has_clock_in_photo"] and pu["has_clock_out_photo"] and pu["status"] == "completed"
    assert r.json()["timesheet"]["punch"]["clock_out_photo_url"].endswith("/photo/out")


def test_multipart_upload_and_size_limit(login):
    f = login("field")
    job = jid(f)
    r = f.post("/v1/timeclock/clock-in", data={"job_id": str(job), "work_description": "pour slab", "pin": PIN},
               files={"photo": ("me.jpg", JPEG, "image/jpeg")})
    assert r.status_code == 201, r.text
    pid = r.json()["punch"]["id"]
    big = b"\xff\xd8\xff" + b"0" * (5 * 1024 * 1024 + 10)
    r = f.post("/v1/timeclock/clock-out", data={"pin": PIN}, files={"photo": ("big.jpg", big, "image/jpeg")})
    assert r.status_code == 422 and "too large" in r.json()["detail"]
    r = f.post("/v1/timeclock/clock-out", data={"pin": PIN, "break_minutes": "15"}, files={"photo": ("o.png", PNG, "image/png")})
    assert r.status_code == 200, r.text
    img = f.get(f"/v1/timeclock/punches/{pid}/photo/in")
    assert img.status_code == 200 and img.headers["content-type"] == "image/jpeg" and img.content == JPEG
    img = f.get(f"/v1/timeclock/punches/{pid}/photo/out")
    assert img.status_code == 200 and img.headers["content-type"] == "image/png" and img.content == PNG


def test_field_without_pin_gets_clear_message(login):
    o, f = login("owner"), login("field")
    fid = user_id(o, "field@demo.local")
    o.post(f"/v1/auth/users/{fid}/clock-pin", json={"pin": None})
    r = cin(f, jid(f), pin=PIN, photo_base64=B64)
    assert r.status_code == 400 and r.json()["detail"] == "Ask your manager to set your 4-digit clock PIN in Setup > Users"
    oid = user_id(o, "owner@demo.local")
    o.post(f"/v1/auth/users/{oid}/clock-pin", json={"pin": None})
    r = cin(o, jid(o), pin=PIN, photo_base64=B64)                    # owner clocking himself
    assert r.status_code == 400 and "Setup > Users" in r.json()["detail"]


def test_manager_override_for_crew_but_photo_still_required(login, seeded):
    sup = login("superintendent")
    job, tyler = jid(sup), seeded["employee_ids"]["Tyler Nguyen"]
    r = cin(sup, job, crew_member_id=tyler)
    assert r.status_code == 422 and r.json()["detail"] == "A clock-in photo is required"
    r = cin(sup, job, crew_member_id=tyler, pin="1357", photo_base64=B64)        # a typed PIN must be right
    assert r.status_code == 400
    r = cin(sup, job, crew_member_id=tyler, photo_base64=B64)                    # manager override, no PIN
    assert r.status_code == 201, r.text
    r = cout(sup, crew_member_id=tyler, pin=PIN, photo_base64=B64)              # manager's own PIN also accepted
    assert r.status_code == 200, r.text
    # but the superintendent clocking HIMSELF needs his PIN
    r = cin(sup, job, photo_base64=B64)
    assert r.status_code == 400 and "PIN" in r.json()["detail"]


def test_wrong_pin_lockout(login):
    f = login("field")
    job = jid(f)
    for _ in range(5):
        assert cin(f, job, pin="0000", photo_base64=B64).status_code == 400
    r = cin(f, job, pin=PIN, photo_base64=B64)
    assert r.status_code == 429 and "wait 15 minutes" in r.json()["detail"]


# ----------------------------------------------------------------------------- photo serving RBAC
def test_photo_rbac(login, seeded):
    sup, f = login("superintendent"), login("field")
    job, tyler = jid(sup), seeded["employee_ids"]["Tyler Nguyen"]
    other = cin(sup, job, crew_member_id=tyler, photo_base64=B64).json()["punch"]["id"]
    mine = cin(f, job, pin=PIN, photo_base64=base64.b64encode(JPEG).decode()).json()["punch"]["id"]
    assert f.get(f"/v1/timeclock/punches/{mine}/photo/in").content == JPEG
    assert f.get(f"/v1/timeclock/punches/{other}/photo/in").status_code == 403
    assert f.get(f"/v1/timeclock/punches/{mine}/photo/out").status_code == 404          # not clocked out yet
    for role in ("owner", "pm", "bookkeeper", "superintendent"):
        c = login(role)
        for pid, body in ((other, PNG), (mine, JPEG)):
            r = c.get(f"/v1/timeclock/punches/{pid}/photo/in")
            assert r.status_code == 200 and r.content == body, role
    assert f.get("/v1/timeclock/punches/999999/photo/in").status_code == 404
    from backend.api.main import app
    with TestClient(app) as anon:
        assert anon.get(f"/v1/timeclock/punches/{mine}/photo/in").status_code == 401
    # subcontractor login -> 403
    from backend import auth
    from backend.database import SessionLocal
    with SessionLocal() as s:
        auth.create_user(s, 1, username="sub@example.com", password="Sub-Portal-2026", role="subcontractor", display_name="Sub Co")
        s.commit()
    sc = TestClient(app)
    sc.__enter__()
    assert sc.post("/v1/auth/login", json={"username": "sub@example.com", "password": "Sub-Portal-2026"}).status_code == 200
    assert sc.get(f"/v1/timeclock/punches/{mine}/photo/in").status_code == 403
    sc.__exit__(None, None, None)
    # punch JSON and lists never carry the bytes, only flags + URLs
    lst = sup.get("/v1/timeclock/punches").json()
    assert all("clock_in_photo_bytes" not in p and "has_clock_in_photo" in p for p in lst)
    m = sup.get("/v1/timeclock/map").json()
    assert any(p["clock_in_photo_url"] for p in m["punches"])


# ----------------------------------------------------------------------------- migration
def test_startup_migration_adds_phase10_columns(tmp_path):
    from sqlalchemy import create_engine, inspect, text
    from backend.database import run_startup_migrations
    eng = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with eng.begin() as c:
        c.execute(text("CREATE TABLE user_accounts (id INTEGER PRIMARY KEY, username VARCHAR(200), role VARCHAR(20))"))
        c.execute(text("CREATE TABLE time_punches (id INTEGER PRIMARY KEY, crew_member_id INTEGER, status VARCHAR(12))"))
        c.execute(text("CREATE TABLE jobs (id INTEGER PRIMARY KEY, name VARCHAR(200))"))
        c.execute(text("CREATE TABLE receipts (id INTEGER PRIMARY KEY, company_id INTEGER)"))
        c.execute(text("CREATE TABLE job_budget_lines (id INTEGER PRIMARY KEY, company_id INTEGER)"))
        c.execute(text("INSERT INTO user_accounts VALUES (1, 'a@b.co', 'field')"))
        c.execute(text("INSERT INTO time_punches VALUES (7, 3, 'completed')"))
    added = set(run_startup_migrations(eng))
    assert {"user_accounts.clock_pin_hash", "time_punches.clock_in_photo_bytes", "time_punches.clock_in_photo_mime",
            "time_punches.clock_out_photo_bytes", "time_punches.clock_out_photo_mime"} <= added
    again = run_startup_migrations(eng)
    assert not any(x.startswith(("time_punches.clock_", "user_accounts.clock_pin")) for x in again)
    cols = {c["name"] for c in inspect(eng).get_columns("time_punches")}
    assert {"clock_in_photo_bytes", "clock_out_photo_mime"} <= cols
    with eng.connect() as c:
        assert c.execute(text("SELECT status FROM time_punches WHERE id = 7")).scalar() == "completed"
        assert c.execute(text("SELECT username FROM user_accounts WHERE id = 1")).scalar() == "a@b.co"
        assert c.execute(text("SELECT clock_pin_hash FROM user_accounts WHERE id = 1")).scalar() is None
    eng.dispose()


# ----------------------------------------------------------------------------- frontend
def test_frontend_wiring():
    html = (FRONTEND / "index.html").read_text()
    for side in ("In", "Out"):
        assert f'id="clockPin{side}" class="pinbox" type="password" inputmode="numeric" maxlength="4" pattern="[0-9]{{4}}" autocomplete="one-time-code"' in html
        assert f'id="clockPhoto{side}" type="file" accept="image/*" capture="user"' in html
        assert f'id="clockPhotoPrev{side}"' in html
    assert html.count("Take Photo (Required)") == 2
    js = (FRONTEND / "app.js").read_text()
    assert "shrinkPhoto" in js and "max = 1024" in js and 'toDataURL("image/jpeg"' in js and "photo_base64" in js
    dic = (FRONTEND / "i18n_dict.js").read_text()      # v8.9.2: the messages live in the EN/ES dictionary, app.js calls i18n.t(key)
    assert "clock.needPhotoIn" in js and "clock.needPhotoOut" in js and "punchPhotos(pu)" in js
    assert "A clock-in photo is required" in dic and "A clock-out photo is required" in dic
    setup = (FRONTEND / "setup.js").read_text()
    assert "PIN set" in setup and "No PIN" in setup and "/clock-pin" in setup and "Set PIN" in setup
    assert "punchPhotos" in (FRONTEND / "crewmap.js").read_text()
    sw = (FRONTEND / "sw.js").read_text()
    assert "co-shell-v8.33.0" in sw
