def test_web_ui_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "Contractor Ops" in r.text and "receiptForm" in r.text
    assert "<script src=\"/app.js\"></script>" in r.text
    assert client.get("/app.js").status_code == 200
    assert client.get("/styles.css").status_code == 200


def test_health(client):
    h = client.get("/health").json()
    assert h["status"] == "ok" and h["auth_required"] is False


def test_openapi_lists_required_endpoints(client):
    paths = client.get("/openapi.json").json()["paths"]
    for p in ["/health", "/v1/jobs", "/v1/jobs/{job_id}/costing", "/v1/jobs/{job_id}/import-estimate", "/v1/receipts",
              "/v1/receipts/{receipt_id}/status", "/v1/timesheets", "/v1/timesheets/{entry_id}/status", "/v1/employees",
              "/v1/cost-codes", "/v1/tax/ms-contractors", "/v1/exports/jobtread/{job_id}",
              "/v1/exports/quickbooks/{job_id}"]:
        assert p in paths, p


def test_jobs_crud(client, seeded):
    jobs = client.get("/v1/jobs").json()
    assert {j["name"] for j in jobs} == {"Biloxi Coastal Retail Build-Out", "Ocean Springs Raised Coastal Residence"}
    assert len(client.get("/v1/jobs?status=active").json()) == 2
    j = client.post("/v1/jobs", json={"job_number": "2610", "name": "Gulfport Office TI", "client_name": "ACME",
                                      "city_state": "Gulfport, MS", "project_type": "commercial",
                                      "pre_tax_contract_amount": 9500}).json()
    assert j["ms_contractors_tax"] == 0 and j["status"] == "bidding"
    j = client.patch(f"/v1/jobs/{j['id']}", json={"pre_tax_contract_amount": 125000, "status": "active",
                                                  "jobtread_job_id": "JT-77"}).json()
    assert j["ms_contractors_tax"] == 4533.68 and j["total_contract_amount"] == 129533.68 and j["jobtread_job_id"] == "JT-77"
    assert client.post("/v1/jobs", json={"job_number": "2610", "name": "dup", "project_type": "commercial"}).status_code == 409
    assert client.post("/v1/jobs", json={"job_number": "x", "name": "y", "project_type": "industrial"}).status_code == 422
    bl = client.post(f"/v1/jobs/{j['id']}/budget-lines", json={"csi_code": "9", "description": "Paint", "budget_amount": 5000})
    assert bl.status_code == 201 and bl.json()["csi_code"] == "09"
    assert client.get("/v1/jobs/overview").json()["jobs"]


def test_tax_endpoints(client):
    g = client.get("/v1/tax/ms-contractors", params={"pre_tax_amount": 486500, "project_type": "commercial"}).json()
    assert g["ms_contractors_tax"] == 17645.06 and g["total_with_tax"] == 504145.06 and g["multiplier"] == "1.0362694"
    p = client.post("/v1/tax/ms-contractors", json={"pre_tax_amount": "10000", "project_type": "commercial"}).json()
    assert p["ms_contractors_tax"] == 0 and not p["taxable"]
    r = client.post("/v1/tax/ms-contractors", json={"pre_tax_amount": 50000, "project_type": "residential"}).json()
    assert r["ms_contractors_tax"] == 0


def test_employees_and_pending(client):
    emps = client.get("/v1/employees").json()
    assert {e["role"] for e in emps} == {"owner", "pm", "superintendent", "field", "bookkeeper"}
    assert client.post("/v1/employees", json={"name": "x", "role": "boss", "burdened_hourly_rate": 1}).status_code == 422
    p = client.get("/v1/approvals/pending").json()
    assert p["counts"]["total"] == len(p["receipts"]) + len(p["timesheets"]) > 0


def test_api_key_auth(client, monkeypatch):
    monkeypatch.setenv("CONTRACTOR_OPS_API_KEY", "s3cret")
    assert client.get("/v1/jobs").status_code == 401
    assert client.get("/v1/jobs", headers={"X-API-Key": "wrong"}).status_code == 401
    assert client.get("/v1/jobs", headers={"X-API-Key": "s3cret"}).status_code == 200
    assert client.get("/v1/jobs", headers={"Authorization": "Bearer s3cret"}).status_code == 200
    assert client.get("/health").status_code == 200 and client.get("/health").json()["auth_required"]
    assert client.get("/").status_code == 200


def test_fresh_start_reset_empty(env):
    from fastapi.testclient import TestClient

    from backend.api.main import app
    from backend.seed import reset_empty
    reset_empty("Real Company LLC")
    with TestClient(app) as c:
        assert c.get("/v1/jobs").json() == []
        assert c.get("/v1/companies").json()[0]["name"] == "Real Company LLC"
        assert len(c.get("/v1/cost-codes").json()) == 24


def test_seed_refuses_to_wipe_real_jobs(seeded):
    import pytest

    from backend.database import session_scope
    from backend.seed import main
    from backend.services import operations as ops
    with session_scope() as s:
        ops.create_job(s, seeded["company_id"], {"job_number": "2701", "name": "Real job", "project_type": "commercial"})
    with pytest.raises(SystemExit):
        main([])
