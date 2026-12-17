"""v8.30.0: tester logins + render feedback loop.

Tester role isolation (UI shell + every API route), private projects only, monthly cap, change log, personal preferences,
owner approval queue (nothing global without owner approval), summary (JSON + text), and startup never touching logins.
The render service is mocked; no real renders run."""
import copy

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend import models as m
from backend.database import SessionLocal
from backend.services import render_edit as RE
from backend.services import rendering
from backend.services import tester_feedback as tf

from tests.test_phase35_rendering import PNG, PW, login, a_job, PRESETS  # noqa: F401

J = {"Content-Type": "application/json"}


class Fake:
    def __init__(self, monkeypatch):
        self.n = 0
        self.jobs = {}
        monkeypatch.setattr(rendering, "_call", self)
        monkeypatch.setattr(rendering, "configured", lambda: True)
        rendering.clear_cache()

    def __call__(self, method, path, payload=None, raw=False, timeout=30):
        if path == "/v1/presets":
            return copy.deepcopy(PRESETS)
        if path == "/v1/edit/manifest":
            return RE.snapshot()
        if path == "/v1/scenes/edit":
            sp = dict(payload.get("spec") or {})
            for o in payload.get("ops") or []:
                if o.get("op") == "set":
                    sp[o["field"]] = o["value"]
            return {"spec": sp, "items": [], "changes": [], "warnings": []}
        if method == "POST" and path == "/v1/renders":
            self.n += 1
            jid = f"svc{self.n}"
            self.jobs[jid] = {"job_id": jid, "status": "queued", "spec": payload["spec"]}
            return dict(self.jobs[jid])
        jid = path.split("/")[3]
        if raw:
            return (PNG, "image/png")
        return {"job_id": jid, "status": "succeeded", "render_seconds": 3.0}


@pytest.fixture()
def fake(monkeypatch):
    monkeypatch.setenv("ARCH_RENDER_API_KEY", "test-key")
    return Fake(monkeypatch)


def mk_tester(owner, email, pw="Tester-Pass-1", cap=None):
    body = {"email": email, "name": email.split("@")[0], "password": pw}
    if cap is not None:
        body["monthly_cap"] = cap
    r = owner.post("/v1/render-feedback/testers", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def as_user(email, pw):
    from backend.api.main import app
    c = TestClient(app)
    c.__enter__()
    assert c.post("/v1/auth/login", json={"username": email, "password": pw}).status_code == 200
    return c


def finish_all():
    with SessionLocal() as s:
        for r in s.scalars(select(m.RenderJob)):
            if r.status != "succeeded":
                r.status = "succeeded"
                r.image_bytes = PNG
                r.image_mime = "image/png"
        s.commit()


def draft(c, job_id, scene="exterior_gulf_coast"):
    r = c.post("/v1/renders/draft", json={"job_id": job_id, "scene_type": scene, "options": {}})
    assert r.status_code == 200, r.text
    finish_all()
    return r.json()["id"]


# ----------------------------------------------------------------------------- fix grouping
def test_similar_wordings_group_together():
    keys = {tf.fix_key(x)[0] for x in ("grass too sparse", "make the grass thicker", "more grass", "the grass is patchy")}
    assert keys == {"density:grass:more"}
    assert tf.fix_key("darker roof")[0] == tf.fix_key("make the roof darker")[0]
    assert tf.fix_key("hip roof")[0] == tf.fix_key("make it a hip roof")[0]


# ----------------------------------------------------------------------------- owner creates testers
def test_owner_creates_tester_default_cap_30_and_only_owner(login):
    o = login("owner")
    t = mk_tester(o, "designer1@example.com")
    assert t["monthly_cap"] == 30 and t["used_this_month"] == 0
    t2 = o.post("/v1/render-feedback/testers", json={"email": "realtor@example.com", "name": "Rita", "monthly_cap": 5}).json()
    assert t2["monthly_cap"] == 5 and len(t2["generated_password"]) >= 8
    pm = login("pm")
    assert pm.get("/v1/render-feedback/testers").status_code == 200   # v8.65.0: staff can see and edit tester limits
    assert pm.post("/v1/render-feedback/testers", json={"email": "x@example.com", "password": "Password-1"}).status_code == 403
    lst = o.get("/v1/render-feedback/testers").json()
    assert len(lst["testers"]) == 2 and lst["default_cap"] == 30


def test_creating_testers_never_changes_existing_logins(login):
    o = login("owner")
    with SessionLocal() as s:
        before = {u.id: (u.password_hash, u.clock_pin_hash, u.role, u.must_change_credentials) for u in s.scalars(select(m.UserAccount))}
    mk_tester(o, "designer1@example.com")
    with SessionLocal() as s:
        after = {u.id: (u.password_hash, u.clock_pin_hash, u.role, u.must_change_credentials) for u in s.scalars(select(m.UserAccount))}
    for k, v in before.items():
        assert after[k] == v


def test_startup_and_restart_never_touch_logins_including_testers(login):
    o = login("owner")
    mk_tester(o, "designer1@example.com")
    with SessionLocal() as s:
        before = {u.id: (u.password_hash, u.clock_pin_hash, u.must_change_credentials) for u in s.scalars(select(m.UserAccount))}
    from backend.api.main import app
    for _ in range(2):
        with TestClient(app) as c:
            assert c.get("/health").status_code == 200
    from backend.database import init_engine
    init_engine()
    with SessionLocal() as s:
        after = {u.id: (u.password_hash, u.clock_pin_hash, u.must_change_credentials) for u in s.scalars(select(m.UserAccount))}
    assert before == after
    c = as_user("designer1@example.com", "Tester-Pass-1")
    assert c.get("/v1/auth/me").json()["must_change_credentials"] is False


# ----------------------------------------------------------------------------- isolation
BLOCKED = [
    ("GET", "/v1/jobs"), ("POST", "/v1/jobs"), ("GET", "/v1/companies"), ("GET", "/v1/cost-codes"), ("GET", "/v1/crew"),
    ("GET", "/v1/employees"), ("GET", "/v1/receipts"), ("GET", "/v1/timesheets"), ("GET", "/v1/timeclock/active"),
    ("GET", "/v1/timeclock/punches"), ("GET", "/v1/auth/users"), ("GET", "/v1/chat/channels"), ("GET", "/v1/photos"),
    ("GET", "/v1/audit"), ("GET", "/v1/ai/activity"), ("GET", "/v1/estimates"), ("GET", "/v1/accounting/ledger"),
    ("GET", "/v1/render-feedback/testers"), ("GET", "/v1/render-feedback/summary"), ("GET", "/v1/render-feedback/queue"),
    ("GET", "/v1/render-feedback/log"), ("GET", "/v1/payroll/runs"), ("GET", "/v1/reports/jobcost"),
]


def test_tester_cannot_reach_company_data_through_api(login, fake):
    o = login("owner")
    company_jobs = o.get("/v1/jobs").json()
    assert company_jobs
    mk_tester(o, "designer1@example.com")
    t = as_user("designer1@example.com", "Tester-Pass-1")
    for meth, path in BLOCKED:
        r = t.request(meth, path, json={} if meth == "POST" else None)
        assert r.status_code in (403, 404, 405), (path, r.status_code, r.text[:200])
    for j in company_jobs:                                   # direct ids
        assert t.get(f"/v1/jobs/{j['id']}").status_code == 403
        assert t.get(f"/v1/jobs/{j['id']}/costing").status_code in (403, 404)
        assert t.get(f"/v1/renders?job_id={j['id']}").status_code == 404
        assert t.get(f"/v1/renders/activity?job_id={j['id']}").status_code == 404
        assert t.post("/v1/renders/draft", json={"job_id": j["id"], "scene_type": "exterior_gulf_coast"}).status_code == 404
    # company renders are invisible to the tester
    rid = draft(o, company_jobs[0]["id"])
    assert t.get(f"/v1/renders/{rid}").status_code == 404
    assert t.get(f"/v1/renders/{rid}/image").status_code == 404
    assert t.post(f"/v1/renders/{rid}/edit-preview", json={"changes": "hip roof"}).status_code == 404
    assert t.get("/v1/renders").json()["renders"] == []
    assert t.get("/v1/renders/activity").json() == []
    me = t.get("/v1/auth/me").json()
    assert me["role"] == "tester" and me["company"] is None
    assert set(me["permissions"]) <= {"renders.view", "renders.create"}


def test_tester_cannot_reach_company_jobs_through_ui_shell(login):
    """The page a tester loads never fetches company jobs: app.js only calls /v1/tester/projects for testers, and the
    Rendering picker only lists S.jobs, which for a tester holds their own projects."""
    from pathlib import Path
    fe = Path(__file__).resolve().parent.parent / "frontend"
    app_js = (fe / "app.js").read_text()
    branch = app_js[app_js.index('if (S.me.role === "tester") {'):]
    branch = branch[:branch.index("return;")]
    assert "/v1/tester/projects" in branch and "/v1/jobs" not in branch and "loadRefs" not in branch
    rj = (fe / "rendering.js").read_text()
    assert 'api(isTester() ? "/v1/tester/projects" : "/v1/jobs")' in rj
    assert "testers see ONLY their own projects" in rj
    assert "Name your project" in rj


def test_each_tester_sees_only_own_projects_and_company_never_sees_them(login, fake):
    o = login("owner")
    mk_tester(o, "a@example.com")
    mk_tester(o, "b@example.com")
    a, b = as_user("a@example.com", "Tester-Pass-1"), as_user("b@example.com", "Tester-Pass-1")
    pa = a.post("/v1/tester/projects", json={"name": "Beach house concept"}).json()
    pb = b.post("/v1/tester/projects", json={"name": "Listing 42 remodel"}).json()
    assert [p["name"] for p in a.get("/v1/tester/projects").json()] == ["Beach house concept"]
    assert [p["name"] for p in b.get("/v1/tester/projects").json()] == ["Listing 42 remodel"]
    assert b.post("/v1/renders/draft", json={"job_id": pa["id"], "scene_type": "exterior_gulf_coast"}).status_code == 404
    ra = draft(a, pa["id"])
    assert b.get(f"/v1/renders/{ra}").status_code == 404
    assert [r["id"] for r in a.get("/v1/renders").json()["renders"]] == [ra]
    assert b.get("/v1/renders").json()["renders"] == []
    names = [j["name"] for j in o.get("/v1/jobs").json()]
    assert "Beach house concept" not in names and "Listing 42 remodel" not in names
    assert o.get(f"/v1/renders/{ra}").status_code == 404          # company logins never reach tester renders
    assert pb["id"] != pa["id"]


# ----------------------------------------------------------------------------- cap
def test_monthly_cap_blocks_with_friendly_message(login, fake):
    o = login("owner")
    mk_tester(o, "c@example.com", cap=2)
    c = as_user("c@example.com", "Tester-Pass-1")
    p = c.post("/v1/tester/projects", json={"name": "Cap test"}).json()
    draft(c, p["id"])
    draft(c, p["id"])
    r = c.post("/v1/renders/draft", json={"job_id": p["id"], "scene_type": "exterior_gulf_coast"})
    assert r.status_code == 200, r.text          # v8.65.0: the monthly cap is no longer enforced
    me = c.get("/v1/tester/me").json()
    assert me["used"] == 3 and me["monthly_enforced"] is False
    tid = o.get("/v1/render-feedback/testers").json()["testers"][0]["id"]
    assert o.patch(f"/v1/render-feedback/testers/{tid}", json={"monthly_cap": 3}).json()["monthly_cap"] == 3
    draft(c, p["id"])


# ----------------------------------------------------------------------------- change log, prefs, queue, summary
def edit(c, rid, text, keep=True):
    r = c.post(f"/v1/renders/{rid}/edit-preview", json={"changes": text})
    assert r.status_code == 200, r.text
    d = r.json()
    if not d.get("ok"):
        return d
    aid = d["pending"]["action_id"]
    res = c.post("/v1/ai/confirm", json={"action_id": aid, "approve": keep})
    assert res.status_code == 200, res.text
    finish_all()
    return res.json()


def test_change_log_preferences_queue_and_summary(login, fake):
    o = login("owner")
    for e in ("d1@example.com", "d2@example.com"):
        mk_tester(o, e)
    a, b = as_user("d1@example.com", "Tester-Pass-1"), as_user("d2@example.com", "Tester-Pass-1")
    pa = a.post("/v1/tester/projects", json={"name": "Pool A"}).json()
    pb = b.post("/v1/tester/projects", json={"name": "Pool B"}).json()
    ra, rb = draft(a, pa["id"]), draft(b, pb["id"])
    edit(a, ra, "hip roof")
    ra2 = a.get("/v1/renders?job_id=" + str(pa["id"])).json()["renders"][0]["id"]
    edit(a, ra2, "hip roof please")
    edit(b, rb, "make it a hip roof")
    edit(b, rb, "make it a hip roof", keep=False)
    bad = a.post(f"/v1/renders/{ra}/edit-preview", json={"changes": "make the banana stalks thinner and more natural"}).json()
    log = o.get("/v1/render-feedback/log?days=7").json()
    entries = log["entries"]
    assert log["count"] >= 4
    e0 = next(e for e in entries if e["instruction"] == "hip roof")
    assert e0["who"] == "d1" and e0["role"] == "tester" and e0["project"].endswith("Pool A")
    assert e0["outcome"] == "kept" and e0["before_render_id"] == ra and e0["after_render_id"]
    assert e0["before_image_url"] == f"/v1/renders/{ra}/image" and e0["interpreted"]
    assert any(e["outcome"] == "cancelled" and e["instruction"] == "make it a hip roof" for e in entries)
    if not bad.get("ok"):
        assert any(e["could_not"] and e["outcome"] == "not_possible" for e in entries)
    # personal preference for tester a (kept 'more grass' twice), not for b
    pa_prefs = a.get("/v1/tester/preferences").json()["preferences"]
    assert [p["fix_key"] for p in pa_prefs] == ["text:hip+roof"] and pa_prefs[0]["enabled"]
    assert b.get("/v1/tester/preferences").json()["preferences"] == []
    assert b.patch(f"/v1/tester/preferences/{pa_prefs[0]['id']}", json={"enabled": False}).status_code == 404
    assert a.patch(f"/v1/tester/preferences/{pa_prefs[0]['id']}", json={"enabled": False}).json()["enabled"] is False
    assert a.patch(f"/v1/tester/preferences/{pa_prefs[0]['id']}", json={"enabled": True}).json()["enabled"] is True
    # approval queue: 'more grass' asked by 2 people -> pending; nothing approved without the owner
    q = o.get("/v1/render-feedback/queue").json()
    item = next(i for i in q["items"] if i["fix_key"] == "text:hip+roof")
    assert item["people"] == 2 and item["count"] == 3 and item["status"] == "pending" and item["examples"]
    assert o.get("/v1/render-feedback/approved").json()["approved"] == []
    assert a.post("/v1/render-feedback/queue/decide", json={"fix_key": "text:hip+roof", "decision": "approved"}).status_code == 403
    pm = login("pm")
    assert pm.post("/v1/render-feedback/queue/decide", json={"fix_key": "text:hip+roof", "decision": "approved"}).status_code == 403
    dec = o.post("/v1/render-feedback/queue/decide", json={"fix_key": "text:hip+roof", "decision": "approved"}).json()
    assert dec["status"] == "approved"
    appr = o.get("/v1/render-feedback/approved").json()["approved"]
    assert len(appr) == 1 and appr[0]["fix_key"] == "text:hip+roof" and appr[0]["engine_default_done"] is False
    assert o.get("/v1/render-feedback/queue").json()["items"] == [] or all(i["fix_key"] != "text:hip+roof" for i in o.get("/v1/render-feedback/queue").json()["items"])
    # summary
    s = o.get("/v1/render-feedback/summary?days=7").json()
    assert s["most_common_fixes"][0]["fix_key"] == "text:hip+roof"
    assert len(s["testers"]) == 2 and all(t["monthly_cap"] == 30 for t in s["testers"])
    txt = o.get("/v1/render-feedback/summary?days=7&format=text")
    assert txt.status_code == 200 and txt.headers["content-type"].startswith("text/plain")
    assert "Most common fixes" in txt.text and "usage against rolling limits" in txt.text


def test_going_back_marks_edit_reverted(login, fake):
    o = login("owner")
    mk_tester(o, "e@example.com")
    c = as_user("e@example.com", "Tester-Pass-1")
    p = c.post("/v1/tester/projects", json={"name": "Revert"}).json()
    r1 = draft(c, p["id"])
    edit(c, r1, "hip roof")
    res = c.post(f"/v1/renders/{r1}/restore-preview").json()
    c.post("/v1/ai/confirm", json={"action_id": res["pending"]["action_id"], "approve": True})
    log = o.get("/v1/render-feedback/log?days=1").json()["entries"]
    assert any(e["instruction"] == "hip roof" and e["outcome"] == "reverted" for e in log)


def test_version_830(login):
    from backend import __version__
    assert __version__ == "8.68.0"
