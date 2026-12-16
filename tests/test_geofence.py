"""Phase 7: jobsite geofence + crew map - haversine, job fields, punch distances (never blocking), map RBAC,
startup column migration on older databases, frontend wiring."""
import math
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text

from backend import database
from backend.services import geofence as gf

PW = {"owner": ("owner@demo.local", "Demo-Owner-2026"), "pm": ("pm@demo.local", "Demo-PM-2026"),
      "bookkeeper": ("bookkeeper@demo.local", "Demo-Books-2026"),
      "superintendent": ("super@demo.local", "Demo-Super-2026"), "field": ("field@demo.local", "Demo-Field-2026")}
FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
SITE = (30.3960, -88.8853)                       # Biloxi, MS
FT_PER_DEG_LAT = math.pi / 180 * gf.EARTH_RADIUS_FT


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


def north(ft):
    """A latitude that is exactly 'ft' feet north of the site."""
    return SITE[0] + ft / FT_PER_DEG_LAT


def job_id(c):
    return c.get("/v1/jobs").json()[0]["id"]


def set_site(owner, jid, radius=500, lat=SITE[0], lng=SITE[1]):
    r = owner.patch(f"/v1/jobs/{jid}", json={"site_lat": lat, "site_lng": lng, "geofence_radius_ft": radius})
    assert r.status_code == 200, r.text
    return r.json()


def punch_in(c, jid, **kw):
    return c.post("/v1/timeclock/clock-in", json={"job_id": jid, "work_description": "framing interior walls", **kw})


# ============================================================================= haversine
def test_haversine_accuracy():
    assert gf.haversine_ft(30.0, -89.0, 30.0, -89.0) == 0
    d = gf.haversine_ft(30.0, -89.0, 30.001, -89.0)                        # 0.001 deg of latitude ~ 111.2 m
    assert d == pytest.approx(364.8, abs=0.5)
    mile = gf.haversine_ft(30.0, -89.0, 30.0 + 5280 / FT_PER_DEG_LAT, -89.0)   # one statute mile north
    assert mile == pytest.approx(5280, abs=0.01)
    assert gf.haversine_ft(30.0, -89.0, 30.0144, -89.0) == pytest.approx(5280 * 0.9948, rel=0.01)  # ~1 mi (0.0144 deg)
    # symmetric, longitude shrinks with latitude: 0.001 deg lng at 30N ~ cos(30) * 364.8
    assert gf.haversine_ft(30, -89, 30, -88.999) == pytest.approx(364.8 * math.cos(math.radians(30)), rel=0.002)
    assert gf.haversine_ft(30, -89, 30.01, -88.99) == pytest.approx(gf.haversine_ft(30.01, -88.99, 30, -89))
    assert gf.haversine_ft(0, 0, 0, 180) == pytest.approx(math.pi * gf.EARTH_RADIUS_FT, rel=1e-9)   # antipodal, no NaN
    assert gf.haversine_ft(90, 0, -90, 0) == pytest.approx(math.pi * gf.EARTH_RADIUS_FT, rel=1e-9)


def test_distance_labels():
    assert gf.format_distance(1840) == "1,840 ft" and gf.format_distance(1999.4) == "1,999 ft"
    assert gf.format_distance(4224) == "0.8 mi" and gf.format_distance(5280 * 12) == "12.0 mi"
    assert gf.label("outside", 1840) == "Outside geofence \u00b7 1,840 ft"
    assert gf.label("outside", 4224) == "Outside geofence \u00b7 0.8 mi"
    assert gf.label("inside", 12) == "Inside geofence" and gf.label("no_gps", None) == "No GPS"
    assert gf.label("no_geofence", None) is None and gf.label(None, None) is None


# ============================================================================= job fields
def test_job_geofence_create_update_and_validation(login):
    o = login("owner")
    base = {"job_number": "GF-1", "name": "Geofence Test", "project_type": "commercial"}
    r = o.post("/v1/jobs", json=base)
    assert r.status_code == 201
    j = r.json()
    assert j["site_lat"] is None and j["site_lng"] is None and j["geofence_radius_ft"] == 500 and j["has_geofence"] is False
    r = o.post("/v1/jobs", json={**base, "job_number": "GF-2", "site_lat": 30.4, "site_lng": -88.9, "geofence_radius_ft": 1200})
    assert r.status_code == 201
    j2 = r.json()
    assert (j2["site_lat"], j2["site_lng"], j2["geofence_radius_ft"], j2["has_geofence"]) == (30.4, -88.9, 1200, True)
    assert o.get(f"/v1/jobs/{j2['id']}").json()["site_lat"] == 30.4
    # update (partial, radius only keeps the site)
    assert o.patch(f"/v1/jobs/{j2['id']}", json={"geofence_radius_ft": 800}).json()["site_lng"] == -88.9
    u = set_site(o, j["id"], 250, 30.5, -88.7)
    assert (u["site_lat"], u["site_lng"], u["geofence_radius_ft"]) == (30.5, -88.7, 250)
    # validation: out-of-range lat / lng / radius, bad types, half a coordinate
    for bad in ({"site_lat": 91, "site_lng": 0}, {"site_lat": -90.5, "site_lng": 0}, {"site_lat": 0, "site_lng": 181},
                {"site_lat": 0, "site_lng": -180.1}, {"geofence_radius_ft": 49}, {"geofence_radius_ft": 52801},
                {"geofence_radius_ft": 0}, {"site_lat": "north", "site_lng": 1}, {"geofence_radius_ft": 99.5}):
        assert o.patch(f"/v1/jobs/{j['id']}", json=bad).status_code == 422, bad
        assert o.post("/v1/jobs", json={**base, "job_number": "GF-X", **bad}).status_code == 422, bad
    assert o.patch(f"/v1/jobs/{j['id']}", json={"site_lat": 30.1}).status_code in (200, 422)  # lng already set -> stays a valid pair
    assert o.post("/v1/jobs", json={**base, "job_number": "GF-Y", "site_lat": 30.1}).status_code == 422      # half a pin
    ok = {"site_lat": 90, "site_lng": -180, "geofence_radius_ft": 52800}
    assert o.patch(f"/v1/jobs/{j['id']}", json=ok).status_code == 200
    assert o.patch(f"/v1/jobs/{j['id']}", json={"geofence_radius_ft": 50}).json()["geofence_radius_ft"] == 50
    # explicit nulls for BOTH remove the geofence
    cleared = o.patch(f"/v1/jobs/{j['id']}", json={"site_lat": None, "site_lng": None}).json()
    assert cleared["site_lat"] is None and cleared["site_lng"] is None and cleared["has_geofence"] is False
    # only people who manage jobs may change it; field can read it
    assert login("field").patch(f"/v1/jobs/{j['id']}", json={"site_lat": 1, "site_lng": 1}).status_code == 403
    set_site(o, j["id"])
    fj = next(x for x in login("field").get("/v1/jobs").json() if x["id"] == j["id"])
    assert fj["site_lat"] == SITE[0] and fj["geofence_radius_ft"] == 500


# ============================================================================= clock in / out
def test_clock_in_inside_and_outside(login):
    o, f = login("owner"), login("field")
    jid = job_id(f)
    set_site(o, jid, radius=500)
    r = punch_in(f, jid, lat=north(120), lng=SITE[1], accuracy_m=8)
    assert r.status_code == 201, r.text
    p = r.json()["punch"]
    assert p["clock_in_geofence_status"] == "inside" and p["clock_in_distance_ft"] == pytest.approx(120, abs=1)
    assert p["clock_in_geofence_label"] == "Inside geofence" and p["clock_out_geofence_status"] is None
    assert p["geofence_radius_ft"] == 500
    act = f.get("/v1/timeclock/active").json()["active_punch"]
    assert act["clock_in_geofence_status"] == "inside"
    # clock out far away (1,840 ft): recorded as outside, punch is NOT blocked
    out = f.post("/v1/timeclock/clock-out", json={"lat": north(1840), "lng": SITE[1], "accuracy_m": 9})
    assert out.status_code == 200, out.text
    pu = out.json()["punch"]
    assert pu["status"] == "completed" and pu["clock_out_geofence_status"] == "outside"
    assert pu["clock_out_distance_ft"] == pytest.approx(1840, abs=1) and pu["clock_out_geofence_label"] == "Outside geofence \u00b7 1,840 ft"
    assert pu["clock_in_geofence_status"] == "inside"
    assert out.json()["timesheet"]["punch"]["clock_out_geofence_status"] == "outside"
    # outside at clock-in (0.8 mi) is flagged but allowed
    far = punch_in(f, jid, lat=north(4224), lng=SITE[1])
    assert far.status_code == 201
    fp = far.json()["punch"]
    assert fp["clock_in_geofence_status"] == "outside" and fp["clock_in_geofence_label"] == "Outside geofence \u00b7 0.8 mi"
    assert f.post("/v1/timeclock/clock-out", json={"lat": north(499), "lng": SITE[1]}).json()["punch"]["clock_out_geofence_status"] == "inside"


def test_geofence_edge_radius_boundary(login):
    o, f = login("owner"), login("field")
    jid = job_id(f)
    set_site(o, jid, radius=300)
    assert punch_in(f, jid, lat=north(299), lng=SITE[1]).json()["punch"]["clock_in_geofence_status"] == "inside"
    f.post("/v1/timeclock/clock-out", json={})
    assert punch_in(f, jid, lat=north(301), lng=SITE[1]).json()["punch"]["clock_in_geofence_status"] == "outside"


def test_no_geofence_and_no_gps(login):
    o, f = login("owner"), login("field")
    jid = job_id(f)
    # job without coordinates -> no_geofence, distance None (even with GPS)
    p = punch_in(f, jid, lat=30.0, lng=-89.0).json()["punch"]
    assert p["clock_in_geofence_status"] == "no_geofence" and p["clock_in_distance_ft"] is None and p["clock_in_geofence_label"] is None
    o_ = f.post("/v1/timeclock/clock-out", json={}).json()["punch"]
    assert o_["clock_out_geofence_status"] == "no_geofence" and o_["clock_out_distance_ft"] is None
    # geofenced job but the phone sent no GPS -> no_gps (punch still works)
    set_site(o, jid)
    p = punch_in(f, jid).json()["punch"]
    assert p["clock_in_geofence_status"] == "no_gps" and p["clock_in_distance_ft"] is None and p["clock_in_geofence_label"] == "No GPS"
    done = f.post("/v1/timeclock/clock-out", json={"break_minutes": 0}).json()["punch"]
    assert done["clock_out_geofence_status"] == "no_gps" and done["status"] == "completed"
    # no GPS at clock-in but GPS at clock-out
    punch_in(f, jid)
    done = f.post("/v1/timeclock/clock-out", json={"lat": north(10), "lng": SITE[1]}).json()["punch"]
    assert done["clock_in_geofence_status"] == "no_gps" and done["clock_out_geofence_status"] == "inside"


def test_approval_queue_carries_geofence(login):
    o, f = login("owner"), login("field")
    jid = job_id(f)
    set_site(o, jid)
    punch_in(f, jid, lat=north(1840), lng=SITE[1])
    f.post("/v1/timeclock/clock-out", json={"lat": north(50), "lng": SITE[1]})
    q = o.get("/v1/approvals").json() if o.get("/v1/approvals").status_code == 200 else None
    rows = (q["timesheets"] if q else o.get("/v1/timesheets?status=pending&limit=500").json())
    row = next(t for t in rows if t["punch"])
    pb = row["punch"]
    assert pb["clock_in_geofence_status"] == "outside" and pb["clock_in_distance_ft"] == pytest.approx(1840, abs=1)
    assert pb["clock_in_geofence_label"] == "Outside geofence \u00b7 1,840 ft" and pb["clock_out_geofence_status"] == "inside"
    assert pb["geofence_radius_ft"] == 500


# ============================================================================= crew map + RBAC
def test_crew_map_payload_and_rbac(login, seeded):
    o, f, pm, sup = login("owner"), login("field"), login("pm"), login("superintendent")
    jid = job_id(f)
    set_site(o, jid, radius=500)
    ids = seeded["employee_ids"]
    # field user (Luis) clocks in inside; the superintendent clocks Tyler in outside, Jamal in+out (closed)
    assert punch_in(f, jid, lat=north(40), lng=SITE[1]).status_code == 201
    assert punch_in(sup, jid, crew_member_id=ids["Tyler Nguyen"], lat=north(2500), lng=SITE[1]).status_code == 201
    assert punch_in(sup, jid, crew_member_id=ids["Jamal Carter"], lat=north(10), lng=SITE[1]).status_code == 201
    assert sup.post("/v1/timeclock/clock-out", json={"crew_member_id": ids["Jamal Carter"], "lat": north(20), "lng": SITE[1]}).status_code == 200

    m = o.get("/v1/timeclock/map").json()
    assert m["scope"] == "all" and m["hours"] == 24
    active_jobs = [j for j in o.get("/v1/jobs").json() if j["status"] == "active"]
    assert {j["id"] for j in m["jobs"]} == {j["id"] for j in active_jobs}
    mj = next(j for j in m["jobs"] if j["id"] == jid)
    assert set(mj) >= {"id", "name", "code", "address", "site_lat", "site_lng", "geofence_radius_ft"}
    assert (mj["site_lat"], mj["site_lng"], mj["geofence_radius_ft"]) == (SITE[0], SITE[1], 500) and mj["code"]
    names = {x["employee_name"]: x for x in m["punches"]}
    assert set(names) == {"Luis Ortega", "Tyler Nguyen", "Jamal Carter"}
    keys = {"id", "employee_name", "job_name", "status", "clock_in_at", "clock_in_lat", "clock_in_lng", "clock_in_distance_ft",
            "clock_in_geofence_status", "clock_out_at", "clock_out_lat", "clock_out_lng", "clock_out_distance_ft", "clock_out_geofence_status"}
    assert keys <= set(names["Tyler Nguyen"])
    assert names["Tyler Nguyen"]["status"] == "open" and names["Tyler Nguyen"]["clock_in_geofence_status"] == "outside"
    assert names["Luis Ortega"]["clock_in_geofence_status"] == "inside"
    jam = names["Jamal Carter"]
    assert jam["status"] == "closed" and jam["clock_out_at"] and jam["clock_out_geofence_status"] == "inside"
    assert [x["status"] for x in m["punches"]][:2] == ["open", "open"]                 # clocked-in crew listed first
    assert m["counts"] == {"open": 2, "outside": 1}
    assert not any(k in str(m).lower() for k in ("labor_cost", "hourly_rate", "burdened"))
    # PM and superintendent see everyone; field sees ONLY themself (but still sees job circles)
    for c in (pm, sup):
        assert {x["employee_name"] for x in c.get("/v1/timeclock/map").json()["punches"]} == set(names)
    # v7.1.0: the Crew Map is office / superintendent only - field users get 403 (they keep their own clock + punches)
    assert f.get("/v1/timeclock/map").status_code == 403
    assert {x["crew_member_name"] for x in f.get("/v1/timeclock/punches").json()} == {"Luis Ortega"}
    # window: hours validated; an old punch drops out of the window but a clocked-in one never does
    assert o.get("/v1/timeclock/map?hours=0").status_code == 422 and o.get("/v1/timeclock/map?hours=500").status_code == 422
    from datetime import datetime, timedelta, timezone
    from backend import models as mm
    from backend.database import SessionLocal
    with SessionLocal() as s:
        old = s.get(mm.TimePunch, names["Jamal Carter"]["id"])
        old.clock_in_at = datetime.now(timezone.utc) - timedelta(hours=40)
        old.clock_out_at = datetime.now(timezone.utc) - timedelta(hours=39)
        act = s.get(mm.TimePunch, names["Tyler Nguyen"]["id"])
        act.clock_in_at = datetime.now(timezone.utc) - timedelta(hours=30)
        s.commit()
    got = {x["employee_name"] for x in o.get("/v1/timeclock/map?hours=24").json()["punches"]}
    assert got == {"Luis Ortega", "Tyler Nguyen"}
    assert "Jamal Carter" in {x["employee_name"] for x in o.get("/v1/timeclock/map?hours=48").json()["punches"]}


def test_crew_map_requires_login(seeded, monkeypatch):
    from backend.api.main import app
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "true")
    with TestClient(app) as anon:
        assert anon.get("/v1/timeclock/map").status_code == 401


# ============================================================================= startup migration
def _old_db(tmp_path):
    """A database as the Phase 5/6 app left it: new tables exist, the Phase 7 columns do NOT."""
    url = f"sqlite:///{tmp_path / 'old.db'}"
    eng = create_engine(url)
    from backend import models  # noqa: F401
    database.Base.metadata.create_all(eng)
    with eng.begin() as conn:
        for tbl, cols in (("jobs", ("site_lat", "site_lng", "geofence_radius_ft")),
                          ("time_punches", ("clock_in_distance_ft", "clock_in_geofence_status", "clock_out_distance_ft", "clock_out_geofence_status"))):
            for col in cols:
                conn.execute(text(f"ALTER TABLE {tbl} DROP COLUMN {col}"))
        conn.execute(text("INSERT INTO companies (id, name, state, settings, created_at) VALUES (1, 'Old Co', 'MS', '{}', '2026-01-01')"))
        conn.execute(text("INSERT INTO jobs (id, company_id, job_number, name, client_name, city_state, project_type, pre_tax_contract_amount,"
                          " ms_contractors_tax, total_contract_amount, status, created_at, updated_at) VALUES (7, 1, 'OLD-1', 'Old Job', '', '', "
                          "'commercial', 1000, 0, 1000, 'active', '2026-01-01', '2026-01-01')"))
    return url, eng


NEW_COLS = {"jobs": {"site_lat", "site_lng", "geofence_radius_ft"},
            "time_punches": {"clock_in_distance_ft", "clock_in_geofence_status", "clock_out_distance_ft", "clock_out_geofence_status"}}


def test_startup_migration_upgrades_old_database_and_is_idempotent(tmp_path):
    url, eng = _old_db(tmp_path)
    insp = inspect(eng)
    for t, cols in NEW_COLS.items():
        assert not cols & {c["name"] for c in insp.get_columns(t)}
    added = database.run_startup_migrations(eng)
    assert set(added) == {f"{t}.{c}" for t, cs in NEW_COLS.items() for c in cs}
    insp = inspect(eng)
    for t, cols in NEW_COLS.items():
        assert cols <= {c["name"] for c in insp.get_columns(t)}
    with eng.connect() as conn:                                   # existing job keeps its data and gets the 500 ft default
        row = conn.execute(text("SELECT name, site_lat, site_lng, geofence_radius_ft FROM jobs WHERE id = 7")).one()
    assert tuple(row) == ("Old Job", None, None, 500)
    assert database.run_startup_migrations(eng) == []             # second and third run: nothing to do, no errors
    assert database.run_startup_migrations(eng) == []
    assert database.add_missing_columns(eng) == []
    eng.dispose()


def test_init_engine_upgrades_old_database_and_app_works(tmp_path, monkeypatch):
    url, eng = _old_db(tmp_path)
    eng.dispose()
    monkeypatch.setenv("CONTRACTOR_OPS_DATABASE_URL", url)
    monkeypatch.setenv("CONTRACTOR_OPS_DATA_DIR", str(tmp_path))
    e = database.init_engine(url)                                  # what the app's startup does
    assert NEW_COLS["jobs"] <= {c["name"] for c in inspect(e).get_columns("jobs")}
    from backend import models as mm
    from backend.database import SessionLocal
    with SessionLocal() as s:
        j = s.get(mm.Job, 7)
        assert j.name == "Old Job" and j.site_lat is None and j.geofence_radius_ft == 500
    database.init_engine(url)                                      # restart: still fine
    database.init_engine()


def test_migration_sql_for_postgres_and_sqlite():
    have = {"jobs": {"id", "name"}, "time_punches": {"id"}}
    pg = database.migration_statements("postgresql", have)
    expected = sum(1 for t, _, _, _ in database.STARTUP_COLUMNS if t in have)     # 7 (Phase 7) + 4 photo columns (Phase 10) + 6 review columns (Phase 31)
    assert expected == 17
    assert len(pg) == expected and all(" ADD COLUMN IF NOT EXISTS " in s for s in pg)
    assert "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS site_lat FLOAT" in pg[0]
    assert any("geofence_radius_ft INTEGER DEFAULT 500" in s for s in pg)
    assert any("clock_in_geofence_status VARCHAR(20)" in s for s in pg)
    lite = database.migration_statements("sqlite", have)
    assert len(lite) == expected and not any("IF NOT EXISTS" in s for s in lite)
    # already-upgraded tables produce no statements on either dialect; missing tables are left to create_all
    full = {t: set(cols) | NEW_COLS[t] | {c for tt, c, _, _ in database.STARTUP_COLUMNS if tt == t} for t, cols in have.items()}
    assert database.migration_statements("postgresql", full) == [] and database.migration_statements("sqlite", full) == []
    assert database.migration_statements("postgresql", {}) == []


# ============================================================================= wiring
def test_version_and_frontend_wiring(login):
    c = login("owner")
    assert c.get("/health").json()["version"] == "8.30.0"
    assert "/v1/timeclock/map" in c.get("/openapi.json").json()["paths"]
    html = (FRONTEND / "index.html").read_text()
    for needle in ('name="site_lat"', 'name="site_lng"', 'name="geofence_radius_ft"', "Use My Current Location", 'id="crewMapPanel"',
                   'id="crewMap"', 'id="crewMapTable"', 'id="crewMapRefresh"', "/crewmap.js"):
        assert needle in html, needle
    js = (FRONTEND / "crewmap.js").read_text()
    for needle in ("unpkg.com/leaflet@1.9.4", "cdn.jsdelivr.net/npm/leaflet@1.9.4", "tile.openstreetmap.org", "L.circle(", "L.circleMarker(",
                   "/v1/timeclock/map", "clock_in_geofence_status"):
        assert needle in js, needle
    app = (FRONTEND / "app.js").read_text()
    assert "geolocation" in app and "geoHere" in (FRONTEND / "setup.js").read_text()
    assert "geofenceBadge" in app and "Outside geofence" in app and "No GPS" in app
    assert "co-shell-v8.30.0" in (FRONTEND / "sw.js").read_text() and "/crewmap.js" in (FRONTEND / "sw.js").read_text()
