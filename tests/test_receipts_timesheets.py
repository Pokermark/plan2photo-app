import base64
import io

from tests.conftest import division

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")


def test_receipt_upload_approve_and_live_costing(client, seeded):
    jid = seeded["biloxi_job_id"]
    before = division(client.get(f"/v1/jobs/{jid}/costing").json(), "05")
    assert before["total_actual"] == 0
    r = client.post("/v1/receipts", data={"job_id": jid, "csi_code": "05 Metals", "vendor": "Coast Steel",
                                          "amount": "$1,234.56", "receipt_date": "2026-12-10",
                                          "submitted_by": "Luis Ortega", "description": "Lintels"},
                    files={"file": ("receipt.png", io.BytesIO(PNG), "image/png")})
    assert r.status_code == 201, r.text
    rec = r.json()
    assert rec["status"] == "pending" and rec["has_file"] and rec["amount"] == 1234.56 and rec["csi_code"] == "05"
    f = client.get(rec["file_url"])
    assert f.status_code == 200 and f.content == PNG
    d = division(client.get(f"/v1/jobs/{jid}/costing").json(), "05")
    assert d["actual_materials"] == {"approved": 0.0, "pending": 1234.56, "total": 1234.56}
    assert d["total_actual"] == 1234.56 and d["percent_used"] == 10.3 and d["alert"] == "ok"
    a = client.post(f"/v1/receipts/{rec['id']}/status", json={"status": "approved", "reviewed_by": "Karen"})
    assert a.status_code == 200 and a.json()["approved_by"] == "Karen"
    d = division(client.get(f"/v1/jobs/{jid}/costing").json(), "05")
    assert d["actual_materials"]["approved"] == 1234.56 and d["actual_materials"]["pending"] == 0
    fl = client.patch(f"/v1/receipts/{rec['id']}/status", json={"status": "flagged", "note": "wrong job?"}).json()
    assert fl["status"] == "flagged" and fl["approved_by"] is None and fl["review_note"] == "wrong job?"
    d = division(client.get(f"/v1/jobs/{jid}/costing").json(), "05")
    assert d["total_actual"] == 0 and d["flagged_amount"] == 1234.56
    log = client.get("/v1/audit-log").json()
    assert any(x["action"] == "receipt.flagged" and x["entity_id"] == rec["id"] for x in log)


def test_receipt_without_file_and_validation(client, seeded):
    jid = seeded["ocean_springs_job_id"]
    base = {"job_id": jid, "csi_code": "09", "vendor": "Paint store", "amount": "88.10", "receipt_date": "2026-12-09",
            "submitted_by": "Jamal"}
    assert client.post("/v1/receipts", data=base).status_code == 201
    assert client.post("/v1/receipts", data={**base, "csi_code": "15"}).status_code == 422
    assert client.post("/v1/receipts", data={**base, "amount": "0"}).status_code == 422
    assert client.post("/v1/receipts", data={**base, "payment_method": "bitcoin"}).status_code == 422
    bad = client.post("/v1/receipts", data=base, files={"file": ("x.exe", io.BytesIO(b"MZ"), "application/x-msdownload")})
    assert bad.status_code == 422


def test_timesheet_regular_and_ot_burdened_cost(client, seeded):
    jid = seeded["ocean_springs_job_id"]
    emp = client.post("/v1/employees", json={"name": "Test Carpenter", "role": "field", "burdened_hourly_rate": 40}).json()
    assert emp["overtime_multiplier"] == 1.5
    before = division(client.get(f"/v1/jobs/{jid}/costing").json(), "07")
    t = client.post("/v1/timesheets", json={"job_id": jid, "csi_code": "07", "employee_id": emp["id"],
                                            "work_date": "2026-12-10", "regular_hours": 8, "overtime_hours": 2.5,
                                            "notes": "Roof dry-in"})
    assert t.status_code == 201, t.text
    t = t.json()
    assert t["labor_cost"] == 8 * 40 + 2.5 * 40 * 1.5 == 470.0
    assert t["hourly_rate_snapshot"] == 40.0 and t["status"] == "pending"
    d = division(client.get(f"/v1/jobs/{jid}/costing").json(), "07")
    assert d["actual_labor"]["pending"] == before["actual_labor"]["pending"] + 470.0
    assert d["actual_labor"]["hours_pending"] == 10.5
    # rate change later does not rewrite history (snapshot)
    client.patch(f"/v1/employees/{emp['id']}", json={"burdened_hourly_rate": 55})
    ok = client.post(f"/v1/timesheets/{t['id']}/status", json={"status": "approved", "approved_by": "Mike"}).json()
    assert ok["labor_cost"] == 470.0 and ok["approved_by"] == "Mike"
    d = division(client.get(f"/v1/jobs/{jid}/costing").json(), "07")
    assert d["actual_labor"]["approved"] == 470.0
    # custom OT multiplier
    e2 = client.post("/v1/employees", json={"name": "Double-time", "burdened_hourly_rate": 30,
                                            "overtime_multiplier": 2}).json()
    t2 = client.post("/v1/timesheets", json={"job_id": jid, "csi_code": "07", "employee_id": e2["id"],
                                             "work_date": "2026-12-10", "regular_hours": 0, "overtime_hours": 4}).json()
    assert t2["labor_cost"] == 240.0


def test_timesheet_validation(client, seeded):
    jid = seeded["ocean_springs_job_id"]
    eid = seeded["employee_ids"]["Luis Ortega"]
    body = {"job_id": jid, "csi_code": "06", "employee_id": eid, "work_date": "2026-12-10"}
    assert client.post("/v1/timesheets", json={**body, "regular_hours": 16, "overtime_hours": 9}).status_code == 422
    assert client.post("/v1/timesheets", json={**body, "regular_hours": 0}).status_code == 422
    client.patch(f"/v1/employees/{eid}", json={"active": False})
    assert client.post("/v1/timesheets", json={**body, "regular_hours": 8}).status_code == 422


def test_seed_alerts_visible(client, seeded):
    c = client.get(f"/v1/jobs/{seeded['biloxi_job_id']}/costing").json()
    assert c["job"]["ms_contractors_tax"] == 17645.06 and c["job"]["total_contract_amount"] == 504145.06
    assert division(c, "02")["alert"] == "over_budget" and division(c, "02")["variance"] < 0
    assert division(c, "06")["alert"] == "warning"
    assert c["summary"]["divisions_over_budget"] == 1 and c["summary"]["divisions_warning"] == 1
    assert c["summary"]["pending_approvals"]["total"] > 0 and c["summary"]["flagged_amount"] == 86.4
    o = client.get(f"/v1/jobs/{seeded['ocean_springs_job_id']}/costing").json()
    assert o["job"]["project_type"] == "residential" and o["job"]["ms_contractors_tax"] == 0
    assert o["summary"]["divisions_over_budget"] == 0


def test_alert_thresholds():
    from decimal import Decimal as D

    from backend.services.costing import alert_status
    assert alert_status(D("100"), D("84.9"))[1] == "ok"
    assert alert_status(D("100"), D("85"))[1] == "warning"
    assert alert_status(D("100"), D("100"))[1] == "warning"
    assert alert_status(D("100"), D("100.01"))[1] == "over_budget"
    assert alert_status(D("0"), D("5")) == (None, "over_budget")
    assert alert_status(D("0"), D("0")) == (None, "ok")
