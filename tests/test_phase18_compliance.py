"""Phase 18 (v8.3.0): Sub compliance holds & lien waivers - compliance doc CRUD + status math, automatic 409 payment
hold on expired COIs, strict enforce_payment_holds (missing W-9 / COI / lien waiver), Owner-only audited override,
lien waiver CRUD + printable Mississippi waiver PDF, RBAC, frontend wiring and theme-only CSS."""
import re
from datetime import date, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from tests.test_phase15_accounting import _db
from tests.test_qbo_sync import PW, login  # noqa: F401  (pytest fixture)

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
TODAY = date.today()


def d(days):
    return (TODAY + timedelta(days=days)).isoformat()


def _job_id(client):
    return client.get("/v1/jobs").json()[0]["id"]


def _sub_and_draw(client, name="Coastal Electric LLC", gross="10000.00"):
    jid = _job_id(client)
    r = client.post("/v1/subcontracts", json={"job_id": jid, "csi_code": "26", "subcontractor_name": name,
                                              "contract_amount": "50000.00", "retainage_pct": "10"})
    assert r.status_code == 201, r.text
    s = r.json()
    r = client.post(f"/v1/subcontracts/{s['id']}/draws", json={"gross_amount": gross})
    assert r.status_code == 201, r.text
    return jid, s, r.json()


def _doc(client, name, doc_type, exp=None, **kw):
    body = {"subcontractor_name": name, "doc_type": doc_type, "expiration_date": exp}
    body.update(kw)
    r = client.post("/v1/compliance/docs", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _all_docs(client, name):
    _doc(client, name, "coi_gl", d(200), carrier_name="Gulf South Mutual", coverage_amount=1000000)
    _doc(client, name, "coi_wc", d(200))
    _doc(client, name, "w9")


def _status(client, draw_id, st, **kw):
    return client.post(f"/v1/draws/{draw_id}/status", json={"status": st, **kw})


# ----------------------------------------------------------------------------- docs + status math
def test_compliance_doc_crud_and_status_math(client):
    s = client.get("/v1/compliance/settings").json()
    assert s["enforce_payment_holds"] is False and s["require_coi_gl"] and s["require_coi_wc"] and s["require_w9"]
    assert s["require_ms_license"] is False and s["require_lien_waiver"] is True and s["expiring_warning_days"] == 30
    valid = _doc(client, "Bayou Plumbing", "coi_gl", d(90), policy_number="GL-1", effective_date=d(-275))
    soon = _doc(client, "Bayou Plumbing", "coi_wc", d(30))
    expired = _doc(client, "Bayou Plumbing", "coi_auto", d(-1))
    w9 = _doc(client, "Bayou Plumbing", "w9")
    assert valid["status"] == "valid" and valid["doc_label"] == "General Liability COI" and valid["verified"] is True
    assert soon["status"] == "expiring_soon" and soon["days_to_expiration"] == 30
    assert expired["status"] == "expired" and w9["status"] == "valid" and w9["expiration_date"] is None
    assert _doc(client, "Bayou Plumbing", "other", d(0))["status"] == "expiring_soon"     # expires today = not expired
    assert _doc(client, "Bayou Plumbing", "other", d(31))["status"] == "valid"
    # case-insensitive matching + filters
    rows = client.get("/v1/compliance/docs", params={"subcontractor_name": "  bayou   PLUMBING "}).json()
    assert len(rows) == 6
    assert len(client.get("/v1/compliance/docs?doc_type=coi_gl").json()) == 1
    # patch / validation / delete
    p = client.patch(f"/v1/compliance/docs/{soon['id']}", json={"expiration_date": d(120), "notes": "renewed"})
    assert p.status_code == 200 and p.json()["status"] == "valid" and p.json()["notes"] == "renewed"
    for bad in ({"subcontractor_name": "", "doc_type": "w9"}, {"subcontractor_name": "x", "doc_type": "passport"},
                {"subcontractor_name": "x", "doc_type": "w9", "expiration_date": "12/31/2026"},
                {"subcontractor_name": "x", "doc_type": "coi_gl", "effective_date": d(10), "expiration_date": d(1)},
                {"subcontractor_name": "x", "doc_type": "w9", "bogus": 1}):
        assert client.post("/v1/compliance/docs", json=bad).status_code == 422, bad
    assert client.delete(f"/v1/compliance/docs/{expired['id']}").json()["deleted"] is True
    assert client.delete(f"/v1/compliance/docs/{expired['id']}").status_code == 404
    # warning days setting changes the math
    assert client.patch("/v1/compliance/settings", json={"expiring_warning_days": 150}).json()["expiring_warning_days"] == 150
    assert next(x for x in client.get("/v1/compliance/docs").json() if x["id"] == valid["id"])["status"] == "expiring_soon"


def test_summary_matrix_and_kpis(client):
    _sub_and_draw(client, "Coastal Electric LLC")
    _all_docs(client, "coastal electric llc")
    _doc(client, "Magnolia Drywall", "coi_gl", d(-5))
    _doc(client, "Pine Belt Roofing", "coi_gl", d(10)); _doc(client, "Pine Belt Roofing", "coi_wc", d(100)); _doc(client, "Pine Belt Roofing", "w9")
    s = client.get("/v1/compliance/summary").json()
    by = {r["subcontractor_name"].lower(): r for r in s["matrix"]}
    assert by["coastal electric llc"]["status"] == "compliant"
    mag = by["magnolia drywall"]
    assert mag["status"] == "hold" and f"General Liability COI expired {d(-5)}" in mag["hold_reasons"]
    assert "W-9 missing" in mag["hold_reasons"] and "Workers' Comp COI missing" in mag["hold_reasons"]
    assert by["pine belt roofing"]["status"] == "expiring_soon" and by["pine belt roofing"]["warnings"]
    k = s["kpis"]
    assert k["compliant"] >= 1 and k["on_hold"] >= 1 and k["expiring_soon"] == 1 and k["pending_waivers"] == 0
    assert by["coastal electric llc"]["docs"]["coi_gl"]["status"] == "valid"
    # renewed COI replaces the expired one
    _doc(client, "Magnolia Drywall", "coi_gl", d(300))
    mag = next(r for r in client.get("/v1/compliance/summary").json()["matrix"] if r["subcontractor_name"] == "Magnolia Drywall")
    assert not any("expired" in x for x in mag["hold_reasons"])


# ----------------------------------------------------------------------------- payment holds
def test_expired_coi_blocks_draw_even_when_not_enforced(client):
    _, s, dr = _sub_and_draw(client)
    _doc(client, "COASTAL ELECTRIC LLC", "coi_gl", d(-10))
    chk = client.get(f"/v1/compliance/check-draw/{dr['id']}").json()
    assert chk["allowed"] is False and chk["hold_reasons"] == [f"General Liability COI expired {d(-10)}"]
    assert chk["waiver_status"] == "missing" and chk["enforce_payment_holds"] is False
    r = _status(client, dr["id"], "approved")
    assert r.status_code == 409, r.text
    det = r.json()["detail"]
    assert det["code"] == "compliance_hold" and det["hold_reasons"] == [f"General Liability COI expired {d(-10)}"]
    assert client.get(f"/v1/draws?subcontract_id={s['id']}").json()[0]["status"] == "pending"
    # flagging is never held
    assert _status(client, dr["id"], "flagged", note="expired COI").status_code == 200
    # renew -> allowed
    _doc(client, "Coastal Electric LLC", "coi_gl", d(365))
    assert client.get(f"/v1/compliance/check-draw/{dr['id']}").json()["allowed"] is True
    assert _status(client, dr["id"], "approved").json()["status"] == "approved"
    assert _status(client, dr["id"], "paid").json()["status"] == "paid"


def test_no_docs_no_enforcement_draws_flow_unchanged(client):
    _, _, dr = _sub_and_draw(client)
    chk = client.get(f"/v1/compliance/check-draw/{dr['id']}").json()
    assert chk["allowed"] is True and chk["hold_reasons"] == [] and chk["warnings"]          # warnings only
    assert _status(client, dr["id"], "approved").status_code == 200
    assert _status(client, dr["id"], "paid").status_code == 200


def test_strict_enforcement_missing_docs_and_waiver_then_unblock(client):
    jid, s, dr = _sub_and_draw(client)
    assert client.patch("/v1/compliance/settings", json={"enforce_payment_holds": True, "require_ms_license": True}).status_code == 200
    r = _status(client, dr["id"], "approved")
    assert r.status_code == 409
    reasons = r.json()["detail"]["hold_reasons"]
    for want in ("General Liability COI missing", "Workers' Comp COI missing", "W-9 missing",
                 "Mississippi Contractor License missing", f"Lien waiver for draw #{dr['draw_number']} missing"):
        assert want in reasons, (want, reasons)
    _all_docs(client, "Coastal Electric LLC")
    _doc(client, "Coastal Electric LLC", "ms_license", d(400), policy_number="MS-R-12345")
    reasons = _status(client, dr["id"], "approved").json()["detail"]["hold_reasons"]
    assert reasons == [f"Lien waiver for draw #{dr['draw_number']} missing"]
    w = client.post("/v1/compliance/lien-waivers", json={"draw_id": dr["id"]})
    assert w.status_code == 201, w.text
    wj = w.json()
    assert wj["job_id"] == jid and wj["subcontract_id"] == s["id"] and wj["subcontractor_name"] == "Coastal Electric LLC"
    assert wj["amount"] == dr["net_payable"] and wj["through_date"] == dr["invoice_date"] and wj["status"] == "requested"
    chk = client.get(f"/v1/compliance/check-draw/{dr['id']}").json()
    assert chk["allowed"] is False and chk["waiver_status"] == "requested"
    assert client.get("/v1/compliance/summary").json()["kpis"]["pending_waivers"] == 1
    assert client.patch(f"/v1/compliance/lien-waivers/{wj['id']}", json={"status": "verified", "signed_by": "R. Ladner"}).json()["status"] == "verified"
    chk = client.get(f"/v1/compliance/check-draw/{dr['id']}").json()
    assert chk["allowed"] is True and chk["waiver_status"] == "verified"
    assert _status(client, dr["id"], "approved").status_code == 200
    # waiver not required -> no waiver needed for a second draw
    client.patch("/v1/compliance/settings", json={"require_lien_waiver": False})
    d2 = client.post(f"/v1/subcontracts/{s['id']}/draws", json={"gross_amount": "1000.00"}).json()
    assert _status(client, d2["id"], "approved").status_code == 200


def test_owner_override_audited_and_non_owner_rejected(login, seeded):
    owner = login("owner")
    _, _, dr = _sub_and_draw(owner)
    _doc(owner, "Coastal Electric LLC", "coi_wc", d(-3))
    pm = login("pm")
    r = _status(pm, dr["id"], "approved")
    assert r.status_code == 409 and r.json()["detail"]["can_override"] is False
    r = _status(pm, dr["id"], "approved", override_hold=True, override_reason="PM says ok")
    assert r.status_code == 403
    bk = login("bookkeeper")
    assert _status(bk, dr["id"], "approved", override_hold=True).status_code == 403
    r = _status(owner, dr["id"], "approved")
    assert r.status_code == 409 and r.json()["detail"]["can_override"] is True
    r = _status(owner, dr["id"], "approved", override_hold=True, override_reason="Renewal cert emailed, carrier confirmed")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "approved" and r.json()["compliance_override"]["hold_reasons"]
    log = owner.get("/v1/audit-log?limit=50").json()
    ov = [x for x in log if x["action"] == "draw.compliance_override"]
    assert len(ov) == 1 and ov[0]["entity_id"] == dr["id"]
    assert ov[0]["detail"]["override_reason"] == "Renewal cert emailed, carrier confirmed"
    assert f"Workers' Comp COI expired {d(-3)}" in ov[0]["detail"]["hold_reasons"]


# ----------------------------------------------------------------------------- lien waivers + PDF
def test_lien_waiver_crud_and_pdf(client):
    jid, s, dr = _sub_and_draw(client)
    for wt in ("conditional_progress", "unconditional_progress", "conditional_final", "unconditional_final"):
        r = client.post("/v1/compliance/lien-waivers", json={"job_id": jid, "subcontract_id": s["id"], "waiver_type": wt,
                                                             "through_date": d(-1), "amount": 4500.5, "check_or_ref": "CHK 1042"})
        assert r.status_code == 201, r.text
        w = r.json()
        assert w["subcontractor_name"] == "Coastal Electric LLC" and w["waiver_type"] == wt and w["amount"] == 4500.5
        pdf = client.get(f"/v1/compliance/lien-waivers/{w['id']}/pdf")
        assert pdf.status_code == 200 and pdf.headers["content-type"].startswith("application/pdf")
        assert pdf.content.startswith(b"%PDF-") and len(pdf.content) > 1500
        assert "Calhoun-Co-Lien-Waiver" in pdf.headers["content-disposition"]
    rows = client.get(f"/v1/compliance/lien-waivers?job_id={jid}").json()
    assert len(rows) == 4 and all(x["job_number"] for x in rows)
    wid = rows[0]["id"]
    assert client.patch(f"/v1/compliance/lien-waivers/{wid}", json={"status": "received"}).json()["status"] == "received"
    assert [x["id"] for x in client.get("/v1/compliance/lien-waivers?status=received").json()] == [wid]
    assert client.patch(f"/v1/compliance/lien-waivers/{wid}", json={"status": "signed"}).status_code == 422
    for bad in ({"subcontractor_name": "x"}, {"job_id": jid}, {"job_id": 99999, "subcontractor_name": "x", "through_date": d(0)},
                {"job_id": jid, "subcontractor_name": "x", "through_date": d(0), "waiver_type": "partial"},
                {"job_id": jid, "subcontractor_name": "x", "through_date": d(0), "amount": -1}):
        assert client.post("/v1/compliance/lien-waivers", json=bad).status_code in (404, 422), bad
    assert client.delete(f"/v1/compliance/lien-waivers/{wid}").json()["deleted"] is True
    assert client.get(f"/v1/compliance/lien-waivers/{wid}/pdf").status_code == 404


def test_pdfs_carry_hobbs_letterhead(client):
    from backend.services import compliance, estimating
    assert estimating.LETTERHEAD_CONTACT == "Hobbs Mize  |  (601) 519-8189  |  hobbs@calhounco.net"
    src = (ROOT / "backend/services/estimating.py").read_text() + (ROOT / "backend/services/compliance.py").read_text()
    assert src.count("LETTERHEAD_CONTACT") >= 3
    jid, s, dr = _sub_and_draw(client)
    w = client.post("/v1/compliance/lien-waivers", json={"draw_id": dr["id"]}).json()
    with _db() as db:
        pdf, _ = compliance.lien_waiver_pdf(db, 1, w["id"])
    assert pdf.startswith(b"%PDF-")


# ----------------------------------------------------------------------------- RBAC
def test_compliance_rbac(login, seeded):
    for role in ("owner", "pm", "bookkeeper"):
        c = login(role)
        assert c.get("/v1/compliance/summary").status_code == 200, role
        assert c.get("/v1/compliance/settings").status_code == 200, role
        assert c.patch("/v1/compliance/settings", json={"expiring_warning_days": 45}).status_code == 200, role
        r = c.post("/v1/compliance/docs", json={"subcontractor_name": f"{role} sub", "doc_type": "w9"})
        assert r.status_code == 201, role
        assert c.get("/v1/compliance/docs").status_code == 200
        jid = c.get("/v1/jobs").json()[0]["id"]
        w = c.post("/v1/compliance/lien-waivers", json={"job_id": jid, "subcontractor_name": f"{role} sub", "through_date": d(0)})
        assert w.status_code == 201, role
        assert c.get(f"/v1/compliance/lien-waivers/{w.json()['id']}/pdf").status_code == 200
    owner = login("owner")
    doc_id = owner.get("/v1/compliance/docs").json()[0]["id"]
    wid = owner.get("/v1/compliance/lien-waivers").json()[0]["id"]
    for role in ("superintendent", "field"):
        c = login(role)
        assert c.get("/v1/compliance/summary").status_code == 403, role
        assert c.get("/v1/compliance/settings").status_code == 403
        assert c.patch("/v1/compliance/settings", json={"enforce_payment_holds": True}).status_code == 403
        assert c.get("/v1/compliance/docs").status_code == 403
        assert c.post("/v1/compliance/docs", json={"subcontractor_name": "x", "doc_type": "w9"}).status_code == 403
        assert c.delete(f"/v1/compliance/docs/{doc_id}").status_code == 403
        assert c.get("/v1/compliance/lien-waivers").status_code == 403
        assert c.get(f"/v1/compliance/lien-waivers/{wid}/pdf").status_code == 403
        assert c.get("/v1/compliance/check-draw/1").status_code == 403
    from backend import auth
    with _db() as s:
        auth.create_user(s, 1, username="sub@comp.test", password="Sub-Comp-2026!", role="subcontractor", display_name="Acme", actor="test")
        s.commit()
    from backend.api.main import app
    with TestClient(app) as c:
        assert c.post("/v1/auth/login", json={"username": "sub@comp.test", "password": "Sub-Comp-2026!"}).status_code == 200
        assert c.get("/v1/compliance/summary").status_code == 403
        assert c.get(f"/v1/compliance/lien-waivers/{wid}/pdf").status_code == 403
    with TestClient(app) as anon:
        assert anon.get("/v1/compliance/summary").status_code == 401


# ----------------------------------------------------------------------------- frontend, styles, version
def test_frontend_compliance_ui_wired():
    html = (FRONTEND / "index.html").read_text()
    js = (FRONTEND / "compliance.js").read_text()
    subs = (FRONTEND / "cos_subs.js").read_text()
    assert '<script src="/compliance.js"></script>' in html and html.index("/accounting.js") < html.index("/compliance.js")
    assert 'data-acct-sub="compliance"' in html and 'data-acct-pane="compliance"' in html
    for frag in ("Compliance &amp; Waivers", "+ New Lien Waiver", "Enforce Payment Holds", "Require Lien Waiver", "Warning Days"):
        assert frag in html, frag
    for frag in ("+ Add Doc", "Mark Received", "Mark Verified", "Download PDF", "/v1/compliance/summary"):
        assert frag in js or frag in html, frag
    assert re.search(r"^\(function\s*\(\)\s*\{", js, re.M) and js.rstrip().endswith("})();")
    assert "compliance_hold" in subs and "override_hold" in subs
    sw = (FRONTEND / "sw.js").read_text()
    assert 'const VERSION = "co-shell-v8.67.0"' in sw and '"/compliance.js"' in sw


def test_phase18_styles_use_theme_variables():
    css = (FRONTEND / "styles.css").read_text()
    block = css[css.index("/* Phase 18 (v8.3.0)"):]
    assert ".cmp-" in block and not re.search(r"#[0-9a-fA-F]{3,8}\b", block)


def test_version_830(client):
    from backend import __version__
    assert __version__ == "8.67.0" and client.get("/health").json()["version"] == "8.67.0"
    assert 'version = "8.67.0"' in (ROOT / "pyproject.toml").read_text()


# ----------------------------------------------------------------------------- v8.3.0 extras: 8-char passwords, company rename
def test_password_minimum_is_8_characters(login, seeded):
    from backend import auth
    assert auth.MIN_PASSWORD_LEN == 8
    owner = login("owner")
    ok = owner.post("/v1/auth/users", json={"username": "eight@demo.local", "password": "Gulf2026", "role": "bookkeeper",
                                            "display_name": "Eight"})
    if ok.status_code == 404:      # route alias
        ok = owner.post("/v1/users", json={"username": "eight@demo.local", "password": "Gulf2026", "role": "bookkeeper",
                                           "display_name": "Eight"})
    assert ok.status_code in (200, 201), ok.text
    bad = owner.post("/v1/auth/users", json={"username": "seven@demo.local", "password": "Gulf202", "role": "bookkeeper"})
    assert bad.status_code == 422
    with TestClient(__import__("backend.api.main", fromlist=["app"]).app) as c:
        assert c.post("/v1/auth/login", json={"username": "eight@demo.local", "password": "Gulf2026"}).status_code == 200
    with _db() as s:
        import pytest
        with pytest.raises(Exception):
            auth._check_password("1234567")
        auth._check_password("12345678")


def test_owner_can_rename_company(login, seeded):
    owner = login("owner")
    cid = owner.get("/v1/auth/me").json()["company_id"]
    r = owner.patch(f"/v1/companies/{cid}", json={"name": "Calhoun & Co"})
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "Calhoun & Co"
    assert owner.get("/v1/companies").json()[0]["name"] == "Calhoun & Co"
    assert owner.patch("/v1/company", json={"name": "  Calhoun   &  Co  "}).json()["name"] == "Calhoun & Co"
    assert owner.patch(f"/v1/companies/{cid}", json={"name": ""}).status_code == 422
    assert owner.patch(f"/v1/companies/{cid + 99}", json={"name": "Other"}).status_code == 403
    for role in ("pm", "bookkeeper", "superintendent", "field"):
        assert login(role).patch(f"/v1/companies/{cid}", json={"name": "Nope"}).status_code == 403, role
    assert any(x["action"] == "company.update" for x in owner.get("/v1/audit-log").json())
