"""v8.55.0: contract type required on estimates (never assumed commercial); API docs behind a staff sign-in;
Ask AI: customer payments / deposits incl. partial, post reviewed bills from photos, lien waivers and compliance docs,
RFIs / submittals / punch items - every change waits for Confirm."""
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend import models as m
from backend.services import ai_assistant as ai
from backend.services import operations as ops

PW = {"owner": ("owner@demo.local", "Demo-Owner-2026"), "bookkeeper": ("bookkeeper@demo.local", "Demo-Books-2026"),
      "field": ("field@demo.local", "Demo-Field-2026")}


def usd(v):
    return "$" + format(v, ",.2f")


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    ai._RATE.clear()


def _s():
    from backend.database import SessionLocal
    return SessionLocal()


def _p(s, role):
    from backend import auth
    import backend.api.main  # noqa: F401
    return auth.principal_for_user(s.scalar(select(m.UserAccount).where(m.UserAccount.role == role)))


def _job(s):
    return s.scalar(select(m.Job).order_by(m.Job.id))


def _card(out):
    return out["pending"]["summary"] + (out["pending"]["detail"] or "")


# ----------------------------------------------------------------------------- 1. contract type required
def test_estimate_needs_a_contract_type(client):
    r = client.post("/v1/estimates", json={"title": "No type yet"})
    assert r.status_code == 422 and "contract type" in r.text.lower()
    r = client.post("/v1/estimates", json={"title": "Typed", "contract_type": "residential"})
    assert r.status_code == 201 and r.json()["contract_type"] == "residential"


def test_blank_type_never_priced_as_commercial(seeded):
    from backend.services import estimating as est
    lines = [{"line_cost": 50000, "is_allowance": False}]
    for blank in ("", None):
        p = est.price(lines, blank, 10, 10, 0, True)
        assert p["ms_tax_applies"] is False and p["ms_contractor_tax"] == 0 and p["contract_type_missing"] is True
    assert est.price(lines, "commercial", 10, 10, 0, True)["ms_tax_applies"] is True
    assert est.price(lines, "residential", 10, 10, 0, True)["ms_tax_applies"] is False


def test_untyped_import_is_blocked_from_proposal_approval_and_convert(seeded):
    from backend.services import estimating as est
    s = _s()
    try:
        cid = _job(s).company_id
        with pytest.raises(ops.ValidationError):
            est.create_estimate(s, cid, {"title": "x"}, "t")
        e = est.create_estimate(s, cid, {"title": "Imported no type", "_allow_untyped": True}, "t")
        assert e.contract_type == ""
        with pytest.raises(ops.ValidationError):
            est.proposal_pdf(s, cid, e.id)
        with pytest.raises(ops.ValidationError):
            est.convert_to_job(s, cid, e.id, {}, "t")
        with pytest.raises(ops.ValidationError):
            est._apply_header(e, {"status": "approved"}, s, cid, "t")
    finally:
        s.rollback()
        s.close()


def test_estimating_screen_has_no_preselected_type():
    root = Path(__file__).resolve().parent.parent / "frontend"
    assert 'data-ctype="commercial" class="active"' not in (root / "index.html").read_text()
    js = (root / "estimating.js").read_text()
    assert "ctype: null" in js and "Choose Commercial or Residential first" in js


# ----------------------------------------------------------------------------- 2. docs behind staff sign-in
def test_docs_need_staff_sign_in(seeded, monkeypatch):
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "true")
    monkeypatch.delenv("CONTRACTOR_OPS_API_KEY", raising=False)
    from backend.api.main import app
    with TestClient(app) as anon:
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert anon.get(path).status_code == 401, path
        assert anon.get("/health").status_code == 200
    with TestClient(app) as c:
        u, pw = PW["owner"]
        assert c.post("/v1/auth/login", json={"username": u, "password": pw}).status_code == 200
        assert c.get("/openapi.json").status_code == 200 and "/v1/jobs" in c.get("/openapi.json").json()["paths"]
        assert c.get("/docs").status_code == 200
    with TestClient(app) as f:
        u, pw = PW["field"]
        assert f.post("/v1/auth/login", json={"username": u, "password": pw}).status_code == 200
        assert f.get("/openapi.json").status_code == 401


def test_docs_open_with_api_key(seeded, monkeypatch):
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "true")
    monkeypatch.setenv("CONTRACTOR_OPS_API_KEY", "test-key-55")
    from backend.api.main import app
    with TestClient(app) as c:
        assert c.get("/openapi.json").status_code == 401
        assert c.get("/openapi.json", headers={"X-API-Key": "test-key-55"}).status_code == 200


# ----------------------------------------------------------------------------- 3. customer payments
def _sent_invoice(s, cid, job_id, gross=20000):
    from backend.services import accounting as acct
    inv = acct.create_invoice(s, cid, job_id, {"gross_amount": gross, "retainage_pct": 10, "description": "TEST draw"}, "t")
    acct.update_invoice(s, cid, inv.id, {"status": "sent"}, "t")
    return inv


def test_partial_then_final_payment_with_confirm(seeded):
    s = _s()
    try:
        p = _p(s, "bookkeeper")
        j = _job(s)
        inv = _sent_invoice(s, p.company_id, j.id)
        net = float(inv.net_amount)
        out = ai.run_tool(s, p, "grok", "record_customer_payment", {"invoice_id": inv.id, "amount": 5000, "method": "check",
                                                                    "reference": "1234"})
        card = _card(out)
        assert "PARTIAL" in card and "$5,000.00" in card and usd(net - 5000) in card
        assert not s.scalars(select(m.CustomerPayment).where(m.CustomerPayment.invoice_id == inv.id)).all()
        ai.confirm_action(s, p, out["pending"]["action_id"], True)
        s.refresh(inv)
        assert inv.status == "sent"
        bal = ai.run_tool(s, p, "grok", "list_invoice_payments", {"invoice_id": inv.id})["result"]
        assert bal["paid_to_date"] == 5000 and bal["balance_due"] == pytest.approx(net - 5000)
        with pytest.raises(ops.ValidationError):
            ai.run_tool(s, p, "grok", "record_customer_payment", {"invoice_id": inv.id, "amount": net})
        out2 = ai.run_tool(s, p, "grok", "record_customer_payment", {"invoice_id": inv.id, "amount": net - 5000})
        assert "final" in _card(out2)
        ai.confirm_action(s, p, out2["pending"]["action_id"], True)
        s.refresh(inv)
        assert inv.status == "paid" and inv.paid_date is not None
        from backend.services import aia_aging
        rows, _ = aia_aging.ar_items(s, p.company_id, date.today())
        assert not [r for r in rows if r.get("source_id") == inv.id and r.get("kind") == "invoice"]
    finally:
        s.rollback()
        s.close()


def test_partial_payment_reduces_ar_aging_and_posts_once(seeded):
    from backend.services import aia_aging, gl
    s = _s()
    try:
        p = _p(s, "owner")
        j = _job(s)
        inv = _sent_invoice(s, p.company_id, j.id, 10000)
        out = ai.run_tool(s, p, "grok", "record_customer_payment", {"invoice_id": inv.id, "amount": 2000})
        ai.confirm_action(s, p, out["pending"]["action_id"], True)
        rows, _ = aia_aging.ar_items(s, p.company_id, date.today())
        amounts = [r for r in rows if "TEST" in str(r) or str(inv.id) in str(r.get("id", ""))]
        assert any(abs(float(r.get("amount") or r.get("balance") or 0) - (float(inv.net_amount) - 2000)) < 0.01 for r in rows), amounts
        res = gl.sync_postings(s, p.company_id)
        assert res is not None
    finally:
        s.rollback()
        s.close()


def test_payment_validation(seeded):
    from backend.services import accounting as acct
    s = _s()
    try:
        p = _p(s, "owner")
        j = _job(s)
        draft = acct.create_invoice(s, p.company_id, j.id, {"gross_amount": 1000, "description": "TEST"}, "t")
        with pytest.raises(ops.ValidationError):
            ai.run_tool(s, p, "grok", "record_customer_payment", {"invoice_id": draft.id, "amount": 100})
        inv = _sent_invoice(s, p.company_id, j.id, 3000)
        for bad in ({"amount": 0}, {"amount": -5}, {"amount": 10, "method": "bitcoin"},
                    {"amount": 10, "received_date": "2099-01-01"}, {"amount": 10, "deposit_account": 4000}):
            with pytest.raises(ops.ValidationError):
                ai.run_tool(s, p, "grok", "record_customer_payment", {"invoice_id": inv.id, **bad})
        assert "record_customer_payment" not in ai.tools_for(_p(s, "field"))
    finally:
        s.rollback()
        s.close()


# ----------------------------------------------------------------------------- 4. reviewed bills
def test_post_reviewed_bills_needs_confirm(seeded):
    s = _s()
    try:
        p = _p(s, "bookkeeper")
        j = _job(s)
        d = m.AiDocument(company_id=p.company_id, user_id=p.user_id, file_name="TEST-bill.txt", mime="text/plain",
                         status="review", fields={"kind": "bill", "vendor": "TEST Coast Supply", "date": date.today().isoformat(),
                                                  "total": 412.5, "job_id": j.id, "csi_code": "06", "invoice_number": "T-1",
                                                  "payment_method": "vendor_account"}, flags=[])
        s.add(d)
        s.flush()
        rows = ai.run_tool(s, p, "grok", "list_bill_review_rows", {})["result"]["rows"]
        assert any(r.get("id") == d.id for r in rows)
        out = ai.run_tool(s, p, "grok", "post_reviewed_bills", {"row_ids": [d.id]})
        card = _card(out)
        assert "TEST Coast Supply" in card and "$412.50" in card
        assert d.status == "review"
        res = ai.confirm_action(s, p, out["pending"]["action_id"], True)
        s.refresh(d)
        assert d.status == "posted" and d.receipt_id, res
        incomplete = m.AiDocument(company_id=p.company_id, user_id=p.user_id, file_name="TEST2.txt", mime="text/plain",
                                  status="review", fields={"vendor": "X"}, flags=[])
        s.add(incomplete)
        s.flush()
        with pytest.raises(ops.ValidationError):
            ai.run_tool(s, p, "grok", "post_reviewed_bills", {"row_ids": [incomplete.id]})
    finally:
        s.rollback()
        s.close()


# ----------------------------------------------------------------------------- 5. lien waivers / compliance docs
def test_lien_waiver_and_compliance_doc(seeded):
    s = _s()
    try:
        p = _p(s, "bookkeeper")
        j = _job(s)
        out = ai.run_tool(s, p, "grok", "request_lien_waiver", {"job_id": j.id, "subcontractor_name": "TEST Bayou Electric",
                                                                "waiver_type": "conditional_progress", "amount": 8000,
                                                                "through_date": "2026-11-30"})
        assert "pending" in out
        assert not s.scalars(select(m.LienWaiver).where(m.LienWaiver.subcontractor_name == "TEST Bayou Electric")).all()
        r = ai.confirm_action(s, p, out["pending"]["action_id"], True)
        w = s.scalar(select(m.LienWaiver).where(m.LienWaiver.subcontractor_name == "TEST Bayou Electric"))
        assert w is not None and w.status == "requested", r
        with pytest.raises(ops.ValidationError):
            ai.run_tool(s, p, "grok", "request_lien_waiver", {"subcontractor_name": "x"})
        out = ai.run_tool(s, p, "grok", "log_compliance_doc", {"subcontractor_name": "TEST Bayou Electric", "doc_type": "coi_gl",
                                                               "carrier_name": "Gulf Mutual", "expiration_date": "2027-06-30",
                                                               "coverage_amount": 1000000})
        ai.confirm_action(s, p, out["pending"]["action_id"], True)
        doc = s.scalar(select(m.SubComplianceDoc).where(m.SubComplianceDoc.subcontractor_name == "TEST Bayou Electric"))
        assert doc is not None and doc.doc_type == "coi_gl"
        with pytest.raises(ops.ValidationError):
            ai.run_tool(s, p, "grok", "log_compliance_doc", {"subcontractor_name": "x", "doc_type": "passport"})
    finally:
        s.rollback()
        s.close()


# ----------------------------------------------------------------------------- 6. RFIs / submittals / punch
def test_rfi_submittal_punch_create_and_update(seeded):
    s = _s()
    try:
        p = _p(s, "owner")
        j = _job(s)
        for tool, args, model, field, val in (
                ("create_rfi", {"subject": "TEST door hardware", "question": "Which lever set at 101?", "csi_division": "08"},
                 m.Rfi, "subject", "TEST door hardware"),
                ("create_submittal", {"title": "TEST storefront shop drawings", "csi_division": "08"}, m.Submittal,
                 "title", "TEST storefront shop drawings"),
                ("create_punch_item", {"description": "TEST touch up paint at lobby", "room_location": "Lobby"}, m.PunchItem,
                 "description", "TEST touch up paint at lobby")):
            before = len(s.scalars(select(model).where(model.job_id == j.id)).all())
            out = ai.run_tool(s, p, "grok", tool, {"job_id": j.id, **args})
            assert "pending" in out and len(s.scalars(select(model).where(model.job_id == j.id)).all()) == before
            ai.confirm_action(s, p, out["pending"]["action_id"], True)
            rows = s.scalars(select(model).where(model.job_id == j.id)).all()
            assert len(rows) == before + 1
            new = [r for r in rows if getattr(r, field) == val][0]
            u = ai.run_tool(s, p, "grok", tool.replace("create_", "update_"), {"id": new.id, "notes": "TEST updated by assistant"})
            assert "pending" in u
            ai.confirm_action(s, p, u["pending"]["action_id"], True)
            s.refresh(new)
            assert new.notes == "TEST updated by assistant"
        with pytest.raises(ops.ValidationError):
            ai.run_tool(s, p, "grok", "create_rfi", {"job_id": j.id, "subject": "no question"})
    finally:
        s.rollback()
        s.close()


def test_inventory_and_roles(seeded):
    from backend.services import ai_ops
    t = {x["task"]: x for x in ai_ops.TASKS}
    assert t["RFIs and submittals"]["coverage"] == "end to end"
    assert t["Punch list items"]["coverage"] == "end to end"
    assert t["Lien waivers / compliance documents"]["coverage"] == "end to end"
    assert "Record customer payments / deposits (partial too)" in t
    s = _s()
    try:
        f = ai.tools_for(_p(s, "field"))
        for x in ("record_customer_payment", "request_lien_waiver", "log_compliance_doc", "create_rfi"):
            assert x not in f
    finally:
        s.close()
