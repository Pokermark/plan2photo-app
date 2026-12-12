import pytest

from backend.services.csi import CSI_DIVISIONS, normalize_csi_code

REQUIRED = {"01": "General Requirements", "02": "Existing Conditions", "03": "Concrete", "04": "Masonry",
            "05": "Metals", "06": "Wood, Plastics, and Composites", "07": "Thermal and Moisture Protection",
            "08": "Openings", "09": "Finishes", "10": "Specialties", "11": "Equipment", "12": "Furnishings",
            "13": "Special Construction", "21": "Fire Suppression", "22": "Plumbing", "26": "Electrical",
            "31": "Earthwork", "32": "Exterior Improvements", "33": "Utilities"}


def test_division_list_is_masterformat():
    d = dict(CSI_DIVISIONS)
    for code, title in REQUIRED.items():
        assert d[code] == title
    assert "HVAC" in d["23"]
    assert all(1 <= int(c) <= 33 for c in d)


def test_divisions_seeded_per_company(client):
    codes = client.get("/v1/cost-codes").json()
    assert {c["code"]: c["title"] for c in codes}.items() >= REQUIRED.items()
    assert len(codes) == len(CSI_DIVISIONS)
    new = client.post("/v1/companies", json={"name": "Second Co"}).json()
    codes2 = client.get("/v1/cost-codes", headers={"X-Company-Id": str(new["id"])}).json()
    assert [c["code"] for c in codes2] == [c["code"] for c in codes]


@pytest.mark.parametrize("raw,expected", [("9", "09"), ("09", "09"), ("09 Finishes", "09"), ("Division 06", "06"),
                                          ("09 29 00", "09"), ("092900", "09"), ("26-0500", "26"), (3, "03"),
                                          ("div. 31", "31")])
def test_normalize(raw, expected):
    assert normalize_csi_code(raw) == expected


@pytest.mark.parametrize("raw", ["15", "99", "abc", "", "1234567"])
def test_normalize_rejects(raw):
    with pytest.raises(ValueError):
        normalize_csi_code(raw)


def test_multi_company_isolation(client, seeded):
    a_job = seeded["biloxi_job_id"]
    b = client.post("/v1/companies", json={"name": "Other Contractor LLC", "state": "AL"}).json()
    hb = {"X-Company-Id": str(b["id"])}
    # B sees nothing of A
    assert client.get("/v1/jobs", headers=hb).json() == []
    assert client.get("/v1/employees", headers=hb).json() == []
    assert client.get("/v1/receipts", headers=hb).json() == []
    assert client.get("/v1/timesheets", headers=hb).json() == []
    assert client.get(f"/v1/jobs/{a_job}", headers=hb).status_code == 404
    assert client.get(f"/v1/jobs/{a_job}/costing", headers=hb).status_code == 404
    assert client.get(f"/v1/exports/jobtread/{a_job}", headers=hb).status_code == 404
    # B cannot post against A's job, approve A's receipts, or use A's employees
    r = client.post("/v1/receipts", headers=hb, data={"job_id": a_job, "csi_code": "06", "vendor": "X", "amount": "10",
                                                     "receipt_date": "2026-12-01", "submitted_by": "x"})
    assert r.status_code == 404
    a_receipt = client.get("/v1/receipts").json()[0]["id"]
    assert client.post(f"/v1/receipts/{a_receipt}/status", headers=hb, json={"status": "approved"}).status_code == 404
    bjob = client.post("/v1/jobs", headers=hb, json={"job_number": "B-1", "name": "B job", "project_type": "commercial",
                                                     "pre_tax_contract_amount": 50000}).json()
    emp_a = next(iter(seeded["employee_ids"].values()))
    t = client.post("/v1/timesheets", headers=hb, json={"job_id": bjob["id"], "csi_code": "03", "employee_id": emp_a,
                                                         "work_date": "2026-12-01", "regular_hours": 8})
    assert t.status_code == 404
    # same job number may exist in both companies; A still sees only its own 2 jobs
    assert client.post("/v1/jobs", headers=hb, json={"job_number": "SAMPLE-2601", "name": "dup ok",
                                                     "project_type": "residential"}).status_code == 201
    assert len(client.get("/v1/jobs").json()) == 2
    assert client.get("/v1/jobs", headers={"X-Company-Id": "9999"}).status_code == 404


def test_every_core_table_has_company_id():
    from backend import models as m
    for model in (m.Employee, m.CostCode, m.Job, m.JobBudgetLine, m.Receipt, m.TimesheetEntry, m.AuditLog):
        assert "company_id" in model.__table__.columns
