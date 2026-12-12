import csv
import io

from tests.conftest import division


def _new_job(client, ptype="commercial"):
    return client.post("/v1/jobs", json={"job_number": f"T-{ptype}", "name": "Import test", "project_type": ptype,
                                         "status": "bidding"}).json()


def test_import_estimate_json_sets_budget_and_tax(client):
    job = _new_job(client)
    payload = {"line_items": [{"csi_code": "03", "description": "Slab", "amount": 18500},
                              {"division": "09 Finishes", "description": "Paint", "budget": "$6,250.50"},
                              {"csi_code": "26 05 00", "description": "Lights", "quantity": 10, "unit_cost": 125}],
               "set_contract_from_total": True}
    r = client.post(f"/v1/jobs/{job['id']}/import-estimate", json=payload)
    assert r.status_code == 200, r.text
    r = r.json()
    assert r["lines_imported"] == 3 and r["imported_total"] == 26000.5
    assert r["job"]["pre_tax_contract_amount"] == 26000.5
    assert r["job"]["ms_contractors_tax"] == 943.02           # 26000.50 x 1.0362694 = 26943.5225 -> 26943.52
    assert r["job"]["total_contract_amount"] == 26943.52
    lines = client.get(f"/v1/jobs/{job['id']}/budget-lines").json()
    assert {l["csi_code"] for l in lines} == {"03", "09", "26"}


def test_import_estimate_csv_body_append_and_file_upload(client):
    job = _new_job(client, "residential")
    csv_text = "CSI Code,Description,Amount\n06,Framing,\"$42,000.00\"\n07,Roofing,18000\n"
    r = client.post(f"/v1/jobs/{job['id']}/import-estimate?set_contract_from_total=true", content=csv_text,
                    headers={"Content-Type": "text/csv"}).json()
    assert r["imported_total"] == 60000.0 and r["job"]["ms_contractors_tax"] == 0   # residential
    r2 = client.post(f"/v1/jobs/{job['id']}/import-estimate", data={"mode": "append"},
                     files={"file": ("est.csv", io.BytesIO(b"division,description,budget\n22,Plumbing,9000\n"), "text/csv")}).json()
    assert r2["mode"] == "append" and r2["job_budget_total"] == 69000.0
    r3 = client.post(f"/v1/jobs/{job['id']}/import-estimate",
                     files={"file": ("e.json", io.BytesIO(b'[{"csi_code":"31","amount":500}]'), "application/json")}).json()
    assert r3["mode"] == "replace" and r3["job_budget_total"] == 500.0


def test_import_estimate_rejects_bad_lines(client):
    job = _new_job(client)
    assert client.post(f"/v1/jobs/{job['id']}/import-estimate",
                       json=[{"csi_code": "15", "amount": 100}]).status_code == 422
    assert client.post(f"/v1/jobs/{job['id']}/import-estimate", json=[{"csi_code": "03"}]).status_code == 422
    assert client.post(f"/v1/jobs/{job['id']}/import-estimate", json=[]).status_code == 422
    assert client.post(f"/v1/jobs/{job['id']}/import-estimate", content=b"x",
                       headers={"Content-Type": "application/octet-stream"}).status_code == 415


def test_jobtread_exports(client, seeded):
    jid = seeded["biloxi_job_id"]
    r = client.get(f"/v1/exports/jobtread/{jid}?format=csv")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(r.text)))
    assert list(rows[0].keys())[:6] == ["Job Number", "Job Name", "JobTread Job ID", "Cost Code", "Cost Code Name", "Budget"]
    by = {row["Cost Code"]: row for row in rows}
    # approved-only basis: 02 is 92% (warning); with pending crew hours it is over budget
    # Phase 3 sample data: approved CO-001 (+14,200 to 08) and CO-002 (-3,100 to 09) revise the budget
    assert by["02"]["Status"] == "warning" and by["TOTAL"]["Budget"] == "383600.00"
    costing = client.get(f"/v1/jobs/{jid}/costing").json()
    d02 = division(costing, "02")
    assert float(by["02"]["Actual Total"]) == round(d02["approved_actual"], 2)      # approved-only by default
    j = client.get(f"/v1/exports/jobtread/{jid}?format=json&include_pending=true").json()
    assert j["basis"] == "approved + pending" and j["job"]["ms_contractors_tax"] == 17645.06
    assert {x["csi_code"]: x["status"] for x in j["lines"]}["02"] == "over_budget"
    assert j["totals"]["actual_total"] == costing["summary"]["total_actual"]


def test_quickbooks_exports(client, seeded):
    jid = seeded["biloxi_job_id"]
    exp = client.get(f"/v1/exports/quickbooks/{jid}?kind=expenses")
    assert exp.status_code == 200
    rows = list(csv.DictReader(io.StringIO(exp.text)))
    assert rows and all(r["Status"] == "approved" for r in rows)
    assert {"Date", "Vendor", "Amount", "Customer:Job", "Class"} <= set(rows[0])
    approved_total = sum(r["amount"] for r in client.get(f"/v1/receipts?job_id={jid}&status=approved").json())
    assert round(sum(float(r["Amount"]) for r in rows), 2) == round(approved_total, 2)
    allr = list(csv.DictReader(io.StringIO(client.get(f"/v1/exports/quickbooks/{jid}?kind=expenses&include_pending=true").text)))
    assert any(r["Status"] == "pending" for r in allr) and not any(r["Status"] == "flagged" for r in allr)
    ts = list(csv.DictReader(io.StringIO(client.get(f"/v1/exports/quickbooks/{jid}?kind=timesheets").text)))
    assert ts and {"Employee", "Regular Hours", "Overtime Hours", "Labor Cost", "Service Item"} <= set(ts[0])
    t0 = ts[0]
    expect = float(t0["Regular Hours"]) * float(t0["Burdened Rate"]) + float(t0["Overtime Hours"]) * float(t0["Burdened Rate"]) * float(t0["OT Multiplier"])
    assert abs(float(t0["Labor Cost"]) - expect) < 0.01


def test_jobtread_client_stub(monkeypatch):
    import pytest

    from backend.integrations.jobtread import JobTreadClient, JobTreadNotConfigured
    c = JobTreadClient()
    assert not c.configured
    with pytest.raises(JobTreadNotConfigured):
        c.push_budget_actuals({"job": {}, "lines": []})
    monkeypatch.setenv("JOBTREAD_API_KEY", "x")
    c = JobTreadClient()
    payload = c.build_budget_sync_payload({"job": {"jobtread_job_id": "jt1"},
                                           "lines": [{"csi_code": "03", "cost_code_name": "Concrete", "budget": 1,
                                                      "actual_total": 2}]})
    assert payload["jobId"] == "jt1" and payload["costItems"][0]["costCode"] == "03 Concrete"
