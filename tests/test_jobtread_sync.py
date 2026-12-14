"""Phase 9 (v7.1.0): live read-only JobTread sync - Pave pagination, CSI rollup + cost-type split, skip-test filter,
double-sync idempotency, approved vendor bills -> actuals, RBAC, status endpoint (never leaks the key) - plus the
v7.1.0 field-role lock-down of crew timesheets / Crew Map. All Pave HTTP calls are mocked (no network)."""
import copy
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from backend.integrations import jobtread
from backend.integrations.jobtread import JobTreadClient, JobTreadError, JobTreadNotConfigured
from backend.services import jobtread_sync as jts

SECRET = "22TESTSECRETgrantKEY0000000000"
ORG = "org1"
PW = {"owner": ("owner@demo.local", "Demo-Owner-2026"), "pm": ("pm@demo.local", "Demo-PM-2026"),
      "bookkeeper": ("bookkeeper@demo.local", "Demo-Books-2026"),
      "superintendent": ("super@demo.local", "Demo-Super-2026"), "field": ("field@demo.local", "Demo-Field-2026")}
FRONTEND = Path(__file__).resolve().parent.parent / "frontend"


def ci(i, name, number, cost=0, price=0, doc=None, ctype=None):
    return {"id": f"ci{i}", "name": name, "cost": cost, "price": price, "costCode": {"number": number, "name": name},
            "costType": {"name": ctype} if ctype else None, "document": doc}


def bill_doc(i, status="approved"):
    return {"id": f"bill{i}", "type": "vendorBill", "status": status}


def make_data():
    loc = lambda acct, name, addr: {"id": "l" + acct, "name": name, "address": addr,
                                    "account": {"id": acct, "name": name if False else acct_names[acct], "type": "customer"}}
    acct_names = {"c1": "Ozerden Residence", "c2": "Template", "c3": "Jason test", "c4": "Warehouse 1928 LLC"}
    jobs = [
        {"id": "J1", "name": "Job 5001", "number": "5001", "status": "approved", "closedOn": None, "createdAt": "2026-11-11T00:00:00Z",
         "location": loc("c1", "435 Goose Pointe", "435 Goose Pointe Blvd, Biloxi, MS 39531, USA")},
        {"id": "J2", "name": "Job 5005", "number": "5005", "status": "created", "closedOn": None, "createdAt": "2026-12-04T00:00:00Z",
         "location": loc("c2", "808 Howard", "808 Howard Ave, Biloxi, MS 39530, USA")},
        {"id": "J3", "name": "Job 5009", "number": "5009", "status": "created", "closedOn": None, "createdAt": "2026-12-05T00:00:00Z",
         "location": loc("c3", "Test St", "1 Test St")},
        {"id": "J4", "name": "Job 5000", "number": "5000", "status": "created", "closedOn": "2026-12-01", "createdAt": "2026-11-01T00:00:00Z",
         "location": loc("c4", "24th Ave", "24th Ave, Gulfport, MS 39501, USA")},
    ]
    j1 = [ci(1, "Field Admin", "01 15 00.01", cost=1000, price=1500),
          ci(2, "Permits", "01 05 00.05", cost=200, price=300),
          ci(3, "Concrete sub", "03 30 00.02", cost=5000, price=6000),
          ci(4, "Concrete eq", "03 30 00.03", cost=300, price=400),
          ci(5, "Uncategorized", "00", cost=50, price=50, ctype="Labor"),
          ci(6, "Conveyor", "41 21 00.05", cost=700, price=800),
          ci(7, "Wiring sub", "26 27 26.02", cost=0, price=0)]                              # $0 group -> no line
    # 120 budget items spread over 3 pages -> pagination must collect all of them
    j1 += [ci(100 + k, f"Framing {k}", "06 10 00.01", cost=10, price=12) for k in range(120)]
    j1 += [ci(300, "Windows", "08 51 13.05", cost=900, doc=bill_doc(1)),
           ci(301, "Sealant", "07 92 00.05", cost=100, doc=bill_doc(1)),
           ci(302, "Windows labor", "08 51 13.01", cost=50, doc=bill_doc(1)),
           ci(303, "Lumber", "06 10 00.05", cost=400, doc=bill_doc(2)),
           ci(304, "Pending stuff", "09 29 00.05", cost=999, doc=bill_doc(3, "pending")),
           ci(305, "Proposal line", "01 15 00.01", price=9999, doc={"id": "co1", "type": "customerOrder", "status": "approved"})]
    j2 = [ci(400, "Template line", "01 15 00.01", cost=0, price=100)]
    j4 = [ci(500, "Price only", "09 29 00.05", cost=0, price=2500), ci(501, "Price only 2", "09 91 00.01", cost=0, price=500)]
    docs = [{"id": "bill1", "type": "vendorBill", "status": "approved", "number": 10, "name": "Bill", "issueDate": "2026-01-21",
             "createdAt": "2026-12-11T00:00:00Z", "cost": 1050, "price": 0, "tax": 0,
             "account": {"id": "v1", "name": "Phillips Building Supply", "type": "vendor"}, "job": {"id": "J1"}},
            {"id": "bill2", "type": "vendorBill", "status": "approved", "number": 11, "name": "Bill", "issueDate": "2026-02-01",
             "createdAt": "2026-12-11T00:00:00Z", "cost": 400, "price": 0, "tax": 0,
             "account": {"id": "v2", "name": "Beach Lumber", "type": "vendor"}, "job": {"id": "J1"}},
            {"id": "bill3", "type": "vendorBill", "status": "pending", "number": 12, "name": "Bill", "issueDate": "2026-02-02",
             "createdAt": "2026-12-11T00:00:00Z", "cost": 999, "price": 0, "tax": 0,
             "account": {"id": "v2", "name": "Beach Lumber", "type": "vendor"}, "job": {"id": "J1"}},
            {"id": "bill9", "type": "vendorBill", "status": "approved", "number": 19, "name": "Bill", "issueDate": "2026-02-03",
             "createdAt": "2026-12-11T00:00:00Z", "cost": 77, "price": 0, "tax": 0,
             "account": {"id": "v1", "name": "Phillips Building Supply", "type": "vendor"}, "job": {"id": "J2"}},
            {"id": "co1", "type": "customerOrder", "status": "approved", "number": 240, "name": "Proposal", "issueDate": "2026-01-01",
             "createdAt": "2026-12-11T00:00:00Z", "cost": 0, "price": 250000, "tax": 0,
             "account": {"id": "c1", "name": "Ozerden Residence", "type": "customer"}, "job": {"id": "J1"}}]
    accounts = [{"id": "v1", "name": "Phillips Building Supply", "type": "vendor"},
                {"id": "v2", "name": "Beach Lumber", "type": "vendor"},
                {"id": "v3", "name": "Coast Concrete", "type": "vendor"}] + \
               [{"id": k, "name": v, "type": "customer"} for k, v in acct_names.items()]
    codes = [{"id": f"cc{k}", "name": f"code {k}", "number": f"{k:02d}", "parentCostCode": None} for k in (0, 1, 3, 6)] + \
            [{"id": f"cd{k}", "name": f"detail {k}", "number": f"01 {k:02d} 00.01", "parentCostCode": {"id": "cc1"}} for k in range(150)]
    return {"jobs": jobs, "job_items": {"J1": j1, "J2": j2, "J3": [], "J4": j4}, "documents": docs, "accounts": accounts,
            "cost_codes": codes, "memberships": make_memberships()}


def mem(i, name, email, role):
    return {"id": f"m{i}", "role": {"id": f"r{role}", "name": role}, "user": {"id": f"u{i}", "name": name, "emailAddress": email}}


def make_memberships():
    """The 7 Calhoun & Co team members (+ a test user, one with no email) as JobTread returns them."""
    return [mem(1, "Allen Mize", "Allen@Calhoun.test", "Admin"), mem(2, "Bethany Hungerford", "bethany@calhoun.test", "Admin"),
            mem(3, "Hailey Hungerford", "hailey@calhoun.test", "Admin"),
            mem(4, "Israel Broussard", "israel@calhoun.test", "Project Manager"),
            mem(5, "Erik Jackson", "erik@calhoun.test", "Field Employee"),
            mem(6, "Isaac Sanchez", "isaac@calhoun.test", "Field Employee"),
            mem(7, "James Graves", "james@calhoun.test", "Field Employee"),
            mem(8, "Jason test", "jason@calhoun.test", "Admin"),
            mem(9, "No Email", "", "Field Employee")]


class FakePave:
    """Minimal Pave: answers read queries, pages with size/page/nextPage, records every payload."""

    def __init__(self, data=None, page_size_cap=50):
        self.data = data or make_data()
        self.calls = []
        self.cap = page_size_cap

    def _page(self, rows, conn):
        params = conn.get("$") or {}
        size = min(int(params.get("size", 25)), self.cap)
        start = int(params.get("page") or 0)
        chunk = rows[start:start + size]
        nxt = str(start + size) if start + size < len(rows) else None
        return {"nodes": copy.deepcopy(chunk), "nextPage": nxt}

    def __call__(self, client, payload):
        self.calls.append(payload)
        q = payload["query"]
        assert q["$"]["grantKey"] == SECRET
        out = {}
        if "currentGrant" in q:
            out["currentGrant"] = {"id": "g1", "user": {"id": "u1", "name": "Allen Mize", "memberships": {"nodes": [
                {"id": "m1", "role": {"name": "Admin"}, "organization": {"id": ORG, "name": "Calhoun & Co"}}]}}}
        if "organization" in q:
            o = q["organization"]
            assert o["$"]["id"] == ORG
            res = {}
            for field, key in (("jobs", "jobs"), ("accounts", "accounts"), ("costCodes", "cost_codes"), ("documents", "documents"),
                               ("memberships", "memberships")):
                if field in o:
                    res[field] = self._page(self.data[key], o[field])
            out["organization"] = res
        if "job" in q:
            jq = q["job"]
            out["job"] = {"costItems": self._page(self.data["job_items"].get(jq["$"]["id"], []), jq["costItems"])}
        return out


@pytest.fixture()
def pave(monkeypatch):
    monkeypatch.setenv("JOBTREAD_GRANT_KEY", SECRET)
    jts._STATUS_CACHE.clear()
    fake = FakePave()
    monkeypatch.setattr(JobTreadClient, "_post", lambda self, payload: fake(self, payload))
    return fake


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


# ----------------------------------------------------------------------------- pure helpers
def test_division_and_cost_type_mapping():
    assert jts.division_of("08 51 13.05") == ("08", True)
    assert jts.division_of("00") == ("00", True) and jts.division_of("41 21 00.05") == ("41", True)
    assert jts.division_of("99 00") == ("01", False) and jts.division_of(None) == ("01", False)
    assert [jts.cost_type_of(f"03 30 00.{s}") for s in ("01", "02", "03", "05")] == ["labor", "subcontractor", "equipment", "material"]
    assert jts.cost_type_of("00", "Labor") == "labor" and jts.cost_type_of("00", "Materials") == "material"
    assert jts.cost_type_of("01 05 00.04") == "other" and jts.cost_type_of("02", None) == "other"


def test_skip_test_names():
    for n in ("Template", "template ", "Jason test", "Template - kitchen", "test customer"):
        assert jts.is_test_name(n), n
    for n in ("Ozerden Residence", "Testa Homes", "Warehouse 1928 LLC", "", None):
        assert not jts.is_test_name(n), n


def test_client_is_read_only_and_never_leaks_key(monkeypatch):
    monkeypatch.delenv("JOBTREAD_GRANT_KEY", raising=False)
    assert not JobTreadClient().configured
    with pytest.raises(JobTreadNotConfigured):
        JobTreadClient().query({"organization": {}})
    c = JobTreadClient(api_key=SECRET)
    assert SECRET not in repr(c)
    with pytest.raises(JobTreadError, match="read-only"):
        c.query({"createJob": {"$": {"name": "x"}}})
    with pytest.raises(JobTreadError, match="read-only"):
        c.query({"organization": {}, "deleteDocument": {}})
    with pytest.raises(NotImplementedError):
        c.push_budget_actuals({"job": {}, "lines": []})
    # backwards compat: JOBTREAD_API_KEY still works; JOBTREAD_GRANT_KEY wins
    monkeypatch.setenv("JOBTREAD_API_KEY", "old")
    assert JobTreadClient().api_key == "old"
    monkeypatch.setenv("JOBTREAD_GRANT_KEY", SECRET)
    assert JobTreadClient().api_key == SECRET


def test_http_errors_are_scrubbed(monkeypatch):
    import io
    import urllib.error
    import urllib.request

    def boom(req, timeout=0):
        raise urllib.error.HTTPError(req.full_url, 400, "bad", {}, io.BytesIO(f"bad key {SECRET}".encode()))
    monkeypatch.setattr(urllib.request, "urlopen", boom)
    with pytest.raises(JobTreadError) as ei:
        JobTreadClient(api_key=SECRET).current_grant()
    assert SECRET not in str(ei.value) and "400" in str(ei.value)


def test_pagination_collects_everything(pave):
    c = JobTreadClient()
    items = c.list_job_cost_items("J1")
    assert len(items) == len(pave.data["job_items"]["J1"]) == 133
    assert len(c.list_cost_codes(ORG)) == 154
    pages = [p for p in pave.calls if "job" in p["query"]]
    assert len(pages) == 3                                    # 133 items / 50 per page
    assert pages[0]["query"]["job"]["costItems"]["$"] == {"size": 100}
    assert pages[1]["query"]["job"]["costItems"]["$"]["page"] == "50"


# ----------------------------------------------------------------------------- plan
def test_build_plan_rollup_and_skip(pave):
    plan = jts.fetch_plan(True)
    assert plan["organization"]["name"] == "Calhoun & Co"
    names = {j["number"]: j for j in plan["jobs"]}
    assert set(names) == {"5001", "5000"}
    assert {s["number"] for s in plan["skipped_jobs"]} == {"5005", "5009"}
    oz = names["5001"]
    assert oz["name"] == "Ozerden Residence (#5001)" and oz["site"].startswith("435 Goose Pointe Blvd")
    assert oz["status"] == "active" and oz["budget_basis"] == "cost"
    assert float(oz["contract_price"]) == 250000.0 and oz["contract_source"] == "approved customer order"
    lines = {(ln["csi_code"], ln["cost_type"]): float(ln["amount"]) for ln in oz["budget_lines"]}
    assert lines == {("00", "labor"): 50.0, ("01", "labor"): 1000.0, ("01", "material"): 200.0,
                     ("03", "subcontractor"): 5000.0, ("03", "equipment"): 300.0, ("06", "labor"): 1200.0,
                     ("41", "material"): 700.0}
    assert oz["budget_items"] == 127                           # document line items are NOT budget
    wh = names["5000"]
    assert wh["status"] == "completed" and wh["budget_basis"] == "price" and float(wh["budget_total"]) == 3000.0
    # approved bills only, for kept jobs only, split per division
    bills = {b["jobtread_document_id"]: b for b in plan["bills"]}
    assert set(bills) == {"bill1", "bill2"} and plan["bills_skipped"] == 1     # bill9 belongs to the Template job
    assert {ln["csi_code"]: float(ln["amount"]) for ln in bills["bill1"]["lines"]} == {"07": 100.0, "08": 950.0}
    assert float(bills["bill1"]["total"]) == 1050.0 and bills["bill1"]["vendor"] == "Phillips Building Supply"
    # customers Template / Jason test skipped, vendors all kept
    assert plan["accounts_skipped"] == 2
    assert sorted(a["name"] for a in plan["accounts"] if a["account_type"] == "vendor") == ["Beach Lumber", "Coast Concrete", "Phillips Building Supply"]
    assert "00" in plan["divisions_used"] and "41" in plan["divisions_used"]
    # skip off -> template jobs come through
    plan2 = jts.fetch_plan(False)
    assert {j["number"] for j in plan2["jobs"]} == {"5001", "5005", "5009", "5000"} and plan2["bills_skipped"] == 0


# ----------------------------------------------------------------------------- sync (DB)
def _counts(s):
    from backend import models as m
    return {t.__tablename__: s.scalar(select(func.count()).select_from(t)) for t in
            (m.Job, m.JobBudgetLine, m.Receipt, m.ExternalAccount, m.CostCode)}


def test_sync_twice_is_idempotent_and_costing_shows_actuals(seeded, pave):
    from backend import models as m
    from backend.database import SessionLocal
    from backend.services.costing import job_costing
    cid = seeded["company_id"]
    with SessionLocal() as s:
        before = _counts(s)
        r1 = jts.sync(s, cid, True)
        s.commit()
        after1 = _counts(s)
    assert r1["jobs_created"] == 2 and r1["jobs_updated"] == 0 and r1["jobs_skipped"] == 2
    assert r1["vendors_synced"] == 3 and r1["customers_synced"] == 2 and r1["accounts_skipped"] == 2
    assert r1["budget_lines_created"] == 9 and r1["budget_lines_synced"] == 9
    assert r1["bills_created"] == 2 and r1["bills_synced"] == 2 and r1["bill_lines_created"] == 3
    assert r1["actuals_imported"] == 1450.0 and sorted(r1["divisions_created"]) == ["00", "41"]
    assert after1["jobs"] == before["jobs"] + 2 and after1["external_accounts"] == 5
    assert after1["cost_codes"] == before["cost_codes"] + 2
    with SessionLocal() as s:
        r2 = jts.sync(s, cid, True)
        s.commit()
        after2 = _counts(s)
    assert after2 == after1                                   # ZERO duplicates
    assert r2["jobs_created"] == 0 and r2["jobs_updated"] == 0 and r2["jobs_unchanged"] == 2
    assert r2["vendors_created"] == r2["vendors_updated"] == 0 and r2["budget_lines_created"] == 0
    assert r2["budget_lines_updated"] == 0 and r2["bills_created"] == 0 and r2["bills_unchanged"] == 2
    assert r2["bill_lines_created"] == 0 and r2["divisions_created"] == []
    with SessionLocal() as s:
        oz = s.scalar(select(m.Job).where(m.Job.jobtread_job_id == "J1"))
        assert oz.name == "Ozerden Residence (#5001)" and oz.job_number == "5001" and oz.project_type == "residential"
        assert float(oz.pre_tax_contract_amount) == 250000.0 and float(oz.ms_contractors_tax) == 0.0
        c = job_costing(s, cid, oz.id)
        d08 = next(d for d in c["divisions"] if d["csi_code"] == "08")
        assert d08["actual_materials"]["approved"] == 950.0 and d08["budget"] == 0.0
        d00 = next(d for d in c["divisions"] if d["csi_code"] == "00")
        assert d00["budget"] == 50.0 and d00["csi_title"] == "Procurement and Contracting Requirements"
        assert c["summary"]["budget"] == 8450.0 and c["summary"]["approved_actual"] == 1450.0
        assert c["summary"]["total_actual"] == 1450.0 + 999.0       # Phase 23: the pending JobTread bill shows as pending
        rc = s.scalars(select(m.Receipt).where(m.Receipt.jobtread_document_id == "bill1")).all()
        assert {r.status for r in rc} == {"approved"} and {r.payment_method for r in rc} == {"vendor_account"}
        settings = s.get(m.Company, cid).settings["jobtread"]
        assert settings["organization_name"] == "Calhoun & Co" and settings["last_sync_at"]


def test_sync_updates_changes_and_flags_unapproved(seeded, pave):
    from backend import models as m
    from backend.database import SessionLocal
    cid = seeded["company_id"]
    with SessionLocal() as s:
        jts.sync(s, cid, True)
        s.commit()
    d = pave.data
    d["job_items"]["J1"][0]["cost"] = 1100                       # budget change
    d["jobs"][0]["location"]["account"]["name"] = "Ozerden Family"
    d["documents"][1]["status"] = "draft"                        # bill2 no longer approved
    next(i for i in d["job_items"]["J1"] if i["id"] == "ci300")["cost"] = 1000   # bill1 08 line changes
    with SessionLocal() as s:
        r = jts.sync(s, cid, True)
        s.commit()
        assert r["jobs_updated"] == 1 and r["budget_lines_updated"] == 1 and r["bills_updated"] == 1
        assert r["bill_lines_flagged"] == 1 and r["bills_synced"] == 1
        assert s.scalar(select(m.Job.name).where(m.Job.jobtread_job_id == "J1")) == "Ozerden Family (#5001)"
        b2 = s.scalar(select(m.Receipt).where(m.Receipt.jobtread_document_id == "bill2"))
        assert b2.status == "flagged" and "JobTread" in b2.review_note
        assert s.scalar(select(func.count(m.JobBudgetLine.id)).where(m.JobBudgetLine.source == "jobtread")) == 9


def test_sync_links_existing_job_by_number(seeded, pave):
    from backend import models as m
    from backend.database import SessionLocal
    from backend.services import operations as ops
    cid = seeded["company_id"]
    with SessionLocal() as s:
        ops.create_job(s, cid, {"job_number": "5001", "name": "Ozerden", "project_type": "residential"})
        s.commit()
        n = s.scalar(select(func.count(m.Job.id)))
        r = jts.sync(s, cid, True)
        s.commit()
        assert r["jobs_linked"] == 1 and r["jobs_created"] == 1
        assert s.scalar(select(func.count(m.Job.id))) == n + 1
        assert s.scalar(select(m.Job.jobtread_job_id).where(m.Job.job_number == "5001")) == "J1"


def test_startup_migration_adds_phase9_columns(tmp_path):
    from sqlalchemy import create_engine, inspect, text
    from backend.database import run_startup_migrations
    eng = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with eng.begin() as c:
        c.execute(text("CREATE TABLE receipts (id INTEGER PRIMARY KEY, company_id INTEGER, amount NUMERIC)"))
        c.execute(text("CREATE TABLE job_budget_lines (id INTEGER PRIMARY KEY, company_id INTEGER)"))
        c.execute(text("CREATE TABLE jobs (id INTEGER PRIMARY KEY, geofence_radius_ft INTEGER, site_lat FLOAT, site_lng FLOAT)"))
        c.execute(text("INSERT INTO receipts (id, company_id, amount) VALUES (1, 1, 5)"))
    added = run_startup_migrations(eng)
    assert {"receipts.jobtread_document_id", "receipts.external_ref", "job_budget_lines.external_ref"} <= set(added)
    assert run_startup_migrations(eng) == [] or "receipts.external_ref" not in run_startup_migrations(eng)
    insp = inspect(eng)
    assert "external_ref" in {c["name"] for c in insp.get_columns("receipts")}
    assert "uq_receipts_company_external_ref" in {i["name"] for i in insp.get_indexes("receipts")}
    with eng.connect() as c:
        assert c.execute(text("SELECT amount FROM receipts WHERE id = 1")).scalar() == 5        # zero data loss


# ----------------------------------------------------------------------------- API + RBAC
def test_status_preview_sync_endpoints(login, pave):
    o = login("owner")
    st = o.get("/v1/integrations/jobtread/status").json()
    assert st["configured"] and st["connected"] and st["organization_name"] == "Calhoun & Co"
    assert st["organization_id"] == ORG and st["grant_user"] == "Allen Mize" and st["last_sync_at"] is None
    assert SECRET not in json.dumps(st)
    pv = o.post("/v1/integrations/jobtread/preview", json={"skip_test_records": True})
    assert pv.status_code == 200, pv.text
    pv = pv.json()
    assert pv["preview"] and pv["would_import"]["jobs_created"] == 2 and pv["jobtread"]["approved_bills"] == 2
    assert pv["jobtread"]["vendors"] == 3 and pv["jobtread"]["budget_lines"] == 9
    assert all(j["job_number"] != "5001" for j in o.get("/v1/jobs").json())                 # preview saved nothing
    r1 = o.post("/v1/integrations/jobtread/sync", json={"skip_test_records": True}).json()
    assert r1["jobs_created"] == 2 and r1["bills_synced"] == 2 and r1["budget_lines_synced"] == 9
    r2 = o.post("/v1/integrations/jobtread/sync").json()                                    # default body
    assert r2["jobs_created"] == 0 and r2["bill_lines_created"] == 0 and r2["budget_lines_created"] == 0
    assert "Ozerden Residence (#5001)" in {j["name"] for j in o.get("/v1/jobs").json()}
    st2 = o.get("/v1/integrations/jobtread/status").json()
    assert st2["last_sync_at"] and st2["last_result"]["jobs_created"] == 0
    assert SECRET not in json.dumps(r1) + json.dumps(pv) + o.get("/v1/audit-log").text if o.get("/v1/audit-log").status_code == 200 else True


def test_jobtread_rbac(login, pave):
    for role in ("pm", "bookkeeper", "superintendent", "field"):
        c = login(role)
        assert c.post("/v1/integrations/jobtread/preview", json={}).status_code == 403, role
        assert c.post("/v1/integrations/jobtread/sync", json={}).status_code == 403, role
    for role in ("pm", "bookkeeper"):
        assert login(role).get("/v1/integrations/jobtread/status").status_code == 200
    for role in ("superintendent", "field"):
        assert login(role).get("/v1/integrations/jobtread/status").status_code == 403


def test_not_configured_and_upstream_errors(login, pave, monkeypatch):
    o = login("owner")
    monkeypatch.delenv("JOBTREAD_GRANT_KEY")
    st = o.get("/v1/integrations/jobtread/status").json()
    assert st["configured"] is False and st["connected"] is False
    assert o.post("/v1/integrations/jobtread/sync", json={}).status_code == 409
    monkeypatch.setenv("JOBTREAD_GRANT_KEY", SECRET)

    def down(self, payload):
        raise JobTreadError("JobTread API error 502: server error page")
    monkeypatch.setattr(JobTreadClient, "_post", down)
    jts._STATUS_CACHE.clear()
    assert o.post("/v1/integrations/jobtread/preview", json={}).status_code == 502
    st = o.get("/v1/integrations/jobtread/status").json()
    assert st["configured"] and not st["connected"] and "502" in st["error"]


def test_frontend_jobtread_card():
    html = (FRONTEND / "index.html").read_text()
    assert 'id="jtCard" data-perm="integrations.manage"' in html and 'id="jtSkip" checked' in html
    assert "Preview Sync" in html and "Sync from JobTread" in html and "/jobtread.js" in html
    js = (FRONTEND / "jobtread.js").read_text()
    assert "/v1/integrations/jobtread/" in js and 'run("sync")' in js and 'run("preview")' in js and "skip_test_records" in js
    sw = (FRONTEND / "sw.js").read_text()
    assert "co-shell-v8.11.0" in sw and "/jobtread.js" in sw


# ----------------------------------------------------------------------------- v7.1.0 field-role crew timesheet lock-down
def test_field_sees_only_own_clock_and_punches(login, seeded):
    o, f = login("owner"), login("field")
    jid = o.get("/v1/jobs").json()[0]["id"]
    ids = seeded["employee_ids"]
    assert f.post("/v1/timeclock/clock-in", json={"job_id": jid, "work_description": "framing"}).status_code == 201
    act = f.get("/v1/timeclock/active").json()
    assert act["active_punch"] and act["crew_member"]["name"] == "Luis Ortega" and "company_active_count" not in act
    out = f.post("/v1/timeclock/clock-out", json={})
    assert out.status_code == 200 and "labor_cost" not in out.json()["timesheet"]
    assert {p["crew_member_name"] for p in f.get("/v1/timeclock/punches").json()} == {"Luis Ortega"}
    # never the crew: map, other people's timesheets, crew lists, approvals
    assert f.get("/v1/timeclock/map").status_code == 403
    assert f.get("/v1/crew").status_code == 403 and f.get("/v1/employees").status_code == 403
    assert f.get("/v1/approvals/pending").status_code == 403
    other = ids["Tyler Nguyen"]
    assert f.get(f"/v1/timeclock/active?crew_member_id={other}").status_code in (403, 422)
    ts = f.get(f"/v1/timesheets?employee_id={other}").json()
    assert ts and {t["employee_id"] for t in ts} == {ids["Luis Ortega"]}
    assert f.post("/v1/timeclock/clock-in", json={"job_id": jid, "crew_member_id": other}).status_code in (403, 422)


def test_office_roles_keep_full_crew_timesheet_access(login, seeded):
    sup = login("superintendent")
    jid = sup.get("/v1/jobs").json()[0]["id"]
    ids = seeded["employee_ids"]
    assert sup.post("/v1/timeclock/clock-in", json={"job_id": jid, "crew_member_id": ids["Tyler Nguyen"],
                                                   "work_description": "framing"}).status_code == 201
    for role in ("owner", "pm", "bookkeeper", "superintendent"):
        c = login(role)
        assert c.get("/v1/timeclock/map").status_code == 200, role
        names = {t["employee_name"] for t in c.get("/v1/timesheets").json()}
        assert len(names) > 1, role
        assert "Tyler Nguyen" in {p["crew_member_name"] for p in c.get("/v1/timeclock/punches").json()}, role


def test_frontend_hides_crew_timesheet_from_field():
    html = (FRONTEND / "index.html").read_text()
    assert 'id="crewTsPanel" data-perm="timesheets.submit_any"' in html
    assert 'id="crewMapPanel" data-perm="timeclock.view_all"' in html
    from backend.auth import ROLE_PERMISSIONS
    f = ROLE_PERMISSIONS["field"]
    assert not f & {"timesheets.submit_any", "timesheets.view_all", "timeclock.view_all", "crew.view", "integrations.manage"}
    assert "timeclock.use" in f
    for role in ("owner", "pm", "superintendent"):
        assert "timesheets.submit_any" in ROLE_PERMISSIONS[role]
    for role in ("owner", "pm", "bookkeeper", "superintendent"):
        assert {"timesheets.view_all", "timeclock.view_all"} <= ROLE_PERMISSIONS[role]
    assert "integrations.manage" in ROLE_PERMISSIONS["owner"] and "integrations.manage" not in ROLE_PERMISSIONS["pm"]



# ----------------------------------------------------------------------------- Phase 11 (v7.3.0): employee sync
NEW_PEOPLE = {"allen@calhoun.test": "owner", "bethany@calhoun.test": "owner", "hailey@calhoun.test": "owner",
              "israel@calhoun.test": "pm", "erik@calhoun.test": "field", "isaac@calhoun.test": "field",
              "james@calhoun.test": "field"}


def _users(s):
    from backend import models as m
    return {u.username: u for u in s.scalars(select(m.UserAccount))}


def test_role_mapping():
    cases = {"Admin": "owner", "admin": "owner", "Owner": "owner", "Administrator": "owner", "Project Manager": "pm",
             "project-manager": "pm", "Superintendent": "superintendent", "Bookkeeper": "bookkeeper",
             "Accountant": "bookkeeper", "Accounting": "bookkeeper", "Field Employee": "field", "Field": "field",
             "Crew": "field", "Estimator": "field", "": "field", None: "field"}
    for name, want in cases.items():
        assert jts.map_role(name) == want, name
    from backend import models as m
    assert set(cases.values()) <= set(m.USER_ROLES)


def test_client_reads_memberships_read_only(pave):
    c = JobTreadClient()
    rows = c.list_memberships(ORG)
    assert len(rows) == 9 and rows[0]["user"]["emailAddress"] == "Allen@Calhoun.test" and rows[0]["role"]["name"] == "Admin"
    q = [p["query"]["organization"]["memberships"] for p in pave.calls if "organization" in p["query"]]
    assert q and q[0]["nodes"] == {"id": {}, "role": {"id": {}, "name": {}},
                                   "user": {"id": {}, "name": {}, "emailAddress": {}}}
    assert set(pave.calls[0]["query"]) - {"$"} == {"organization"}                      # a read root only


def test_memberships_paginate(monkeypatch, pave):
    pave.data["memberships"] = [mem(i, f"Person {i}", f"p{i}@calhoun.test", "Field") for i in range(130)]
    assert len(JobTreadClient().list_memberships(ORG)) == 130                           # 3 pages (cap 50)


def test_build_plan_employees(pave):
    plan = jts.build_plan(JobTreadClient().snapshot())
    assert {e["email"]: e["mapped_role"] for e in plan["employees"]} == NEW_PEOPLE
    assert [x["name"] for x in plan["employees_skipped"]] == ["Jason test", "No Email"]
    allen = next(e for e in plan["employees"] if e["name"] == "Allen Mize")
    assert allen["jobtread_role"] == "Admin" and allen["jobtread_user_id"] == "u1"
    keep = jts.build_plan(JobTreadClient().snapshot(), skip_test_records=False)
    assert "jason@calhoun.test" in {e["email"] for e in keep["employees"]}
    assert [x["name"] for x in keep["employees_skipped"]] == ["No Email"]


def test_new_employees_created_with_random_passwords(seeded, pave):
    from backend import auth, models as m
    from backend.database import SessionLocal
    with SessionLocal() as s:
        r = jts.sync(s, 1)
        s.commit()
        assert (r["employees_created"], r["employees_updated"], r["employees_unchanged"]) == (7, 0, 0)
        assert r["employees_skipped"] == 2 and r["employees_synced"] == 7
        users = _users(s)
        for email, role in NEW_PEOPLE.items():
            u = users[email]
            assert u.role == role and u.active and not u.is_demo and u.jobtread_user_id and u.clock_pin_hash is None
            assert u.password_hash.startswith("scrypt$")
        assert users["allen@calhoun.test"].display_name == "Allen Mize"           # lower-cased email, JobTread name
        hashes = [users[e].password_hash for e in NEW_PEOPLE]
        assert len(set(hashes)) == 7                                              # every password is different
        for pw in ("password", "changeme", "Demo-Owner-2026", "allen@calhoun.test", "Calhoun2026", ""):
            assert not any(auth.verify_password(pw, h) for h in hashes)
        assert "jason@calhoun.test" not in users and "" not in users
        # the field logins are linked to crew members (the app requires it so they can only clock themselves)
        for e in ("erik", "isaac", "james"):
            u = users[f"{e}@calhoun.test"]
            assert u.employee_id and s.get(m.Employee, u.employee_id).name.lower().startswith(e)
        assert users["israel@calhoun.test"].employee_id is None
        by = {e["email"]: e for e in r["employees"] if e["action"] == "created"}
        assert by["israel@calhoun.test"]["mapped_role"] == "pm" and by["israel@calhoun.test"]["jobtread_role"] == "Project Manager"
        assert "password" not in json.dumps(r).lower()


def test_resync_is_idempotent_zero_duplicates(seeded, pave):
    from backend import models as m
    from backend.database import SessionLocal
    with SessionLocal() as s:
        jts.sync(s, 1)
        s.commit()
        n_users, n_emps = s.scalar(select(func.count(m.UserAccount.id))), s.scalar(select(func.count(m.Employee.id)))
        hashes = {u.username: u.password_hash for u in s.scalars(select(m.UserAccount))}
        r2 = jts.sync(s, 1)
        s.commit()
        assert (r2["employees_created"], r2["employees_updated"], r2["employees_unchanged"]) == (0, 0, 7)
        assert s.scalar(select(func.count(m.UserAccount.id))) == n_users and s.scalar(select(func.count(m.Employee.id))) == n_emps
        assert {u.username: u.password_hash for u in s.scalars(select(m.UserAccount))} == hashes
        assert s.scalar(select(func.count(m.UserAccount.jobtread_user_id))) == 7
        # name change in JobTread is picked up, nothing else moves
        pave.data["memberships"][4]["user"]["name"] = "Erik T. Jackson"
        r3 = jts.sync(s, 1)
        s.commit()
        assert r3["employees_updated"] == 1 and r3["employees_unchanged"] == 6
        assert _users(s)["erik@calhoun.test"].display_name == "Erik T. Jackson"


def test_existing_users_keep_password_pin_active_and_owner(seeded, pave):
    from backend import auth, models as m
    from backend.database import SessionLocal
    pave.data["memberships"] = [
        mem(1, "Demo Owner Renamed", "OWNER@demo.local", "Field Employee"),     # JobTread says field, but is an owner here
        mem(2, "Pat PM", "pm@demo.local", "Superintendent"),
        mem(3, "Fran Field", "field@demo.local", "Admin"),
        mem(4, "Inactive Ivy", "super@demo.local", "Field")]
    with SessionLocal() as s:
        users = _users(s)
        users["super@demo.local"].active = False
        s.commit()
        before = {k: (u.password_hash, u.clock_pin_hash, u.active, u.role, u.employee_id) for k, u in _users(s).items()}
        assert before["owner@demo.local"][1] and before["owner@demo.local"][3] == "owner"
        n = len(before)
        r = jts.sync(s, 1)
        s.commit()
        assert (r["employees_created"], r["employees_updated"]) == (0, 4)
        after = _users(s)
        assert len(after) == n
        for k, u in after.items():
            assert (u.password_hash, u.clock_pin_hash, u.active, u.role, u.employee_id) == before[k], k
        assert auth.verify_password("Demo-Owner-2026", after["owner@demo.local"].password_hash)
        assert after["owner@demo.local"].role == "owner" and after["super@demo.local"].active is False
        assert after["owner@demo.local"].jobtread_user_id == "u1" and after["owner@demo.local"].display_name == "Demo Owner Renamed"
        assert after["pm@demo.local"].role == "pm" and after["field@demo.local"].role == "field"
        assert r2_unchanged(s) == 4


def r2_unchanged(s):
    return jts.sync(s, 1)["employees_unchanged"]


def test_match_by_jobtread_user_id_first(seeded, pave):
    from backend.database import SessionLocal
    pave.data["memberships"] = [mem(1, "Allen Mize", "allen@calhoun.test", "Admin")]
    with SessionLocal() as s:
        jts.sync(s, 1)
        s.commit()
        pave.data["memberships"] = [mem(1, "Allen Mize", "allen.new@calhoun.test", "Admin")]    # email changed in JobTread
        r = jts.sync(s, 1)
        s.commit()
        assert r["employees_created"] == 0 and r["employees_unchanged"] == 1
        assert list(_users(s).keys()).count("allen.new@calhoun.test") == 0 and "allen@calhoun.test" in _users(s)


def test_preview_includes_employees_and_saves_nothing(seeded, pave):
    from backend import models as m
    from backend.database import SessionLocal
    with SessionLocal() as s:
        n = s.scalar(select(func.count(m.UserAccount.id)))
    from backend.database import SessionLocal as SL
    pv = jts.preview(SL, 1)
    assert pv["would_import"]["employees_created"] == 7 and pv["would_import"]["employees_synced"] == 7
    assert len(pv["jobtread"]["employees"]) == 7 and pv["jobtread"]["employees"][0].keys() >= {"name", "email", "jobtread_role", "mapped_role"}
    assert {e["action"] for e in pv["would_import"]["employees"] if e["action"] != "skipped"} == {"created"}
    with SL() as s:
        assert s.scalar(select(func.count(m.UserAccount.id))) == n


def test_startup_migration_adds_user_jobtread_user_id(tmp_path):
    from sqlalchemy import create_engine, inspect, text
    from backend.database import migration_statements, run_startup_migrations
    eng = create_engine(f"sqlite:///{tmp_path / 'old2.db'}")
    with eng.begin() as c:
        c.execute(text("CREATE TABLE user_accounts (id INTEGER PRIMARY KEY, username VARCHAR(200), password_hash VARCHAR(300), "
                       "clock_pin_hash VARCHAR(200), role VARCHAR(20), active BOOLEAN)"))
        c.execute(text("INSERT INTO user_accounts VALUES (1, 'owner@x.test', 'scrypt$keep', 'pinhash', 'owner', 1)"))
        c.execute(text("CREATE TABLE receipts (id INTEGER PRIMARY KEY, company_id INTEGER, amount NUMERIC)"))
        c.execute(text("CREATE TABLE job_budget_lines (id INTEGER PRIMARY KEY, company_id INTEGER)"))
        c.execute(text("CREATE TABLE jobs (id INTEGER PRIMARY KEY, geofence_radius_ft INTEGER, site_lat FLOAT, site_lng FLOAT)"))
    added = run_startup_migrations(eng)
    assert "user_accounts.jobtread_user_id" in added
    assert "jobtread_user_id" in {c["name"] for c in inspect(eng).get_columns("user_accounts")}
    assert "user_accounts.jobtread_user_id" not in run_startup_migrations(eng)               # idempotent
    with eng.connect() as c:
        row = c.execute(text("SELECT username, password_hash, clock_pin_hash, role, jobtread_user_id FROM user_accounts")).one()
    assert tuple(row) == ("owner@x.test", "scrypt$keep", "pinhash", "owner", None)           # zero data loss
    stmts = migration_statements("postgresql", {"user_accounts": {"id", "username"}})
    assert "ALTER TABLE user_accounts ADD COLUMN IF NOT EXISTS jobtread_user_id VARCHAR(64)" in stmts


def test_employee_sync_endpoints(login, pave):
    o = login("owner")
    pv = o.post("/v1/integrations/jobtread/preview", json={"skip_test_records": True}).json()
    assert pv["would_import"]["employees_created"] == 7 and len(pv["jobtread"]["employees"]) == 7
    users = {u["username"] for u in o.get("/v1/auth/users").json()}
    assert "allen@calhoun.test" not in users                                               # preview saved nothing
    r1 = o.post("/v1/integrations/jobtread/sync", json={"skip_test_records": True}).json()
    assert r1["employees_created"] == 7 and len(r1["employees"]) == 9
    roles = {u["username"]: u["role"] for u in o.get("/v1/auth/users").json()}
    assert {k: roles[k] for k in NEW_PEOPLE} == NEW_PEOPLE
    r2 = o.post("/v1/integrations/jobtread/sync").json()
    assert r2["employees_created"] == 0 and r2["employees_unchanged"] == 7
    assert len(o.get("/v1/auth/users").json()) == len(roles)
    assert SECRET not in json.dumps(r1) + json.dumps(pv)
    # the new logins can't be used with a guessed password
    from fastapi.testclient import TestClient
    from backend.api.main import app
    with TestClient(app) as c:
        for pw in ("password", "Demo-Owner-2026", "allen@calhoun.test"):
            assert c.post("/v1/auth/login", json={"username": "allen@calhoun.test", "password": pw}).status_code in (400, 401, 403)


def test_frontend_shows_employees():
    js = (FRONTEND / "jobtread.js").read_text()
    assert "employees_created" in js and "renderEmployees" in js and "Team members" in js
    assert "co-shell-v8.11.0" in (FRONTEND / "sw.js").read_text()
    from backend import __version__
    assert __version__ == "8.11.0"
