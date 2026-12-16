"""Phase 28 (v8.12.0): the Calhoun Field app (/field) for field crews + Field App Only security + the phone tab bar with More.

Field App Only: a login whose security groups are ALL Field App Only (the Field Crew group by default), or one the owner switched
on for that person, only ever sees /field. The server refuses every route outside the field app for it, whatever its rights."""
import base64
import html.parser
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import models as m

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
PW = {"owner": ("owner@demo.local", "Demo-Owner-2026"), "pm": ("pm@demo.local", "Demo-PM-2026"),
      "bookkeeper": ("bookkeeper@demo.local", "Demo-Books-2026"),
      "superintendent": ("super@demo.local", "Demo-Super-2026"), "field": ("field@demo.local", "Demo-Field-2026")}
PIN = "2468"
PNG_B64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFBQIAX8jx0gAAAABJRU5ErkJggg=="
PNG = base64.b64decode(PNG_B64)


@pytest.fixture()
def login(seeded, monkeypatch):
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "true")
    from backend.api.main import app
    made = []

    def _login(role, creds=None):
        c = TestClient(app)
        c.__enter__()
        made.append(c)
        u, pw = creds or PW[role]
        assert c.post("/v1/auth/login", json={"username": u, "password": pw}).status_code == 200
        return c
    yield _login
    for c in made:
        c.__exit__(None, None, None)


@pytest.fixture()
def anon(seeded, monkeypatch):
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "true")
    from backend.api.main import app
    with TestClient(app) as c:
        yield c


def _uid(owner, username):
    return next(u["id"] for u in owner.get("/v1/auth/users").json() if u["username"] == username)


@pytest.fixture()
def fieldonly(login):
    """The seeded field login switched back to the default (follow its group = Field Crew = field app only)."""
    owner = login("owner")
    r = owner.put(f"/v1/security/users/{_uid(owner, 'field@demo.local')}/field-app", json={"field_app_only": None})
    assert r.status_code == 200, r.text
    return login("field"), owner


def _job_id(owner):
    return owner.get("/v1/jobs").json()[0]["id"]


# ----------------------------------------------------------------------------- the setting
def test_field_crew_group_defaults_on_and_every_other_group_off(login):
    owner = login("owner")
    groups = {g["role_template"]: g for g in owner.get("/v1/security").json()["groups"]}
    assert groups["field"]["field_app_only"] is True
    assert all(groups[r]["field_app_only"] is False for r in ("owner", "pm", "bookkeeper", "superintendent", "subcontractor"))


def test_default_field_login_is_field_only_and_others_are_not(fieldonly, login):
    f, owner = fieldonly
    me = f.get("/v1/auth/me").json()
    assert me["field_app_only"] is True
    for role in ("owner", "pm", "bookkeeper", "superintendent"):
        assert login(role).get("/v1/auth/me").json()["field_app_only"] is False


def test_field_only_permissions_are_trimmed_to_the_field_app(fieldonly):
    from backend.services.security import FIELD_APP_PERMS
    f, _ = fieldonly
    perms = set(f.get("/v1/auth/me").json()["permissions"])
    assert perms and perms <= FIELD_APP_PERMS
    assert {"timeclock.use", "receipts.submit", "photos.upload"} <= perms


def test_owner_can_switch_a_group_and_a_person(fieldonly, login):
    f, owner = fieldonly
    gid = next(g["id"] for g in owner.get("/v1/security").json()["groups"] if g["role_template"] == "field")
    assert owner.patch(f"/v1/security/groups/{gid}", json={"field_app_only": False}).json()["field_app_only"] is False
    assert f.get("/v1/jobs").status_code == 200                                   # group off -> full app again
    assert f.get("/v1/auth/me").json()["field_app_only"] is False
    owner.patch(f"/v1/security/groups/{gid}", json={"field_app_only": True})
    assert f.get("/v1/jobs").status_code == 403
    # per person: always field app / full app / follow group
    fid = _uid(owner, "field@demo.local")
    assert owner.put(f"/v1/security/users/{fid}/field-app", json={"field_app_only": False}).json()["field_app_only"] is False
    assert f.get("/v1/jobs").status_code == 200
    assert owner.put(f"/v1/security/users/{fid}/field-app", json={"field_app_only": None}).json()["field_app_only"] is True
    assert f.get("/v1/jobs").status_code == 403


def test_owner_can_send_any_other_user_to_the_field_app_but_not_an_owner(login):
    owner, sup = login("owner"), login("superintendent")
    sid, oid = _uid(owner, "super@demo.local"), _uid(owner, "owner@demo.local")
    assert sup.get("/v1/jobs").status_code == 200
    assert owner.put(f"/v1/security/users/{sid}/field-app", json={"field_app_only": True}).status_code == 200
    assert sup.get("/v1/jobs").status_code == 403 and sup.get("/v1/field/jobs").status_code == 200
    assert owner.put(f"/v1/security/users/{sid}/field-app", json={"field_app_only": None}).status_code == 200
    assert sup.get("/v1/jobs").status_code == 200
    assert owner.put(f"/v1/security/users/{oid}/field-app", json={"field_app_only": True}).status_code == 422
    assert owner.get("/v1/jobs").status_code == 200


def test_only_owners_may_change_the_setting(login):
    pm, owner = login("pm"), login("owner")
    fid = _uid(owner, "field@demo.local")
    assert pm.put(f"/v1/security/users/{fid}/field-app", json={"field_app_only": True}).status_code == 403
    assert login("field").put(f"/v1/security/users/{fid}/field-app", json={"field_app_only": None}).status_code == 403


def test_in_a_second_group_the_person_keeps_the_full_app(fieldonly):
    f, owner = fieldonly
    groups = {g["role_template"]: g["id"] for g in owner.get("/v1/security").json()["groups"]}
    fid = _uid(owner, "field@demo.local")
    owner.put(f"/v1/security/users/{fid}/groups", json={"group_ids": [groups["field"], groups["superintendent"]]})
    assert f.get("/v1/jobs").status_code == 200
    owner.put(f"/v1/security/users/{fid}/groups", json={"group_ids": [groups["field"]]})
    assert f.get("/v1/jobs").status_code == 403


def test_role_change_resets_the_override(login):
    owner = login("owner")
    sid = _uid(owner, "super@demo.local")
    owner.put(f"/v1/security/users/{sid}/field-app", json={"field_app_only": True})
    assert owner.patch(f"/v1/auth/users/{sid}", json={"role": "pm"}).status_code == 200
    assert owner.get(f"/v1/security/users/{sid}").json()["field_app_override"] is None
    owner.patch(f"/v1/auth/users/{sid}", json={"role": "superintendent"})


def test_security_screen_lists_the_setting_per_group_and_per_user(login):
    owner = login("owner")
    d = owner.get("/v1/security").json()
    assert all("field_app_only" in g for g in d["groups"]) and all("field_app_only" in u and "field_app_override" in u for u in d["users"])
    js = (FRONTEND / "security.js").read_text()
    assert "field_app_only" in js and "/field-app" in js and "Field App Only" in js


# ----------------------------------------------------------------------------- server lock-down
ALLOWED = {("GET", "/v1/field/jobs"), ("GET", "/v1/field/my-week"), ("GET", "/v1/field/daily-log"), ("POST", "/v1/field/daily-log"), ("GET", "/v1/ai/providers"), ("POST", "/v1/ai/chat"), ("POST", "/v1/ai/confirm"), ("GET", "/v1/field/recent"), ("GET", "/v1/field/csi-suggest"), ("POST", "/v1/field/notes"), ("GET", "/v1/timeclock/active"),
           ("POST", "/v1/timeclock/clock-in"), ("POST", "/v1/timeclock/clock-out"), ("POST", "/v1/receipts"),
           ("POST", "/v1/receipts/scan"), ("POST", "/v1/job-photos")}


PUBLIC_AUTH = {"/v1/auth/login", "/v1/auth/config", "/v1/auth/logout", "/v1/auth/me", "/v1/auth/invite-info", "/v1/auth/accept-invite",
                     "/v1/auth/credentials-status", "/v1/auth/change-credentials"}


def test_field_only_is_refused_on_every_other_v1_route(fieldonly):
    """Walks the whole OpenAPI route table: costing, accounting, pay, jobs list / detail, security, exports ... all 403."""
    from backend.api.main import app
    f, _ = fieldonly
    paths = app.openapi()["paths"]
    checked = 0
    for path, ops_ in paths.items():
        if not path.startswith("/v1/") or path in PUBLIC_AUTH:
            continue
        for method in ops_:
            if method.upper() not in ("GET", "POST", "PUT", "PATCH", "DELETE") or (method.upper(), path) in ALLOWED:
                continue
            url = re.sub(r"\{[^}]+\}", "1", path)
            r = f.request(method.upper(), url, json={} if method.upper() != "GET" else None)
            assert r.status_code == 403, (method, path, r.status_code)
            checked += 1
    assert checked > 150


def test_field_only_cannot_reach_costing_accounting_pay_or_job_detail(fieldonly):
    f, owner = fieldonly
    jid = _job_id(owner)
    for url in ("/v1/jobs", f"/v1/jobs/{jid}", "/v1/jobs/overview", f"/v1/jobs/{jid}/costing", f"/v1/jobs/{jid}/budget-lines",
                f"/v1/jobs/{jid}/contract", f"/v1/jobs/{jid}/drilldown", f"/v1/jobs/{jid}/accounting/ledger", f"/v1/jobs/{jid}/invoices",
                "/v1/employees", "/v1/crew", "/v1/timesheets", "/v1/receipts", "/v1/approvals", "/v1/audit-log", "/v1/cost-codes",
                "/v1/companies", "/v1/security", "/v1/auth/users", "/v1/chat/channels", "/v1/timeclock/punches",   # v8.28.0: /v1/ai/providers is allowed (Ask in Calhoun Field, phone tools only)
               
                "/v1/timeclock/map", "/v1/job-photos", f"/v1/jobs/{jid}/daily-logs", f"/v1/jobs/{jid}/schedule", "/v1/gl/accounts",
                "/v1/gl/trial-balance"):
        r = f.get(url)
        assert r.status_code in (403, 404), (url, r.status_code)
        if r.status_code == 404:
            assert url.startswith("/v1/gl/") or url in ("/v1/approvals",), url            # route doesn't exist under that name
        else:
            assert "Calhoun Field app" in r.text or "Field" in r.text
    assert f.patch(f"/v1/jobs/{jid}", json={"name": "x"}).status_code == 403
    assert f.post("/v1/timesheets", json={}).status_code == 403
    assert f.post("/v1/auth/users", json={}).status_code == 403


def test_field_only_cannot_use_a_session_to_open_the_full_app_data_via_api_key_style_headers(fieldonly):
    f, owner = fieldonly
    assert f.get("/v1/jobs", headers={"X-Company-Id": "1"}).status_code == 403
    assert f.get("/v1/jobs?company_id=1").status_code == 403


# ----------------------------------------------------------------------------- what the field app can do
def test_field_jobs_are_names_only(fieldonly):
    f, owner = fieldonly
    jobs = f.get("/v1/field/jobs").json()
    assert jobs and set(jobs[0]) == {"id", "job_number", "name", "city_state", "site_lat", "site_lng", "geofence_radius_ft", "budget", "codes"}
    assert "budget_amount" not in json.dumps(jobs) and all(set(c) == {"code", "title"} for c in jobs[0]["codes"])    # still no money
    assert all(j["id"] in {x["id"] for x in owner.get("/v1/jobs").json()} for j in jobs)


def test_clock_in_and_out_with_pin_photo_and_gps_use_the_existing_endpoints(fieldonly):
    f, owner = fieldonly
    jid = f.get("/v1/field/jobs").json()[0]["id"]
    assert f.get("/v1/timeclock/active").json()["active_punch"] is None
    bad = f.post("/v1/timeclock/clock-in", json={"job_id": jid, "work_description": "framing", "photo_base64": PNG_B64})
    assert bad.status_code == 400 and "PIN" in bad.text, bad.text                            # no PIN
    r = f.post("/v1/timeclock/clock-in", json={"job_id": jid, "work_description": "framing", "pin": PIN, "photo_base64": PNG_B64,
                                               "lat": 30.39, "lng": -88.88, "accuracy_m": 8})
    assert r.status_code == 201, r.text
    assert f.get("/v1/timeclock/active").json()["active_punch"]["job_id"] == jid
    r = f.post("/v1/timeclock/clock-out", json={"break_minutes": 15, "pin": PIN, "photo_base64": PNG_B64,
                                                "lat": 30.39, "lng": -88.88, "accuracy_m": 8})
    assert r.status_code == 200, r.text
    assert "labor_cost" not in json.dumps(r.json()) or r.json()["timesheet"].get("labor_cost") is None
    assert f.get("/v1/timeclock/active").json()["active_punch"] is None


def test_offline_clock_in_with_device_time_is_accepted(fieldonly):
    f, _ = fieldonly
    jid = f.get("/v1/field/jobs").json()[0]["id"]
    from datetime import datetime, timedelta, timezone
    when = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    r = f.post("/v1/timeclock/clock-in", json={"job_id": jid, "work_description": "tile", "pin": PIN, "photo_base64": PNG_B64, "clock_in_at": when,
                                               "lat": 30.39, "lng": -88.88, "accuracy_m": 8})
    assert r.status_code == 201, r.text
    p = f.get("/v1/field/recent").json()
    assert p and p[0]["type"] == "punch" and p[0]["status"] == "active"


def test_receipt_with_photo_ocr_and_own_name(fieldonly):
    f, owner = fieldonly
    jid = f.get("/v1/field/jobs").json()[0]["id"]
    img = (ROOT / "tests" / "fixtures" / "gulf_coast_lumber_receipt.png").read_bytes()
    scan = f.post("/v1/receipts/scan", files={"file": ("r.png", img, "image/png")})
    assert scan.status_code in (200, 422, 503), scan.text
    r = f.post("/v1/receipts", data={"job_id": jid, "vendor": "Gulf Coast Lumber", "amount": "86.40", "receipt_date": "2026-12-11",
                                      "payment_method": "company_card", "description": "2x4 studs", "submitted_by": "Somebody Else"},
               files={"file": ("receipt.jpg", PNG, "image/png")})
    assert r.status_code == 201, r.text
    assert r.json()["submitted_by"] == "Luis Ortega" and r.json()["has_file"]
    rec = f.get("/v1/field/recent").json()
    assert any(x["type"] == "receipt" and x["vendor"] == "Gulf Coast Lumber" and x["amount"] == 86.4 for x in rec)
    assert f.get(f"/v1/receipts/{r.json()['id']}").status_code == 403                # read-back goes through /field/recent only


def test_job_photo_with_caption(fieldonly):
    f, owner = fieldonly
    jid = f.get("/v1/field/jobs").json()[0]["id"]
    r = f.post("/v1/job-photos", json={"job_id": jid, "photo_base64": PNG_B64, "caption": "rough-in done", "category": "progress"})
    assert r.status_code == 201, r.text
    assert any(x["type"] == "photo" and x["detail"] == "rough-in done" for x in f.get("/v1/field/recent").json())
    assert any(p["caption"] == "rough-in done" for p in owner.get("/v1/job-photos").json())


def test_notes_go_to_the_daily_log_and_are_deduplicated(fieldonly):
    f, owner = fieldonly
    jid = f.get("/v1/field/jobs").json()[0]["id"]
    n1 = f.post("/v1/field/notes", json={"job_id": jid, "body": "Delivery came short 4 sheets", "client_id": "abc-1"})
    assert n1.status_code == 201, n1.text
    again = f.post("/v1/field/notes", json={"job_id": jid, "body": "Delivery came short 4 sheets", "client_id": "abc-1"})
    assert again.status_code == 201 and again.json()["id"] == n1.json()["id"]          # an offline re-send is not saved twice
    assert f.post("/v1/field/notes", json={"job_id": jid, "body": "Second note"}).status_code == 201
    logs = owner.get(f"/v1/jobs/{jid}/daily-logs").json()
    text = logs[0]["work_completed"]
    assert "Delivery came short 4 sheets" in text and "Second note" in text and "Luis Ortega" in text
    assert text.count("Delivery came short") == 1
    assert [x["detail"] for x in f.get("/v1/field/recent").json() if x["type"] == "note"][:2] == ["Second note", "Delivery came short 4 sheets"]
    assert f.post("/v1/field/notes", json={"job_id": jid, "body": "   "}).status_code == 422
    assert f.post("/v1/field/notes", json={"job_id": 99999, "body": "x"}).status_code == 404
    assert f.post("/v1/field/notes", json={"job_id": jid, "body": "x" * 2001}).status_code == 422


def test_recent_shows_only_my_own_entries(fieldonly, login):
    from backend import auth
    from backend.database import SessionLocal
    f, owner = fieldonly
    with SessionLocal() as s:
        cid = s.query(m.Company).first().id
        luis = s.query(m.Employee).filter(m.Employee.name == "Luis Ortega").one()
        other = s.query(m.Employee).filter(m.Employee.id != luis.id, m.Employee.active.is_(True)).first()
        u = auth.create_user(s, cid, username="crew2@demo.local", password="Crew-Two-2026", role="field", employee_id=other.id)
        u.clock_pin_hash = auth.hash_pin(PIN)
        s.commit()
    g = login("field", ("crew2@demo.local", "Crew-Two-2026"))
    assert g.get("/v1/auth/me").json()["field_app_only"] is True
    jid = g.get("/v1/field/jobs").json()[0]["id"]
    assert g.post("/v1/field/notes", json={"job_id": jid, "body": "crew two only"}).status_code == 201
    assert g.post("/v1/job-photos", json={"job_id": jid, "photo_base64": PNG_B64, "caption": "crew two photo"}).status_code == 201
    mine = f.get("/v1/field/recent").json()
    assert not any("crew two" in json.dumps(x) for x in mine)
    theirs = g.get("/v1/field/recent").json()
    assert {x["type"] for x in theirs} == {"note", "photo"}


def test_field_app_works_for_office_roles_who_open_it(login):
    sup = login("superintendent")
    assert sup.get("/v1/field/jobs").status_code == 200
    assert sup.get("/v1/jobs").status_code == 200                                      # full app unchanged
    assert login("bookkeeper").get("/v1/field/jobs").status_code == 200                # has receipts.submit
    assert login("owner").get("/v1/jobs").status_code == 200


# ----------------------------------------------------------------------------- main app unchanged for everybody else
@pytest.mark.parametrize("role", ["owner", "pm", "bookkeeper", "superintendent", "field"])
def test_main_app_sign_in_still_works_for_every_role(login, role):
    c = login(role)
    me = c.get("/v1/auth/me")
    assert me.status_code == 200 and me.json()["role"] == role
    if role != "field":
        assert c.get("/v1/jobs").status_code == 200


def test_permissions_of_non_field_roles_are_exactly_as_before(login):
    from backend.auth import ROLE_PERMISSIONS
    for role in ("pm", "bookkeeper", "superintendent"):
        assert set(login(role).get("/v1/auth/me").json()["permissions"]) == ROLE_PERMISSIONS[role], role


def test_main_app_sends_field_only_logins_to_the_field_app():
    js = (FRONTEND / "app.js").read_text()
    assert 'S.me.field_app_only' in js and 'location.replace("/field")' in js
    assert 'id="openFieldApp"' in (FRONTEND / "index.html").read_text()


def test_service_key_and_dev_mode_are_not_field_only(seeded, monkeypatch):
    monkeypatch.setenv("CONTRACTOR_OPS_API_KEY", "k-test-123")
    from backend.api.main import app
    with TestClient(app) as c:
        assert c.get("/v1/jobs", headers={"X-API-Key": "k-test-123"}).status_code == 200


# ----------------------------------------------------------------------------- pages, manifest, service worker
def test_field_page_manifest_icons_and_worker(anon):
    r = anon.get("/field")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html") and "Calhoun Field" in r.text
    assert r.headers["cache-control"] == "no-store"
    assert anon.get("/field/").status_code == 200
    assert 'href="/field/manifest.webmanifest"' in r.text and "/field.js" in r.text and "/field_i18n.js" in r.text
    man = anon.get("/field/manifest.webmanifest")
    assert man.status_code == 200 and man.headers["content-type"].startswith("application/manifest+json")
    j = man.json()
    assert j["name"] == "Calhoun Field" and j["short_name"] == "Time Clock" and j["start_url"] == "/field" and j["scope"] == "/field"
    assert j["display"] == "standalone" and j["theme_color"] == "#002366" and j["background_color"] == "#F6F2EA"
    assert any(i["sizes"] == "192x192" for i in j["icons"]) and any(i["sizes"] == "512x512" for i in j["icons"])
    for i in j["icons"]:
        ic = anon.get(i["src"])
        assert ic.status_code == 200 and ic.headers["content-type"] == "image/png" and ic.content[:4] == b"\x89PNG"
    assert j["icons"][0]["src"] != "/icons/icon-192.png"                                  # its own icon, not the main app's
    sw = anon.get("/field-sw.js")
    assert sw.status_code == 200 and "javascript" in sw.headers["content-type"]
    assert sw.headers["service-worker-allowed"] == "/field" and sw.headers["cache-control"] == "no-cache"
    assert 'const VERSION = "co-field-v8.40.0"' in sw.text
    # a field-only login with no session can't read anything: the page itself holds no data
    assert anon.get("/v1/field/jobs").status_code == 401


def test_field_worker_caches_exist_and_update_like_the_main_app(anon):
    sw = (FRONTEND / "field-sw.js").read_text()
    shell = re.search(r"const SHELL = \[(.*?)\];", sw, re.S).group(1)
    for path in re.findall(r'"(/[^"]*)"', shell):
        assert anon.get(path).status_code == 200, path
    assert "fetch(req, { cache: \"no-cache\" })" in sw and "caches.delete(k)" in sw and 'k.startsWith("co-field-")' in sw
    assert "self.skipWaiting()" in sw and "self.clients.claim()" in sw
    js = (FRONTEND / "field.js").read_text()
    assert 'register("/field-sw.js", { scope: "/field", updateViaCache: "none" })' in js and "controllerchange" in js
    main = (FRONTEND / "sw.js").read_text()
    assert 'const VERSION = "co-shell-v8.40.0"' in main
    assert 'startsWith("co-field-")' in main                                            # the main worker never wipes the field caches
    assert '"/field"' in main and '"/tabbar.js"' in main


def test_field_html_has_the_big_buttons_toggle_install_link_and_scripts():
    h = (FRONTEND / "field.html").read_text()
    for needle in ('id="btnClock"', 'id="btnReceipt"', 'id="btnPhoto"', 'id="btnNote"', 'data-lang="en"', 'data-lang="es"', "English", "Espa&ntilde;ol",
                   'installBtn', "Add to Home Screen", 'id="recentList"', 'id="ckPin"', 'id="ckGps"', 'capture="environment"',
                   'rel="manifest" href="/field/manifest.webmanifest"', "apple-mobile-web-app-title\" content=\"Time Clock\""):
        assert needle in h, needle
    js = (FRONTEND / "field.js").read_text()
    for needle in ("beforeinstallprompt", "sheetInstall", "installAndroid", "indexedDB", "/v1/timeclock/clock-in", "/v1/receipts/scan", "/v1/job-photos",
                   "/v1/field/notes", "/v1/field/recent", "X-Offline-Queued-At"):
        assert needle in js, needle
    css = (FRONTEND / "field.css").read_text()
    assert "#002366" in css and "#F6F2EA" in css and "--tap:64px" in css


# ----------------------------------------------------------------------------- Spanish
class _Text(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.out, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("script", "style") or a.get("translate") == "no":
            self.skip += 1
        for k in ("placeholder", "aria-label", "alt", "title"):
            if a.get(k) and a.get("translate") != "no":
                self.out.append(a[k])

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.skip:
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip and data.strip():
            self.out.append(data)


def _block(src, name):
    i = src.index("var " + name + " = ") + len("var " + name + " = ")
    j = src.index("\n};", i)
    return json.loads(src[i:j + 2])


def test_every_field_app_string_has_a_spanish_version():
    main = json.loads((FRONTEND / "i18n_dict.js").read_text().split("window.I18N_DICT = ", 1)[1].strip()[:-1])
    fsrc = (FRONTEND / "field_i18n.js").read_text()
    en, es, ph = _block(fsrc, "EN"), _block(fsrc, "ES"), _block(fsrc, "PH")
    assert set(en) == set(es) and en
    for k in en:
        assert sorted(re.findall(r"\{(\w+)\}", en[k])) == sorted(re.findall(r"\{(\w+)\}", es[k])), k
        assert es[k].strip() and es[k] != en[k] or k in ("qNote",), k
    phrases = {**ph, **main["phrases"]}
    low = {k.lower(): v for k, v in phrases.items()}

    def has(s):
        s = re.sub(r"\s+", " ", s).strip()
        s2 = re.sub(r"^[^A-Za-z0-9]+", "", s)
        return any(x in phrases or x.lower() in low for x in (s, s2, s.rstrip(":.\u2026"), s2.rstrip(":.\u2026")))
    p = _Text()
    p.feed((FRONTEND / "field.html").read_text())
    brand = {'Calhoun Field', 'Calhoun & Co', 'Cambiar a espa\u00f1ol', 'Example: Delivery came short 4 sheets of 5/8 drywall.'}   # names, Spanish label, textarea placeholder (set in JS via notePh)
    missing = [t for t in p.out if t not in brand and re.search(r"[A-Za-z]{2}", t) and not has(t) and not re.fullmatch(r"[\W\d_]*", t)]
    js = (FRONTEND / "field.js").read_text()
    missing += [t for t in re.findall(r'\bL\("((?:[^"\\]|\\.)*)"\)', js) if not has(t)]
    for key in set(re.findall(r'\btt\("(\w+)"', js)):
        assert key in en or key.startswith("st_"), key
    assert not missing, missing
    for st in ("pending", "approved", "flagged", "active", "completed", "cancelled", "sent"):
        assert "st_" + st in en


def test_security_screen_and_settings_link_have_spanish():
    main = json.loads((FRONTEND / "i18n_dict.js").read_text().split("window.I18N_DICT = ", 1)[1].strip()[:-1])["phrases"]
    for s in ("Field App Only", "Field app", "Follow group", "Always field app only", "Full app", "Field app saved",
              "Open the Calhoun Field app (clock in / out, receipts, photos, notes)"):
        assert s in main, s


# ----------------------------------------------------------------------------- phone tab bar with More
def test_phone_tab_bar_files_and_rules():
    html_ = (FRONTEND / "index.html").read_text()
    js = (FRONTEND / "tabbar.js").read_text()
    css = (FRONTEND / "styles.css").read_text()
    assert html_.index('src="/app.js"') < html_.index('src="/tabbar.js"')
    assert "MAX_BAR = 4" in js and "moreSheet" in js and "in-more" in js and 'aria-expanded' in js
    assert "@media (max-width:759px)" in css and ".tabs button.in-more{display:none}" in css
    assert "(min-width:760px){.tabs .moretab{display:none!important}" in css.replace("\n", "")
    for tab in re.findall(r'<button data-tab="([a-z]+)"', html_):
        assert re.search(tab + r': \["[^"]+", "[^"]+"\]', js), tab


def test_short_tab_labels_are_short_enough_for_320px():
    js = (FRONTEND / "tabbar.js").read_text()
    for en, es in re.findall(r'\["([^"]+)", "([^"]+)"\]', js.split("var SHORT")[1].split("};")[0]):
        assert len(en) <= 9 and len(es) <= 10, (en, es)


def test_every_main_tab_has_a_short_label_selector_in_app_js():
    app = (FRONTEND / "app.js").read_text()
    assert '#tabs button[data-tab]' in app and '$$("#tabs button")' not in app


def test_field_js_language_hook_does_not_shadow_the_reload_function():
    """window.refreshAll is i18n.js's language-change hook. A top-level function with the same name would be overwritten by it
    (a script-level function IS window.<name>) and jobs would silently never load."""
    js = (FRONTEND / "field.js").read_text(encoding="utf-8")
    assert "function refreshAll" not in js and "window.refreshAll =" in js
    assert "async function reloadAll" in js
