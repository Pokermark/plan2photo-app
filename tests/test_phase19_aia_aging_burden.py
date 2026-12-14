"""Phase 19 (v8.4.0): AIA G702 / G703 pay apps, AP / AR aging, 30-60-90 cash-flow forecast and payroll labor burden -
burden CRUD + loaded labor in the Job Cost Ledger / WIP (unchanged at 0%), aging bucket math, cash-flow windows,
SOV seeding from budgets, multi-application carry-forward, G702 line 1-9 math, printable PDF, RBAC, frontend wiring."""
import re
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from fastapi.testclient import TestClient

from backend import models as m
from tests.test_phase15_accounting import _db, _job
from tests.test_qbo_sync import PW, login  # noqa: F401  (pytest fixture)

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
AS_OF = date(2026, 12, 15)


def _emp_id():
    with _db() as s:
        return s.query(m.Employee).filter(m.Employee.company_id == 1).first().id


def _timesheet(job_id, code, cost, status="approved"):
    with _db() as s:
        t = m.TimesheetEntry(company_id=1, job_id=job_id, csi_code=code, employee_id=_emp_id(), work_date=date(2026, 12, 1),
                             regular_hours=Decimal("10"), overtime_hours=Decimal("0"), hourly_rate_snapshot=Decimal(str(cost / 10)),
                             labor_cost=Decimal(str(cost)), status=status)
        s.add(t)
        s.commit()
        return t.id


def _receipt(job_id, amount, rdate, method="vendor_account", status="approved", vendor="Gulf Supply"):
    with _db() as s:
        r = m.Receipt(company_id=1, job_id=job_id, csi_code="06", vendor=vendor, receipt_date=rdate,
                      amount=Decimal(str(amount)), payment_method=method, status=status, description="lumber")
        s.add(r)
        s.commit()
        return r.id


def _budget(client, jid, code, amt):
    r = client.post(f"/v1/jobs/{jid}/budget-lines", json={"csi_code": code, "description": "budget", "budget_amount": amt})
    assert r.status_code == 201, r.text


def _mine(rows, jid):
    return [r for r in rows if r["job_id"] == jid]


# ----------------------------------------------------------------------------- labor burden
def test_labor_burden_crud_defaults_and_validation(client):
    b = client.get("/v1/accounting/labor-burden").json()
    assert b["total_burden_pct"] == 0.0 and all(b[k] == 0.0 for k in ("fica_pct", "futa_suta_pct", "workers_comp_pct",
                                                                        "gl_insurance_pct", "benefits_pct"))
    p = client.patch("/v1/accounting/labor-burden", json={"fica_pct": 7.65, "futa_suta_pct": 3.2, "workers_comp_pct": 8.5,
                                                          "gl_insurance_pct": 2.15, "benefits_pct": 3.5})
    assert p.status_code == 200, p.text
    assert p.json()["total_burden_pct"] == 25.0 and p.json()["multiplier"] == 1.25
    assert client.patch("/v1/accounting/labor-burden", json={"benefits_pct": 0}).json()["total_burden_pct"] == 21.5
    assert client.get("/v1/accounting/labor-burden").json()["fica_pct"] == 7.65
    for bad in ({"fica_pct": -1}, {"workers_comp_pct": 101}, {"bogus": 1}):
        assert client.patch("/v1/accounting/labor-burden", json=bad).status_code == 422, bad


def test_burden_zero_is_unchanged_and_positive_loads_ledger_and_wip(client):
    jid = _job(client, job_number="LB-1", contract="100000.00")
    _budget(client, jid, "06", "40000")
    _timesheet(jid, "06", 1000.00)
    _timesheet(jid, "06", 500.00, status="pending")
    led0 = client.get(f"/v1/jobs/{jid}/accounting/ledger").json()
    wip0 = client.get(f"/v1/jobs/{jid}/accounting/wip").json()
    assert led0["summary"]["actual"] == 1000.0 and led0["summary"]["pending"] == 500.0
    assert "labor_burden_pct" not in led0["summary"] and "labor_burden_pct" not in wip0
    # an explicit 0% row changes nothing either
    client.get("/v1/accounting/labor-burden")
    assert client.get(f"/v1/jobs/{jid}/accounting/ledger").json() == led0
    client.patch("/v1/accounting/labor-burden", json={"fica_pct": 7.65, "workers_comp_pct": 12.35})     # 20%
    led = client.get(f"/v1/jobs/{jid}/accounting/ledger").json()
    s = led["summary"]
    assert s["labor_burden_pct"] == 20.0 and s["base_labor_cost"] == 1000.0 and s["labor_burden_amount"] == 200.0
    assert s["loaded_labor_cost"] == 1200.0 and s["actual"] == 1200.0 and s["pending"] == 600.0
    assert s["cost_types"]["labor"]["actual"] == 1200.0
    div = next(d for d in led["divisions"] if d["csi_code"] == "06")
    assert div["actual"] == 1200.0 and div["cost_types"]["labor"] == 1200.0
    item = next(i for i in div["items"] if i["source"] == "labor" and i["status"] == "approved")
    assert item["amount"] == 1200.0 and item["base_labor_cost"] == 1000.0 and item["labor_burden_amount"] == 200.0
    wip = client.get(f"/v1/jobs/{jid}/accounting/wip").json()
    assert wip["actual_cost"] == 1200.0 and wip["labor_burden_amount"] == 200.0 and wip["labor_burden_pct"] == 20.0
    assert wip["estimated_gross_profit"] == 100000.0 - wip["projected_final_cost"]
    assert wip["percent_complete"] == 3.0                         # 1,200 / 40,000
    client.patch("/v1/accounting/labor-burden", json={"fica_pct": 0, "workers_comp_pct": 0})
    assert client.get(f"/v1/jobs/{jid}/accounting/ledger").json() == led0


# ----------------------------------------------------------------------------- AP / AR aging + cash flow
def test_bucket_boundaries():
    from backend.services.aia_aging import bucket_for
    assert [bucket_for(x) for x in (-5, 0, 1, 30, 31, 60, 61, 90, 91, 400)] == \
        ["current", "current", "d1_30", "d1_30", "d31_60", "d31_60", "d61_90", "d61_90", "d90_plus", "d90_plus"]


def test_ap_aging_buckets_retainage_and_mark_paid(client):
    jid = _job(client, job_number="AP-1")
    base = client.get("/v1/accounting/aging/ap", params={"as_of": AS_OF.isoformat()}).json()
    # receipt date + 30 = due; as_of 2026-12-15
    r_cur = _receipt(jid, 100, date(2026, 12, 1))                        # due 12-31 -> current
    _receipt(jid, 200, date(2026, 11, 1))                                # due 12-01 -> 14 days -> 1-30
    _receipt(jid, 300, date(2026, 10, 1))                                # due 10-31 -> 45 -> 31-60
    _receipt(jid, 400, date(2026, 9, 1))                                 # due 10-01 -> 75 -> 61-90
    _receipt(jid, 500, date(2026, 6, 1), method="personal_reimbursable")  # 90+
    _receipt(jid, 999, date(2026, 6, 1), method="company_card")          # paid at purchase -> not AP
    _receipt(jid, 888, date(2026, 6, 1), status="pending")               # not approved -> not AP
    s = client.post("/v1/subcontracts", json={"job_id": jid, "csi_code": "26", "subcontractor_name": "Bayou Electric",
                                              "contract_amount": "50000.00", "retainage_pct": "10"}).json()
    d = client.post(f"/v1/subcontracts/{s['id']}/draws", json={"gross_amount": "10000.00", "invoice_date": "2026-12-10"})
    assert d.status_code == 201, d.text
    assert client.post(f"/v1/draws/{d.json()['id']}/status", json={"status": "approved"}).status_code == 200
    ap = client.get("/v1/accounting/aging/ap", params={"as_of": AS_OF.isoformat()}).json()
    rows = _mine(ap["items"], jid)
    assert len(rows) == 6
    got = {r["amount"]: r["bucket"] for r in rows}
    assert got == {100.0: "current", 200.0: "d1_30", 300.0: "d31_60", 400.0: "d61_90", 500.0: "d90_plus", 9000.0: "current"}
    assert next(r for r in rows if r["amount"] == 500.0)["kind"] == "reimbursement"
    sub = next(r for r in rows if r["kind"] == "sub_draw")
    assert sub["gross_amount"] == 10000.0 and sub["retainage_held"] == 1000.0 and sub["party"] == "Bayou Electric"
    t, b0 = ap["totals"], base["totals"]
    assert round(t["current"] - b0["current"], 2) == 9100.0 and round(t["d1_30"] - b0["d1_30"], 2) == 200.0
    assert round(t["d31_60"] - b0["d31_60"], 2) == 300.0 and round(t["d61_90"] - b0["d61_90"], 2) == 400.0
    assert round(t["d90_plus"] - b0["d90_plus"], 2) == 500.0
    assert round(t["retainage"] - b0["retainage"], 2) == 1000.0
    assert t["total"] == round(sum(t[k] for k in ("current", "d1_30", "d31_60", "d61_90", "d90_plus")), 2)
    v = next(x for x in ap["vendors"] if x["vendor"] == "Bayou Electric")
    assert v["current"] == 9000.0 and v["retainage"] == 1000.0 and v["total_with_retainage"] == 10000.0
    # mark paid drops it out; null puts it back
    assert client.patch(f"/v1/accounting/payables/receipts/{r_cur}", json={"paid_date": "2026-12-12"}).json()["paid_date"] == "2026-12-12"
    rows = _mine(client.get("/v1/accounting/aging/ap", params={"as_of": AS_OF.isoformat()}).json()["items"], jid)
    assert 100.0 not in [r["amount"] for r in rows]
    client.patch(f"/v1/accounting/payables/receipts/{r_cur}", json={"paid_date": None})
    rows = _mine(client.get("/v1/accounting/aging/ap", params={"as_of": AS_OF.isoformat()}).json()["items"], jid)
    assert 100.0 in [r["amount"] for r in rows]
    # paid draw leaves AP but its retainage stays payable
    assert client.post(f"/v1/draws/{d.json()['id']}/status", json={"status": "paid"}).status_code == 200
    ap2 = client.get("/v1/accounting/aging/ap", params={"as_of": AS_OF.isoformat()}).json()
    assert not [r for r in _mine(ap2["items"], jid) if r["kind"] == "sub_draw"]
    assert round(ap2["totals"]["retainage"] - b0["retainage"], 2) == 1000.0
    assert client.get("/v1/accounting/aging/ap?as_of=12/15/2026").status_code == 422


def test_ar_aging_buckets_and_cashflow(client):
    jid = _job(client, job_number="AR-1", contract="300000.00")
    base_ar = client.get("/v1/accounting/aging/ar", params={"as_of": AS_OF.isoformat()}).json()
    base_cf = client.get("/v1/accounting/cashflow", params={"as_of": AS_OF.isoformat()}).json()

    def inv(gross, due, status="sent"):
        r = client.post(f"/v1/jobs/{jid}/invoices", json={"gross_amount": gross, "due_date": due, "retainage_pct": "10"})
        assert r.status_code == 201, r.text
        if status != "draft":
            assert client.patch(f"/v1/invoices/{r.json()['id']}", json={"status": status}).status_code == 200
        return r.json()
    inv("10000", "2027-01-10")            # net 9,000 current, due in 26 days -> next_30
    inv("20000", "2026-12-01")            # 14 days past -> 1-30, past due -> next_30
    inv("30000", "2026-10-01")            # 75 -> 61-90
    inv("40000", "2026-08-01")            # 136 -> 90+
    inv("5000", "2027-02-01")             # current, 48 days out -> 31-60
    inv("7000", "2027-03-01")             # 76 days out -> 61-90 window
    inv("50000", "2026-12-01", status="draft")      # draft: not receivable
    inv("60000", "2026-12-01", status="paid")       # paid: not open, retainage still receivable
    ar = client.get("/v1/accounting/aging/ar", params={"as_of": AS_OF.isoformat()}).json()
    rows = _mine(ar["items"], jid)
    got = sorted((r["amount"], r["bucket"]) for r in rows)
    assert got == [(4500.0, "current"), (6300.0, "current"), (9000.0, "current"), (18000.0, "d1_30"),
                   (27000.0, "d61_90"), (36000.0, "d90_plus")]
    j = next(x for x in ar["jobs"] if x["job_id"] == jid)
    assert j["current"] == 19800.0 and j["d1_30"] == 18000.0 and j["d61_90"] == 27000.0 and j["d90_plus"] == 36000.0
    assert j["total"] == 100800.0 and j["retainage"] == 17200.0                # 10% of 112k + 60k paid
    t, b0 = ar["totals"], base_ar["totals"]
    assert round(t["total"] - b0["total"], 2) == 100800.0 and round(t["past_due"] - b0["past_due"], 2) == 81000.0
    cf = client.get("/v1/accounting/cashflow", params={"as_of": AS_OF.isoformat()}).json()
    w, w0 = cf["windows"], base_cf["windows"]
    assert round(w["next_30"]["inflow"] - w0["next_30"]["inflow"], 2) == 9000 + 18000 + 27000 + 36000
    assert round(w["days_31_60"]["inflow"] - w0["days_31_60"]["inflow"], 2) == 4500.0
    assert round(w["days_61_90"]["inflow"] - w0["days_61_90"]["inflow"], 2) == 6300.0
    for k in ("next_30", "days_31_60", "days_61_90", "total_90"):
        assert w[k]["net"] == round(w[k]["inflow"] - w[k]["outflow"], 2), k
    assert w["total_90"]["inflow"] == round(w["next_30"]["inflow"] + w["days_31_60"]["inflow"] + w["days_61_90"]["inflow"], 2)
    # outflows land in their windows too
    _receipt(jid, 1234, date(2026, 12, 10))                     # due 2027-01-09 -> next_30
    _receipt(jid, 4321, date(2027, 1, 5))                       # due 2027-02-04 -> 51 days -> 31-60
    cf2 = client.get("/v1/accounting/cashflow", params={"as_of": AS_OF.isoformat()}).json()["windows"]
    assert round(cf2["next_30"]["outflow"] - w["next_30"]["outflow"], 2) == 1234.0
    assert round(cf2["days_31_60"]["outflow"] - w["days_31_60"]["outflow"], 2) == 4321.0
    k = client.get("/v1/accounting/aging/kpis", params={"as_of": AS_OF.isoformat()}).json()
    assert k["open_ar"] == t["total"] and k["net_90_day_cash_flow"] == cf2["total_90"]["net"] and k["labor_burden_pct"] == 0.0


# ----------------------------------------------------------------------------- AIA G702 / G703
def test_aia_seed_from_budget_carry_forward_and_g702_math(client):
    jid = _job(client, job_number="AIA-1", contract="100000.00", name="Gulfport Retail Shell")   # commercial: MS tax
    for code, amt in (("03", "30000"), ("06", "50000"), ("26", "20000")):
        _budget(client, jid, code, amt)
    r = client.post(f"/v1/jobs/{jid}/aia-pay-apps", json={"seed_from_budget": True, "period_to": "2026-11-30",
                                                          "architect_name": "Coastal Design Group", "contract_date": "2026-09-01"})
    assert r.status_code == 201, r.text
    a1 = r.json()
    assert a1["application_number"] == 1 and a1["status"] == "draft" and a1["owner_name"] == "WIP Owner LLC"
    assert a1["original_contract_sum"] == 103626.94                 # 100,000 x 1.0362694
    assert a1["contract_sum_to_date"] == 103626.94 and a1["g702"]["sov_matches_contract"] is True
    lines = a1["lines"]
    assert [ln["csi_division"] for ln in lines] == ["03", "06", "26", "01"]
    assert [ln["scheduled_value"] for ln in lines] == [30000.0, 50000.0, 20000.0, 3626.94]
    assert "contractor's tax" in lines[3]["description"].lower()
    # bill app #1: 03 by $, 06 by %, stored materials on 26
    p = client.patch(f"/v1/aia-pay-apps/{a1['id']}", json={"lines": [
        {"id": lines[0]["id"], "work_this_period": 15000}, {"id": lines[1]["id"], "this_period_pct": 20},
        {"id": lines[2]["id"], "materials_stored": 4000}]})
    assert p.status_code == 200, p.text
    g = p.json()["g702"]
    assert p.json()["lines"][1]["work_this_period"] == 10000.0
    assert g["total_completed_stored"] == 29000.0
    assert g["retainage_completed_work"] == 2500.0 and g["retainage_stored_materials"] == 400.0 and g["total_retainage"] == 2900.0
    assert g["total_earned_less_retainage"] == 26100.0 and g["less_previous_certificates"] == 0.0
    assert g["current_payment_due"] == 26100.0
    assert g["balance_to_finish_including_retainage"] == round(103626.94 - 26100.0, 2)
    ln26 = p.json()["lines"][2]
    assert ln26["total_completed_stored"] == 4000.0 and ln26["percent_complete"] == 20.0 and ln26["balance_to_finish"] == 16000.0
    assert client.patch(f"/v1/aia-pay-apps/{a1['id']}", json={"status": "submitted"}).json()["status"] == "submitted"
    # AR picks up the submitted app at current payment due
    ar = client.get("/v1/accounting/aging/ar", params={"as_of": "2026-12-15"}).json()
    row = next(x for x in ar["items"] if x["kind"] == "aia_pay_app" and x["job_id"] == jid)
    assert row["amount"] == 26100.0 and row["bucket"] == "current" and row["due_date"] == "2026-12-30"
    assert next(x for x in ar["jobs"] if x["job_id"] == jid)["retainage"] == 2900.0
    # app #2 carries forward column D = prior G and line 7 = prior line 6
    r2 = client.post(f"/v1/jobs/{jid}/aia-pay-apps", json={"seed_from_budget": True, "period_to": "2026-12-31"})
    assert r2.status_code == 201, r2.text
    a2 = r2.json()
    assert a2["application_number"] == 2 and a2["architect_name"] == "Coastal Design Group"
    assert [ln["work_previous"] for ln in a2["lines"]] == [15000.0, 10000.0, 4000.0, 0.0]
    assert [ln["scheduled_value"] for ln in a2["lines"]] == [30000.0, 50000.0, 20000.0, 3626.94]
    assert a2["less_previous_certificates"] == 26100.0 and a2["g702"]["less_previous_auto"] is True
    p2 = client.patch(f"/v1/aia-pay-apps/{a2['id']}", json={"lines": [{"id": a2["lines"][0]["id"], "work_this_period": 15000},
                                                                      {"id": a2["lines"][3]["id"], "work_this_period": 1000}]}).json()
    g2 = p2["g702"]
    assert g2["total_completed_stored"] == 45000.0 and g2["total_retainage"] == 4500.0       # stored now counted as work
    assert g2["total_earned_less_retainage"] == 40500.0 and g2["current_payment_due"] == 14400.0
    assert p2["lines"][0]["percent_complete"] == 100.0 and p2["lines"][0]["balance_to_finish"] == 0.0
    # editable line 7 override, then back to auto
    o = client.patch(f"/v1/aia-pay-apps/{a2['id']}", json={"less_previous_certificates": 20000}).json()
    assert o["current_payment_due"] == 20500.0 and o["g702"]["less_previous_auto"] is False
    o = client.patch(f"/v1/aia-pay-apps/{a2['id']}", json={"less_previous_certificates": None}).json()
    assert o["current_payment_due"] == 14400.0
    # list / get / ordering / line add + delete / per-line retainage
    lst = client.get(f"/v1/jobs/{jid}/aia-pay-apps").json()
    assert [x["application_number"] for x in lst] == [1, 2] and lst[1]["current_payment_due"] == 14400.0
    got = client.get(f"/v1/aia-pay-apps/{a2['id']}").json()
    assert got["g702"]["contract_sum_to_date"] == 103626.94 and len(got["lines"]) == 4 and "change_orders" in got
    add = client.patch(f"/v1/aia-pay-apps/{a2['id']}", json={"lines": [{"csi_division": "09", "description": "Paint allowance",
                                                                        "scheduled_value": 2000, "work_this_period": 1000,
                                                                        "retainage_pct": 5}]}).json()
    new = next(ln for ln in add["lines"] if ln["csi_division"] == "09")
    assert new["retainage"] == 50.0 and add["g702"]["sov_matches_contract"] is False
    rm = client.patch(f"/v1/aia-pay-apps/{a2['id']}", json={"lines": [{"id": new["id"], "delete": True}]}).json()
    assert len(rm["lines"]) == 4 and rm["current_payment_due"] == 14400.0
    # validation + delete rules (only the latest app)
    assert client.patch(f"/v1/aia-pay-apps/{a2['id']}", json={"status": "bogus"}).status_code == 422
    assert client.patch(f"/v1/aia-pay-apps/{a2['id']}", json={"lines": [{"id": 999999, "work_this_period": 1}]}).status_code == 422
    assert client.post(f"/v1/jobs/{jid}/aia-pay-apps", json={"period_to": "12/31/2026"}).status_code == 422
    assert client.delete(f"/v1/aia-pay-apps/{a1['id']}").status_code == 409
    assert client.get("/v1/aia-pay-apps/999999").status_code == 404
    assert client.get("/v1/jobs/999999/aia-pay-apps").status_code == 404
    # PDF
    pdf = client.get(f"/v1/aia-pay-apps/{a2['id']}/pdf")
    assert pdf.status_code == 200 and pdf.headers["content-type"] == "application/pdf" and pdf.content[:5] == b"%PDF-"
    assert "Calhoun-Co-AIA-Pay-App-AIA-1-2.pdf" in pdf.headers["content-disposition"]
    assert pdf.content.count(b"/Type /Page") - pdf.content.count(b"/Type /Pages") >= 2
    assert client.delete(f"/v1/aia-pay-apps/{a2['id']}").json()["deleted"] is True
    assert client.delete(f"/v1/aia-pay-apps/{a1['id']}").json()["deleted"] is True
    assert client.get(f"/v1/jobs/{jid}/aia-pay-apps").json() == []


def test_aia_residential_and_no_budget_seed(client):
    jid = _job(client, job_number="AIA-R", project_type="residential", contract="250000.00")
    a = client.post(f"/v1/jobs/{jid}/aia-pay-apps", json={"seed_from_budget": True}).json()
    assert a["original_contract_sum"] == 250000.0 and len(a["lines"]) == 1 and a["lines"][0]["scheduled_value"] == 250000.0
    assert a["period_to"] == date.today().isoformat()
    m2 = client.post(f"/v1/jobs/{jid}/aia-pay-apps", json={"lines": [{"csi_division": "Division 3", "description": "Slab",
                                                                      "scheduled_value": 1000}]}).json()
    assert m2["application_number"] == 2 and m2["lines"][0]["csi_division"] == "03"
    assert client.post(f"/v1/jobs/{jid}/aia-pay-apps", json={"lines": [{"csi_division": "zz", "scheduled_value": 1}]}).status_code == 422


def test_pay_app_pdf_carries_letterhead():
    from backend.services import aia_aging
    src = Path(aia_aging.__file__).read_text()
    assert "LETTERHEAD_CONTACT" in src and "NAVY" in src and "IVORY" in src and "TAUPE" in src
    assert "G702" in src and "G703" in src and "CURRENT PAYMENT DUE" in src


# ----------------------------------------------------------------------------- RBAC
def test_phase19_rbac(login, seeded):
    for role in ("owner", "pm", "bookkeeper"):
        c = login(role)
        assert c.get("/v1/accounting/labor-burden").status_code == 200, role
        assert c.patch("/v1/accounting/labor-burden", json={"fica_pct": 7.65}).status_code == 200, role
        for path in ("/v1/accounting/aging/ap", "/v1/accounting/aging/ar", "/v1/accounting/cashflow", "/v1/accounting/aging/kpis",
                     "/v1/jobs/1/aia-pay-apps"):
            assert c.get(path).status_code == 200, (role, path)
        r = c.post("/v1/jobs/1/aia-pay-apps", json={"seed_from_budget": True})
        assert r.status_code == 201, (role, r.text)
        pid = r.json()["id"]
        assert c.get(f"/v1/aia-pay-apps/{pid}").status_code == 200
        assert c.patch(f"/v1/aia-pay-apps/{pid}", json={"notes": role}).status_code == 200
        assert c.get(f"/v1/aia-pay-apps/{pid}/pdf").status_code == 200
    owner = login("owner")
    pid = owner.get("/v1/jobs/1/aia-pay-apps").json()[-1]["id"]
    denied = [("get", "/v1/accounting/labor-burden"), ("patch", "/v1/accounting/labor-burden"), ("get", "/v1/accounting/aging/ap"),
              ("get", "/v1/accounting/aging/ar"), ("get", "/v1/accounting/cashflow"), ("get", "/v1/accounting/aging/kpis"),
              ("get", "/v1/jobs/1/aia-pay-apps"), ("post", "/v1/jobs/1/aia-pay-apps"), ("get", f"/v1/aia-pay-apps/{pid}"),
              ("patch", f"/v1/aia-pay-apps/{pid}"), ("delete", f"/v1/aia-pay-apps/{pid}"), ("get", f"/v1/aia-pay-apps/{pid}/pdf"),
              ("patch", "/v1/accounting/payables/receipts/1")]
    for role in ("superintendent", "field"):
        c = login(role)
        for meth, path in denied:
            kw = {"json": {}} if meth in ("post", "patch") else {}
            assert getattr(c, meth)(path, **kw).status_code == 403, (role, meth, path)
    from backend import auth
    with _db() as s:
        auth.create_user(s, 1, username="sub@aia.test", password="Sub-Aia-2026!", role="subcontractor", display_name="Acme", actor="test")
        s.commit()
    from backend.api.main import app
    with TestClient(app) as c:
        assert c.post("/v1/auth/login", json={"username": "sub@aia.test", "password": "Sub-Aia-2026!"}).status_code == 200
        for meth, path in denied:
            kw = {"json": {}} if meth in ("post", "patch") else {}
            assert getattr(c, meth)(path, **kw).status_code == 403, ("subcontractor", meth, path)
    with TestClient(app) as anon:
        assert anon.get("/v1/accounting/aging/ar").status_code == 401
        assert anon.get(f"/v1/aia-pay-apps/{pid}/pdf").status_code == 401


# ----------------------------------------------------------------------------- frontend, styles, version
def test_frontend_aging_aia_ui_wired():
    html = (FRONTEND / "index.html").read_text()
    js = (FRONTEND / "aging_aia.js").read_text()
    assert '<script src="/aging_aia.js"></script>' in html and html.index("/accounting.js") < html.index("/aging_aia.js")
    assert 'data-acct-sub="aia"' in html and 'data-acct-pane="aia"' in html
    for frag in ("AIA Pay Apps &amp; Aging", "+ New Pay App (Auto-Fill SOV from Budget)", "Download G702/G703 PDF",
                 "30 / 60 / 90-Day Cash-Flow Forecast", "AR Aging", "AP Aging", "Payroll Labor Burden Settings",
                 "FICA %", "FUTA/SUTA %", "Workers' Comp %", "GL Insurance %", "Benefits %"):
        assert frag in html, frag
    for frag in ("/v1/accounting/aging/ap", "/v1/accounting/aging/ar", "/v1/accounting/cashflow", "/v1/accounting/labor-burden",
                 "/aia-pay-apps", "Current Payment Due", "this_period_pct", "materials_stored"):
        assert frag in js, frag
    assert re.search(r"^\(function\s*\(\)\s*\{", js, re.M) and js.rstrip().endswith("})();")
    sw = (FRONTEND / "sw.js").read_text()
    assert 'const VERSION = "co-shell-v8.12.0"' in sw and '"/aging_aia.js"' in sw


def test_phase19_styles_use_theme_variables():
    css = (FRONTEND / "styles.css").read_text()
    block = css[css.index("/* Phase 19 (v8.4.0)"):]
    assert ".aia-" in block and not re.search(r"#[0-9a-fA-F]{3,8}\b", block)


def test_version_840(client):
    from backend import __version__
    assert __version__ == "8.12.0" and client.get("/health").json()["version"] == "8.12.0"
    assert 'version = "8.12.0"' in (ROOT / "pyproject.toml").read_text()
