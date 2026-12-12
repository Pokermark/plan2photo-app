"""Phase 3: logins + RBAC, change orders, subcontracts/draws, PWA endpoints, new MCP tools."""
import csv
import io
import json
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from tests.conftest import division

PW = {"owner": ("owner@demo.local", "Demo-Owner-2026"), "pm": ("pm@demo.local", "Demo-PM-2026"),
      "bookkeeper": ("bookkeeper@demo.local", "Demo-Books-2026"),
      "superintendent": ("super@demo.local", "Demo-Super-2026"), "field": ("field@demo.local", "Demo-Field-2026")}


def tax(x):  # independent MS contractor's tax reference: commercial over $10k -> x * 0.0362694
    x = Decimal(str(x))
    return float((x * Decimal("0.0362694")).quantize(Decimal("0.01"))) if x > 10000 else 0.0


@pytest.fixture()
def app_auth(seeded, monkeypatch):
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "true")
    from backend.api.main import app
    return app


@pytest.fixture()
def login(app_auth):
    clients = []

    def _login(role):
        c = TestClient(app_auth)
        c.__enter__()
        clients.append(c)
        u, pw = PW[role]
        r = c.post("/v1/auth/login", json={"username": u, "password": pw})
        assert r.status_code == 200, r.text
        return c
    yield _login
    for c in clients:
        c.__exit__(None, None, None)


@pytest.fixture()
def anon(app_auth):
    with TestClient(app_auth) as c:
        yield c


# ============================================================================= auth basics
def test_password_hashing():
    from backend.auth import hash_password, verify_password
    a, b = hash_password("Correct-Horse-1"), hash_password("Correct-Horse-1")
    assert a != b and a.startswith("scrypt$16384$8$1$")          # random salt per hash
    assert verify_password("Correct-Horse-1", a) and not verify_password("correct-horse-1", a)
    assert not verify_password("x", "garbage") and "Correct-Horse-1" not in a


def test_login_logout_me_and_cookie(anon):
    assert anon.get("/v1/jobs").status_code == 401
    assert anon.get("/health").status_code == 200 and anon.get("/health").json()["auth_required"] is True
    cfg = anon.get("/v1/auth/config").json()
    assert cfg["auth_required"] and {d["role"] for d in cfg["demo_accounts"]} == set(PW)
    assert anon.post("/v1/auth/login", json={"username": "owner@demo.local", "password": "nope-nope-1"}).status_code == 401
    r = anon.post("/v1/auth/login", json={"username": "Owner@Demo.Local", "password": "Demo-Owner-2026"})
    assert r.status_code == 200 and "token" not in r.json()
    sc = r.headers["set-cookie"].lower()
    assert "co_session=" in sc and "httponly" in sc and "samesite=lax" in sc
    me = anon.get("/v1/auth/me").json()
    assert me["role"] == "owner" and me["display_name"] == "Dana Whitfield" and "users.manage" in me["permissions"]
    assert anon.get("/v1/jobs").status_code == 200
    assert anon.post("/v1/auth/logout").json()["revoked"] is True
    assert anon.get("/v1/auth/me").status_code == 401


def test_bearer_token_and_revocation(anon):
    tok = anon.post("/v1/auth/login", json={"username": "pm@demo.local", "password": "Demo-PM-2026",
                                            "issue_token": True}).json()["token"]
    anon.cookies.clear()
    h = {"Authorization": f"Bearer {tok}"}
    assert anon.get("/v1/auth/me", headers=h).json()["role"] == "pm"
    anon.post("/v1/auth/logout", headers=h)
    assert anon.get("/v1/auth/me", headers=h).status_code == 401


def test_login_rate_limit(anon):
    for _ in range(5):
        assert anon.post("/v1/auth/login", json={"username": "field@demo.local", "password": "wrong-pass"}).status_code == 401
    assert anon.post("/v1/auth/login", json={"username": "field@demo.local", "password": "Demo-Field-2026"}).status_code == 429


def test_api_key_service_auth_still_works(anon, monkeypatch, seeded):
    monkeypatch.setenv("CONTRACTOR_OPS_API_KEY", "svc-key-123")
    assert anon.get("/v1/jobs").status_code == 401
    assert anon.get("/v1/jobs", headers={"X-API-Key": "bad"}).status_code == 401
    r = anon.get(f"/v1/jobs/{seeded['biloxi_job_id']}/costing", headers={"X-API-Key": "svc-key-123"})
    assert r.status_code == 200 and "contract" in r.json()["summary"]


def test_user_locked_to_own_company(login, seeded):
    c = login("owner")
    assert c.get("/v1/jobs", headers={"X-Company-Id": "999"}).status_code == 403
    assert [x["id"] for x in c.get("/v1/companies").json()] == [seeded["company_id"]]
    assert c.post("/v1/companies", json={"name": "Other Co"}).status_code == 403


# ============================================================================= RBAC
def test_field_role_restrictions(login, seeded):
    c = login("field")
    jid = seeded["biloxi_job_id"]
    for url in (f"/v1/jobs/{jid}/costing", "/v1/employees", f"/v1/exports/jobtread/{jid}",
                f"/v1/exports/quickbooks/{jid}", "/v1/change-orders", "/v1/subcontracts", "/v1/approvals/pending",
                "/v1/audit-log", "/v1/crew", "/v1/auth/users", "/v1/jobs/overview", f"/v1/jobs/{jid}/budget-lines"):
        assert c.get(url).status_code == 403, url
    assert c.post("/v1/receipts/1/status", json={"status": "approved"}).status_code == 403
    assert c.patch("/v1/receipts/1/status", json={"status": "approved"}).status_code == 403
    assert c.post("/v1/timesheets/1/status", json={"status": "approved"}).status_code == 403
    jobs = c.get("/v1/jobs").json()
    assert jobs and all("pre_tax_contract_amount" not in j and "revised_total_contract" not in j for j in jobs)
    assert c.get("/v1/receipts").json() == []                          # seeded receipts aren't theirs
    assert c.get("/v1/receipts/1").status_code == 404
    r = c.post("/v1/receipts", data={"job_id": jid, "csi_code": "06", "vendor": "Gulf Coast Lumber", "amount": "41.20",
                                     "receipt_date": "2026-12-10", "submitted_by": "Somebody Else"})
    assert r.status_code == 201 and r.json()["submitted_by"] == "Luis Ortega"
    mine = c.get("/v1/receipts").json()
    assert [x["id"] for x in mine] == [r.json()["id"]] and c.get(f"/v1/receipts/{r.json()['id']}").status_code == 200
    emp = seeded["employee_ids"]
    body = {"job_id": jid, "csi_code": "06", "work_date": "2026-12-10", "regular_hours": 8}
    assert c.post("/v1/timesheets", json=body | {"employee_id": emp["Jamal Carter"]}).status_code == 403
    t = c.post("/v1/timesheets", json=body | {"employee_id": emp["Luis Ortega"]})
    assert t.status_code == 201 and "labor_cost" not in t.json() and "hourly_rate_snapshot" not in t.json()
    ts = c.get("/v1/timesheets").json()
    assert ts and {x["employee_id"] for x in ts} == {emp["Luis Ortega"]} and all("labor_cost" not in x for x in ts)


def test_superintendent_role(login, seeded):
    c = login("superintendent")
    jid = seeded["biloxi_job_id"]
    cost = c.get(f"/v1/jobs/{jid}/costing").json()
    s = cost["summary"]
    assert "budget" in s and "contract" not in s and "projected_gross_profit_at_budget" not in s
    assert "pre_tax_contract_amount" not in cost["job"]
    assert c.get("/v1/employees").status_code == 403
    crew = c.get("/v1/crew").json()
    assert crew and all(set(x) == {"id", "name", "role", "active"} for x in crew)
    assert c.get("/v1/change-orders").status_code == 403 and c.get("/v1/exports/jobtread/1").status_code == 403
    subs = c.get("/v1/subcontracts", params={"job_id": jid}).json()
    assert len(subs) == 3
    d = c.post(f"/v1/subcontracts/{subs[0]['id']}/draws", json={"gross_amount": "500"})
    assert d.status_code == 201
    assert c.post(f"/v1/draws/{d.json()['id']}/status", json={"status": "approved"}).status_code == 403
    assert c.post("/v1/subcontracts", json={"job_id": jid, "csi_code": "09", "subcontractor_name": "X",
                                            "contract_amount": "100"}).status_code == 403
    ts = c.post("/v1/timesheets", json={"job_id": jid, "csi_code": "01", "work_date": "2026-12-10", "regular_hours": 8,
                                        "employee_id": seeded["employee_ids"]["Tyler Nguyen"]})
    assert ts.status_code == 201 and "labor_cost" not in ts.json()
    assert c.get("/v1/auth/users").status_code == 403


def test_bookkeeper_role(login, seeded):
    c = login("bookkeeper")
    jid = seeded["biloxi_job_id"]
    assert "contract" in c.get(f"/v1/jobs/{jid}/costing").json()["summary"]
    assert c.get(f"/v1/exports/jobtread/{jid}").status_code == 200
    assert c.get("/v1/employees").status_code == 200
    pend = c.get("/v1/approvals/pending").json()
    assert pend["counts"]["draws"] == 1 and pend["counts"]["change_orders"] == 1
    rid = pend["receipts"][0]["id"]
    r = c.post(f"/v1/receipts/{rid}/status", json={"status": "approved", "reviewed_by": "Spoofed Name"})
    assert r.status_code == 200 and r.json()["approved_by"] == "Karen Pierce"
    assert c.post(f"/v1/timesheets/{pend['timesheets'][0]['id']}/status", json={"status": "approved"}).status_code == 403
    assert c.get("/v1/change-orders").status_code == 200
    assert c.post("/v1/change-orders", json={"job_id": jid, "title": "x", "pre_tax_amount": "100"}).status_code == 403
    assert c.post(f"/v1/draws/{pend['draws'][0]['id']}/status", json={"status": "approved"}).status_code == 200
    line = c.get(f"/v1/jobs/{jid}/budget-lines").json()[0]
    assert c.delete(f"/v1/jobs/{jid}/budget-lines/{line['id']}").status_code == 403
    assert c.patch(f"/v1/jobs/{jid}", json={"name": "x"}).status_code == 403
    assert c.get("/v1/auth/users").status_code == 403


def test_user_management(login, seeded):
    pm = login("pm")
    emp = seeded["employee_ids"]
    users = pm.get("/v1/auth/users").json()
    assert len(users) == 5 and all("password_hash" not in u for u in users)
    assert pm.post("/v1/auth/users", json={"username": "boss2@demo.local", "password": "Long-Enough-1",
                                           "role": "owner"}).status_code == 403
    assert pm.post("/v1/auth/users", json={"username": "nolink@demo.local", "password": "Long-Enough-1",
                                           "role": "field"}).status_code == 422
    r = pm.post("/v1/auth/users", json={"username": "jamal@demo.local", "password": "Long-Enough-1", "role": "field",
                                        "employee_id": emp["Jamal Carter"]})
    assert r.status_code == 201 and r.json()["display_name"] == "Jamal Carter"
    assert pm.post("/v1/auth/users", json={"username": "jamal@demo.local", "password": "Long-Enough-1", "role": "field",
                                           "employee_id": emp["Jamal Carter"]}).status_code == 409
    owner_id = next(u["id"] for u in users if u["role"] == "owner")
    assert pm.patch(f"/v1/auth/users/{owner_id}", json={"active": False}).status_code == 403
    owner = login("owner")
    assert owner.post("/v1/auth/users", json={"username": "boss2@demo.local", "password": "Long-Enough-1",
                                              "role": "owner"}).status_code == 201
    # deactivated user can't sign in; existing sessions revoked
    pm.patch(f"/v1/auth/users/{r.json()['id']}", json={"active": False})
    from backend.api.main import app
    with TestClient(app) as c:
        assert c.post("/v1/auth/login", json={"username": "jamal@demo.local", "password": "Long-Enough-1"}).status_code == 401


# ============================================================================= change orders
def test_seeded_change_orders_and_revised_contract(login, seeded):
    c = login("owner")
    jid = seeded["biloxi_job_id"]
    k = c.get(f"/v1/jobs/{jid}/contract").json()
    assert k["original_pre_tax"] == 486500.0 and k["original_ms_tax"] == 17645.06
    assert k["approved_co_pre_tax"] == 14300.0 and k["revised_pre_tax"] == 500800.0
    assert k["revised_ms_tax"] == 18163.72 == tax(500800) and k["revised_total"] == 518963.72
    cos = {x["co_number"]: x for x in k["change_orders"]}
    assert cos["CO-001"]["ms_contractors_tax"] == round(tax(505000) - tax(486500), 2) == 670.99
    assert cos["CO-002"]["ms_contractors_tax"] == round(tax(500800) - tax(505000), 2) == -152.33
    assert round(17645.06 + 670.99 - 152.33, 2) == k["revised_ms_tax"]          # exact to the penny
    assert cos["CO-003"]["status"] == "submitted" and cos["CO-003"]["tax_basis"].startswith("projected")
    job = c.get(f"/v1/jobs/{jid}").json()
    assert job["revised_total_contract"] == 518963.72 and job["pending_co_count"] == 1
    s = c.get(f"/v1/jobs/{jid}/costing").json()["summary"]
    assert s["budget"] == 383600.0 and s["budget_change_orders"] == 11100.0 and s["contract"]["revised_pre_tax"] == 500800.0
    assert s["divisions_over_budget"] == 1 and s["divisions_warning"] == 1          # seed alerts unchanged
    o = c.get(f"/v1/jobs/{seeded['ocean_springs_job_id']}/contract").json()
    assert o["revised_pre_tax"] == 436000.0 and o["revised_ms_tax"] == 0 and o["change_orders"][0]["ms_contractors_tax"] == 0


def test_change_order_lifecycle_commercial(login, seeded):
    c = login("pm")
    jid = seeded["biloxi_job_id"]
    pv = c.get("/v1/change-orders/preview", params={"job_id": jid, "pre_tax_amount": "10000"}).json()
    assert pv["ms_contractors_tax"] == round(tax(510800) - tax(500800), 2) == 362.69
    r = c.post("/v1/change-orders", json={"job_id": jid, "title": "Add canopy lighting", "pre_tax_amount": "10000",
                                          "csi_code": "26", "budget_adjustment": "7500"})
    assert r.status_code == 201
    co = r.json()
    assert co["co_number"] == "CO-004" and co["status"] == "draft" and co["ms_contractors_tax"] == 362.69
    assert co["total_amount"] == 10362.69
    before = division(c.get(f"/v1/jobs/{jid}/costing").json(), "26")["budget"]
    assert c.patch(f"/v1/change-orders/{co['id']}", json={"pre_tax_amount": "12000"}).json()["ms_contractors_tax"] == \
        round(tax(512800) - tax(500800), 2)
    assert c.post(f"/v1/change-orders/{co['id']}/status", json={"status": "submitted"}).json()["status"] == "submitted"
    a = c.post(f"/v1/change-orders/{co['id']}/status", json={"status": "approved", "approved_by": "Spoof"}).json()
    assert a["status"] == "approved" and a["approved_by"] == "Mike Broussard" and a["approved_at"]
    assert a["ms_contractors_tax"] == round(tax(512800) - tax(500800), 2) and a["tax_basis"] == "frozen at approval"
    k = c.get(f"/v1/jobs/{jid}/contract").json()
    assert k["revised_pre_tax"] == 512800.0 and k["revised_ms_tax"] == tax(512800)
    assert division(c.get(f"/v1/jobs/{jid}/costing").json(), "26")["budget"] == before + 7500
    lines = [x for x in c.get(f"/v1/jobs/{jid}/budget-lines").json() if x["description"].startswith("CO-004")]
    assert len(lines) == 1 and lines[0]["source"] == "change_order"
    assert c.post(f"/v1/change-orders/{co['id']}/status", json={"status": "rejected"}).status_code == 409
    assert c.patch(f"/v1/change-orders/{co['id']}", json={"title": "x"}).status_code == 409
    rj = c.post("/v1/change-orders", json={"job_id": jid, "title": "Rejected one", "pre_tax_amount": "5000"}).json()
    c.post(f"/v1/change-orders/{rj['id']}/status", json={"status": "rejected", "note": "Owner declined"})
    assert c.get(f"/v1/jobs/{jid}/contract").json()["revised_pre_tax"] == 512800.0
    assert c.post("/v1/change-orders", json={"job_id": jid, "title": "x", "pre_tax_amount": "0"}).status_code == 422
    assert c.post("/v1/change-orders", json={"job_id": jid, "title": "x", "pre_tax_amount": "5",
                                             "budget_adjustment": "5"}).status_code == 422


def test_change_order_threshold_and_deductive(login):
    c = login("owner")
    j = c.post("/v1/jobs", json={"job_number": "T-1", "name": "Small commercial", "project_type": "commercial",
                                 "pre_tax_contract_amount": "9000"}).json()
    assert j["ms_contractors_tax"] == 0
    up = c.post("/v1/change-orders", json={"job_id": j["id"], "title": "Add scope", "pre_tax_amount": "2000"}).json()
    assert up["ms_contractors_tax"] == tax(11000) == 398.96          # whole revised contract becomes taxable
    c.post(f"/v1/change-orders/{up['id']}/status", json={"status": "approved"})
    dn = c.post("/v1/change-orders", json={"job_id": j["id"], "title": "Deduct", "pre_tax_amount": "-1500"}).json()
    assert dn["ms_contractors_tax"] == -398.96 and dn["total_amount"] == -1898.96
    c.post(f"/v1/change-orders/{dn['id']}/status", json={"status": "approved"})
    k = c.get(f"/v1/jobs/{j['id']}/contract").json()
    assert k["revised_pre_tax"] == 9500.0 and k["revised_ms_tax"] == 0 and k["revised_total"] == 9500.0
    big = c.post("/v1/change-orders", json={"job_id": j["id"], "title": "Too big", "pre_tax_amount": "-9600"})
    assert big.status_code == 422
    r = c.post("/v1/jobs", json={"job_number": "T-2", "name": "House", "project_type": "residential",
                                 "pre_tax_contract_amount": "250000"}).json()
    rco = c.post("/v1/change-orders", json={"job_id": r["id"], "title": "Deduct", "pre_tax_amount": "-8000"}).json()
    assert rco["ms_contractors_tax"] == 0 and rco["total_amount"] == -8000.0


# ============================================================================= subs & draws
def test_seeded_subs_in_costing(login, seeded):
    c = login("owner")
    jid = seeded["biloxi_job_id"]
    cost = c.get(f"/v1/jobs/{jid}/costing").json()
    d21, d23, d26 = (division(cost, x) for x in ("21", "23", "26"))
    assert d21["actual_subs"] == {"approved": 6320.0, "pending": 4740.0, "total": 11060.0} and d21["sub_committed"] == 15800.0
    assert d21["total_actual"] == 11060.0 and d21["sub_unbilled"] == 4740.0
    assert d23["actual_subs"]["approved"] == 13350.0                     # paid counts as approved
    assert d26["sub_committed"] == 44800.0 and d26["sub_unbilled"] == 44800.0
    assert d26["projected_cost"] == round(d26["total_actual"] + 44800, 2) and d26["projected_alert"] == "warning"
    s = cost["summary"]
    m_, l_, sb = s["actual_materials"]["total"], s["actual_labor"]["total"], s["actual_subs"]["total"]
    assert sb == 24410.0 and s["total_actual"] == round(m_ + l_ + sb, 2)
    assert s["sub_committed"] == 105100.0 and s["sub_retainage_held"] == 1967.0
    subs = {x["subcontractor_name"].split(" (")[0]: x for x in c.get("/v1/subcontracts", params={"job_id": jid}).json()}
    fire = subs["Coastal Fire Protection"]
    assert fire["billed_to_date"] == 11060.0 and fire["balance_to_finish"] == 4740.0 and fire["retainage_held_to_date"] == 632.0
    o = c.get("/v1/subcontracts", params={"job_id": seeded["ocean_springs_job_id"]}).json()[0]
    assert o["retainage_pct"] == 0 and o["retainage_held_to_date"] == 0
    rows = list(csv.DictReader(io.StringIO(c.get(f"/v1/exports/jobtread/{jid}").text)))
    by = {r["Cost Code"]: r for r in rows}
    assert by["21"]["Actual Subs"] == "6320.00" and by["21"]["Actual Total"] == "6320.00"   # approved basis
    qb = c.get(f"/v1/exports/quickbooks/{jid}", params={"kind": "sub_draws"}).text.splitlines()
    assert qb[0].startswith("Bill Date,Vendor") and len(qb) == 3                           # approved + paid only


def test_draw_retainage_and_workflow(login, seeded):
    c = login("pm")
    jid = seeded["biloxi_job_id"]
    s = c.post("/v1/subcontracts", json={"job_id": jid, "csi_code": "09", "subcontractor_name": "Coast Drywall",
                                         "contract_amount": "20000"}).json()
    assert s["retainage_pct"] == 10.0                                     # commercial default
    d = c.post(f"/v1/subcontracts/{s['id']}/draws", json={"gross_amount": "1234.56", "invoice_date": "2026-12-10"}).json()
    assert d["draw_number"] == 1 and d["retainage_held"] == 123.46 and d["net_payable"] == 1111.10 and d["status"] == "pending"
    assert c.post(f"/v1/subcontracts/{s['id']}/draws", json={"gross_amount": "18800"}).status_code == 422  # over-bill
    assert c.post(f"/v1/draws/{d['id']}/status", json={"status": "paid"}).status_code == 409
    assert c.post(f"/v1/draws/{d['id']}/status", json={"status": "approved"}).json()["approved_by"] == "Mike Broussard"
    assert c.post(f"/v1/draws/{d['id']}/status", json={"status": "paid"}).json()["paid_at"]
    assert c.post(f"/v1/draws/{d['id']}/status", json={"status": "pending"}).status_code == 409
    d2 = c.post(f"/v1/subcontracts/{s['id']}/draws", json={"gross_amount": "500"}).json()
    assert d2["draw_number"] == 2
    c.post(f"/v1/draws/{d2['id']}/status", json={"status": "flagged", "note": "No lien waiver"})
    div = division(c.get(f"/v1/jobs/{jid}/costing").json(), "09")
    assert div["actual_subs"]["approved"] == 1234.56 and div["actual_subs"]["pending"] == 0 and div["flagged_amount"] >= 500
    res = c.post("/v1/subcontracts", json={"job_id": seeded["ocean_springs_job_id"], "csi_code": "26",
                                           "subcontractor_name": "Res Electric", "contract_amount": "9000"}).json()
    assert res["retainage_pct"] == 0.0
    custom = c.post("/v1/subcontracts", json={"job_id": jid, "csi_code": "10", "subcontractor_name": "Signs",
                                              "contract_amount": "3000", "retainage_pct": "5"}).json()
    dc = c.post(f"/v1/subcontracts/{custom['id']}/draws", json={"gross_amount": "1000"}).json()
    assert dc["retainage_held"] == 50.0 and dc["net_payable"] == 950.0
    assert c.patch(f"/v1/subcontracts/{custom['id']}", json={"contract_amount": "900"}).status_code == 422


# ============================================================================= PWA
def test_pwa_endpoints(anon):
    r = anon.get("/manifest.webmanifest")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/manifest+json")
    m = r.json()
    assert m["name"] == "Contractor Ops" and m["short_name"] == "ContractorOps" and m["display"] == "standalone"
    assert {i["sizes"] for i in m["icons"]} >= {"192x192", "512x512"} and m["theme_color"] and m["background_color"]
    sw = anon.get("/sw.js")
    assert sw.status_code == 200 and "javascript" in sw.headers["content-type"]
    assert sw.headers["service-worker-allowed"] == "/" and "no-cache" in sw.headers["cache-control"]
    assert "offline" in sw.text.lower()
    for icon in ("/icons/icon-192.png", "/icons/icon-512.png"):
        i = anon.get(icon)
        assert i.status_code == 200 and i.headers["content-type"] == "image/png" and i.content[:4] == b"\x89PNG"
    html = anon.get("/").text
    assert 'rel="manifest"' in html and "apple-touch-icon" in html and "offline.js" in html


# ============================================================================= MCP
def test_mcp_change_order_and_sub_tools(seeded):
    import asyncio
    from mcp import Client
    from mcp_server import server
    from tests.test_mcp import payload
    jid = seeded["biloxi_job_id"]

    async def run():
        async with Client(server.mcp) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            assert {"list_change_orders", "create_change_order", "approve_change_order", "list_subcontracts",
                    "create_subcontract", "log_subcontractor_draw"} <= names
            lst = payload(await c.call_tool("list_change_orders", {"job_id": jid}))
            assert len(lst["change_orders"]) == 3 and lst["contract"]["revised_ms_tax"] == 18163.72
            co = payload(await c.call_tool("create_change_order", {"job_id": jid, "title": "MCP CO", "pre_tax_amount": 10000,
                                                                   "csi_code": "26", "budget_adjustment": 8000}))
            assert co["status"] == "submitted" and co["ms_contractors_tax"] == 362.69
            ap = payload(await c.call_tool("approve_change_order", {"change_order_id": co["id"]}))
            assert ap["change_order"]["status"] == "approved" and ap["contract"]["revised_pre_tax"] == 510800.0
            sc = payload(await c.call_tool("create_subcontract", {"job_id": jid, "csi_code": "07",
                                                                  "subcontractor_name": "Gulf Roofing", "contract_amount": 9000}))
            assert sc["retainage_pct"] == 10.0
            d = payload(await c.call_tool("log_subcontractor_draw", {"subcontract_id": sc["id"], "gross_amount": 4500}))
            assert d["retainage_held"] == 450.0 and d["net_payable"] == 4050.0
            ls = payload(await c.call_tool("list_subcontracts", {"job_id": jid}))
            assert len(ls["subcontracts"]) == 4
            ok = payload(await c.call_tool("approve_subcontractor_draw", {"draw_id": d["id"]}))
            assert ok["status"] == "approved"
    asyncio.run(run())


def test_add_missing_columns_migration(tmp_path):
    from sqlalchemy import create_engine, inspect, text
    from backend.database import add_missing_columns
    eng = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with eng.begin() as conn:
        conn.execute(text("CREATE TABLE receipts (id INTEGER PRIMARY KEY, vendor VARCHAR(200))"))
    added = add_missing_columns(eng)
    assert "receipts.submitted_by_user_id" in added
    assert "submitted_by_user_id" in {c["name"] for c in inspect(eng).get_columns("receipts")}
