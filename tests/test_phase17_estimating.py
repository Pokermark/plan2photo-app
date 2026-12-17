"""Phase 17 (v8.2.0): Estimating & branded Calhoun & Co proposals - estimate / line CRUD, half-up pricing math,
Mississippi contractor's tax (commercial > $10,000 only, x 0.0362694), allowances, overhead / profit / contingency,
seed from job takeoffs, convert to a live job budget (ledger + WIP), branded PDF proposal and RBAC."""
import re
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select

from backend import models as m
from tests.test_phase15_accounting import _db
from tests.test_qbo_sync import PW, login  # noqa: F401  (pytest fixture)

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"


def _est(client, **kw):
    body = {"title": "Gulfport Retail Shell", "client_name": "Harbor Retail LLC", "project_address": "100 Beach Blvd, Gulfport, MS",
            "contract_type": "commercial"}
    body.update(kw)
    r = client.post("/v1/estimates", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _line(client, eid, **kw):
    body = {"csi_division": "03", "description": "3000 psi slab on grade", "quantity": 100, "unit": "CY", "unit_cost": 125}
    body.update(kw)
    r = client.post(f"/v1/estimates/{eid}/lines", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _get(client, eid):
    r = client.get(f"/v1/estimates/{eid}")
    assert r.status_code == 200, r.text
    return r.json()


def _r2(x):
    return Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


# ----------------------------------------------------------------------------- estimate CRUD + numbering
def test_estimate_crud_defaults_and_numbering(client):
    e = _est(client)
    assert e["estimate_number"] == "EST-1001" and e["status"] == "draft" and e["contract_type"] == "commercial"
    assert e["overhead_pct"] == 10.0 and e["profit_pct"] == 10.0 and e["contingency_pct"] == 0.0 and e["ms_tax_enabled"] is True
    assert e["lines"] == [] and e["divisions"] == [] and e["pricing"]["grand_total"] == 0.0 and e["job_id"] is None
    e2 = _est(client, title="Second bid")
    assert e2["estimate_number"] == "EST-1002"
    custom = _est(client, title="Custom #", estimate_number="BID-77")
    assert custom["estimate_number"] == "BID-77"
    assert _est(client, title="Next")["estimate_number"] == "EST-1003"
    # validation
    for bad in ({"title": ""}, {"title": "x", "contract_type": "industrial"}, {"title": "x", "overhead_pct": -1},
                {"title": "x", "profit_pct": 101}, {"title": "x", "status": "won"}, {"title": "x", "bogus": 1},
                {"title": "x", "job_id": 9999}):
        assert client.post("/v1/estimates", json=bad).status_code in (404, 422), bad
    # patch header
    p = client.patch(f"/v1/estimates/{e['id']}", json={"title": "Gulfport Retail Shell - Rev A", "contract_type": "residential",
                                                       "overhead_pct": 12.5, "valid_until": "2027-01-15", "scope_summary": "Shell only",
                                                       "exclusions": "Permits", "payment_terms": "Net 30", "client_email": "a@b.co"})
    assert p.status_code == 200, p.text
    j = p.json()
    assert j["title"].endswith("Rev A") and j["contract_type"] == "residential" and j["overhead_pct"] == 12.5
    assert j["valid_until"] == "2027-01-15" and j["scope_summary"] == "Shell only" and j["exclusions"] == "Permits"
    assert j["payment_terms"] == "Net 30" and j["client_email"] == "a@b.co"
    # status flow: sent -> approved stamps approved_at / approved_by; 'converted' only via convert endpoint
    assert client.patch(f"/v1/estimates/{e['id']}", json={"status": "sent"}).json()["status"] == "sent"
    ap = client.patch(f"/v1/estimates/{e['id']}", json={"status": "approved"}).json()
    assert ap["status"] == "approved" and ap["approved_at"] and ap["approved_by"]
    assert client.patch(f"/v1/estimates/{e['id']}", json={"status": "converted"}).status_code == 422
    # list + filters
    rows = client.get("/v1/estimates").json()
    assert len(rows) == 4 and all("grand_total" in r and "pricing" in r for r in rows)
    assert [r["id"] for r in client.get("/v1/estimates?status=approved").json()] == [e["id"]]
    # delete removes the lines too
    _line(client, e2["id"])
    assert client.delete(f"/v1/estimates/{e2['id']}").json()["deleted"] is True
    assert client.get(f"/v1/estimates/{e2['id']}").status_code == 404
    with _db() as s:
        assert s.scalars(select(m.EstimateLine).where(m.EstimateLine.estimate_id == e2["id"])).first() is None
    assert client.delete(f"/v1/estimates/{e2['id']}").status_code == 404


def test_line_crud_and_half_up_math(client):
    e = _est(client)
    ln = _line(client, e["id"])
    assert ln["line_cost"] == 12500.0 and ln["unit"] == "CY" and ln["cost_type"] == "material" and ln["is_allowance"] is False
    assert ln["csi_label"].startswith("03")
    for q, u, want in ((7.5, 12.345, 92.59), (2.675, 1, 2.68), (0.1, 0.2, 0.02), (3, 0.333, 1.0), (12, 19.99, 239.88)):
        assert _line(client, e["id"], quantity=q, unit_cost=u, unit="LF")["line_cost"] == want, (q, u)
    d = client.post(f"/v1/estimates/{e['id']}/lines", json={"csi_division": "1", "description": "Mobilization"}).json()
    assert d["csi_division"] == "01" and d["quantity"] == 1.0 and d["unit"] == "EA" and d["line_cost"] == 0.0
    ls = _line(client, e["id"], quantity=4, unit_cost=None, line_cost=1000, unit="LS")
    assert ls["line_cost"] == 1000.0 and ls["unit_cost"] == 250.0
    for bad in (dict(csi_division="77"), dict(description=""), dict(quantity=-1), dict(unit_cost=-2), dict(cost_type="snacks")):
        assert client.post(f"/v1/estimates/{e['id']}/lines", json={"csi_division": "03", "description": "x", **bad}).status_code == 422, bad
    assert client.post("/v1/estimates/9999/lines", json={"csi_division": "03", "description": "x"}).status_code == 404
    # edit: qty x unit cost recomputes; change division
    p = client.patch(f"/v1/estimates/lines/{ln['id']}", json={"quantity": 110, "csi_division": "31", "vendor_name": "Coast Ready-Mix"})
    assert p.status_code == 200 and p.json()["line_cost"] == 13750.0 and p.json()["csi_division"] == "31"
    assert p.json()["vendor_name"] == "Coast Ready-Mix"
    # allowance via cost type, then back to material clears the flag
    a = client.patch(f"/v1/estimates/lines/{ln['id']}", json={"cost_type": "allowance"}).json()
    assert a["is_allowance"] is True
    assert client.patch(f"/v1/estimates/lines/{ln['id']}", json={"cost_type": "material"}).json()["is_allowance"] is False
    assert client.delete(f"/v1/estimates/lines/{ln['id']}").json()["deleted"] is True
    assert client.patch(f"/v1/estimates/lines/{ln['id']}", json={"quantity": 1}).status_code == 404
    detail = _get(client, e["id"])
    assert detail["line_count"] == len(detail["lines"]) == 7
    assert detail["pricing"]["direct_cost"] == float(sum(_r2(x["line_cost"]) for x in detail["lines"]))


# ----------------------------------------------------------------------------- pricing: allowances, markups, MS tax
def test_allowances_overhead_profit_contingency_and_ms_tax(client):
    e = _est(client, contingency_pct=5)
    _line(client, e["id"])                                                                           # 12,500.00
    _line(client, e["id"], csi_division="09", cost_type="allowance", description="Flooring allowance", unit="LS",
          unit_cost=None, quantity=1, line_cost=2000)                                                # 2,000.00 allowance
    _line(client, e["id"], csi_division="06", cost_type="labor", description="Blocking", quantity=7.5, unit_cost=12.345)  # 92.59
    p = _get(client, e["id"])["pricing"]
    assert p["direct_cost"] == 14592.59 and p["allowances_total"] == 2000.0
    assert p["overhead_amount"] == 1459.26                         # 10% of direct
    assert p["profit_amount"] == 1605.19                           # 10% of (direct + overhead) = 1605.185 half-up
    assert p["contingency_amount"] == 729.63                       # 5% of direct = 729.6295
    assert p["pre_tax_total"] == 18386.67 and p["ms_tax_applies"] is True
    assert p["ms_contractor_tax"] == float(_r2(Decimal("18386.67") * Decimal("0.0362694"))) == 666.87
    assert p["grand_total"] == 19053.54 and p["ms_tax_rate_pct"] == "3.62694"
    divs = {d["csi_division"]: d for d in _get(client, e["id"])["divisions"]}
    assert divs["09"]["allowances"] == 2000.0 and divs["03"]["total"] == 12500.0 and divs["06"]["by_cost_type"]["labor"] == 92.59
    # turning MS tax off zeroes it
    off = client.patch(f"/v1/estimates/{e['id']}", json={"ms_tax_enabled": False}).json()["pricing"]
    assert off["ms_contractor_tax"] == 0.0 and off["grand_total"] == off["pre_tax_total"] == 18386.67


def test_ms_tax_threshold_commercial_and_residential(client):
    def priced(ctype, amount):
        e = _est(client, title=f"{ctype} {amount}", contract_type=ctype, overhead_pct=0, profit_pct=0)
        _line(client, e["id"], description="Lump", unit="LS", quantity=1, unit_cost=None, line_cost=amount)
        return _get(client, e["id"])["pricing"]
    at = priced("commercial", 10000)
    assert at["pre_tax_total"] == 10000.0 and at["ms_contractor_tax"] == 0.0 and at["ms_tax_applies"] is False
    assert at["grand_total"] == 10000.0
    below = priced("commercial", 9500)
    assert below["ms_contractor_tax"] == 0.0
    over = priced("commercial", 10000.01)
    assert over["ms_tax_applies"] is True and over["ms_contractor_tax"] == float(_r2(Decimal("10000.01") * Decimal("0.0362694"))) == 362.69
    assert over["grand_total"] == 10362.70
    big = priced("commercial", 250000)
    assert big["ms_contractor_tax"] == 9067.35 and big["grand_total"] == float(_r2(Decimal("250000") * Decimal("1.0362694")))
    res = priced("residential", 250000)
    assert res["ms_contractor_tax"] == 0.0 and res["grand_total"] == 250000.0 and res["ms_tax_applies"] is False


# ----------------------------------------------------------------------------- seed from job takeoffs
def test_seed_from_job_budget_and_takeoff_entries(client):
    client.post("/v1/accounting/jobs/1/cost-entries", json={"division_code": "06", "entry_kind": "budget", "description": "2x10 SYP joists",
                                                            "quantity": 64, "unit": "LF", "unit_cost": 3.25, "vendor_name": "Gulf Lumber"})
    client.post("/v1/accounting/jobs/1/cost-entries", json={"division_code": "06", "entry_kind": "actual", "description": "Not imported",
                                                            "quantity": 1, "unit_cost": 99})
    with _db() as s:
        bl = list(s.scalars(select(m.JobBudgetLine).where(m.JobBudgetLine.job_id == 1)))
        n_bl, bl_sum = len(bl), sum(Decimal(str(x.budget_amount)) for x in bl)
    e = _est(client, seed_from_job_id=1)
    assert e["job_id"] is None and e["line_count"] == n_bl + 1
    joists = [x for x in e["lines"] if x["description"] == "2x10 SYP joists"]
    assert len(joists) == 1 and joists[0]["line_cost"] == 208.0 and joists[0]["unit"] == "LF" and joists[0]["vendor_name"] == "Gulf Lumber"
    assert not [x for x in e["lines"] if x["description"] == "Not imported"]
    assert e["pricing"]["direct_cost"] == float(_r2(bl_sum + Decimal("208")))
    # import into an existing estimate (Import from Current Job button)
    e2 = _est(client, title="Re-price")
    r = client.post(f"/v1/estimates/{e2['id']}/import-job/1")
    assert r.status_code == 200 and r.json()["imported"] == n_bl + 1 and r.json()["estimate"]["line_count"] == n_bl + 1
    assert client.post(f"/v1/estimates/{e2['id']}/import-job/9999").status_code == 404
    assert client.post("/v1/estimates", json={"title": "x", "contract_type": "commercial", "seed_from_job_id": 9999}).status_code == 404


# ----------------------------------------------------------------------------- convert to a live job budget
def _ledger(client, job_id):
    r = client.get(f"/v1/jobs/{job_id}/accounting/ledger")
    assert r.status_code == 200, r.text
    return r.json()


def test_convert_to_new_job_populates_ledger_and_wip(client):
    e = _est(client, contingency_pct=5)
    _line(client, e["id"])
    _line(client, e["id"], csi_division="09", cost_type="allowance", description="Flooring allowance", unit="LS",
          unit_cost=None, quantity=1, line_cost=2000)
    _line(client, e["id"], csi_division="06", cost_type="labor", description="Blocking", quantity=7.5, unit_cost=12.345)
    empty = _est(client, title="Empty")
    assert client.post(f"/v1/estimates/{empty['id']}/convert-to-job").status_code == 422
    r = client.post(f"/v1/estimates/{e['id']}/convert-to-job")
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["created_job"] is True and out["job_number"] == "JOB-1001" and out["budget_lines_created"] == 4  # 3 + contingency
    est = out["estimate"]
    assert est["status"] == "converted" and est["converted_job_id"] == out["job_id"] == est["job_id"]
    job = client.get(f"/v1/jobs/{out['job_id']}").json()
    assert job["name"] == "Gulfport Retail Shell" and job["client_name"] == "Harbor Retail LLC" and job["project_type"] == "commercial"
    assert job["pre_tax_contract_amount"] == 18386.67 and job["ms_contractors_tax"] == 666.87 and job["total_contract_amount"] == 19053.54
    led = _ledger(client, out["job_id"])
    divs = {d["csi_code"]: d for d in led["divisions"]}
    assert divs["03"]["budget"] == 12500.0 and divs["09"]["budget"] == 2000.0 and divs["06"]["budget"] == 92.59
    assert divs["01"]["budget"] == 729.63                                   # contingency carried as a Div 01 budget line
    assert any(i["description"].startswith("[Allowance]") for i in divs["09"]["budget_items"])
    assert led["summary"]["revised_budget"] == 14592.59 + 729.63
    wip = client.get(f"/v1/jobs/{out['job_id']}/accounting/wip")
    assert wip.status_code == 200
    # cannot convert twice
    assert client.post(f"/v1/estimates/{e['id']}/convert-to-job").status_code == 409
    # list filter by job finds it
    assert [x["id"] for x in client.get(f"/v1/estimates?job_id={out['job_id']}").json()] == [e["id"]]
    # declined estimates can't convert
    d = _est(client, title="Declined")
    _line(client, d["id"])
    client.patch(f"/v1/estimates/{d['id']}", json={"status": "declined"})
    assert client.post(f"/v1/estimates/{d['id']}/convert-to-job").status_code == 422


def test_convert_updates_linked_job(client):
    before = {d["csi_code"]: d["budget"] for d in _ledger(client, 2)["divisions"]}
    e = _est(client, title="Linked", job_id=2, contract_type="residential", overhead_pct=0, profit_pct=0)
    _line(client, e["id"], csi_division="05", description="Steel lintels", quantity=4, unit="EA", unit_cost=212.5)
    client.patch(f"/v1/estimates/{e['id']}", json={"status": "approved"})
    out = client.post(f"/v1/estimates/{e['id']}/convert-to-job", json={"job_status": "active"}).json()
    assert out["created_job"] is False and out["job_id"] == 2 and out["budget_lines_created"] == 1
    job = client.get("/v1/jobs/2").json()
    assert job["pre_tax_contract_amount"] == 850.0 and job["project_type"] == "residential" and job["ms_contractors_tax"] == 0.0
    after = {d["csi_code"]: d["budget"] for d in _ledger(client, 2)["divisions"]}
    assert round(after["05"] - before.get("05", 0), 2) == 850.0


# ----------------------------------------------------------------------------- branded PDF proposal
def test_proposal_pdf(client):
    e = _est(client, scope_summary="Build a 6,000 SF retail shell.", exclusions="Permits & fees", payment_terms="Monthly progress draws, net 15",
              valid_until="2027-01-31", contingency_pct=3)
    _line(client, e["id"])
    _line(client, e["id"], csi_division="09", cost_type="allowance", description="Flooring <allowance> & trim", unit="LS",
          unit_cost=None, quantity=1, line_cost=2000)
    r = client.get(f"/v1/estimates/{e['id']}/proposal.pdf")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/pdf")
    assert r.content[:5] == b"%PDF-" and len(r.content) > 2000 and b"%%EOF" in r.content[-1024:]
    assert "Calhoun-Co-Proposal-EST-1001.pdf" in r.headers["content-disposition"]
    # residential / empty estimate also renders
    res = _est(client, title="Res", contract_type="residential")
    r2 = client.get(f"/v1/estimates/{res['id']}/proposal.pdf")
    assert r2.status_code == 200 and r2.content[:5] == b"%PDF-"
    assert client.get("/v1/estimates/9999/proposal.pdf").status_code == 404


# ----------------------------------------------------------------------------- RBAC
def test_estimating_rbac(login, seeded):
    for role in ("owner", "pm", "bookkeeper", "superintendent"):   # v8.9.2: the Estimating tab is open to the superintendent too
        c = login(role)
        assert c.get("/v1/estimates").status_code == 200, role
        r = c.post("/v1/estimates", json={"title": f"{role} bid", "contract_type": "commercial"})
        assert r.status_code == 201, role
        eid = r.json()["id"]
        assert c.post(f"/v1/estimates/{eid}/lines", json={"csi_division": "03", "description": "x", "unit_cost": 5}).status_code == 201
        assert c.get(f"/v1/estimates/{eid}/proposal.pdf").status_code == 200
    owner_est = login("owner").get("/v1/estimates").json()[0]["id"]
    assert login("superintendent").post(f"/v1/estimates/{owner_est}/convert-to-job").status_code == 403   # creates a job contract: owner / PM / bookkeeper
    for role in ("field",):
        c = login(role)
        assert c.get("/v1/estimates").status_code == 403, role
        assert c.post("/v1/estimates", json={"title": "nope"}).status_code == 403, role
        assert c.get(f"/v1/estimates/{owner_est}").status_code == 403, role
        assert c.get(f"/v1/estimates/{owner_est}/proposal.pdf").status_code == 403, role
        assert c.post(f"/v1/estimates/{owner_est}/convert-to-job").status_code == 403, role
        assert c.delete(f"/v1/estimates/{owner_est}").status_code == 403, role
    from backend import auth
    with _db() as s:
        auth.create_user(s, 1, username="sub@est.test", password="Sub-Est-2026!", role="subcontractor", display_name="Acme", actor="test")
        s.commit()
    from backend.api.main import app
    with TestClient(app) as c:
        assert c.post("/v1/auth/login", json={"username": "sub@est.test", "password": "Sub-Est-2026!"}).status_code == 200
        assert c.get("/v1/estimates").status_code == 403
        assert c.get(f"/v1/estimates/{owner_est}/proposal.pdf").status_code == 403
    with TestClient(app) as anon:
        assert anon.get("/v1/estimates").status_code == 401


# ----------------------------------------------------------------------------- frontend, styles, version
def test_frontend_estimating_ui_wired():
    html = (FRONTEND / "index.html").read_text()
    js = (FRONTEND / "estimating.js").read_text()
    assert '<script src="/estimating.js"></script>' in html
    assert html.index("/accounting.js") < html.index("/estimating.js")
    assert 'id="tab-estimating"' in html and 'data-est-sub="estimates"' in html and 'data-est-pane="estimates"' in html
    for frag in ("Estimates &amp; Proposals", "+ New Estimate", "Download Proposal PDF", "Convert to Live Job Budget",
                 "Import from Current Job", "+ Add Line"):
        assert frag in html or frag.replace("&amp;", "&") in js, frag
    body = re.sub(r"/\*.*?\*/", "", js, flags=re.S).strip()
    assert body.startswith('"use strict";\n(function') or body.startswith("(function"), "estimating.js must be an IIFE"
    for frag in ("/v1/estimates", "/lines", "/convert-to-job", "/proposal.pdf", "/import-job/", "estimates.manage"):
        assert frag in js, frag
    sw = (FRONTEND / "sw.js").read_text()
    assert 'const VERSION = "co-shell-v8.68.0"' in sw and '"/estimating.js"' in sw


def test_phase17_styles_use_theme_variables():
    css = (FRONTEND / "styles.css").read_text()
    block = css[css.index("/* Phase 17 (v8.2.0)"):]
    assert "var(--" in block and not re.search(r"#[0-9a-fA-F]{3,6}\b", block)
    used = set(re.findall(r"var\((--[a-z0-9-]+)\)", block))
    themes = (FRONTEND / "themes.css").read_text()
    defs = [p for p in re.split(r'(?=html\[data-theme=)', themes) if p.startswith("html[data-theme=") and "--bg:" in p]
    assert len(defs) >= 6
    for part in defs:
        for v in used:
            assert v + ":" in part, (part[:30], v)


def test_version_820(client):
    from backend import __version__
    assert __version__ == "8.68.0" and client.get("/health").json()["version"] == "8.68.0"
    assert 'version = "8.68.0"' in (ROOT / "pyproject.toml").read_text()
    assert "reportlab" in (ROOT / "requirements.txt").read_text() and "reportlab" in (ROOT / "pyproject.toml").read_text()
