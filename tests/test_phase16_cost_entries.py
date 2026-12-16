"""Phase 16 (v8.1.0): interactive cost-code entries - Hobbs adds / edits / deletes his own budget-takeoff and actual
material lines under any CSI division or sub-code; they roll into the ledger, WIP and the CSV (RBAC, migration, UI)."""
import csv
import io
import re
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import models as m
from tests.test_phase15_accounting import _db, _job
from tests.test_qbo_sync import PW, login  # noqa: F401  (pytest fixture)

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"


def _post(client, job_id, **kw):
    body = {"division_code": "06", "description": "3/4 Advantech subfloor sheets", "quantity": 10, "unit": "EA", "unit_cost": 45.5}
    body.update(kw)
    return client.post(f"/v1/accounting/jobs/{job_id}/cost-entries", json=body)


def _div(led, code):
    return next((d for d in led["divisions"] if d["csi_code"] == code), None)


def _ledger(client, job_id, **params):
    r = client.get(f"/v1/jobs/{job_id}/accounting/ledger", params=params)
    assert r.status_code == 200, r.text
    return r.json()


# ----------------------------------------------------------------------------- create / validate / total math
def test_create_actual_and_budget_entries_and_total_math(client):
    r = _post(client, 1)
    assert r.status_code == 201, r.text
    e = r.json()
    assert e["entry_kind"] == "actual" and e["cost_type"] == "material" and e["division_code"] == "06"
    assert e["quantity"] == 10 and e["unit"] == "EA" and e["unit_cost"] == 45.5 and e["total_cost"] == 455.0
    assert e["entry_date"] == date.today().isoformat() and e["job_id"] == 1 and e["created_by"] and e["created_at"]
    # defaults: qty 1, unit EA, unit_cost 0
    d = client.post("/v1/accounting/jobs/1/cost-entries", json={"division_code": "03", "description": "Permit fee"}).json()
    assert d["quantity"] == 1.0 and d["unit"] == "EA" and d["unit_cost"] == 0.0 and d["total_cost"] == 0.0
    # rounding: round(qty * unit_cost, 2) half-up even for float-hostile values
    for q, u, want in ((3, 0.333, 1.0), (7.5, 12.345, 92.59), (2.675, 1, 2.68), (0.1, 0.2, 0.02), (1000, 0.375, 375.0), (12, 19.99, 239.88)):
        t = _post(client, 1, quantity=q, unit_cost=u, unit="BF").json()
        assert t["total_cost"] == want, (q, u, t["total_cost"])
    # budget / takeoff entry with every field
    b = client.post("/v1/accounting/jobs/1/cost-entries", json={
        "division_code": "06", "entry_kind": "budget", "cost_type": "material", "description": "2x10 SYP joists", "quantity": 64, "unit": "LF",
        "unit_cost": 3.25, "vendor_name": "Gulf Lumber", "invoice_number": "Q-100", "entry_date": "2026-12-01", "notes": "takeoff rev 2"}).json()
    assert b["entry_kind"] == "budget" and b["total_cost"] == 208.0 and b["vendor_name"] == "Gulf Lumber"
    assert b["invoice_number"] == "Q-100" and b["entry_date"] == "2026-12-01" and b["notes"] == "takeoff rev 2"
    # lump sum: explicit total, unit cost back-figured
    ls = client.post("/v1/accounting/jobs/1/cost-entries", json={"division_code": "31", "description": "Haul-off", "unit": "LS",
                                                                 "total_cost": 1234.56}).json()
    assert ls["total_cost"] == 1234.56 and ls["quantity"] == 1.0 and ls["unit_cost"] == 1234.56
    ls5 = client.post("/v1/accounting/jobs/1/cost-entries", json={"division_code": "31", "description": "Fill dirt", "quantity": 5,
                                                                  "total_cost": 100}).json()
    assert ls5["total_cost"] == 100.0 and ls5["unit_cost"] == 20.0
    # quantity x unit_cost wins when both given
    both = _post(client, 1, quantity=2, unit_cost=10, total_cost=999).json()
    assert both["total_cost"] == 20.0
    # custom unit is upper-cased
    assert _post(client, 1, unit="sheet").json()["unit"] == "SHEET"


def test_create_validation(client):
    bad = [dict(entry_kind="estimate"), dict(cost_type="gravy"), dict(division_code="77"), dict(division_code="zz"), dict(description=""),
           dict(description="   "), dict(quantity=-1), dict(unit_cost=-5), dict(entry_date="not-a-date")]
    for kw in bad:
        assert _post(client, 1, **kw).status_code == 422, kw
    assert client.post("/v1/accounting/jobs/1/cost-entries", json={"description": "no division"}).status_code == 422
    assert _post(client, 999).status_code == 404
    # sub-code must belong to the same division / job
    sc = client.post("/v1/jobs/1/subcodes", json={"csi_division": "06", "name": "Subfloor"}).json()
    assert _post(client, 1, division_code="03", sub_code_id=sc["id"]).status_code == 422
    other = _job(client, job_number="OTH-1", name="Other Job")
    assert _post(client, other, sub_code_id=sc["id"]).status_code == 422
    assert _post(client, 1, sub_code_id=987654).status_code == 404
    ok = _post(client, 1, sub_code_id=sc["id"], division_code=None)             # division inferred from the sub-code
    assert ok.status_code == 201 and ok.json()["division_code"] == "06" and ok.json()["sub_code"] == f"{sc['code']} Subfloor"
    assert _post(client, 1, division_code="6").json()["division_code"] == "06"      # '6' normalises to '06'
    # company template sub-codes work on any job
    tmpl = client.post("/v1/jobs/1/subcodes", json={"csi_division": "09", "name": "Paint", "company_template": True}).json()
    assert _post(client, other, division_code="09", sub_code_id=tmpl["id"]).status_code == 201


def test_list_filters_update_delete(client):
    sc = client.post("/v1/jobs/1/subcodes", json={"csi_division": "06", "name": "Framing"}).json()
    a = _post(client, 1, sub_code_id=sc["id"]).json()
    b = _post(client, 1, entry_kind="budget", cost_type="labor", description="Framing labor", unit="HR", quantity=40, unit_cost=35).json()
    c = _post(client, 1, division_code="03", description="Concrete", unit="CY", quantity=3, unit_cost=150, cost_type="material").json()

    def ids(**p):
        r = client.get("/v1/accounting/jobs/1/cost-entries", params=p)
        assert r.status_code == 200, r.text
        return {x["id"] for x in r.json()}
    assert ids() == {a["id"], b["id"], c["id"]}
    assert ids(division_code="06") == {a["id"], b["id"]} and ids(division_code="3") == {c["id"]}
    assert ids(sub_code_id=sc["id"]) == {a["id"]}
    assert ids(entry_kind="budget") == {b["id"]} and ids(entry_kind="actual") == {a["id"], c["id"]}
    assert ids(cost_type="labor") == {b["id"]} and ids(entry_kind="actual", division_code="06") == {a["id"]}
    assert client.get("/v1/accounting/jobs/1/cost-entries", params={"entry_kind": "bogus"}).status_code == 422
    assert client.get("/v1/accounting/jobs/999/cost-entries").status_code == 404
    assert ids() and not [x for x in client.get("/v1/accounting/jobs/2/cost-entries").json() if x["id"] in ids()]

    # PATCH recomputes total_cost, edits any field, moves between sub-codes / divisions
    u = client.patch(f"/v1/accounting/cost-entries/{a['id']}", json={"quantity": 12}).json()
    assert u["total_cost"] == 546.0 and u["unit_cost"] == 45.5
    u = client.patch(f"/v1/accounting/cost-entries/{a['id']}", json={"unit_cost": 50.25, "unit": "SF", "vendor_name": "Lowe's",
                                                                     "invoice_number": "INV-7", "notes": "n", "description": "Plywood",
                                                                     "cost_type": "equipment", "entry_date": "2026-11-30"}).json()
    assert u["total_cost"] == 603.0 and u["unit"] == "SF" and u["vendor_name"] == "Lowe's" and u["invoice_number"] == "INV-7"
    assert u["description"] == "Plywood" and u["cost_type"] == "equipment" and u["entry_date"] == "2026-11-30" and u["updated_at"]
    u = client.patch(f"/v1/accounting/cost-entries/{a['id']}", json={"total_cost": 700}).json()      # lump-sum edit
    assert u["total_cost"] == 700.0
    u = client.patch(f"/v1/accounting/cost-entries/{a['id']}", json={"notes": "only notes"}).json()  # untouched money stays
    assert u["total_cost"] == 700.0 and u["notes"] == "only notes"
    u = client.patch(f"/v1/accounting/cost-entries/{a['id']}", json={"sub_code_id": None}).json()
    assert u["sub_code_id"] is None
    u = client.patch(f"/v1/accounting/cost-entries/{a['id']}", json={"entry_kind": "budget"}).json()
    assert u["entry_kind"] == "budget"
    u = client.patch(f"/v1/accounting/cost-entries/{a['id']}", json={"division_code": "03"}).json()
    assert u["division_code"] == "03"
    assert client.patch(f"/v1/accounting/cost-entries/{a['id']}", json={"description": ""}).status_code == 422
    assert client.patch(f"/v1/accounting/cost-entries/{a['id']}", json={"sub_code_id": sc["id"]}).status_code == 422   # sc is division 06
    assert client.patch(f"/v1/accounting/cost-entries/{a['id']}", json={"quantity": -2}).status_code == 422
    assert client.patch("/v1/accounting/cost-entries/999999", json={"notes": "x"}).status_code == 404

    assert client.delete(f"/v1/accounting/cost-entries/{b['id']}").json() == {"deleted": True, "id": b["id"]}
    assert client.delete(f"/v1/accounting/cost-entries/{b['id']}").status_code == 404
    assert b["id"] not in ids()
    # persisted in the database (not in memory)
    with _db() as s:
        row = s.get(m.CostCodeEntry, a["id"])
        assert row.total_cost == Decimal("700.00") and row.division_code == "03" and row.entry_kind == "budget"
        assert s.get(m.CostCodeEntry, b["id"]) is None
    actions = {x["action"] for x in client.get("/v1/audit").json()} if client.get("/v1/audit").status_code == 200 else set()
    assert not actions or {"cost_entry.create", "cost_entry.update", "cost_entry.delete"} <= actions


# ----------------------------------------------------------------------------- ledger / WIP / CSV roll-up
def test_actual_entries_roll_into_ledger_wip_and_csv(client):
    job = _job(client, job_number="HB-1", name="Hobbs Test Build", contract="100000.00")
    sc = client.post(f"/v1/jobs/{job}/subcodes", json={"csi_division": "06", "name": "Subfloor", "budget_amount": "1000"}).json()
    # a budget for the division so variance / % spent mean something: 10 x 45.50 takeoff = 455
    bud = _post(client, job, entry_kind="budget", sub_code_id=sc["id"]).json()
    assert bud["total_cost"] == 455.0
    before = _ledger(client, job)
    assert before["summary"]["actual"] == 0 and _div(before, "06")["actual"] == 0
    act = _post(client, job, quantity=8, sub_code_id=sc["id"], vendor_name="Gulf Lumber", invoice_number="GL-1001",
                notes="delivered", entry_date="2026-12-02").json()
    lab = _post(client, job, cost_type="labor", description="Framing crew", unit="HR", quantity=10, unit_cost=30).json()
    eq = _post(client, job, division_code="31", cost_type="equipment", description="Skid steer", unit="DAY", quantity=2, unit_cost=250).json()
    led = _ledger(client, job)
    S = led["summary"]
    assert act["total_cost"] == 364.0 and lab["total_cost"] == 300.0 and eq["total_cost"] == 500.0
    assert S["actual"] == pytest.approx(1164.0)
    d06, d31 = _div(led, "06"), _div(led, "31")
    assert d06["actual"] == 664.0 and d31["actual"] == 500.0
    assert d06["cost_types"]["material"] == 364.0 and d06["cost_types"]["labor"] == 300.0 and d31["cost_types"]["equipment"] == 500.0
    assert S["cost_types"]["material"]["actual"] == 364.0 and S["cost_types"]["labor"]["actual"] == 300.0
    assert S["cost_types"]["equipment"]["actual"] == 500.0 and S["cost_types"]["material"]["budget"] == 455.0
    # division 06 budget = the 455 takeoff line; remaining / variance / % spent come off the same numbers
    assert d06["revised_budget"] == 455.0 and d06["remaining"] == pytest.approx(455.0 - 664.0)
    assert d06["projected_final_cost"] == 664.0 and d06["variance"] == pytest.approx(455.0 - 664.0)
    assert d06["percent_spent"] == pytest.approx(round(664 / 455 * 100, 1)) and d06["alert"] == "over_budget"
    assert d31["revised_budget"] == 0 and d31["alert"] == "over_budget"
    # drill-down item carries every field the UI needs for Edit / Delete
    it = next(i for i in d06["items"] if i.get("entry_id") == act["id"])
    assert it["source"] == "manual_entry" and it["source_label"] == "Manual Entry" and it["bucket"] == "actual" and it["amount"] == 364.0
    assert it["quantity"] == 8 and it["unit"] == "EA" and it["unit_cost"] == 45.5 and it["vendor_name"] == "Gulf Lumber"
    assert it["invoice_number"] == "GL-1001" and it["notes"] == "delivered" and it["subcode_id"] == sc["id"] and it["date"] == "2026-12-02"
    assert it["entry_kind"] == "actual" and it["cost_type"] == "material" and it["csi_division"] == "06"
    # sub-code breakdown inside the division
    assert d06["sub_codes"] == d06["subcodes"]
    row = next(x for x in d06["sub_codes"] if x["id"] == sc["id"])
    assert row["budget"] == 1455.0 and row["manual_budget"] == 455.0 and row["actual"] == 364.0
    assert row["remaining"] == pytest.approx(1091.0) and row["variance"] == pytest.approx(1091.0) and row["entry_count"] == 2
    assert row["percent_spent"] == pytest.approx(round(364 / 1455 * 100, 1))
    # budget lines are itemised separately and never mixed into the actual cost entries
    assert [b["entry_id"] for b in d06["budget_items"]] == [bud["id"]] and d06["budget_items"][0]["bucket"] == "budget"
    assert d06["budget_item_count"] == 1 and d06["budget_items_total"] == 455.0 and d06["manual_budget"] == 455.0
    assert all(i["bucket"] != "budget" for i in d06["items"])
    # filters
    mat = _ledger(client, job, cost_type="material")
    assert [i["entry_id"] for d in mat["divisions"] for i in d["items"] if i["source"] == "manual_entry"] == [act["id"]]
    assert [b["entry_id"] for d in mat["divisions"] for b in d["budget_items"]] == [bud["id"]]
    labl = _ledger(client, job, cost_type="labor")
    assert [i["entry_id"] for d in labl["divisions"] for i in d["items"]] == [lab["id"]] and not any(d["budget_items"] for d in labl["divisions"])
    man = _ledger(client, job, source="manual_entry")
    assert {i["entry_id"] for d in man["divisions"] for i in d["items"]} == {act["id"], lab["id"], eq["id"]}
    assert not any(d["items"] for d in _ledger(client, job, source="receipt")["divisions"])
    assert [i["entry_id"] for d in _ledger(client, job, q="skid")["divisions"] for i in d["items"]] == [eq["id"]]
    # WIP: cost-to-cost on the same numbers
    wip = client.get(f"/v1/jobs/{job}/accounting/wip").json()
    projected = S["projected_final_cost"]
    assert wip["actual_cost"] == pytest.approx(1164.0) and projected == pytest.approx(max(455.0, 664.0) + 500.0)
    pct = min(1164.0 / projected, 1.0)
    assert wip["percent_complete"] == pytest.approx(round(pct * 100, 1), abs=0.1)
    assert wip["earned_revenue"] == pytest.approx(round(100000 * pct, 2), abs=0.01)
    assert wip["estimated_gross_profit"] == pytest.approx(100000 - projected) and wip["gross_margin_pct"] == pytest.approx(round((100000 - projected) / 1000, 1))
    co = client.get("/v1/accounting/wip").json()
    row_ = next(r for r in co["jobs"] if r["job_id"] == job)
    assert row_["actual_cost"] == pytest.approx(1164.0) and row_["earned_revenue"] == wip["earned_revenue"]
    assert co["totals"]["actual_cost"] == pytest.approx(sum(r["actual_cost"] for r in co["jobs"]))
    # CSV export carries the manual lines (qty / unit / unit cost / invoice) for actuals and budget lines
    text = client.get(f"/v1/jobs/{job}/accounting/ledger.csv").text
    rows = list(csv.reader(io.StringIO(text)))
    assert rows[0][-4:] == ["Quantity", "Unit", "Unit Cost", "Invoice #"]
    data = [r for r in rows[1:] if r and r[0] not in ("TOTALS", "")]
    mine = {r[13]: r for r in data if r[3] == "Manual Entry"}
    assert len(mine) == 4 and len(data) == 4
    a_row = next(r for r in data if r[6] == act["description"] and r[10] == "actual")
    assert a_row[11] == "364.00" and a_row[14:] == ["8", "EA", "45.5", "GL-1001"] and a_row[8].endswith("Subfloor")
    b_row = next(r for r in data if r[10] == "budget")
    assert b_row[11] == "455.00" and b_row[3] == "Manual Entry"
    actual_sum = sum(float(r[11]) for r in data if r[10] == "actual")
    assert actual_sum == pytest.approx(S["actual"])
    labs = list(csv.reader(io.StringIO(client.get(f"/v1/jobs/{job}/accounting/ledger.csv", params={"cost_type": "labor"}).text)))
    assert all(r[7] == "labor" for r in labs[1:] if r and r[0] not in ("TOTALS", ""))

    # editing / deleting moves every number straight away
    client.patch(f"/v1/accounting/cost-entries/{act['id']}", json={"quantity": 2})
    assert _div(_ledger(client, job), "06")["actual"] == pytest.approx(91.0 + 300.0)
    client.delete(f"/v1/accounting/cost-entries/{lab['id']}")
    client.delete(f"/v1/accounting/cost-entries/{eq['id']}")
    led2 = _ledger(client, job)
    assert led2["summary"]["actual"] == pytest.approx(91.0) and _div(led2, "31") is None
    assert client.get(f"/v1/jobs/{job}/accounting/wip").json()["actual_cost"] == pytest.approx(91.0)


def test_budget_entries_add_to_division_budget_without_clobbering_jobtread(client):
    job = _job(client, job_number="HB-2", name="JobTread Budget Job")
    with _db() as s:
        s.add(m.JobBudgetLine(company_id=1, job_id=job, csi_code="06", description="JobTread Materials", budget_amount=Decimal("5000.00"),
                              source="jobtread", external_ref=f"jobtread:{job}:06:Materials"))
        s.add(m.JobBudgetLine(company_id=1, job_id=job, csi_code="06", description="CO budget", budget_amount=Decimal("700.00"),
                              source="change_order"))
        s.commit()
    base = _div(_ledger(client, job), "06")
    assert base["original_budget"] == 5000.0 and base["approved_changes"] == 700.0 and base["revised_budget"] == 5700.0
    e1 = _post(client, job, entry_kind="budget", quantity=100, unit="SF", unit_cost=2.5, description="Underlayment").json()      # 250
    e2 = _post(client, job, entry_kind="budget", cost_type="labor", quantity=8, unit="HR", unit_cost=40, description="Install").json()  # 320
    led = _ledger(client, job)
    d = _div(led, "06")
    assert d["revised_budget"] == pytest.approx(5700.0 + 570.0) and d["original_budget"] == pytest.approx(5570.0)
    assert d["approved_changes"] == 700.0 and d["manual_budget"] == 570.0 and d["actual"] == 0
    assert led["summary"]["revised_budget"] == pytest.approx(5700.0 + 570.0) and led["summary"]["cost_types"]["labor"]["budget"] == 320.0
    assert d["remaining"] == pytest.approx(6270.0) and d["percent_spent"] == 0.0
    with _db() as s:                                                 # JobTread line untouched in the database
        jt = s.query(m.JobBudgetLine).filter_by(job_id=job, source="jobtread").one()
        assert jt.budget_amount == Decimal("5000.00")
    client.delete(f"/v1/accounting/cost-entries/{e1['id']}")
    client.delete(f"/v1/accounting/cost-entries/{e2['id']}")
    d = _div(_ledger(client, job), "06")
    assert d["revised_budget"] == 5700.0 and d["manual_budget"] == 0 and d["budget_items"] == []
    # budget entry for a division with no other budget still shows up
    _post(client, job, division_code="22", entry_kind="budget", description="Water heater", quantity=1, unit_cost=900)
    d22 = _div(_ledger(client, job), "22")
    assert d22["revised_budget"] == 900.0 and d22["budget_item_count"] == 1 and d22["items"] == []


def test_entries_in_other_jobs_and_deleted_subcode(client):
    j2 = _job(client, job_number="HB-3", name="Second")
    sc = client.post("/v1/jobs/1/subcodes", json={"csi_division": "06", "name": "Trim"}).json()
    e = _post(client, 1, sub_code_id=sc["id"]).json()
    _post(client, j2)
    assert _div(_ledger(client, j2), "06")["actual"] == 455.0
    before = _div(_ledger(client, 1), "06")["actual"]
    assert client.delete(f"/v1/subcodes/{sc['id']}").status_code == 200       # entry is detached, never deleted
    got = client.get("/v1/accounting/jobs/1/cost-entries").json()
    mine = next(x for x in got if x["id"] == e["id"])
    assert mine["sub_code_id"] is None and mine["total_cost"] == 455.0
    assert _div(_ledger(client, 1), "06")["actual"] == before
    assert _div(_ledger(client, j2), "06")["actual"] == 455.0


# ----------------------------------------------------------------------------- RBAC
def test_cost_entries_rbac(login, seeded):
    body = {"division_code": "06", "description": "Plywood", "quantity": 2, "unit_cost": 10}
    for role in ("superintendent", "field"):
        c = login(role)
        assert c.get("/v1/accounting/jobs/1/cost-entries").status_code == 403, role
        assert c.post("/v1/accounting/jobs/1/cost-entries", json=body).status_code == 403, role
        assert c.patch("/v1/accounting/cost-entries/1", json={"notes": "x"}).status_code == 403, role
        assert c.delete("/v1/accounting/cost-entries/1").status_code == 403, role
    made = []
    for role in ("owner", "pm", "bookkeeper"):
        c = login(role)
        assert c.get("/v1/accounting/jobs/1/cost-entries").status_code == 200, role
        r = c.post("/v1/accounting/jobs/1/cost-entries", json=body)
        assert r.status_code == 201, (role, r.text)
        eid = r.json()["id"]
        assert c.patch(f"/v1/accounting/cost-entries/{eid}", json={"quantity": 3}).json()["total_cost"] == 30.0
        made.append(eid)
    c = login("owner")
    for eid in made:
        assert c.delete(f"/v1/accounting/cost-entries/{eid}").status_code == 200
    with _db() as s:                                       # a locked-out role can't touch an existing entry either
        e = m.CostCodeEntry(company_id=1, job_id=1, division_code="06", description="x", total_cost=Decimal("5"))
        s.add(e)
        s.commit()
        eid = e.id
    f = login("field")
    assert f.patch(f"/v1/accounting/cost-entries/{eid}", json={"notes": "hack"}).status_code == 403
    assert f.delete(f"/v1/accounting/cost-entries/{eid}").status_code == 403
    from backend.api.main import app
    with TestClient(app) as anon:
        assert anon.get("/v1/accounting/jobs/1/cost-entries").status_code == 401
        assert anon.post("/v1/accounting/jobs/1/cost-entries", json=body).status_code == 401


def test_subcontractor_blocked_from_cost_entries(login, seeded):
    from backend import auth
    with _db() as s:
        auth.create_user(s, 1, username="sub@p16.test", password="Sub-P16-2026!", role="subcontractor", display_name="Acme", actor="test")
        s.commit()
    from backend.api.main import app
    with TestClient(app) as c:
        assert c.post("/v1/auth/login", json={"username": "sub@p16.test", "password": "Sub-P16-2026!"}).status_code == 200
        assert c.get("/v1/accounting/jobs/1/cost-entries").status_code == 403
        assert c.post("/v1/accounting/jobs/1/cost-entries", json={"division_code": "06", "description": "x"}).status_code == 403
        assert c.delete("/v1/accounting/cost-entries/1").status_code == 403


# ----------------------------------------------------------------------------- migration (SQLite here; PostgreSQL = same DDL via create_all)
def test_startup_creates_cost_code_entries_without_data_loss(tmp_path):
    from sqlalchemy import create_engine, inspect, text
    url = f"sqlite:///{tmp_path / 'v8.db'}"
    from backend.database import init_engine
    init_engine(url)                                              # a v8.0.0-shaped database ...
    e0 = create_engine(url)
    with e0.begin() as c:
        c.execute(text("DROP TABLE cost_code_entries"))           # ... which never had the Phase 16 table
        c.execute(text("INSERT INTO companies (id, name, state, settings, created_at) VALUES (1, 'Calhoun & Co', 'MS', '{}', '2026-01-01 00:00:00')"))
    e0.dispose()
    e2 = init_engine(url)
    insp = inspect(e2)
    assert insp.has_table("cost_code_entries")
    cols = {c["name"] for c in insp.get_columns("cost_code_entries")}
    assert {"id", "job_id", "division_code", "sub_code_id", "entry_kind", "cost_type", "description", "quantity", "unit", "unit_cost",
            "total_cost", "vendor_name", "invoice_number", "entry_date", "notes", "created_by", "created_at", "updated_at"} <= cols
    idx = {c for i in insp.get_indexes("cost_code_entries") for c in i["column_names"]}
    assert {"job_id", "division_code"} <= idx
    init_engine(url)                                              # idempotent second start
    with e2.connect() as c:
        assert c.execute(text("SELECT name FROM companies WHERE id = 1")).scalar() == "Calhoun & Co"


def test_postgres_ddl_compiles_for_cost_code_entries():
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.schema import CreateTable
    ddl = str(CreateTable(m.CostCodeEntry.__table__).compile(dialect=postgresql.dialect()))
    assert "CREATE TABLE cost_code_entries" in ddl and "FLOAT" in ddl.upper() or "DOUBLE" in ddl.upper()
    assert "REFERENCES jobs" in ddl and "REFERENCES cost_subcodes" in ddl and "total_cost NUMERIC(14, 2)" in ddl


# ----------------------------------------------------------------------------- frontend + version
def test_frontend_cost_entry_ui_wiring():
    html = (FRONTEND / "index.html").read_text()
    for frag in ('id="acctAddEntry"', "+ Add Material / Cost", 'id="acctEntryDlg"', 'id="acctEntryForm"', 'data-kind="actual"',
                 'data-kind="budget"', "Actual Cost", "Budget / Takeoff Item", 'name="division_code"', 'name="sub_code_id"', 'name="cost_type"',
                 'name="description"', 'name="quantity"', 'name="unit"', 'name="unit_cost"', 'id="aeTotal"', 'name="vendor_name"',
                 'name="entry_date"', 'name="invoice_number"', 'name="notes"', 'id="acctScDlg"'):
        assert frag in html, frag
    js = (FRONTEND / "accounting.js").read_text()
    for u in ("EA", "SF", "LF", "CY", "TON", "HR", "DAY", "LS", "BF", "GAL", "BOX", "LOAD"):
        assert f'"{u}"' in js, u
    for frag in ("/v1/accounting/jobs/", "/cost-entries", "/v1/accounting/cost-entries/", "data-add-item", "data-add-sc", "data-edit-entry",
                 "data-del-entry", "+ Add Item", "+ Sub-Code", "Budget / Takeoff Items", "Actual Cost Entries", "manual_entry", "sub_codes",
                 "stopPropagation", "A.open.add(", "afterChange", "+ New Sub-Code", "renderWip", "calcTotal"):
        assert frag in js, frag
    assert "Add Another" in html
    sw = (FRONTEND / "sw.js").read_text()
    assert 'const VERSION = "co-shell-v8.54.0"' in sw and '"/accounting.js"' in sw


def test_phase16_styles_use_theme_variables_and_every_theme_defines_them():
    css = (FRONTEND / "styles.css").read_text()
    block = css[css.index("/* Phase 16 (v8.1.0)"):]
    assert "var(--" in block and not re.search(r"#[0-9a-fA-F]{3,6}\b", block), "use themes.css variables, not hard-coded colors"
    used = set(re.findall(r"var\((--[a-z0-9-]+)\)", block))
    themes = (FRONTEND / "themes.css").read_text()
    parts = re.split(r'(?=html\[data-theme=)', themes)
    defs = [p for p in parts if p.startswith("html[data-theme=") and "--bg:" in p]
    assert len(defs) >= 6                                                             # calhoun + 5 others
    for part in defs:
        for v in used:
            assert v + ":" in part, (part[:30], v)


def test_version_810(client):
    from backend import __version__
    assert __version__ == "8.54.0" and client.get("/health").json()["version"] == "8.54.0"
    assert 'version = "8.54.0"' in (ROOT / "pyproject.toml").read_text()
