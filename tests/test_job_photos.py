"""Phase 12 (v7.4.0): Job Photos - 1-2 tap field uploads (JSON base64 or multipart), magic-byte + 10 MB validation,
RBAC (office sees all / field sees own / subcontractor blocked), filters, authenticated image serving, delete rules,
company isolation, startup migration on an existing database, and frontend wiring."""
import base64
import io
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select, text

from backend import models as m

PW = {"owner": ("owner@demo.local", "Demo-Owner-2026"), "pm": ("pm@demo.local", "Demo-PM-2026"),
      "bookkeeper": ("bookkeeper@demo.local", "Demo-Books-2026"),
      "superintendent": ("super@demo.local", "Demo-Super-2026"), "field": ("field@demo.local", "Demo-Field-2026")}
FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFBQIAX8jx0gAAAABJRU5ErkJggg==")
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01" + b"\x01" * 64 + b"\xff\xd9"
GIF = b"GIF89a" + b"\x00" * 32
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 32
PDF = b"%PDF-1.4\n" + b"\x00" * 32
OFFICE = ("owner", "pm", "superintendent", "bookkeeper")
ALL_INTERNAL = OFFICE + ("field",)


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


def jid(c):
    return c.get("/v1/jobs").json()[0]["id"]


def b64(b=PNG):
    return base64.b64encode(b).decode()


def send(c, job, b=PNG, **kw):
    return c.post("/v1/job-photos", json={"job_id": job, "photo_base64": b64(b), "photo_mime": "image/png", **kw})


def user_id(c):
    return c.get("/v1/auth/me").json()["user_id"]


def second_company_owner(clients):
    """A second company with its own job and owner login; returns (client, job_id, company_id)."""
    from backend import auth
    from backend.database import SessionLocal
    with SessionLocal() as s:
        co = m.Company(name="Other Builders", state="MS")
        s.add(co)
        s.flush()
        job = m.Job(company_id=co.id, job_number="X-1", name="Other job", client_name="C", city_state="Biloxi, MS",
                    project_type="commercial", status="active")
        s.add(job)
        auth.create_user(s, co.id, username="boss@other.test", password="Other-Boss-2026-x", role="owner")
        s.commit()
        job_id, cid = job.id, co.id
    c = clients()
    assert c.post("/v1/auth/login", json={"username": "boss@other.test", "password": "Other-Boss-2026-x"}).status_code == 200
    return c, job_id, cid


def second_field_user(clients):
    from backend import auth
    from backend.database import SessionLocal
    with SessionLocal() as s:
        emp = m.Employee(company_id=1, name="Second Hand", role="field")
        cid = s.scalars(select(m.Company.id)).first()
        emp.company_id = cid
        s.add(emp)
        s.flush()
        u2 = auth.create_user(s, cid, username="field2@demo.local", password="Demo-Field2-2026", role="field", employee_id=emp.id)
        u2.field_app_only = False        # v8.12.0: this suite exercises the field ROLE on the full app (see conftest)
        s.commit()
    c = clients()
    assert c.post("/v1/auth/login", json={"username": "field2@demo.local", "password": "Demo-Field2-2026"}).status_code == 200
    return c


# ----------------------------------------------------------------------------- permissions
def test_permission_matrix():
    from backend import auth
    for role in ALL_INTERNAL:
        perms = auth.ROLE_PERMISSIONS[role]
        assert {"photos.upload", "photos.view"} <= perms, role
        assert ("photos.view_all" in perms) == (role in OFFICE), role
    assert not {p for p in auth.ROLE_PERMISSIONS["subcontractor"] if p.startswith("photos.")}
    for p in ("photos.upload", "photos.view", "photos.view_all"):
        assert p in auth.PERMISSIONS


def test_me_lists_photo_permissions(login):
    assert {"photos.upload", "photos.view"} <= set(login("field").get("/v1/auth/me").json()["permissions"])
    assert "photos.view_all" not in login("field").get("/v1/auth/me").json()["permissions"]
    assert "photos.view_all" in login("superintendent").get("/v1/auth/me").json()["permissions"]


# ----------------------------------------------------------------------------- upload (JSON + multipart)
def test_json_upload_defaults_and_metadata_only(login):
    f = login("field")
    r = send(f, jid(f))
    assert r.status_code == 201, r.text
    d = r.json()
    assert d["category"] == "progress" and d["caption"] is None and d["lat"] is None and d["lng"] is None
    assert d["image_url"] == f"/v1/job-photos/{d['id']}/image" and d["photo_mime"] == "image/png"
    assert d["uploaded_by_user_id"] == user_id(f) and d["uploaded_by_name"]
    assert d["job_name"] and d["created_at"]
    assert "photo_bytes" not in d and "photo_base64" not in d and PNG not in r.content


def test_json_upload_all_fields_and_data_url(login):
    f = login("field")
    r = f.post("/v1/job-photos", json={"job_id": jid(f), "photo_base64": "data:image/jpeg;base64," + b64(JPEG),
                                       "category": "Issue", "caption": "  Cracked slab at grid B  ", "lat": 30.39, "lng": -88.88})
    assert r.status_code == 201, r.text
    d = r.json()
    assert d["category"] == "issue" and d["caption"] == "Cracked slab at grid B"
    assert d["lat"] == 30.39 and d["lng"] == -88.88 and d["photo_mime"] == "image/jpeg"   # real type sniffed, claim ignored


def test_multipart_upload(login):
    f = login("field")
    r = f.post("/v1/job-photos", data={"job_id": str(jid(f)), "category": "delivery", "caption": "Rebar", "lat": "30.1", "lng": "-88.2"},
               files={"photo": ("snap.jpg", JPEG, "image/jpeg")})
    assert r.status_code == 201, r.text
    d = r.json()
    assert d["category"] == "delivery" and d["caption"] == "Rebar" and d["lat"] == 30.1 and d["photo_mime"] == "image/jpeg"
    # job + file only: everything else defaults
    r2 = f.post("/v1/job-photos", data={"job_id": str(jid(f))}, files={"photo": ("a.png", PNG, "image/png")})
    assert r2.status_code == 201 and r2.json()["category"] == "progress"
    img = f.get(d["image_url"])
    assert img.status_code == 200 and img.content == JPEG


@pytest.mark.parametrize("data,mime", [(PNG, "image/png"), (JPEG, "image/jpeg"), (GIF, "image/gif"), (WEBP, "image/webp")])
def test_all_four_image_types_accepted(login, data, mime):
    f = login("field")
    r = send(f, jid(f), data)
    assert r.status_code == 201 and r.json()["photo_mime"] == mime
    assert f.get(r.json()["image_url"]).content == data


def test_magic_byte_validation(login):
    f = login("field")
    j = jid(f)
    assert send(f, j, PDF).status_code == 422                               # real PDF, claimed png
    assert send(f, j, b"<html>not an image</html>").status_code == 422
    assert send(f, j, b"RIFF\x00\x00\x00\x00WAVEfmt ").status_code == 422   # RIFF but not WebP
    r = f.post("/v1/job-photos", data={"job_id": str(j)}, files={"photo": ("evil.jpg", PDF, "image/jpeg")})
    assert r.status_code == 422 and "JPEG" in r.json()["detail"]
    assert f.get("/v1/job-photos").json() == []                             # nothing was stored


def test_missing_photo_job_and_bad_fields(login):
    f = login("field")
    j = jid(f)
    assert f.post("/v1/job-photos", json={"job_id": j}).status_code == 422
    assert f.post("/v1/job-photos", json={"photo_base64": b64()}).status_code == 422
    assert f.post("/v1/job-photos", json={"job_id": j, "photo_base64": "!!!"}).status_code == 422
    assert send(f, j, category="graffiti").status_code == 422
    assert send(f, j, lat=123, lng=0).status_code == 422
    assert send(f, j, lat=0, lng=-181).status_code == 422
    assert send(f, j, lat="north").status_code == 422
    assert send(f, j, caption="x" * 501).status_code == 422
    assert send(f, 999999).status_code == 404
    assert f.post("/v1/job-photos", content=b"not json", headers={"Content-Type": "application/json"}).status_code == 422
    assert f.get("/v1/job-photos").json() == []


def test_every_category_accepted(login):
    f = login("field")
    for cat in ("progress", "issue", "delivery", "inspection", "safety", "before_after", "other"):
        assert send(f, jid(f), category=cat).json()["category"] == cat


def test_size_limit_10mb(login):
    f = login("field")
    j = jid(f)
    ok = JPEG + b"\x00" * (10 * 1024 * 1024 - len(JPEG))                    # exactly 10 MB
    assert len(ok) == 10 * 1024 * 1024
    assert send(f, j, ok).status_code == 201
    big = JPEG + b"\x00" * (10 * 1024 * 1024 - len(JPEG) + 1)               # 10 MB + 1 byte
    r = send(f, j, big)
    assert r.status_code == 413 and "10 MB" in r.json()["detail"]
    r = f.post("/v1/job-photos", data={"job_id": str(j)}, files={"photo": ("big.jpg", big, "image/jpeg")})
    assert r.status_code == 413
    assert len(f.get("/v1/job-photos").json()) == 1


# ----------------------------------------------------------------------------- auth / RBAC
def test_unauthenticated_is_401(app_):
    c = TestClient(app_)
    assert c.get("/v1/job-photos").status_code == 401
    assert c.post("/v1/job-photos", json={"job_id": 1, "photo_base64": b64()}).status_code == 401
    assert c.get("/v1/job-photos/1/image").status_code == 401
    assert c.delete("/v1/job-photos/1").status_code == 401


@pytest.mark.parametrize("role", ALL_INTERNAL)
def test_every_internal_role_can_upload_and_view_own(login, role):
    c = login(role)
    r = send(c, jid(c), caption=role)
    assert r.status_code == 201, r.text
    assert [p["id"] for p in c.get("/v1/job-photos").json()] == [r.json()["id"]]
    assert c.get(r.json()["image_url"]).status_code == 200


def test_subcontractor_blocked_everywhere(login, clients):
    o = login("owner")
    j = jid(o)
    pid = send(o, j).json()["id"]
    r = o.post("/v1/auth/invites", json={"email": "sub@example.com", "display_name": "Sub", "role": "subcontractor",
                                         "job_ids": [j], "vendor_name": "Coastal Drywall"})
    assert r.status_code == 201, r.text
    s = clients()
    tok = r.json()["invite_path"].split("invite=", 1)[1]
    assert s.post("/v1/auth/accept-invite", json={"token": tok, "password": "Sub-Password-2026"}).status_code == 200
    assert s.get("/v1/job-photos").status_code == 403
    assert s.post("/v1/job-photos", json={"job_id": j, "photo_base64": b64()}).status_code == 403
    assert s.post("/v1/job-photos", data={"job_id": str(j)}, files={"photo": ("a.png", PNG, "image/png")}).status_code == 403
    assert s.get(f"/v1/job-photos/{pid}/image").status_code == 403
    assert s.delete(f"/v1/job-photos/{pid}").status_code == 403
    assert o.get(f"/v1/job-photos/{pid}/image").status_code == 200           # untouched


def test_office_sees_all_field_sees_own(login, clients):
    f1, f2 = login("field"), second_field_user(clients)
    o, pm, sup, bk = login("owner"), login("pm"), login("superintendent"), login("bookkeeper")
    j = jid(o)
    a = send(f1, j, caption="f1").json()
    b = send(f2, j, caption="f2").json()
    c_ = send(sup, j, caption="sup").json()
    assert {p["id"] for p in f1.get("/v1/job-photos").json()} == {a["id"]}
    assert {p["id"] for p in f2.get("/v1/job-photos").json()} == {b["id"]}
    for office in (o, pm, sup, bk):
        assert {p["id"] for p in office.get("/v1/job-photos").json()} == {a["id"], b["id"], c_["id"]}
    # a field user can't widen the view with filters
    assert f1.get("/v1/job-photos", params={"uploaded_by_user_id": b["uploaded_by_user_id"]}).json() == []
    assert {p["id"] for p in f1.get("/v1/job-photos", params={"uploaded_by_user_id": a["uploaded_by_user_id"]}).json()} == {a["id"]}


def test_image_serving_rbac_headers_and_isolation(login, clients):
    f1, f2 = login("field"), second_field_user(clients)
    o, bk = login("owner"), login("bookkeeper")
    j = jid(o)
    a = send(f1, j, JPEG).json()
    r = f1.get(a["image_url"])
    assert r.status_code == 200 and r.content == JPEG
    assert r.headers["content-type"] == "image/jpeg" and r.headers["cache-control"] == "private, max-age=86400"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert o.get(a["image_url"]).status_code == 200 and bk.get(a["image_url"]).status_code == 200
    assert f2.get(a["image_url"]).status_code == 403                         # another field user's photo
    assert f1.get("/v1/job-photos/987654/image").status_code == 404
    other, other_job, _ = second_company_owner(clients)
    assert other.get(a["image_url"]).status_code == 404                      # company isolation
    assert other.get("/v1/job-photos").json() == []
    assert other.delete(f"/v1/job-photos/{a['id']}").status_code == 404
    assert send(other, j).status_code == 404                                 # can't post to another company's job
    mine = send(other, other_job).json()
    assert o.get(mine["image_url"]).status_code == 404 and f1.get("/v1/job-photos").json()[0]["id"] == a["id"]


def test_api_key_service_acts_as_owner(seeded, monkeypatch):
    monkeypatch.setenv("CONTRACTOR_OPS_API_KEY", "test-key-123")
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "true")
    from backend.api.main import app
    with TestClient(app) as c:
        h = {"X-API-Key": "test-key-123", "X-Actor": "Automation"}
        j = c.get("/v1/jobs", headers=h).json()[0]["id"]
        r = c.post("/v1/job-photos", json={"job_id": j, "photo_base64": b64()}, headers=h)
        assert r.status_code == 201 and r.json()["uploaded_by_user_id"] is None and r.json()["uploaded_by_name"] == "Automation"
        assert len(c.get("/v1/job-photos", headers=h).json()) == 1
        assert c.delete(f"/v1/job-photos/{r.json()['id']}", headers=h).status_code == 200


# ----------------------------------------------------------------------------- list filters
def test_filters_and_limit(login, clients):
    o, f = login("owner"), login("field")
    jobs = o.get("/v1/jobs").json()
    j1, j2 = jobs[0]["id"], jobs[1]["id"]
    a = send(f, j1, category="issue", caption="a").json()
    b = send(o, j2, category="safety", caption="b").json()
    c_ = send(f, j2, category="issue", caption="c").json()
    ids = lambda r: [p["id"] for p in r.json()]
    assert ids(o.get("/v1/job-photos")) == [c_["id"], b["id"], a["id"]]            # newest first
    assert set(ids(o.get("/v1/job-photos", params={"job_id": j2}))) == {b["id"], c_["id"]}
    assert set(ids(o.get("/v1/job-photos", params={"category": "issue"}))) == {a["id"], c_["id"]}
    assert ids(o.get("/v1/job-photos", params={"category": "safety", "job_id": j2})) == [b["id"]]
    assert set(ids(o.get("/v1/job-photos", params={"uploaded_by_user_id": a["uploaded_by_user_id"]}))) == {a["id"], c_["id"]}
    assert ids(o.get("/v1/job-photos", params={"uploaded_by_user_id": b["uploaded_by_user_id"]})) == [b["id"]]
    assert len(ids(o.get("/v1/job-photos", params={"limit": 2}))) == 2
    assert o.get("/v1/job-photos", params={"limit": 0}).status_code == 422
    assert o.get("/v1/job-photos", params={"category": "nope"}).status_code == 422
    assert set(ids(f.get("/v1/job-photos", params={"job_id": j2}))) == {c_["id"]}   # field: own only
    # default limit is 100
    assert [p for p in o.get("/v1/job-photos").json()].__len__() == 3
    for p in o.get("/v1/job-photos").json():
        assert "photo_bytes" not in p and p["image_url"].endswith("/image")


def test_date_filters(login):
    from backend.database import SessionLocal
    o = login("owner")
    j = jid(o)
    old = send(o, j, caption="old").json()
    new = send(o, j, caption="new").json()
    with SessionLocal() as s:
        row = s.get(m.JobPhoto, old["id"])
        row.created_at = datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc)
        s.commit()
    ids = lambda r: [p["id"] for p in r.json()]
    assert ids(o.get("/v1/job-photos", params={"date_from": "2026-01-15", "date_to": "2026-01-15"})) == [old["id"]]   # inclusive day
    assert ids(o.get("/v1/job-photos", params={"date_to": "2026-01-14"})) == []
    assert ids(o.get("/v1/job-photos", params={"date_from": "2026-01-16"})) == [new["id"]]
    assert set(ids(o.get("/v1/job-photos", params={"date_from": "2026-01-01", "date_to": "2099-12-31"}))) == {old["id"], new["id"]}
    today = datetime.now(timezone.utc).date()
    assert ids(o.get("/v1/job-photos", params={"date_from": (today - timedelta(days=1)).isoformat()})) == [new["id"]]
    assert o.get("/v1/job-photos", params={"date_from": "yesterday"}).status_code == 422


# ----------------------------------------------------------------------------- delete
def test_delete_permissions(login, clients):
    f1, f2 = login("field"), second_field_user(clients)
    o, pm, sup, bk = login("owner"), login("pm"), login("superintendent"), login("bookkeeper")
    j = jid(o)

    def fresh(c):
        return send(c, j).json()["id"]
    p = fresh(f1)
    assert f2.delete(f"/v1/job-photos/{p}").status_code == 403           # another field user can't see it -> refused
    assert sup.delete(f"/v1/job-photos/{p}").status_code == 403          # office but not owner / PM / uploader
    assert bk.delete(f"/v1/job-photos/{p}").status_code == 403
    assert o.get(f"/v1/job-photos/{p}/image").status_code == 200
    assert f1.delete(f"/v1/job-photos/{p}").json() == {"deleted": True, "id": p}   # the uploader
    assert o.get(f"/v1/job-photos/{p}/image").status_code == 404
    assert f1.delete(f"/v1/job-photos/{p}").status_code == 404
    p = fresh(f1)
    assert pm.delete(f"/v1/job-photos/{p}").status_code == 200           # PM
    p = fresh(f1)
    assert o.delete(f"/v1/job-photos/{p}").status_code == 200            # owner
    p = fresh(sup)
    assert sup.delete(f"/v1/job-photos/{p}").status_code == 200          # a superintendent can delete their own
    p = fresh(bk)
    assert bk.delete(f"/v1/job-photos/{p}").status_code == 200
    assert o.get("/v1/job-photos").json() == []
    assert o.delete("/v1/job-photos/424242").status_code == 404


def test_upload_and_delete_are_audited(login):
    f, o = login("field"), login("owner")
    p = send(f, jid(f), category="safety").json()
    o.delete(f"/v1/job-photos/{p['id']}")
    acts = [a["action"] for a in o.get("/v1/audit-log").json()]
    assert "job_photo.upload" in acts and "job_photo.delete" in acts


def test_photo_survives_its_uploaders_account(seeded):
    from backend.database import SessionLocal
    from backend import auth
    with SessionLocal() as s:
        job = s.scalars(select(m.Job)).first()
        cid = job.company_id
        u = s.scalars(select(m.UserAccount).where(m.UserAccount.username == "field@demo.local")).one()
        ph = m.JobPhoto(company_id=cid, job_id=job.id, uploaded_by_user_id=u.id, uploaded_by_name="x", photo_bytes=PNG, photo_mime="image/png")
        s.add(ph)
        s.commit()
        assert ph.category == "progress" and ph.created_at is not None
        s.delete(u)
        s.commit()
        s.refresh(ph)
        assert ph.uploaded_by_user_id is None          # photo survives its uploader's account


# ----------------------------------------------------------------------------- migration
def test_job_photos_table_shape():
    cols = {c.name: c for c in m.JobPhoto.__table__.columns}
    assert set(cols) == {"id", "company_id", "job_id", "uploaded_by_user_id", "uploaded_by_name", "category", "caption",
                         "photo_bytes", "photo_mime", "lat", "lng", "created_at"}
    assert cols["caption"].nullable and cols["lat"].nullable and cols["lng"].nullable
    assert not cols["photo_bytes"].nullable and cols["category"].default.arg == "progress"
    assert m.JobPhoto.__table__.name == "job_photos"


def test_startup_migration_on_existing_database_keeps_data(tmp_path):
    """An existing v7.3.0 database (no job_photos table) upgrades on startup with zero data loss; running it twice is a no-op."""
    from backend import database
    url = f"sqlite:///{tmp_path / 'old.db'}"
    database.init_engine(url)
    from backend.seed import load_sample_data
    load_sample_data(url)
    eng = database.get_engine()
    with eng.begin() as conn:
        conn.execute(text("DROP TABLE job_photos"))
    assert "job_photos" not in inspect(eng).get_table_names()
    with eng.connect() as conn:
        jobs_before = conn.execute(text("SELECT COUNT(*) FROM jobs")).scalar()
        users_before = conn.execute(text("SELECT COUNT(*) FROM user_accounts")).scalar()
    assert jobs_before > 0
    database.init_engine(url)                                                # "restart"
    database.init_engine(url)                                                # and again: idempotent
    eng = database.get_engine()
    assert "job_photos" in inspect(eng).get_table_names()
    with eng.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM jobs")).scalar() == jobs_before
        assert conn.execute(text("SELECT COUNT(*) FROM user_accounts")).scalar() == users_before
        assert conn.execute(text("SELECT COUNT(*) FROM job_photos")).scalar() == 0
    idx = {i["name"] for i in inspect(eng).get_indexes("job_photos")}
    assert any("company_id" in n for n in idx) and any("job_id" in n for n in idx)


def test_photos_survive_restart(login, env):
    from backend import database
    f = login("field")
    p = send(f, jid(f), JPEG).json()
    database.init_engine()                                                   # re-run create_all + migrations on the live DB
    assert f.get(p["image_url"]).content == JPEG


# ----------------------------------------------------------------------------- health, OpenAPI, version, frontend
def test_version_health_and_openapi(app_):
    from backend import __version__
    assert __version__ == "8.66.0"
    assert re.search(r'^version = "8\.66\.0"', (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text(), re.M)
    with TestClient(app_) as c:
        assert c.get("/health").json()["version"] == "8.66.0"
        spec = app_.openapi()                       # v8.56.0: /openapi.json needs a staff sign-in
        assert {"post", "get"} <= set(spec["paths"]["/v1/job-photos"])
        assert "delete" in spec["paths"]["/v1/job-photos/{photo_id}"]
        assert "get" in spec["paths"]["/v1/job-photos/{photo_id}/image"]


def test_frontend_wiring():
    html = (FRONTEND / "index.html").read_text()
    js = (FRONTEND / "photos.js").read_text()
    css = (FRONTEND / "styles.css").read_text()
    sw = (FRONTEND / "sw.js").read_text()
    # prominent nav tab, for field + office roles, never for subcontractors
    assert re.search(r'<button data-tab="photos" data-perm="photos\.upload\|photos\.view">.*Job Photos</button>', html)
    assert 'id="tab-photos"' in html and '<script src="/photos.js">' in html
    # rear camera + library with multi-select
    assert re.search(r'<input type="file" id="phCam" accept="image/\*" capture="environment"', html)
    assert re.search(r'<input type="file" id="phLib" accept="image/\*" multiple', html)
    assert "Take Photo" in html and "Choose from Library" in html and "Send Photo" in html
    assert 'id="phJob"' in html and 'id="phNote"' in html and 'id="phPills"' in html
    for f in ("phFJob", "phFCat", "phFUser"):
        assert f'id="{f}"' in html                                           # gallery filters: job / category / uploader
    # compression + categories + GPS + auto job + lightbox + delete
    assert "MAX_EDGE = 1600" in js and "QUALITY = 0.82" in js and '"image/jpeg"' in js
    for label in ("Progress", "Issue", "Delivery", "Inspection", "Safety", "Before / After"):
        assert label in js
    assert "geolocation" in js and "/v1/timeclock/active" in js and "active_punch" in js
    assert "/v1/job-photos" in js and "Photo sent!" in js and "FormData" in js and 'method: "DELETE"' in js
    assert "photomodal" in js and "canDelete" in js
    assert "navigator.geolocation.getCurrentPosition(pos" in js and "() => {}" in js     # denied GPS never blocks
    assert ".phbtn" in css and ".phgrid" in css and ".phpill" in css
    # service worker: new cache name, photos.js precached, photo API never cached
    assert "co-shell-v8.66.0" in sw and '"/photos.js"' in sw
    assert "job-photos" not in sw
    assert "/photos.js" in html
