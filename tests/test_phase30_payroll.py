"""Phase 30 (v8.14.0): Sage 100 Contractor-style payroll - employee payroll setup (W-4 2020+, MS 89-350, direct deposit),
payroll runs from approved timesheets, IRS Pub 15-T Worksheet 1A + Mississippi withholding from seeded tables with sources,
overrides / payroll-service import, Final posts PR (2110-2190 liabilities, 2170 burden, actual pay to job cost), paychecks
and direct-deposit advices, void, NACHA file, and the 941 / 940 / MS / W-2 exports (no e-filing)."""
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend import models as m

PW = {"owner": ("owner@demo.local", "Demo-Owner-2026"), "pm": ("pm@demo.local", "Demo-PM-2026"),
      "bookkeeper": ("bookkeeper@demo.local", "Demo-Books-2026")}


@pytest.fixture()
def login(seeded, monkeypatch):
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "true")
    from backend.api.main import app
    made = []

    def _login(role):
        c = TestClient(app)
        c.__enter__()
        made.append(c)
        u, pw = PW[role]
        assert c.post("/v1/auth/login", json={"username": u, "password": pw}).status_code == 200
        return c
    yield _login
    for c in made:
        c.__exit__(None, None, None)


def _worker(name="Test Carpenter", day=date(2026, 12, 8), hours=40, ot=0):
    from backend.database import SessionLocal
    with SessionLocal() as s:
        cid = s.query(m.Company).first().id
        job = s.scalars(select(m.Job).order_by(m.Job.id)).first()
        e = m.Employee(company_id=cid, name=name, role="field", burdened_hourly_rate=Decimal("35"), active=True)
        s.add(e)
        s.flush()
        t = m.TimesheetEntry(company_id=cid, job_id=job.id, csi_code="06", employee_id=e.id, work_date=day, regular_hours=Decimal(hours),
                             overtime_hours=Decimal(ot), hourly_rate_snapshot=Decimal("35"), overtime_multiplier_snapshot=Decimal("1.5"),
                             labor_cost=Decimal("35") * hours + Decimal("52.5") * ot, status="approved", approved_by="test")
        s.add(t)
        s.commit()
        return e.id, t.id, job.id


def _setup(c, eid, **kw):
    body = {"on_payroll": True, "pay_type": "hourly", "hourly_rate": 25, "frequency": "weekly", "fed_filing_status": "single",
            "ms_filing_status": "single", "ms_exemption": 6000, "ssn": "123-45-6789", "legal_name": "Test Carpenter",
            "address1": "1 Main St", "city": "Biloxi", "state": "MS", "zip": "39530", **kw}
    r = c.patch(f"/v1/payroll/employees/{eid}", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def _entries(stype, sid):
    from backend.database import SessionLocal
    with SessionLocal() as s:
        out = []
        for e in s.scalars(select(m.JournalEntry).where(m.JournalEntry.source_type == stype, m.JournalEntry.source_id == sid)):
            for ln in s.scalars(select(m.JournalLine).where(m.JournalLine.entry_id == e.id)):
                out.append((s.get(m.GlAccount, ln.account_id).number, Decimal(str(ln.debit or 0)), Decimal(str(ln.credit or 0)), ln.job_id))
        return out


def _net(lines, acct):
    return sum((d - c for n, d, c, _j in lines if n == acct), Decimal("0"))


def test_withholding_math_matches_pub15t_and_ms_tables():
    from backend.services import payroll as pr
    from backend.services.payroll_tables import FED, MS
    ep = m.EmployeePayroll(fed_filing_status="single", fed_step2=False, fed_dependents=0, fed_other_income=0, fed_deductions=0,
                           fed_extra=0, fed_exempt=False, ms_filing_status="single", ms_exemption=6000, ms_extra=0, ms_exempt=False)
    # $1,000 weekly, 2026: (52,000 - 8,600) = 43,400 -> 1,240 + 12% x (43,400 - 19,900) = 4,060 / 52 = 78.08
    assert pr.federal_withholding(FED["2026"], ep, Decimal("1000"), 52) == Decimal("78.08")
    # MS 2026: (52,000 - 2,300 - 6,000 - 10,000) x 4% = 1,348 / 52 = 25.92
    assert pr.ms_withholding(MS["2026"], ep, Decimal("1000"), 52) == Decimal("25.92")
    ep.fed_step2 = True                      # Step 2 checkbox: no 1(g) amount, checkbox table
    assert pr.federal_withholding(FED["2026"], ep, Decimal("1000"), 52) > Decimal("78.08")
    ep.fed_step2, ep.fed_dependents, ep.fed_extra = False, Decimal("2000"), Decimal("10")
    assert pr.federal_withholding(FED["2026"], ep, Decimal("1000"), 52) == Decimal("78.08") - Decimal("38.46") + Decimal("10")
    ep.fed_exempt = True
    assert pr.federal_withholding(FED["2026"], ep, Decimal("1000"), 52) == 0
    assert FED["2026"]["step1g"] == {"mfj": 12900.0, "other": 8600.0}


def test_payroll_run_final_posting_print_void(login):
    owner = login("owner")
    eid, tid, job_id = _worker()
    emp = _setup(owner, eid)
    assert emp["ssn"].endswith("6789") and "12345" not in emp["ssn"]
    run = owner.post("/v1/payroll/runs", json={"period_start": "2026-12-07", "period_end": "2026-12-13", "check_date": "2026-12-18",
                                               "frequency": "weekly"})
    assert run.status_code == 201, run.text
    run = run.json()
    pc = next(p for p in run["paychecks"] if p["employee_id"] == eid)
    assert pc["gross"] == 1000.0 and pc["fit"] == 78.08 and pc["ms_wh"] == 25.92
    assert pc["ss_ee"] == 62.0 and pc["medicare_ee"] == 14.5 and pc["net"] == 819.5
    assert any("SUTA" in n for n in pc["notes"])                    # SUTA rate not entered yet
    # the same time can't go on a second draft
    assert owner.post("/v1/payroll/runs", json={"period_start": "2026-12-07", "period_end": "2026-12-13"}).status_code == 409
    # override + recalc
    r = owner.patch(f"/v1/payroll/paychecks/{pc['id']}", json={"other_pay": 100, "other_pay_memo": "Safety bonus", "overrides": {"ms_wh": "30"}})
    pc = next(p for p in r.json()["paychecks"] if p["employee_id"] == eid)
    assert pc["gross"] == 1100.0 and pc["ms_wh"] == 30.0
    fin = owner.post(f"/v1/payroll/runs/{run['id']}/finalize")
    assert fin.status_code == 200, fin.text
    pc = next(p for p in fin.json()["paychecks"] if p["employee_id"] == eid)
    lines = _entries("paycheck", pc["id"])
    assert sum(d for _n, d, _c, _j in lines) == sum(c for _n, _d, c, _j in lines)
    assert _net(lines, 2180) == Decimal("1400.00")                 # clears what the timesheet accrued at the job-cost rate
    assert _net(lines, 5200) == Decimal("-400.00")                 # job cost moves to the actual wage (40 x 25)
    assert _net(lines, 8100) == Decimal("100.00")                  # other pay
    assert _net(lines, 2110) == -Decimal(str(pc["fit"])) and _net(lines, 2150) == Decimal("-30.00")
    assert _net(lines, 1002) == -Decimal(str(pc["net"]))
    assert _net(lines, 2170) == Decimal(str(pc["employer_taxes"]))
    assert _net(lines, 2120) == -(Decimal(str(pc["ss_ee"])) * 2 + Decimal(str(pc["medicare_ee"])) + Decimal(str(pc["medicare_er"])))
    # print: check number from cash account 1002
    pdf = owner.post(f"/v1/payroll/runs/{run['id']}/print", json={})
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"
    pc = next(p for p in owner.get(f"/v1/payroll/runs/{run['id']}").json()["paychecks"] if p["employee_id"] == eid)
    assert pc["check_number"] == 1001 and pc["printed"]
    reg = owner.get("/v1/checks", params={"kind": "payroll"}).json()
    assert reg["count"] == 1 and reg["rows"][0]["cash_account"] == 1002
    assert owner.post(f"/v1/checks/{reg['rows'][0]['id']}/void", json={}).status_code == 422   # paychecks void from payroll
    # time is paid once
    r2 = owner.post("/v1/payroll/runs", json={"period_start": "2026-12-07", "period_end": "2026-12-13", "check_date": "2026-12-19"}).json()
    assert all(p["employee_id"] != eid for p in r2["paychecks"])
    owner.delete(f"/v1/payroll/runs/{r2['id']}").raise_for_status()
    # void: reversing entry, time freed
    v = owner.post(f"/v1/payroll/paychecks/{pc['id']}/void", json={"void_date": "2026-12-20", "reason": "Wrong hours"})
    assert v.status_code == 200, v.text
    assert _net(_entries("paycheck", pc["id"]) + _entries("paycheck_void", pc["id"]), 1002) == 0
    r3 = owner.post("/v1/payroll/runs", json={"period_start": "2026-12-07", "period_end": "2026-12-13", "check_date": "2026-12-21"}).json()
    assert any(p["employee_id"] == eid for p in r3["paychecks"])


def test_missing_2027_ms_table_blocks_final_until_import(login):
    owner = login("owner")
    eid, tid, _ = _worker(day=date(2027, 1, 5))
    _setup(owner, eid)
    run = owner.post("/v1/payroll/runs", json={"period_start": "2027-01-04", "period_end": "2027-01-10", "check_date": "2027-01-15"}).json()
    pc = next(p for p in run["paychecks"] if p["employee_id"] == eid)
    assert run["has_missing"] and pc["fit"] > 0                     # 2027 federal table is seeded, MS 2027 is not
    assert owner.post(f"/v1/payroll/runs/{run['id']}/finalize").status_code == 422
    csv = "employee,ms_wh,fit\nTest Carpenter,24.00,80.00\nNobody,1,1\n"
    d = owner.post(f"/v1/payroll/runs/{run['id']}/import", json={"csv": csv}).json()
    assert d["imported"] == 1 and len(d["problems"]) == 1
    pc = next(p for p in d["paychecks"] if p["employee_id"] == eid)
    assert pc["ms_wh"] == 24.0 and pc["fit"] == 80.0 and not d["has_missing"]
    assert owner.post(f"/v1/payroll/runs/{run['id']}/finalize").status_code == 200
    # entering a table works too and keeps its source
    from backend.services.payroll_tables import MS
    t = owner.put("/v1/payroll/tax-tables/ms/2027", json={"data": MS["2026"], "source": "test copy", "confirmed": False})
    assert t.status_code == 200 and t.json()["confirmed"] is False
    bad = owner.put("/v1/payroll/tax-tables/ms/2028", json={"data": {"std_deduction": {}}, "source": "x"})
    assert bad.status_code == 422


def test_direct_deposit_nacha_and_reports_and_permissions(login):
    owner, pm, bk = login("owner"), login("pm"), login("bookkeeper")
    eid, _t, _ = _worker(name="DD Worker")
    _setup(owner, eid, legal_name="DD Worker", dd_enabled=True, dd_routing="011000015", dd_account="123456789")
    assert owner.patch(f"/v1/payroll/employees/{eid}", json={"dd_routing": "011000016"}).status_code == 422   # check digit
    owner.patch("/v1/payroll/settings", json={"suta_rate": 1.0, "nacha": {"bank_routing": "011000015", "immediate_origin": "1640000000",
                                                                         "company_id": "1640000000", "company_name": "GULF COAST BLDR"}}).raise_for_status()
    run = owner.post("/v1/payroll/runs", json={"period_start": "2026-12-07", "period_end": "2026-12-13", "check_date": "2026-12-18"}).json()
    pc = next(p for p in run["paychecks"] if p["employee_id"] == eid)
    assert pc["method"] == "dd" and pc["suta"] == 10.0
    owner.post(f"/v1/payroll/runs/{run['id']}/finalize").raise_for_status()
    ach = owner.get(f"/v1/payroll/runs/{run['id']}/dd.ach").text.splitlines()
    assert len(ach) % 10 == 0 and all(len(x) == 94 for x in ach)
    assert ach[0].startswith("101 011000015") and ach[1][50:53] == "PPD" and ach[2].startswith("622")
    assert "123456789" in owner.get(f"/v1/payroll/runs/{run['id']}/dd.csv").text
    assert bk.get(f"/v1/payroll/runs/{run['id']}/dd.csv").status_code == 200
    assert owner.post(f"/v1/payroll/runs/{run['id']}/print", json={}).content[:4] == b"%PDF"   # advice, no number
    # reports
    q4 = owner.get("/v1/payroll/reports/941", params={"year": 2026, "quarter": 4}).json()
    assert q4["line2_wages"] >= 1000 and q4["line5a_ss_tax"] == round(q4["line5a_ss_wages"] * 0.124, 2)
    w2 = owner.get("/v1/payroll/reports/w2", params={"year": 2026}).json()
    row = next(r for r in w2["rows"] if r["name"] == "DD Worker")
    assert row["box1_wages"] == 1000.0 and "6789" in row["ssn"] and "12345" not in row["ssn"]
    assert "123456789" in owner.get("/v1/payroll/reports/w2", params={"year": 2026, "format": "csv"}).text
    for kind in ("register", "940", "ms-withholding", "ms-ui"):
        assert owner.get(f"/v1/payroll/reports/{kind}", params={"year": 2026, "quarter": 4}).status_code == 200
    assert owner.get("/v1/payroll/reports/940", params={"year": 2026, "format": "csv"}).text.startswith("field,value")
    # permissions: PMs have no payroll; settings show sources and the SUTA / 2027 flags
    assert pm.get("/v1/payroll/runs").status_code == 403
    assert pm.patch(f"/v1/payroll/employees/{eid}", json={"hourly_rate": 1}).status_code == 403
    st = owner.get("/v1/payroll/settings").json()
    srcs = {(t["jurisdiction"], t["tax_year"]): t["source"] for t in st["tables"]}
    assert "Pub 15-T (2026)" in srcs[("fed", 2026)] and "Pub 15-T (2027)" in srcs[("fed", 2027)] and "89-700" in srcs[("ms", 2026)]
    assert ("ms", 2027) not in srcs and st["ss_wage_base"]["2027"] == 192300


def test_payroll_ui_spanish_version_and_security_item():
    import re
    from pathlib import Path
    fe = Path(__file__).resolve().parent.parent / "frontend"
    html = (fe / "index.html").read_text()
    assert 'data-acct-sub="payroll" data-perm="payroll.view"' in html and 'data-acct-pane="payroll"' in html
    assert html.index("/payables.js") < html.index("/payroll.js") < html.index("/security.js")
    src = (fe / "i18n_dict.js").read_text(encoding="utf-8")
    ph = {k.lower() for k in re.findall(r'^"((?:[^"\\]|\\.)*)":', src, re.M)}
    want = set(re.findall(r'L\("((?:[^"\\]|\\.)*)"\)', (fe / "payroll.js").read_text())) - {"FUTA", "MS SUTA", "Total", "No", "OT"}
    missing = sorted(w for w in want if w.lower() not in ph)
    assert not missing, missing
    sw = (fe / "sw.js").read_text()
    assert 'const VERSION = "co-shell-v8.60.0"' in sw and '"/payroll.js"' in sw
    from backend import __version__
    from backend.auth import ROLE_PERMISSIONS as R
    from backend.services import security
    assert __version__ == "8.60.0"
    assert "payroll.setup" in R["owner"] and "payroll.setup" in R["bookkeeper"] and "payroll.setup" not in R["pm"]
    assert ("Payroll", "payroll.setup") in {(a, k) for a, k, _l, _r in security.ITEMS}
