"""Phase 8: one-time invite / reset links, subcontractor role isolation, subcontractor portal documents, chat boundaries,
role CHECK-constraint migration, frontend wiring."""
import hashlib
import io
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text

from backend import database
from backend import models as m

PW = {"owner": ("owner@demo.local", "Demo-Owner-2026"), "pm": ("pm@demo.local", "Demo-PM-2026"),
      "bookkeeper": ("bookkeeper@demo.local", "Demo-Books-2026"),
      "superintendent": ("super@demo.local", "Demo-Super-2026"), "field": ("field@demo.local", "Demo-Field-2026")}
FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
PDF = b"%PDF-1.4\n%test\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
SUB_PW = "Sub-Password-2026"
FINANCIAL = ("contract", "budget", "margin", "profit", "tax", "cost", "amount", "rate", "labor", "total", "client")


@pytest.fixture()
def app_(seeded, monkeypatch):
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "true")
    from backend.api.main import app
    return app


@pytest.fixture()
def clients(app_):
    made = []

    def new():
        c = TestClient(app_)
        c.__enter__()
        made.append(c)
        return c
    yield new
    for c in made:
        c.__exit__(None, None, None)


@pytest.fixture()
def login(clients):
    def _login(role):
        c = clients()
        u, pw = PW[role]
        assert c.post("/v1/auth/login", json={"username": u, "password": pw}).status_code == 200
        return c
    return _login


def jobs(c):
    return c.get("/v1/jobs").json()


def invite(c, **body):
    return c.post("/v1/auth/invites", json=body)


def accept(clients, token, password=SUB_PW):
    c = clients()
    return c, c.post("/v1/auth/accept-invite", json={"token": token, "password": password})


def token_of(r):
    return r.json()["invite_path"].split("invite=", 1)[1]


def make_sub(owner, clients, email, job_ids, vendor="Coastal Drywall LLC"):
    r = invite(owner, email=email, display_name=email.split("@")[0].title(), role="subcontractor", job_ids=job_ids, vendor_name=vendor)
    assert r.status_code == 201, r.text
    c, a = accept(clients, token_of(r))
    assert a.status_code == 200, a.text
    return c, a.json()["user"]["id"]


# ============================================================================= invite links
def test_invite_link_hash_info_accept_single_use(login, clients, env):
    o = login("owner")
    r = invite(o, email="New.PM@Example.com", display_name="Nina PM", role="pm")
    assert r.status_code == 201, r.text
    j = r.json()
    tok = token_of(r)
    assert len(tok) >= 40 and j["invite_url"].endswith("/?invite=" + tok) and j["invite_url"].startswith("http")
    assert j["email"] == "new.pm@example.com" and j["role"] == "pm" and j["kind"] == "invite" and j["status"] == "pending"
    exp = datetime.fromisoformat(j["expires_at"])
    assert timedelta(days=6, hours=23) < exp - datetime.now(timezone.utc) <= timedelta(days=7)
    # only the SHA-256 is stored - the plaintext token is nowhere in the database
    from backend.database import SessionLocal
    with SessionLocal() as s:
        row = s.get(m.UserInvite, j["invite_id"])
        assert row.token_hash == hashlib.sha256(tok.encode()).hexdigest()
        for col in m.UserInvite.__table__.columns:
            assert tok not in str(getattr(row, col.key))
    raw = (env / "test.db").read_bytes()
    assert tok.encode() not in raw
    assert all("token" not in k or k == "token_hash" for k in o.get("/v1/auth/invites").json()[0]) and \
        "token_hash" not in o.get("/v1/auth/invites").json()[0]
    # public invite-info (no session)
    anon = clients()
    info = anon.get("/v1/auth/invite-info", params={"token": tok})
    assert info.status_code == 200
    assert info.json() == {"valid": True, "email": "new.pm@example.com", "display_name": "Nina PM", "role": "pm", "kind": "invite",
                           "company_name": info.json()["company_name"], "expires_at": info.json()["expires_at"]} and info.json()["company_name"]
    # password policy, then success = signed in (cookie) with the same payload as /login
    c, bad = accept(clients, tok, "short")
    assert bad.status_code == 422
    c, ok = accept(clients, tok, "Nina-Strong-Pass-1")
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert set(body) == {"user", "principal"} and body["user"]["role"] == "pm" and body["user"]["username"] == "new.pm@example.com"
    assert "co_session" in ok.headers.get("set-cookie", "") and "httponly" in ok.headers["set-cookie"].lower()
    me = c.get("/v1/auth/me").json()
    assert me["role"] == "pm" and me["display_name"] == "Nina PM"
    assert c.get("/v1/jobs").status_code == 200
    # single use
    assert accept(clients, tok, "Another-Pass-2026")[1].status_code == 410
    assert anon.get("/v1/auth/invite-info", params={"token": tok}).status_code == 410
    assert next(i for i in o.get("/v1/auth/invites").json() if i["invite_id"] == j["invite_id"])["status"] == "used"
    # the password they chose works for normal sign-in
    assert clients().post("/v1/auth/login", json={"username": "new.pm@example.com", "password": "Nina-Strong-Pass-1"}).status_code == 200
    # unknown token
    assert anon.get("/v1/auth/invite-info", params={"token": "x" * 43}).status_code == 404
    assert accept(clients, "y" * 43)[1].status_code == 404
    # issue_token works like /login
    r2 = invite(o, email="tok@example.com", role="bookkeeper")
    t2 = clients().post("/v1/auth/accept-invite", json={"token": token_of(r2), "password": "Token-Pass-2026", "issue_token": True}).json()
    assert len(t2["token"]) > 30


def test_expired_and_revoked_links(login, clients):
    o = login("owner")
    r = invite(o, email="late@example.com", role="bookkeeper")
    tok, iid = token_of(r), r.json()["invite_id"]
    from backend.database import SessionLocal
    with SessionLocal() as s:
        s.get(m.UserInvite, iid).expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        s.commit()
    anon = clients()
    e = anon.get("/v1/auth/invite-info", params={"token": tok})
    assert e.status_code == 410 and "expired" in e.json()["detail"]
    assert accept(clients, tok)[1].status_code == 410
    assert next(i for i in o.get("/v1/auth/invites").json() if i["invite_id"] == iid)["status"] == "expired"
    # revoke + a new link replaces the old unused one
    r1 = invite(o, email="rev@example.com", role="bookkeeper")
    r2 = invite(o, email="rev@example.com", role="bookkeeper")
    assert anon.get("/v1/auth/invite-info", params={"token": token_of(r1)}).status_code == 404      # superseded
    assert o.delete(f"/v1/auth/invites/{r2.json()['invite_id']}").status_code == 200
    assert anon.get("/v1/auth/invite-info", params={"token": token_of(r2)}).status_code == 404
    assert o.delete(f"/v1/auth/invites/{r2.json()['invite_id']}").status_code == 404
    with SessionLocal() as s:
        assert s.scalar(select(m.UserAccount).where(m.UserAccount.username == "late@example.com")) is None


def test_password_reset_link(login, clients):
    o, f = login("owner"), login("field")
    fid = f.get("/v1/auth/me").json()["user_id"]
    r = invite(o, kind="reset", user_id=fid)
    assert r.status_code == 201, r.text
    assert r.json()["kind"] == "reset" and r.json()["email"] == PW["field"][0] and r.json()["role"] == "field"
    tok = token_of(r)
    info = clients().get("/v1/auth/invite-info", params={"token": tok}).json()
    assert info["kind"] == "reset" and info["email"] == PW["field"][0]
    c, a = accept(clients, tok, "Brand-New-Field-1")
    assert a.status_code == 200 and a.json()["user"]["id"] == fid and a.json()["user"]["role"] == "field"
    assert c.get("/v1/auth/me").json()["user_id"] == fid
    assert f.get("/v1/auth/me").status_code == 401                         # old sessions signed out
    assert clients().post("/v1/auth/login", json={"username": PW["field"][0], "password": PW["field"][1]}).status_code == 401
    assert clients().post("/v1/auth/login", json={"username": PW["field"][0], "password": "Brand-New-Field-1"}).status_code == 200
    assert accept(clients, tok, "Again-New-Field-1")[1].status_code == 410
    # reset by email works too; unknown email 404
    assert invite(o, kind="reset", email=PW["bookkeeper"][0]).status_code == 201
    assert invite(o, kind="reset", email="nobody@example.com").status_code == 404


def test_invite_permissions_and_validation(login):
    o, pm = login("owner"), login("pm")
    for role in ("field", "superintendent", "bookkeeper"):
        c = login(role)
        assert invite(c, email="x@example.com", role="pm").status_code == 403
        assert c.get("/v1/auth/invites").status_code == 403
    assert invite(pm, email="boss2@example.com", role="owner").status_code == 403          # only owners make owners
    owner_id = o.get("/v1/auth/me").json()["user_id"]
    assert invite(pm, kind="reset", user_id=owner_id).status_code == 403
    assert invite(o, kind="reset", user_id=owner_id).status_code == 201
    assert invite(pm, email="crew@example.com", role="field").status_code == 422           # field needs a crew link
    assert invite(o, email="not-an-email", role="pm").status_code == 422
    assert invite(o, email="x@example.com", role="admin").status_code == 422
    assert invite(o, email="s@example.com", role="subcontractor", job_ids=[99999]).status_code == 404
    assert invite(pm, email="sub@example.com", role="subcontractor", job_ids=[jobs(o)[0]["id"]]).status_code == 201


# ============================================================================= subcontractor isolation
def test_subcontractor_portal_jobs_only_assigned_and_safe(login, clients):
    o = login("owner")
    j1, j2 = jobs(o)[:2]
    sub, sid = make_sub(o, clients, "drywall@sub.example", [j1["id"]])
    me = sub.get("/v1/auth/me").json()
    assert me["role"] == "subcontractor" and set(me["permissions"]) == {"subportal.use", "chat.use"}
    r = sub.get("/v1/subportal/jobs")
    assert r.status_code == 200
    got = r.json()
    assert [x["id"] for x in got] == [j1["id"]]
    assert set(got[0]) == {"id", "code", "name", "city", "state", "status", "start_date", "target_end_date", "vendor_name"}
    assert got[0]["code"] == j1["job_number"] and got[0]["city"] and got[0]["state"] == "MS" and got[0]["vendor_name"] == "Coastal Drywall LLC"
    blob = str(got).lower()
    assert not any(str(j1[k]) in blob for k in ("pre_tax_contract_amount", "total_contract_amount") if j1.get(k))
    for k in got[0]:
        assert not any(w in k for w in FINANCIAL), k
    assert sub.get(f"/v1/subportal/jobs/{j2['id']}/docs").status_code == 403


def test_subcontractor_refused_everywhere_internal(login, clients, app_):
    o = login("owner")
    jid = jobs(o)[0]["id"]
    sub, _ = make_sub(o, clients, "elec@sub.example", [jid])
    # every GET route under /v1 that isn't portal / chat / sub-docs / auth is 403 for a subcontractor
    paths = o.get("/openapi.json").json()["paths"]
    checked = 0
    for path, ops_ in paths.items():
        if not path.startswith("/v1/") or path.startswith(("/v1/auth/", "/v1/subportal/", "/v1/chat/", "/v1/sub-docs/")):
            continue
        url = path.replace("{job_id}", str(jid))
        for name in ("{receipt_id}", "{entry_id}", "{employee_id}", "{line_id}", "{co_id}", "{sub_id}", "{draw_id}", "{user_id}",
                     "{punch_id}", "{company_id}", "{subcontract_id}", "{change_order_id}"):
            url = url.replace(name, "1")
        url = url.replace("{", "").replace("}", "")
        for method in ops_:
            if method not in ("get", "post", "patch", "delete", "put"):
                continue
            r = sub.request(method.upper(), url, json={})
            assert r.status_code == 403, (method, url, r.status_code)
            checked += 1
    assert checked > 40
    for url in ("/v1/jobs", "/v1/jobs/overview", f"/v1/jobs/{jid}/costing", "/v1/timesheets", "/v1/receipts", "/v1/timeclock/active",
                "/v1/timeclock/map", "/v1/ai/providers", "/v1/companies", "/v1/cost-codes", "/v1/employees", "/v1/crew",
                "/v1/audit-log", "/v1/subcontractors", f"/v1/jobs/{jid}/sub-docs"):
        assert sub.get(url).status_code == 403, url
    assert sub.post("/v1/ai/chat", json={"provider": "grok", "messages": [{"role": "user", "content": "costs?"}]}).status_code == 403
    assert sub.post("/v1/timeclock/clock-in", json={"job_id": jid, "work_description": "x"}).status_code == 403
    assert sub.get("/v1/auth/users").status_code == 403 and invite(sub, email="a@b.co", role="owner").status_code == 403
    # internal users can't use the portal endpoints
    assert o.get("/v1/subportal/jobs").status_code == 403
    assert login("field").get("/v1/subportal/jobs").status_code == 403


def test_subcontractor_chat_boundaries(login, clients):
    o, pm, f = login("owner"), login("pm"), login("field")
    j1, j2 = jobs(o)[:2]
    sub, sid = make_sub(o, clients, "plumb@sub.example", [j1["id"]])
    sub2, sid2 = make_sub(o, clients, "hvac@sub.example", [j2["id"]])
    d = sub.get("/v1/chat/channels").json()
    kinds = {(c["kind"], c["job_id"]) for c in d["channels"]}
    assert kinds == {("job", j1["id"])}                                  # no All-Hands, no other jobs
    assert {u["role"] for u in d["users"]} <= {"owner", "pm", "superintendent"} and len(d["users"]) == 3
    all_ch = o.get("/v1/chat/channels").json()["channels"]
    company = next(c for c in all_ch if c["kind"] == "company")["id"]
    job1 = next(c for c in all_ch if c["job_id"] == j1["id"])["id"]
    job2 = next(c for c in all_ch if c["job_id"] == j2["id"])["id"]
    o.post(f"/v1/chat/channels/{company}/messages", json={"body": "internal only: margins are tight"})
    assert sub.get(f"/v1/chat/channels/{company}/messages").status_code == 403
    assert sub.post(f"/v1/chat/channels/{company}/messages", json={"body": "hi all"}).status_code == 403
    assert sub.get(f"/v1/chat/channels/{job2}/messages").status_code == 403
    assert sub.post(f"/v1/chat/channels/{job2}/messages", json={"body": "x"}).status_code == 403
    assert sub.post(f"/v1/chat/channels/{job1}/messages", json={"body": "rough-in done on level 1"}).status_code == 201
    assert sub.get(f"/v1/chat/channels/{job1}/messages").status_code == 200
    assert "rough-in done" in str(f.get(f"/v1/chat/channels/{job1}/messages").json())       # crew sees it in the job channel
    assert sub.get("/v1/chat/unread").status_code == 200
    # DMs: only with owner / PM / superintendent, still private
    pm_id = pm.get("/v1/auth/me").json()["user_id"]
    dm = sub.post("/v1/chat/dm", json={"target_user_id": pm_id})
    assert dm.status_code == 200
    dm_id = dm.json()["id"]
    assert sub.post(f"/v1/chat/channels/{dm_id}/messages", json={"body": "need the RFI answer"}).status_code == 201
    assert pm.get(f"/v1/chat/channels/{dm_id}/messages").status_code == 200
    assert o.get(f"/v1/chat/channels/{dm_id}/messages").status_code == 403 and sub2.get(f"/v1/chat/channels/{dm_id}/messages").status_code == 403
    fid = f.get("/v1/auth/me").json()["user_id"]
    assert sub.post("/v1/chat/dm", json={"target_user_id": fid}).status_code == 403
    assert sub.post("/v1/chat/dm", json={"target_user_id": sid2}).status_code == 403
    assert f.post("/v1/chat/dm", json={"target_user_id": sid}).status_code == 403
    assert sid not in {u["id"] for u in f.get("/v1/chat/channels").json()["users"]}
    assert o.post("/v1/chat/dm", json={"target_user_id": sid}).status_code == 200
    # unassigning removes the job channel immediately
    assert o.delete(f"/v1/subcontractors/{sid}/jobs/{j1['id']}").status_code == 200
    assert sub.get(f"/v1/chat/channels/{job1}/messages").status_code == 403
    assert [c for c in sub.get("/v1/chat/channels").json()["channels"] if c["kind"] == "job"] == []
    assert sub.get("/v1/subportal/jobs").json() == []


# ============================================================================= documents
def up(c, jid, data, ctype, name, doc_type="coi", title="", notes=""):
    return c.post(f"/v1/subportal/jobs/{jid}/docs", data={"doc_type": doc_type, "title": title, "notes": notes},
                  files={"file": (name, io.BytesIO(data), ctype)})


def test_subcontractor_documents(login, clients):
    o, pm, bk, f = login("owner"), login("pm"), login("bookkeeper"), login("field")
    j1, j2 = jobs(o)[:2]
    sub, sid = make_sub(o, clients, "frame@sub.example", [j1["id"]])
    other, oid = make_sub(o, clients, "paint@sub.example", [j1["id"], j2["id"]])
    outsider, _ = make_sub(o, clients, "roof@sub.example", [j2["id"]])
    a = up(sub, j1["id"], PDF, "application/pdf", "COI 2027.pdf", "coi", "COI - GL & WC", "expires 1/1/2028")
    assert a.status_code == 201, a.text
    da = a.json()
    assert da["doc_type"] == "coi" and da["file_mime"] == "application/pdf" and da["file_size"] == len(PDF) and da["title"] == "COI - GL & WC"
    assert da["file_url"] == f"/v1/sub-docs/{da['id']}/file" and da["uploader_name"]
    b = up(sub, j1["id"], PNG, "image/png", "progress.png", "photo").json()
    assert b["title"] == "Progress Photo"
    assert up(sub, j1["id"], JPG, "image/jpeg", "inv.jpg", "invoice").status_code == 201
    # stored in the database
    from backend.database import SessionLocal
    with SessionLocal() as s:
        assert bytes(s.get(m.SubcontractorDocument, da["id"]).file_bytes) == PDF
    mine = sub.get(f"/v1/subportal/jobs/{j1['id']}/docs").json()
    assert {d["id"] for d in mine} >= {da["id"], b["id"]} and len(mine) == 3
    # downloads: uploader and office roles yes; field, other subs (even on the same job), unassigned subs no
    got = sub.get(da["file_url"])
    assert got.status_code == 200 and got.content == PDF and got.headers["content-type"] == "application/pdf"
    assert got.headers["x-content-type-options"] == "nosniff"
    assert "attachment" in sub.get(da["file_url"] + "?download=true").headers["content-disposition"]
    for c in (o, pm, bk):
        assert c.get(da["file_url"]).content == PDF
    assert f.get(da["file_url"]).status_code == 403
    assert other.get(da["file_url"]).status_code == 403 and outsider.get(da["file_url"]).status_code == 403
    assert other.get(f"/v1/subportal/jobs/{j1['id']}/docs").json() == []           # can't list another sub's W-9 / COI
    assert outsider.get(f"/v1/subportal/jobs/{j1['id']}/docs").status_code == 403
    assert up(outsider, j1["id"], PDF, "application/pdf", "x.pdf").status_code == 403
    assert o.get("/v1/sub-docs/99999/file").status_code == 404
    # internal job view
    listed = o.get(f"/v1/jobs/{j1['id']}/sub-docs").json()
    assert len(listed) == 3 and {d["doc_type"] for d in listed} == {"coi", "photo", "invoice"}
    assert bk.get(f"/v1/jobs/{j1['id']}/sub-docs").status_code == 200 and f.get(f"/v1/jobs/{j1['id']}/sub-docs").status_code == 403
    assert o.get(f"/v1/jobs/{j2['id']}/sub-docs").json() == []
    # validation
    assert up(sub, j1["id"], b"hello", "text/plain", "a.txt").status_code == 422
    assert up(sub, j1["id"], b"<svg/>", "image/svg+xml", "a.svg").status_code == 422
    assert up(sub, j1["id"], PNG, "application/pdf", "fake.pdf").status_code == 422          # declared != real
    assert up(sub, j1["id"], b"GIF89a" + b"\x00" * 20, "image/gif", "a.gif").status_code == 422
    assert up(sub, j1["id"], PDF, "application/pdf", "a.pdf", doc_type="contract").status_code == 422
    assert up(sub, j1["id"], b"", "application/pdf", "empty.pdf").status_code == 422
    big = PDF + b"0" * (10 * 1024 * 1024)
    assert up(sub, j1["id"], big, "application/pdf", "big.pdf").status_code == 413
    assert up(sub, j1["id"], PDF + b"0" * (10 * 1024 * 1024 - len(PDF) - 10), "application/pdf", "ok.pdf").status_code == 201


def test_assignment_admin(login, clients):
    o, pm, sup = login("owner"), login("pm"), login("superintendent")
    j1, j2 = jobs(o)[:2]
    sub, sid = make_sub(o, clients, "steel@sub.example", [])
    assert sub.get("/v1/subportal/jobs").json() == []
    r = pm.post(f"/v1/subcontractors/{sid}/jobs", json={"job_ids": [j1["id"], j2["id"]], "vendor_name": "Gulf Steel"})
    assert r.status_code == 200 and sorted(r.json()["added_job_ids"]) == sorted([j1["id"], j2["id"]])
    assert {x["id"] for x in sub.get("/v1/subportal/jobs").json()} == {j1["id"], j2["id"]}
    assert pm.post(f"/v1/subcontractors/{sid}/jobs", json={"job_ids": [j1["id"]]}).json()["added_job_ids"] == []   # idempotent
    lst = sup.get("/v1/subcontractors").json()
    assert any(s["user_id"] == sid and len(s["jobs"]) == 2 for s in lst)
    assert sup.post(f"/v1/subcontractors/{sid}/jobs", json={"job_ids": [j1["id"]]}).status_code == 403
    assert login("field").get("/v1/subcontractors").status_code == 403
    pm_id = pm.get("/v1/auth/me").json()["user_id"]
    assert o.post(f"/v1/subcontractors/{pm_id}/jobs", json={"job_ids": [j1["id"]]}).status_code == 422          # not a sub login
    assert o.post(f"/v1/subcontractors/{sid}/jobs", json={"job_ids": [99999]}).status_code == 404
    assert o.delete(f"/v1/subcontractors/{sid}/jobs/{j2['id']}").status_code == 200
    assert o.delete(f"/v1/subcontractors/{sid}/jobs/{j2['id']}").status_code == 404
    assert [x["id"] for x in sub.get("/v1/subportal/jobs").json()] == [j1["id"]]
    # re-inviting an existing sub login updates it (new password) instead of failing
    r = invite(o, email="steel@sub.example", role="subcontractor", job_ids=[j2["id"]])
    c, a = accept(clients, token_of(r), "Steel-Again-2026")
    assert a.status_code == 200 and a.json()["user"]["id"] == sid
    assert {x["id"] for x in c.get("/v1/subportal/jobs").json()} == {j1["id"], j2["id"]}
    assert sub.get("/v1/auth/me").status_code == 401                                # old sessions signed out


# ============================================================================= migration of the role CHECK constraint
def _narrow_role_check(eng):
    """Make the database look like it was created before Phase 8 (CHECK without 'subcontractor')."""
    with eng.begin() as conn:
        sql = conn.exec_driver_sql("SELECT sql FROM sqlite_master WHERE type='table' AND name='user_accounts'").scalar()
        old = sql.replace(", 'subcontractor'", "")
        assert old != sql
        ver = conn.exec_driver_sql("PRAGMA schema_version").scalar()
        conn.exec_driver_sql("PRAGMA writable_schema=ON")
        conn.exec_driver_sql("UPDATE sqlite_master SET sql=? WHERE type='table' AND name='user_accounts'", (old,))
        conn.exec_driver_sql(f"PRAGMA schema_version={ver + 1}")
        conn.exec_driver_sql("PRAGMA writable_schema=OFF")
    eng.dispose()


def _insert_user(eng, role, n):
    with eng.begin() as conn:
        conn.execute(text("INSERT INTO user_accounts (company_id, username, display_name, password_hash, role, active, is_demo, created_at) "
                          f"VALUES (1, 'u{n}@x.co', 'U', 'h', :r, 1, 0, '2026-01-01')"), {"r": role})


def test_role_check_migration_on_old_sqlite(tmp_path):
    from sqlalchemy.exc import IntegrityError
    eng = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    database.Base.metadata.create_all(eng)
    with eng.begin() as conn:
        conn.execute(text("INSERT INTO companies (id, name, state, settings, created_at) VALUES (1, 'Old', 'MS', '{}', '2026-01-01')"))
    _narrow_role_check(eng)
    _insert_user(eng, "field", 1)
    with pytest.raises(IntegrityError):
        _insert_user(eng, "subcontractor", 2)
    added = database.run_startup_migrations(eng)
    assert "user_accounts.role CHECK (+subcontractor)" in added
    _insert_user(eng, "subcontractor", 3)
    with pytest.raises(IntegrityError):
        _insert_user(eng, "hacker", 4)                                   # still a real CHECK constraint
    assert database.ensure_role_check(eng) is False and database.run_startup_migrations(eng) == []
    with eng.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA integrity_check").scalar() == "ok"
        assert conn.exec_driver_sql("SELECT count(*) FROM user_accounts").scalar() == 2
    eng.dispose()


def test_new_tables_exist(env):
    from sqlalchemy import inspect
    from backend.database import get_engine
    t = set(inspect(get_engine()).get_table_names())
    assert {"user_invites", "subcontractor_job_access", "subcontractor_documents"} <= t
    cols = {c["name"] for c in inspect(get_engine()).get_columns("user_invites")}
    assert {"token_hash", "assigned_job_ids_json", "expires_at", "used_at", "kind", "user_id", "created_by_user_id"} <= cols
    assert "token" not in cols


# ============================================================================= wiring
def test_version_and_frontend_wiring(login):
    c = login("owner")
    assert c.get("/health").json()["version"] == "8.24.0"
    assert "subcontractor" in c.get("/v1/auth/config").json()["roles"]
    html = (FRONTEND / "index.html").read_text()
    for needle in ('id="inviteView"', "Set Password &amp; Sign In", 'id="inviteForm"', 'data-tab="myjobs"', 'data-perm="subportal.use"',
                   'id="subDocForm"', 'id="newInviteForm"', "Copy Link", 'id="subUploadsPanel"', "/subportal.js"):
        assert needle in html, needle
    js = (FRONTEND / "subportal.js").read_text()
    for needle in ("/v1/auth/invite-info", "/v1/auth/accept-invite", "/v1/subportal/jobs", "/v1/auth/invites", "kind: \"reset\"",
                   "navigator.clipboard", "history.replaceState", "/sub-docs", "/v1/subcontractors"):
        assert needle in js, needle
    assert "co-shell-v8.24.0" in (FRONTEND / "sw.js").read_text() and "/subportal.js" in (FRONTEND / "sw.js").read_text()


# ============================================================================= frontend script collisions
def _strip_js(src):
    """Blank out comments and string/template/regex literals so brace and declaration scanning is reliable."""
    out, i, n, prev = [], 0, len(src), ""
    while i < n:
        c = src[i]
        two = src[i:i + 2]
        if two == "//":
            j = src.find("\n", i); j = n if j < 0 else j
            out.append(" " * (j - i)); i = j; continue
        if two == "/*":
            j = src.find("*/", i + 2); j = n if j < 0 else j + 2
            out.append("".join(ch if ch == "\n" else " " for ch in src[i:j])); i = j; continue
        if c in "'\"`":
            j = i + 1
            while j < n and src[j] != c:
                j += 2 if src[j] == "\\" else 1
            j = min(j + 1, n)
            out.append(c + "".join(ch if ch == "\n" else " " for ch in src[i + 1:j - 1]) + c); i = j; prev = c; continue
        if c == "/" and prev in "(,=:[!&|?{};" + "":
            j, in_class = i + 1, False
            while j < n and (in_class or src[j] != "/") and src[j] != "\n":
                if src[j] == "\\": j += 1
                elif src[j] == "[": in_class = True
                elif src[j] == "]": in_class = False
                j += 1
            if j < n and src[j] == "/":
                out.append(" " * (j + 1 - i)); i = j + 1; prev = "/"; continue
        out.append(c)
        if not c.isspace(): prev = c
        i += 1
    return "".join(out)


def _top_level_lexical_names(src):
    """Names declared by top-level const / let / class in a classic (non-module) script."""
    import re
    code = _strip_js(src)
    names, depth, start = set(), 0, 0
    stmts = []
    for k, ch in enumerate(code):
        if ch in "{[(": depth += 1
        elif ch in "}])":
            depth -= 1
            if depth == 0 and ch == "}":
                stmts.append(code[start:k + 1]); start = k + 1
        elif ch == ";" and depth == 0:
            stmts.append(code[start:k]); start = k + 1
    stmts.append(code[start:])
    for st in stmts:
        st = st.strip()
        m = re.match(r"(?:const|let)\s+(.*)$", st, re.S)
        if m:
            # split declarators on top-level commas, take the identifier(s) before '='
            body, d, cur, parts = m.group(1), 0, "", []
            for ch in body:
                d += ch in "{[("
                d -= ch in "}])"
                if ch == "," and d == 0: parts.append(cur); cur = ""
                else: cur += ch
            parts.append(cur)
            for p in parts:
                lhs = p.split("=", 1)[0]
                names.update(re.findall(r"[A-Za-z_$][\w$]*", lhs))
        m = re.match(r"class\s+([A-Za-z_$][\w$]*)", st)
        if m: names.add(m.group(1))
    return names


def test_frontend_scripts_have_no_top_level_declaration_collisions():
    """Regression: cos_subs.js and subportal.js both declared top-level `const JH`, which threw
    "SyntaxError: Identifier 'JH' has already been declared" and stopped subportal.js from loading."""
    import re
    html = (FRONTEND / "index.html").read_text()
    scripts = re.findall(r'<script[^>]*\ssrc="/?([^"]+)"', html)
    assert "cos_subs.js" in scripts and "subportal.js" in scripts
    seen = {}
    for s in scripts:
        for name in _top_level_lexical_names((FRONTEND / s).read_text()):
            assert name not in seen, f"top-level const/let/class '{name}' declared in both {seen.get(name)} and {s}"
            seen[name] = s
    assert "JH" in _top_level_lexical_names((FRONTEND / "cos_subs.js").read_text())
    assert "JH" not in _top_level_lexical_names((FRONTEND / "subportal.js").read_text())
    assert "const SP_JH" in (FRONTEND / "subportal.js").read_text()
    assert not re.search(r"\bJH\b", _strip_js((FRONTEND / "subportal.js").read_text()))
