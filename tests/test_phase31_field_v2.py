"""Phase 31 (v8.15.0): Calhoun Field app v2 - plain-English cost codes taken from the job budget (with an override from the budget codes),
GPS required on every field punch, an excuse note when the punch is outside the job geofence, office review flags, offline queue wiring."""
import base64
import json
import math
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
PW = {"owner": ("owner@demo.local", "Demo-Owner-2026"), "field": ("field@demo.local", "Demo-Field-2026")}
PIN = "2468"
PNG_B64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFBQIAX8jx0gAAAABJRU5ErkJggg=="
SITE = (30.3960, -88.8853)
FT_PER_DEG = math.pi / 180 * 20902230.97


def north(ft):
    return SITE[0] + ft / FT_PER_DEG


@pytest.fixture()
def login(seeded, monkeypatch):
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "true")
    from backend.api.main import app
    made = []

    def _login(role):
        c = TestClient(app)
        c.__enter__()
        made.append(c)
        assert c.post("/v1/auth/login", json={"username": PW[role][0], "password": PW[role][1]}).status_code == 200
        return c
    yield _login
    for c in made:
        c.__exit__(None, None, None)


@pytest.fixture()
def world(login):
    """The seeded field login (Field App Only by default) + a job with a site circle and a budget of only 06 and 09."""
    owner = login("owner")
    uid = next(u["id"] for u in owner.get("/v1/auth/users").json() if u["username"] == "field@demo.local")
    assert owner.put(f"/v1/security/users/{uid}/field-app", json={"field_app_only": None}).status_code == 200
    f = login("field")
    j = owner.post("/v1/jobs", json={"job_number": "F2-1", "name": "Field v2 job", "project_type": "commercial", "status": "active",
                                     "site_lat": SITE[0], "site_lng": SITE[1], "geofence_radius_ft": 500})
    assert j.status_code == 201, j.text
    jid = j.json()["id"]
    for code, amt in (("06", 40000), ("09", 25000)):
        assert owner.post(f"/v1/jobs/{jid}/budget-lines", json={"csi_code": code, "description": "x", "budget_amount": amt}).status_code == 201
    j2 = owner.post("/v1/jobs", json={"job_number": "F2-2", "name": "No budget yet", "project_type": "commercial", "status": "active"})
    assert j2.status_code == 201, j2.text
    return f, owner, jid


def clock_in(f, jid, **kw):
    body = {"job_id": jid, "work_description": "framing the walls", "pin": PIN, "photo_base64": PNG_B64,
            "lat": SITE[0], "lng": SITE[1], "accuracy_m": 6}
    body.update(kw)
    return f.post("/v1/timeclock/clock-in", json=body)


def clock_out(f, **kw):
    body = {"pin": PIN, "photo_base64": PNG_B64, "lat": SITE[0], "lng": SITE[1], "accuracy_m": 6}
    body.update(kw)
    return f.post("/v1/timeclock/clock-out", json=body)


# ----------------------------------------------------------------------------- 1. cost codes from the job budget
def test_field_jobs_carry_the_budget_codes_and_site_circle_but_no_money(world):
    f, owner, jid = world
    jobs = {j["id"]: j for j in f.get("/v1/field/jobs").json()}
    j = jobs[jid]
    assert [c["code"] for c in j["codes"]] == ["06", "09"] and j["budget"] is True
    assert j["site_lat"] == SITE[0] and j["geofence_radius_ft"] == 500
    assert "40000" not in json.dumps(j) and all(set(c) == {"code", "title"} for c in j["codes"])
    other = next(x for x in jobs.values() if x["job_number"] == "F2-2")           # a job with no budget lines lists every code
    assert len(other["codes"]) > 10


def test_suggestion_comes_from_the_budget_and_falls_back_inside_it(world):
    f, owner, jid = world
    g = lambda t: f.get("/v1/field/csi-suggest", params={"job_id": jid, "text": t}).json()["suggestion"]
    assert g("hanging drywall in the hallway")["code"] == "09"
    assert g("framing the walls")["code"] == "06"
    s = g("pouring concrete footings")                       # 03 is NOT budgeted: the answer is still a budget code, marked low
    assert s["code"] in ("06", "09") and s["confidence"] == "low" and s["in_budget"] is True
    sp = g("colando losa y cimientos")                       # Spanish works the same way
    assert sp["code"] in ("06", "09")
    assert f.get("/v1/field/csi-suggest", params={"job_id": jid, "text": ""}).json()["suggestion"] is None
    assert f.get("/v1/field/csi-suggest", params={"job_id": 999999, "text": "x"}).status_code == 404


def test_clock_in_assigns_a_budget_code_and_the_timesheet_keeps_it(world):
    f, owner, jid = world
    r = clock_in(f, jid, work_description="hanging drywall")
    assert r.status_code == 201, r.text
    assert r.json()["punch"]["csi_division"] == "09" and r.json()["punch"]["csi_confidence"] in ("high", "medium")
    o = clock_out(f)
    assert o.status_code == 200, o.text
    assert o.json()["timesheet"]["csi_code"] == "09"
    # words that only match an unbudgeted division still land on a budget code (low confidence, office sees the tag)
    r2 = clock_in(f, jid, work_description="pouring concrete footings")
    assert r2.json()["punch"]["csi_division"] in ("06", "09") and r2.json()["punch"]["csi_confidence"] == "low"
    assert clock_out(f).json()["timesheet"]["csi_code"] in ("06", "09")


def test_worker_can_override_with_a_budget_code_only(world):
    f, owner, jid = world
    bad = clock_in(f, jid, work_description="cleanup", csi_division="03")
    assert bad.status_code == 422 and "budget" in bad.text
    ok = clock_in(f, jid, work_description="cleanup", csi_division="06")
    assert ok.status_code == 201 and ok.json()["punch"]["csi_division"] == "06" and ok.json()["punch"]["csi_confidence"] == "manual"
    assert clock_out(f).json()["timesheet"]["csi_code"] == "06"
    # the office's full time clock is unchanged: it may still pick any division
    r = owner.post("/v1/timeclock/clock-in", json={"job_id": jid, "work_description": "cleanup", "csi_division": "03"})
    assert r.status_code == 201, r.text


def test_field_receipt_keeps_the_suggested_code_tagged_auto(world):
    f, owner, jid = world
    r = f.post("/v1/receipts", data={"job_id": jid, "vendor": "Lumber Yard", "amount": "50.00", "receipt_date": "2026-12-11", "description": "2x4 studs",
                                      "csi_code": "06", "csi_auto": "high"}, files={"file": ("r.jpg", base64.b64decode(PNG_B64), "image/png")})
    assert r.status_code == 201, r.text
    full = owner.get(f"/v1/receipts/{r.json()['id']}").json()
    assert full["csi_code"] == "06" and full["csi_auto_confidence"] == "high"
    r2 = f.post("/v1/receipts", data={"job_id": jid, "vendor": "Lumber Yard", "amount": "5.00", "receipt_date": "2026-12-11", "csi_code": "09"},
                files={"file": ("r.jpg", base64.b64decode(PNG_B64), "image/png")})
    assert owner.get(f"/v1/receipts/{r2.json()['id']}").json()["csi_auto_confidence"] is None          # a hand pick stays manual


# ----------------------------------------------------------------------------- 2. GPS required + geofence excuse
def test_field_punch_without_gps_is_refused_in_and_out(world):
    f, owner, jid = world
    r = f.post("/v1/timeclock/clock-in", json={"job_id": jid, "work_description": "framing", "pin": PIN, "photo_base64": PNG_B64})
    assert r.status_code == 422 and "Location is required" in r.text and "settings" in r.text
    assert f.get("/v1/timeclock/active").json()["active_punch"] is None
    assert clock_in(f, jid).status_code == 201
    r = f.post("/v1/timeclock/clock-out", json={"pin": PIN, "photo_base64": PNG_B64})
    assert r.status_code == 422 and "Location is required" in r.text
    assert f.get("/v1/timeclock/active").json()["active_punch"] is not None            # still on the clock; nothing was saved
    assert clock_out(f).status_code == 200


def test_the_field_app_header_requires_gps_for_office_logins_too_but_the_full_app_does_not(world):
    f, owner, jid = world
    body = {"job_id": jid, "work_description": "framing"}
    r = owner.post("/v1/timeclock/clock-in", json=body, headers={"X-Client": "field-app"})
    assert r.status_code == 422 and "Location is required" in r.text
    r = owner.post("/v1/timeclock/clock-in", json=body)                                  # full app: GPS stays optional there
    assert r.status_code == 201, r.text


def test_outside_the_geofence_needs_an_excuse_and_is_flagged_for_the_office(world):
    f, owner, jid = world
    far = {"lat": north(2000), "lng": SITE[1]}
    r = clock_in(f, jid, **far)
    assert r.status_code == 422 and "outside the job-site area" in r.text and "note" in r.text
    r = clock_in(f, jid, outside_note="  ", **far)
    assert r.status_code == 422
    r = clock_in(f, jid, outside_note="Picking up drywall at the supply house", **far)
    assert r.status_code == 201, r.text
    p = r.json()["punch"]
    assert p["clock_in_geofence_status"] == "outside" and p["needs_review"] is True
    assert p["clock_in_excuse"] == "Picking up drywall at the supply house" and "outside the geofence" in p["review_reason"]
    # clock out outside too: needs its own note
    assert clock_out(f, lat=north(1500), lng=SITE[1]).status_code == 422
    o = clock_out(f, lat=north(1500), lng=SITE[1], outside_note="Hauling debris to the dump")
    assert o.status_code == 200, o.text
    assert o.json()["punch"]["clock_out_excuse"] == "Hauling debris to the dump"
    notes = o.json()["timesheet"]["notes"]
    assert "OFFICE REVIEW" in notes and "supply house" in notes and "dump" in notes          # the approver sees it on the timesheet line
    # the office sees the flag in the punch list, filters on it, and can clear it (once)
    flagged = owner.get("/v1/timeclock/punches", params={"needs_review": "true"}).json()
    assert [x["id"] for x in flagged] == [p["id"]] and flagged[0]["clock_in_excuse"] and flagged[0]["clock_out_excuse"]
    rv = owner.post(f"/v1/timeclock/punches/{p['id']}/review", json={"note": "OK, was a supply run"})
    assert rv.status_code == 200 and rv.json()["punch"]["needs_review"] is False and rv.json()["punch"]["reviewed_by"]
    assert owner.get("/v1/timeclock/punches", params={"needs_review": "true"}).json() == []
    assert owner.post(f"/v1/timeclock/punches/{p['id']}/review", json={}).status_code == 409
    assert f.post(f"/v1/timeclock/punches/{p['id']}/review", json={}).status_code == 403     # crews cannot clear their own flags
    assert owner.get("/v1/timeclock/map").json()["punches"][0]["needs_review"] is False


def test_inside_the_geofence_or_a_job_with_no_site_needs_no_note_and_is_not_flagged(world):
    f, owner, jid = world
    r = clock_in(f, jid, lat=north(300))                                                 # 300 ft away, radius 500
    assert r.status_code == 201 and r.json()["punch"]["needs_review"] is False and r.json()["punch"]["clock_in_geofence_status"] == "inside"
    assert clock_out(f, lat=north(100)).json()["punch"]["needs_review"] is False
    nosite = next(j["id"] for j in f.get("/v1/field/jobs").json() if j["job_number"] == "F2-2")
    r = clock_in(f, nosite, lat=31.0, lng=-89.0)                                          # GPS is still recorded and required, no fence to break
    assert r.status_code == 201 and r.json()["punch"]["clock_in_geofence_status"] == "no_geofence" and r.json()["punch"]["clock_in_lat"] == 31.0
    assert r.json()["punch"]["needs_review"] is False


def test_an_offline_punch_keeps_its_gps_and_note_when_it_syncs_later(world):
    f, owner, jid = world
    from datetime import datetime, timedelta, timezone
    when = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
    r = f.post("/v1/timeclock/clock-in", headers={"X-Client": "field-app", "X-Offline-Queued-At": when},
               json={"job_id": jid, "work_description": "tile", "pin": PIN, "photo_base64": PNG_B64, "clock_in_at": when,
                     "lat": north(1200), "lng": SITE[1], "accuracy_m": 9, "outside_note": "Offline: at the lumber yard"})
    assert r.status_code == 201, r.text
    p = r.json()["punch"]
    assert p["clock_in_lat"] == pytest.approx(north(1200)) and p["needs_review"] is True and p["clock_in_excuse"].startswith("Offline")


# ----------------------------------------------------------------------------- the phone app wiring + Spanish
def test_field_app_code_is_wired_for_gps_codes_and_the_offline_queue():
    js = (FRONTEND / "field.js").read_text()
    for needle in ('"X-Client": "field-app"', "/v1/field/csi-suggest", "outside_note", "csi_division", "csi_auto", "csi_code", "getCurrentPosition",
                   'name: "geolocation"', "navigator.permissions", "queueAdd({ kind: out ? \"punch_out\" : \"punch_in\", body })", "ckExcuse", "fenceCheck",
                   "gpsHelpIos", "gpsHelpAndroid", "needGps", "needExcuse"):
        assert needle in js, needle
    # the punch is never sent (or queued) without a fix: the submit handler returns before building the body when there is none
    sub = js[js.index('$("#clockForm").addEventListener("submit"'):]
    assert sub.index("if (!gps)") < sub.index("const body = Object.assign(") < sub.index("queueAdd(")
    assert "Use my location" not in (FRONTEND / "field.html").read_text()                  # no opt-out checkbox any more
    h = (FRONTEND / "field.html").read_text()
    for needle in ('id="ckCode"', 'id="ckCsiPill"', 'id="ckGpsRetry"', 'id="ckFence"', 'id="ckExcuse"', 'id="rcCode"', 'id="rcCsiPill"', 'id="stCode"'):
        assert needle in h, needle


def test_spanish_for_the_new_field_strings_and_division_names():
    src = (FRONTEND / "field_i18n.js").read_text()

    def blk(name):
        i = src.index("var " + name + " = ") + len("var " + name + " = ")
        return json.loads(src[i:src.index("\n};", i) + 2])
    en, es, ph = blk("EN"), blk("ES"), blk("PH")
    for k in ("codeAuto", "codeSuggested", "gpsDeniedTitle", "gpsHelpIos", "gpsHelpAndroid", "fenceWarn", "needGps", "needExcuse", "outsideSaved", "costCode"):
        assert en[k] != es[k] and sorted(re.findall(r"\{(\w+)\}", en[k])) == sorted(re.findall(r"\{(\w+)\}", es[k])), k
    from backend.services.csi import CSI_DIVISIONS
    for _code, title in CSI_DIVISIONS:
        assert ph.get(title), title                                                         # every division name has a Spanish name
    assert "Location is blocked" in en["gpsDeniedTitle"] and "Settings" in en["gpsHelpIos"] and "Configuración" in es["gpsHelpIos"]


def test_versions_and_caches():
    from backend import __version__
    assert __version__ == "8.20.0"
    assert 'const VERSION = "co-field-v8.17.0"' in (FRONTEND / "field-sw.js").read_text()
    assert 'const VERSION = "co-shell-v8.20.0"' in (FRONTEND / "sw.js").read_text()
    assert 'version = "8.20.0"' in (ROOT / "pyproject.toml").read_text()
