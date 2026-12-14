"""v8.23.0: shared temporary login (Calhoun1 / PIN 1111) with a forced password + PIN change on first sign-in,
for the office app and the Calhoun Field app."""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
TEMP_PW, TEMP_PIN = "Calhoun1", "1111"
OWNER = ("owner@demo.local", "Demo-Owner-2026")
FIELD = ("field@demo.local", "Demo-Field-2026")


@pytest.fixture()
def app_on(seeded, monkeypatch):
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "true")
    from backend.api.main import app
    with TestClient(app) as c:
        yield c


def login(c, user, pw):
    return c.post("/v1/auth/login", json={"username": user, "password": pw})


def reset_to_temp(c, username):
    assert login(c, *OWNER).status_code == 200
    users = c.get("/v1/auth/users").json()
    uid = next(u["id"] for u in users if u["username"] == username)
    r = c.post(f"/v1/auth/users/{uid}/reset-temporary")
    assert r.status_code == 200, r.text
    c.post("/v1/auth/logout")
    return uid


def test_forced_change_blocks_apis_until_done(app_on):
    c = app_on
    reset_to_temp(c, FIELD[0])
    r = login(c, FIELD[0], TEMP_PW)
    assert r.status_code == 200 and r.json()["principal"]["must_change_credentials"] is True
    me = c.get("/v1/auth/me").json()
    assert me["must_change_credentials"] is True
    for path in ("/v1/timeclock/active", "/v1/field/jobs", "/v1/jobs", "/v1/auth/users"):
        r = c.get(path)
        assert r.status_code == 403 and r.json().get("code") == "must_change_credentials", (path, r.status_code, r.text)
    assert c.post("/v1/timeclock/clock-in", json={}).status_code == 403
    # logout still works
    assert c.post("/v1/auth/logout").status_code == 200


def test_change_then_temp_credentials_stop_working(app_on):
    c = app_on
    reset_to_temp(c, FIELD[0])
    assert login(c, FIELD[0], TEMP_PW).status_code == 200
    r = c.post("/v1/auth/change-credentials", json={"new_password": "MyOwnPass99", "confirm_password": "MyOwnPass99",
                                                    "new_pin": "4826", "confirm_pin": "4826"})
    assert r.status_code == 200, r.text
    assert c.get("/v1/auth/me").json()["must_change_credentials"] is False
    assert c.get("/v1/timeclock/active").status_code == 200          # unblocked, same session kept
    c.post("/v1/auth/logout")
    assert login(c, FIELD[0], TEMP_PW).status_code == 401            # temporary password no longer works
    assert login(c, FIELD[0], "MyOwnPass99").status_code == 200
    assert c.get("/v1/auth/me").json()["must_change_credentials"] is False
    from backend import auth, models as m
    from backend.database import SessionLocal
    from sqlalchemy import select
    with SessionLocal() as s:
        u = s.scalar(select(m.UserAccount).where(m.UserAccount.username == FIELD[0]))
        assert auth.verify_pin("4826", u.clock_pin_hash)
        from backend.services import temp_login
        assert not temp_login.pin_matches(TEMP_PIN, u.clock_pin_hash)
        assert u.password_hash.startswith("scrypt$") and TEMP_PW not in u.password_hash


@pytest.mark.parametrize("pw,pin,why", [
    (TEMP_PW, "4826", "temporary password"),
    ("short", "4826", "8 characters"),
    ("MyOwnPass99", "111", "temporary PIN"),
    ("MyOwnPass99", "1111", "temporary PIN"),
    ("MyOwnPass99", "12a4", "4 digits"),
    ("MyOwnPass99", "48261", "4 digits"),
    ("MyOwnPass99", "", "4 digits"),
])
def test_new_credential_rules(app_on, pw, pin, why):
    c = app_on
    reset_to_temp(c, FIELD[0])
    assert login(c, FIELD[0], TEMP_PW).status_code == 200
    r = c.post("/v1/auth/change-credentials", json={"new_password": pw, "new_pin": pin})
    assert r.status_code == 422, r.text
    assert why in r.json()["detail"]
    assert c.get("/v1/auth/me").json()["must_change_credentials"] is True   # still forced


def test_confirmation_mismatch(app_on):
    c = app_on
    reset_to_temp(c, FIELD[0])
    login(c, FIELD[0], TEMP_PW)
    r = c.post("/v1/auth/change-credentials", json={"new_password": "MyOwnPass99", "confirm_password": "Other12345", "new_pin": "4826"})
    assert r.status_code == 422 and "match" in r.json()["detail"]
    r = c.post("/v1/auth/change-credentials", json={"new_password": "MyOwnPass99", "new_pin": "4826", "confirm_pin": "4827"})
    assert r.status_code == 422 and "PIN" in r.json()["detail"]


def test_owner_is_included_and_other_users_unaffected_by_admin_reset(app_on):
    c = app_on
    reset_to_temp(c, OWNER[0])
    assert login(c, *OWNER).status_code == 401
    r = login(c, OWNER[0], TEMP_PW)
    assert r.status_code == 200 and r.json()["principal"]["must_change_credentials"] is True
    assert c.get("/v1/jobs").json().get("code") == "must_change_credentials"
    r = c.post("/v1/auth/change-credentials", json={"new_password": "OwnerNewPass1", "new_pin": "7391"})
    assert r.status_code == 200
    assert c.get("/v1/jobs").status_code == 200
    # field login untouched by the owner's reset
    c.post("/v1/auth/logout")
    assert login(c, *FIELD).status_code == 200


def test_new_users_default_to_temporary_unless_admin_sets_password(app_on):
    c = app_on
    assert login(c, *OWNER).status_code == 200
    r = c.post("/v1/auth/users", json={"username": "new.pm@example.com", "role": "pm", "display_name": "New PM"})
    assert r.status_code == 201, r.text
    assert r.json()["must_change_credentials"] is True and r.json()["has_clock_pin"] is True
    r = c.post("/v1/auth/users", json={"username": "custom.pm@example.com", "role": "pm", "password": "ChosenPass123"})
    assert r.status_code == 201 and r.json()["must_change_credentials"] is False
    r = c.post("/v1/auth/users", json={"username": "short.pm@example.com", "role": "pm", "password": "short"})
    assert r.status_code == 422
    c.post("/v1/auth/logout")
    assert login(c, "new.pm@example.com", TEMP_PW).json()["principal"]["must_change_credentials"] is True
    c.post("/v1/auth/logout")
    assert login(c, "custom.pm@example.com", "ChosenPass123").json()["principal"]["must_change_credentials"] is False


def test_rollout_resets_existing_active_logins_once(seeded, monkeypatch, tmp_path):
    monkeypatch.setenv("CONTRACTOR_OPS_TEMP_LOGIN_ROLLOUT", "true")
    from backend import auth, models as m
    from backend.database import SessionLocal
    from backend.services import temp_login
    from sqlalchemy import select
    with SessionLocal() as s:
        # one inactive login must be left alone
        pm = s.scalar(select(m.UserAccount).where(m.UserAccount.username == "pm@demo.local"))
        pm.active = False
        s.commit()
    done = temp_login.run_rollout_at_startup()
    assert done is not None and len(done) >= 4
    names = {d["username"] for d in done}
    assert "owner@demo.local" in names and "field@demo.local" in names and "pm@demo.local" not in names
    assert temp_login.run_rollout_at_startup() is None                 # only once
    with SessionLocal() as s:
        o = s.scalar(select(m.UserAccount).where(m.UserAccount.username == "owner@demo.local"))
        assert o.must_change_credentials and auth.verify_password(TEMP_PW, o.password_hash)
        assert temp_login.pin_matches(TEMP_PIN, o.clock_pin_hash)
        pm = s.scalar(select(m.UserAccount).where(m.UserAccount.username == "pm@demo.local"))
        assert not pm.must_change_credentials and auth.verify_password("Demo-PM-2026", pm.password_hash)
        # someone who has changed theirs is not reset by a restart
        o.password_hash = auth.hash_password("ChangedAlready1")
        o.must_change_credentials = False
        s.commit()
    assert temp_login.run_rollout_at_startup() is None
    with SessionLocal() as s:
        o = s.scalar(select(m.UserAccount).where(m.UserAccount.username == "owner@demo.local"))
        assert auth.verify_password("ChangedAlready1", o.password_hash)


def test_api_key_not_affected(seeded, monkeypatch):
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "true")
    monkeypatch.setenv("CONTRACTOR_OPS_API_KEY", "test-service-key-123")
    from backend.api.main import app
    from backend.services import temp_login
    temp_login.run_rollout_at_startup()
    with TestClient(app) as c:
        r = c.get("/v1/jobs", headers={"X-API-Key": "test-service-key-123"})
        assert r.status_code == 200
        assert c.get("/v1/auth/me", headers={"X-API-Key": "test-service-key-123"}).json()["must_change_credentials"] is False


def test_field_app_flow_pages_and_assets(app_on):
    c = app_on
    assert "/first_login.js" in c.get("/field").text and "/first_login.js" in c.get("/").text
    js = (FRONTEND / "first_login.js").read_text()
    assert TEMP_PW not in js and "Hobbs" not in js                       # never in client code
    assert "Cree su propia" in js                                        # Spanish
    assert "FirstLogin" in (FRONTEND / "field.js").read_text() and "FirstLogin" in (FRONTEND / "app.js").read_text()
    assert "Reset to temporary login" in (FRONTEND / "setup.js").read_text()
    # field app: a field-only login on the temporary credentials is forced, then works with the new PIN
    reset_to_temp(c, FIELD[0])
    r = login(c, FIELD[0], TEMP_PW)
    assert r.json()["principal"]["must_change_credentials"] is True
    assert c.get("/v1/field/jobs", headers={"X-Client": "field-app"}).status_code == 403
    assert c.get("/v1/auth/credentials-status").json() == {"must_change_credentials": True, "pin_required": True, "pin_length": 4}
    r = c.post("/v1/auth/change-credentials", json={"new_password": "FieldOwnPass1", "new_pin": "5937"})
    assert r.status_code == 200
    assert c.get("/v1/field/jobs", headers={"X-Client": "field-app"}).status_code == 200
