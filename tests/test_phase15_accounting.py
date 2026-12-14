"""Phase 15 (v8.0.0): deep job costing + construction accounting ledger.

Sub-codes, commitments (POs / subcontracts) + retainage, customer progress billing, WIP math (earned revenue, over /
under billing, margin, MS contractor's tax), the unified drill-down ledger across every cost source, CSV exports,
QuickBooks Online customer-invoice push (auto-sync, Sync Now idempotency, paid pull, fail-open), RBAC, safe startup
migration and the Accounting tab wiring."""
import csv
import io
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend import models as m
from tests.test_qbo_sync import FakeQbo, MAPS, PW, connect, login, qbo  # noqa: F401  (pytest fixtures)

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"


def _db():
    from backend.database import SessionLocal
    return SessionLocal()


def _job(client, **kw):
    body = {"job_number": kw.pop("job_number", "WIP-1"), "name": kw.pop("name", "WIP Test Retail"),
            "project_type": kw.pop("project_type", "commercial"), "pre_tax_contract_amount": kw.pop("contract", "200000.00"),
            "status": "active", "client_name": "WIP Owner LLC"}
    r = client.post("/v1/jobs", json=body)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _receipt(job_id, code, amount, status="approved", **kw):
    with _db() as s:
        r = m.Receipt(company_id=1, job_id=job_id, csi_code=code, vendor=kw.pop("vendor", "Gulf Supply"),
                      receipt_date=date(2026, 12, 1), amount=Decimal(str(amount)), payment_method="company_card",
                      status=status, description=kw.pop("description", "materials"), **kw)
        s.add(r)
        s.commit()
        return r.id


# ----------------------------------------------------------------------------- permissions
def test_accounting_permission_matrix():
    from backend import auth
    assert "accounting.manage" in auth.PERMISSIONS
    for role in ("owner", "pm", "bookkeeper"):
        assert "accounting.manage" in auth.ROLE_PERMISSIONS[role], role
    for role in ("superintendent", "field", "subcontractor"):
        assert "accounting.manage" not in auth.ROLE_PERMISSIONS[role], role


def test_accounting_rbac_blocks_field_super_and_subs(login, seeded):
    endpoints = [("get", "/v1/jobs/1/subcodes"), ("post", "/v1/jobs/1/subcodes"), ("patch", "/v1/subcodes/1"),
                 ("delete", "/v1/subcodes/1"), ("get", "/v1/jobs/1/commitments"), ("post", "/v1/jobs/1/commitments"),
                 ("patch", "/v1/commitments/1"), ("delete", "/v1/commitments/1"), ("get", "/v1/jobs/1/invoices"),
                 ("post", "/v1/jobs/1/invoices"), ("patch", "/v1/invoices/1"), ("delete", "/v1/invoices/1"),
                 ("get", "/v1/jobs/1/accounting/ledger"), ("get", "/v1/jobs/1/accounting/ledger.csv"),
                 ("get", "/v1/jobs/1/accounting/wip"), ("get", "/v1/accounting/wip"), ("get", "/v1/accounting/wip.csv")]
    for role in ("superintendent", "field"):
        c = login(role)
        for meth, path in endpoints:
            kw = {"json": {}} if meth in ("post", "patch") else {}
            assert getattr(c, meth)(path, **kw).status_code == 403, (role, meth, path)
    for role in ("owner", "pm", "bookkeeper"):
        c = login(role)
        for path in ("/v1/jobs/1/subcodes", "/v1/jobs/1/commitments", "/v1/jobs/1/invoices", "/v1/jobs/1/accounting/ledger",
                     "/v1/jobs/1/accounting/wip", "/v1/accounting/wip"):
            assert c.get(path).status_code == 200, (role, path)
        assert c.get("/v1/accounting/wip.csv").status_code == 200
    from backend.api.main import app
    with TestClient(app) as anon:
        assert anon.get("/v1/accounting/wip").status_code == 401
        assert anon.get("/v1/jobs/1/accounting/ledger").status_code == 401


def test_subcontractor_login_blocked(login, seeded):
    from backend import auth
    with _db() as s:
        auth.create_user(s, 1, username="sub@acct.test", password="Sub-Acct-2026!", role="subcontractor",
                         display_name="Acme Concrete", actor="test")
        s.commit()
    from backend.api.main import app
    with TestClient(app) as c:
        assert c.post("/v1/auth/login", json={"username": "sub@acct.test", "password": "Sub-Acct-2026!"}).status_code == 200
        for path in ("/v1/accounting/wip", "/v1/jobs/1/accounting/ledger", "/v1/jobs/1/commitments", "/v1/jobs/1/invoices",
                     "/v1/jobs/1/subcodes", "/v1/accounting/wip.csv"):
            assert c.get(path).status_code == 403, path


# ----------------------------------------------------------------------------- sub-codes
def test_subcodes_crud_validation_and_templates(client):
    r = client.post("/v1/jobs/1/subcodes", json={"csi_division": "03", "code": "03-100", "name": "Footings",
                                                 "cost_type": "material", "budget_amount": "25000"})
    assert r.status_code == 201, r.text
    sc = r.json()
    assert sc["code"] == "03-100" and sc["job_id"] == 1 and sc["budget_amount"] == 25000.0 and sc["csi_label"].startswith("03")
    auto = client.post("/v1/jobs/1/subcodes", json={"csi_division": "3", "name": "Slab on grade", "cost_type": "labor"}).json()
    assert auto["code"] == "03-200" and auto["csi_division"] == "03"
    tmpl = client.post("/v1/jobs/1/subcodes", json={"csi_division": "09", "name": "Paint", "company_template": True}).json()
    assert tmpl["job_id"] is None
    assert client.post("/v1/jobs/1/subcodes", json={"csi_division": "03", "code": "03-100", "name": "Dup"}).status_code == 422
    assert client.post("/v1/jobs/1/subcodes", json={"csi_division": "77", "name": "Bad"}).status_code == 422
    assert client.post("/v1/jobs/1/subcodes", json={"csi_division": "03", "code": "05-100", "name": "Wrong div"}).status_code == 422
    assert client.post("/v1/jobs/1/subcodes", json={"csi_division": "03", "name": "X", "cost_type": "snacks"}).status_code == 422
    rows = client.get("/v1/jobs/1/subcodes").json()
    assert {x["code"] for x in rows} == {"03-100", "03-200", "09-100"}
    assert {x["code"] for x in client.get("/v1/jobs/1/subcodes?include_templates=false").json()} == {"03-100", "03-200"}
    p = client.patch(f"/v1/subcodes/{sc['id']}", json={"budget_amount": "27500.50", "name": "Footings & grade beams"})
    assert p.status_code == 200 and p.json()["budget_amount"] == 27500.5 and p.json()["name"] == "Footings & grade beams"
    # deleting a sub-code never deletes the costs coded to it
    rid = _receipt(1, "03", "1200.00", subcode_id=sc["id"])
    assert client.delete(f"/v1/subcodes/{sc['id']}").json()["deleted"] is True
    with _db() as s:
        assert s.get(m.Receipt, rid).subcode_id is None and s.get(m.CostSubcode, sc["id"]) is None
    assert client.delete(f"/v1/subcodes/{sc['id']}").status_code == 404


# ----------------------------------------------------------------------------- commitments
def test_commitments_math_retainage_and_status(client):
    r = client.post("/v1/jobs/1/commitments", json={"kind": "subcontract", "vendor_name": "Coastal Concrete LLC",
                                                    "csi_division": "03", "description": "Foundations",
                                                    "original_amount": "100000", "approved_co_amount": "5000",
                                                    "billed_to_date": "40000", "paid_to_date": "30000"})
    assert r.status_code == 201, r.text
    c = r.json()
    assert c["number"] == "SUB-101" and c["cost_type"] == "subcontract" and c["retainage_pct"] == 10.0
    assert c["revised_amount"] == 105000.0 and c["remaining_commitment"] == 65000.0 and c["retainage_held"] == 4000.0
    assert c["percent_billed"] == pytest.approx(38.1)
    po = client.post("/v1/jobs/1/commitments", json={"kind": "po", "vendor_name": "Gulf Lumber", "csi_division": "06",
                                                     "original_amount": "12500", "cost_type": "material"}).json()
    assert po["number"] == "PO-101" and po["retainage_pct"] == 0.0 and po["retainage_held"] == 0.0 and po["remaining_commitment"] == 12500.0
    p = client.patch(f"/v1/commitments/{c['id']}", json={"billed_to_date": "60000"}).json()
    assert p["retainage_held"] == 6000.0 and p["remaining_commitment"] == 45000.0
    p = client.patch(f"/v1/commitments/{c['id']}", json={"approved_co_amount": "-2500"}).json()
    assert p["revised_amount"] == 97500.0 and p["remaining_commitment"] == 37500.0
    assert client.patch(f"/v1/commitments/{c['id']}", json={"paid_to_date": "70000"}).status_code == 422
    assert client.patch(f"/v1/commitments/{c['id']}", json={"status": "closed"}).json()["status"] == "closed"
    assert client.post("/v1/jobs/1/commitments", json={"vendor_name": "X", "csi_division": "99", "original_amount": "1"}).status_code == 422
    rows = client.get("/v1/jobs/1/commitments").json()
    assert len(rows) == 2 and len(client.get("/v1/jobs/1/commitments?kind=po").json()) == 1
    assert client.delete(f"/v1/commitments/{po['id']}").json()["deleted"] is True
    assert len(client.get("/v1/jobs/1/commitments").json()) == 1


# ----------------------------------------------------------------------------- progress billing
def test_progress_billing_math_and_draw_numbers(client):
    r = client.post("/v1/jobs/1/invoices", json={"gross_amount": "50000", "period_start": "2026-11-01", "period_end": "2026-11-30"})
    assert r.status_code == 201, r.text
    inv = r.json()
    assert inv["draw_number"] == 1 and inv["retainage_pct"] == 10.0 and inv["retainage_amount"] == 5000.0
    assert inv["net_amount"] == 45000.0 and inv["status"] == "draft" and inv["invoice_number"].endswith("-01")
    assert inv["ms_tax_applies"] is True and inv["ms_contractors_tax_on_gross"] == pytest.approx(1813.47)
    inv2 = client.post("/v1/jobs/1/invoices", json={"gross_amount": "20000", "retainage_pct": "5"}).json()
    assert inv2["draw_number"] == 2 and inv2["retainage_amount"] == 1000.0 and inv2["net_amount"] == 19000.0
    assert client.post("/v1/jobs/1/invoices", json={"gross_amount": "1", "draw_number": 2}).status_code == 422
    assert client.post("/v1/jobs/1/invoices", json={"gross_amount": "0"}).status_code == 422
    p = client.patch(f"/v1/invoices/{inv['id']}", json={"gross_amount": "60000"}).json()
    assert p["retainage_amount"] == 6000.0 and p["net_amount"] == 54000.0
    s = client.patch(f"/v1/invoices/{inv['id']}", json={"status": "sent"}).json()
    assert s["status"] == "sent" and s["issued_date"] == date.today().isoformat()
    pd = client.patch(f"/v1/invoices/{inv['id']}", json={"status": "paid"}).json()
    assert pd["paid_date"] == date.today().isoformat()
    assert len(client.get("/v1/jobs/1/invoices").json()) == 2
    assert client.delete(f"/v1/invoices/{inv2['id']}").json()["deleted"] is True
    res = client.post("/v1/jobs/2/invoices", json={"gross_amount": "10000"}).json()      # residential job: no MS tax
    assert res["ms_tax_applies"] is False and res["ms_contractors_tax_on_gross"] == 0.0


# ----------------------------------------------------------------------------- unified ledger
def test_ledger_drill_down_across_every_source(client):
    sc = client.post("/v1/jobs/1/subcodes", json={"csi_division": "03", "code": "03-100", "name": "Footings",
                                                  "budget_amount": "10000"}).json()
    rid = _receipt(1, "03", "2500.00", subcode_id=sc["id"], vendor="Coastal Ready-Mix", description="footing concrete")
    jt = _receipt(1, "06", "1234.56", vendor="Gulf Lumber (JobTread)", external_ref="jobtread:bill:BILL9:06", jobtread_document_id="BILL9")
    eq = _receipt(1, "31", "800.00", vendor="Sunbelt Rentals", description="mini excavator", cost_type="equipment")
    _receipt(1, "03", "999.00", status="flagged", vendor="Flagged Vendor")
    client.post("/v1/jobs/1/commitments", json={"kind": "po", "vendor_name": "Coastal Ready-Mix", "csi_division": "03",
                                                "subcode_id": sc["id"], "original_amount": "15000"})
    r = client.get("/v1/jobs/1/accounting/ledger")
    assert r.status_code == 200, r.text
    led = r.json()
    items = [i for d in led["divisions"] for i in d["items"]]
    sources = {i["source"] for i in items}
    assert {"receipt", "vendor_bill", "sub_pay_app", "labor", "subcontract", "commitment", "change_order"} <= sources, sources
    assert all("Flagged Vendor" != i["vendor_or_worker"] for i in items)
    # every item has the drill-down fields
    for i in items:
        assert {"source", "date", "vendor_or_worker", "description", "cost_type", "subcode", "status", "amount", "retainage", "ref_id"} <= set(i)
    # actual = approved receipts + approved/paid draws (gross) + approved labor, matches the database exactly
    with _db() as s:
        rc = sum(Decimal(str(x.amount)) for x in s.scalars(select(m.Receipt).where(m.Receipt.job_id == 1, m.Receipt.status == "approved")))
        dr = sum(Decimal(str(x.gross_amount)) for x in s.scalars(select(m.SubcontractorDraw).where(
            m.SubcontractorDraw.job_id == 1, m.SubcontractorDraw.status.in_(("approved", "paid")))))
        lb = sum(Decimal(str(x.labor_cost)) for x in s.scalars(select(m.TimesheetEntry).where(
            m.TimesheetEntry.job_id == 1, m.TimesheetEntry.status == "approved")))
        pend = sum(Decimal(str(x.amount)) for x in s.scalars(select(m.Receipt).where(m.Receipt.job_id == 1, m.Receipt.status == "pending")))
        budget = sum(Decimal(str(x.budget_amount)) for x in s.scalars(select(m.JobBudgetLine).where(m.JobBudgetLine.job_id == 1)))
        subs = sum(Decimal(str(x.contract_amount)) for x in s.scalars(select(m.Subcontract).where(m.Subcontract.job_id == 1)))
    S = led["summary"]
    assert S["actual"] == pytest.approx(float(rc + dr + lb))
    assert S["pending"] >= float(pend)
    assert S["revised_budget"] == pytest.approx(float(budget))
    assert S["committed"] == pytest.approx(float(subs) + 15000.0)
    assert S["remaining_budget"] == pytest.approx(S["revised_budget"] - S["actual"])
    assert S["projected_final_cost"] >= S["revised_budget"] - 0.01
    assert sum(d["actual"] for d in led["divisions"]) == pytest.approx(S["actual"])
    ct = S["cost_types"]
    assert set(ct) == {"material", "labor", "subcontract", "equipment", "other"}
    assert ct["equipment"]["actual"] == 800.0 and ct["labor"]["actual"] == pytest.approx(float(lb))
    assert ct["subcontract"]["actual"] == pytest.approx(float(dr))
    assert sum(v["actual"] for v in ct.values()) == pytest.approx(S["actual"])
    d03 = next(d for d in led["divisions"] if d["csi_code"] == "03")
    foot = next(x for x in d03["subcodes"] if x["code"] == "03-100")
    assert foot["actual"] == 2500.0 and foot["committed"] == 15000.0 and foot["remaining"] == 7500.0
    assert any(i["ref_id"] == rid and i["subcode"] == "03-100 Footings" for i in d03["items"])
    for d in led["divisions"]:
        assert d["remaining"] == pytest.approx(d["revised_budget"] - d["actual"])
        assert d["projected_final_cost"] == pytest.approx(max(d["revised_budget"], d["actual"] + d["open_commitments"]))
    vb = next(i for i in items if i["ref_id"] == jt and i["source"] == "vendor_bill")
    assert vb["status"] == "approved" and vb["amount"] == 1234.56
    assert any(i["ref_id"] == eq and i["cost_type"] == "equipment" for i in items)

    # filters
    lab = client.get("/v1/jobs/1/accounting/ledger", params={"cost_type": "labor"}).json()
    li = [i for d in lab["divisions"] for i in d["items"]]
    assert li and all(i["cost_type"] == "labor" for i in li)
    assert lab["summary"]["actual"] == S["actual"]                            # summary always = whole job
    vbs = client.get("/v1/jobs/1/accounting/ledger", params={"source": "vendor_bill"}).json()
    assert [i["ref_id"] for d in vbs["divisions"] for i in d["items"]] == [jt]
    q = client.get("/v1/jobs/1/accounting/ledger", params={"q": "excavator"}).json()
    assert [i["ref_id"] for d in q["divisions"] for i in d["items"]] == [eq] and q["filtered"]["amount"] == 800.0
    dv = client.get("/v1/jobs/1/accounting/ledger", params={"csi_division": "3"}).json()
    assert {d["csi_code"] for d in dv["divisions"]} == {"03"}
    assert client.get("/v1/jobs/1/accounting/ledger", params={"source": "bogus"}).status_code == 422
    assert client.get("/v1/jobs/999/accounting/ledger").status_code == 404


def test_ledger_csv_export(client):
    r = client.get("/v1/jobs/1/accounting/ledger.csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"] and "ledger-" in r.headers["content-disposition"]
    rows = list(csv.reader(io.StringIO(r.text)))
    assert rows[0][:4] == ["Job", "CSI Division", "Division Title", "Source"]
    led = client.get("/v1/jobs/1/accounting/ledger").json()
    n = sum(len(d["items"]) for d in led["divisions"])
    data = [x for x in rows[1:] if x and x[0] not in ("TOTALS", "")]
    assert len(data) == n
    lab = list(csv.reader(io.StringIO(client.get("/v1/jobs/1/accounting/ledger.csv", params={"cost_type": "labor"}).text)))
    assert all(x[7] == "labor" for x in lab[1:] if x and x[0] not in ("TOTALS", ""))


# ----------------------------------------------------------------------------- WIP
def test_wip_math_over_under_billing_margin_and_ms_tax(client):
    jid = _job(client)
    for code, amt in (("03", "100000"), ("09", "50000")):
        assert client.post(f"/v1/jobs/{jid}/budget-lines", json={"csi_code": code, "description": "budget", "budget_amount": amt}).status_code == 201
    _receipt(jid, "03", "30000.00")
    _receipt(jid, "03", "5000.00", status="pending")                      # pending: never in WIP actual
    _receipt(jid, "09", "60000.00")                                       # 09 over budget
    client.post(f"/v1/jobs/{jid}/commitments", json={"kind": "subcontract", "vendor_name": "Sub A", "csi_division": "03",
                                                     "original_amount": "60000", "billed_to_date": "20000"})
    d1 = client.post(f"/v1/jobs/{jid}/invoices", json={"gross_amount": "80000", "status": "paid"}).json()
    client.post(f"/v1/jobs/{jid}/invoices", json={"gross_amount": "40000", "status": "sent"})
    client.post(f"/v1/jobs/{jid}/invoices", json={"gross_amount": "10000"})          # draft: not billed
    assert d1["net_amount"] == 72000.0
    w = client.get(f"/v1/jobs/{jid}/accounting/wip").json()
    # 03: actual 30k + open commitment 40k = 70k < 100k budget -> 100k ; 09: 60k actual > 50k budget -> 60k
    assert w["revised_contract"] == 200000.0 and w["revised_budget"] == 150000.0 and w["committed"] == 60000.0
    assert w["actual_cost"] == 90000.0 and w["pending_cost"] == 5000.0
    assert w["projected_final_cost"] == 160000.0 and w["cost_to_complete"] == 70000.0
    assert w["estimated_gross_profit"] == 40000.0 and w["gross_margin_pct"] == 20.0
    assert w["percent_complete"] == 56.2 or w["percent_complete"] == 56.3
    assert w["earned_revenue"] == 112500.0                                # 200k x 90k / 160k
    assert w["billed_to_date"] == 120000.0 and w["retainage_receivable"] == 12000.0 and w["collected_to_date"] == 72000.0
    assert w["over_under_billed"] == 7500.0 and w["billing_position"] == "over_billed"
    assert w["ms_tax_applies"] is True and w["ms_contractors_tax"] == 7253.88 and w["revised_contract_with_tax"] == 207253.88
    assert "1.0362694" in w["ms_tax_note"]
    # under-billed once more cost lands
    _receipt(jid, "09", "20000.00")
    w2 = client.get(f"/v1/jobs/{jid}/accounting/wip").json()
    assert w2["actual_cost"] == 110000.0 and w2["projected_final_cost"] == 180000.0
    assert w2["earned_revenue"] == pytest.approx(122222.22, abs=0.01) and w2["billing_position"] == "under_billed"
    assert w2["over_under_billed"] == pytest.approx(120000 - 122222.22, abs=0.01)

    co = client.get("/v1/accounting/wip").json()
    ids = {r["job_id"] for r in co["jobs"]}
    assert jid in ids and 1 in ids and co["job_count"] == len(co["jobs"])
    assert co["totals"]["revised_contract"] == pytest.approx(sum(r["revised_contract"] for r in co["jobs"]))
    assert co["totals"]["over_under_billed"] == pytest.approx(sum(r["over_under_billed"] for r in co["jobs"]))
    assert "1.0362694" in co["ms_tax_note"]
    res = next(r for r in co["jobs"] if r["project_type"] == "residential")
    assert res["ms_tax_applies"] is False and res["ms_contractors_tax"] == 0.0
    small = _job(client, job_number="SM-1", name="Small commercial", contract="9500.00")
    assert client.get(f"/v1/jobs/{small}/accounting/wip").json()["ms_tax_applies"] is False   # <= $10,000: no tax


def test_wip_csv_export(client):
    _job(client)
    r = client.get("/v1/accounting/wip.csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv") and "wip-" in r.headers["content-disposition"]
    rows = list(csv.reader(io.StringIO(r.text)))
    assert rows[0][0] == "Job #" and "Over/(Under) Billed" in rows[0] and "MS Contractor's Tax" in rows[0]
    co = client.get("/v1/accounting/wip").json()
    assert len(rows) == co["job_count"] + 2 and rows[-1][0] == "TOTAL"


def test_completed_jobs_optional_in_wip(client):
    jid = _job(client, job_number="DONE-1")
    client.patch(f"/v1/jobs/{jid}", json={"status": "completed"})
    assert jid not in {r["job_id"] for r in client.get("/v1/accounting/wip").json()["jobs"]}
    assert jid in {r["job_id"] for r in client.get("/v1/accounting/wip?include_completed=true").json()["jobs"]}


# ----------------------------------------------------------------------------- QuickBooks Online customer invoices
def _items(qbo):
    qbo.store["Item"] = [{"Id": "1", "Name": "Services", "Type": "Service", "Active": True}]


def test_qbo_invoice_auto_push_idempotent_and_paid_pull(qbo, login):
    _items(qbo)
    connect()
    o = login("owner")
    inv = o.post("/v1/jobs/1/invoices", json={"gross_amount": "50000", "due_date": "2027-01-15"}).json()
    assert qbo.creates("Invoice") == []                                   # drafts never go to QuickBooks
    r = o.patch(f"/v1/invoices/{inv['id']}", json={"status": "sent"})
    assert r.status_code == 200, r.text
    created = qbo.creates("Invoice")
    assert len(created) == 1
    body = created[0][2]
    assert [l["Amount"] for l in body["Line"]] == [50000.0, -5000.0]
    assert body["Line"][0]["SalesItemLineDetail"]["ItemRef"] == {"value": "1"}
    assert body["DueDate"] == "2027-01-15" and "customer invoice" in body["PrivateNote"]
    cust = body["CustomerRef"]["value"]
    with _db() as s:
        ln = s.scalar(select(m.QboEntityLink).where(m.QboEntityLink.local_type == "job", m.QboEntityLink.local_id == 1))
        assert ln is not None and ln.qbo_id == cust                          # linked to the JOB's QBO customer
        row = s.get(m.CustomerInvoice, inv["id"])
        assert row.qbo_invoice_id == created[0][2].get("Id") or row.qbo_invoice_id
    got = o.get("/v1/jobs/1/invoices").json()[0]
    assert got["qbo_sync"]["status"] == "synced" and got["qbo_invoice_id"]
    # Preview + Sync Now never re-post it
    pv = o.post("/v1/integrations/quickbooks/preview").json()
    inv_items = [i for i in pv["items"] if i["local_type"] == "invoice"]
    assert inv_items and inv_items[0]["action"] == "already_synced"
    assert o.post("/v1/integrations/quickbooks/sync").status_code == 200
    assert o.post("/v1/integrations/quickbooks/sync").status_code == 200
    assert len(qbo.creates("Invoice")) == 1
    # money is locked once it is in QuickBooks; delete refused (void instead)
    assert o.patch(f"/v1/invoices/{inv['id']}", json={"gross_amount": "1"}).status_code == 422
    assert o.delete(f"/v1/invoices/{inv['id']}").status_code == 422
    # two-way: balance 0 in QuickBooks -> marked paid here
    for row in qbo.store["Invoice"]:
        row["Balance"] = 0
    assert o.post("/v1/integrations/quickbooks/sync").status_code == 200
    got = o.get("/v1/jobs/1/invoices").json()[0]
    assert got["status"] == "paid" and got["paid_date"]


def test_qbo_invoice_fail_open_then_retry(qbo, login):
    _items(qbo)
    connect()
    o = login("owner")
    inv = o.post("/v1/jobs/1/invoices", json={"gross_amount": "12000"}).json()
    qbo.fail_creates = 50
    r = o.patch(f"/v1/invoices/{inv['id']}", json={"status": "sent"})
    assert r.status_code == 200 and r.json()["status"] == "sent"         # a QuickBooks outage never blocks billing
    got = o.get("/v1/jobs/1/invoices").json()[0]
    assert got["qbo_sync"]["status"] == "error"
    qbo.fail_creates = 0
    res = o.post("/v1/integrations/quickbooks/sync").json()
    assert any(i["local_type"] == "invoice" and i["result"] == "synced" for i in res["items"])
    assert len([c for c in qbo.creates("Invoice") if c[2].get("CustomerRef")]) >= 1
    assert o.get("/v1/jobs/1/invoices").json()[0]["qbo_sync"]["status"] == "synced"


def test_qbo_invoice_without_item_list_uses_qbo_default(qbo, seeded):
    from backend.services import qbo_sync
    connect()
    with _db() as s:
        from backend.services import accounting as acct
        inv = acct.create_invoice(s, 1, 1, {"gross_amount": "1000", "retainage_pct": "0", "status": "sent"}, "t")
        s.commit()
        out = qbo_sync.sync(s, 1, "t")
        s.commit()
    body = qbo.creates("Invoice")[0][2]
    assert len(body["Line"]) == 1 and "ItemRef" not in body["Line"][0]["SalesItemLineDetail"]
    assert out["counts"].get("error", 0) == 0


# ----------------------------------------------------------------------------- migrations
def test_startup_migration_adds_accounting_tables_and_columns_without_data_loss(tmp_path):
    from sqlalchemy import create_engine, inspect, text
    url = f"sqlite:///{tmp_path / 'old.db'}"
    eng = create_engine(url)
    with eng.begin() as c:
        c.execute(text("CREATE TABLE companies (id INTEGER PRIMARY KEY, name VARCHAR(200), state VARCHAR(2), settings JSON, created_at DATETIME)"))
        c.execute(text("INSERT INTO companies (id, name, state, settings) VALUES (1, 'Calhoun & Co', 'MS', '{}')"))
        c.execute(text("CREATE TABLE receipts (id INTEGER PRIMARY KEY, company_id INTEGER, job_id INTEGER, csi_code VARCHAR(2), "
                       "vendor VARCHAR(200), receipt_date DATE, amount NUMERIC(14,2), status VARCHAR(10), "
                       "jobtread_document_id VARCHAR(80), external_ref VARCHAR(160))"))
        c.execute(text("INSERT INTO receipts (id, company_id, job_id, csi_code, vendor, receipt_date, amount, status) "
                       "VALUES (7, 1, 1, '03', 'Old Vendor', '2026-01-02', 123.45, 'approved')"))
    eng.dispose()
    from backend.database import init_engine
    e2 = init_engine(url)
    insp = inspect(e2)
    for t in ("cost_subcodes", "commitments", "customer_invoices"):
        assert insp.has_table(t), t
    assert {"subcode_id", "cost_type"} <= {c["name"] for c in insp.get_columns("receipts")}
    assert {"retainage_pct", "billed_to_date", "paid_to_date", "retainage_held", "approved_co_amount", "subcode_id"} <= \
        {c["name"] for c in insp.get_columns("commitments")}
    assert {"draw_number", "gross_amount", "retainage_amount", "net_amount", "qbo_invoice_id"} <= \
        {c["name"] for c in insp.get_columns("customer_invoices")}
    init_engine(url)                                                       # idempotent second start
    with e2.connect() as c:
        assert c.execute(text("SELECT vendor FROM receipts WHERE id = 7")).scalar() == "Old Vendor"
        assert c.execute(text("SELECT name FROM companies WHERE id = 1")).scalar() == "Calhoun & Co"


def test_postgres_migration_statements_are_additive():
    from backend.database import migration_statements
    stmts = migration_statements("postgresql", {"receipts": {"id", "vendor"}})
    assert "ALTER TABLE receipts ADD COLUMN IF NOT EXISTS subcode_id INTEGER" in stmts
    assert "ALTER TABLE receipts ADD COLUMN IF NOT EXISTS cost_type VARCHAR(20)" in stmts
    assert not any("DROP" in s.upper() for s in stmts)
    assert migration_statements("postgresql", {"receipts": {"subcode_id", "cost_type"}}) == [] or \
        all("receipts" not in s or ("subcode_id" not in s and "cost_type" not in s) for s in
            migration_statements("postgresql", {"receipts": {"subcode_id", "cost_type"}}))


# ----------------------------------------------------------------------------- frontend
def test_frontend_accounting_tab_wiring():
    html = (FRONTEND / "index.html").read_text()
    assert 'data-tab="accounting" data-perm="accounting.manage|gl.view"' in html and 'id="tab-accounting"' in html
    assert '<script src="/accounting.js"></script>' in html
    for sub in ("ledger", "commitments", "billing", "subcodes"):
        assert f'data-acct-sub="{sub}"' in html, sub
    for label in ("Job Cost Ledger", "Commitments (POs &amp; Subs)", "Progress Billing &amp; WIP", "CSI Sub-Codes",
                  "Export CSV", "Export WIP CSV"):
        assert label in html, label
    js = (FRONTEND / "accounting.js").read_text()
    for frag in ("/accounting/ledger", "/accounting/ledger.csv", "/v1/accounting/wip", "/v1/accounting/wip.csv", "/commitments",
                 "/invoices", "/subcodes", "accounting.manage", "Material", "Labor", "Subcontract", "Equipment", "Other"):
        assert frag in js, frag
    sw = (FRONTEND / "sw.js").read_text()
    assert 'const VERSION = "co-shell-v8.19.0"' in sw and '"/accounting.js"' in sw


def test_accounting_styles_use_theme_variables():
    css = (FRONTEND / "styles.css").read_text()
    start = css.index("/* Phase 15 accounting */")
    block = css[start:]
    import re
    assert "var(--" in block
    assert not re.search(r"#[0-9a-fA-F]{3,6}\b", block), "use themes.css variables, not hard-coded colors"


def test_chatgpt_still_hidden_from_ask_ai():
    js = (FRONTEND / "ai_drawer.js").read_text()
    assert 'info.providers.filter(p => p.id !== "chatgpt")' in js and "#aiProvider\").innerHTML = shown.map" in js


def test_version_800(client):
    from backend import __version__
    assert __version__ == "8.19.0" and client.get("/health").json()["version"] == "8.19.0"
    assert 'version = "8.19.0"' in (ROOT / "pyproject.toml").read_text()
