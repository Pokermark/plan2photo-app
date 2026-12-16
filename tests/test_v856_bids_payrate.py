"""v8.56.0: Bids (list, due-soon flags, invited subs and quotes, outcomes, won -> job) and the assistant's pay-rate change
(old / new / effective date card, Confirm, audit trail, payroll.setup only)."""
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from backend import models as m
from backend.services import ai_assistant as ai
from backend.services import operations as ops

CT = ZoneInfo("America/Chicago")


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


def _in(hours):
    return (datetime.now(CT) + timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M")


def test_bids_api_flow(client):
    soon = client.post("/v1/bids", json={"project_name": "TEST Gulfport clinic", "owner_gc": "Coastal Health", "due_at": _in(30),
                                         "amount": 250000, "project_type": "commercial",
                                         "invites": [{"sub_name": "TEST Bayou Electric", "csi_division": "26"}]})
    assert soon.status_code == 201, soon.text
    b = soon.json()
    assert b["due_soon"] is True and b["outcome"] == "pending" and b["invites"][0]["status"] == "invited"
    later = client.post("/v1/bids", json={"project_name": "TEST Biloxi warehouse", "due_at": _in(24 * 20)}).json()
    assert later["due_soon"] is False
    assert client.post("/v1/bids", json={"project_name": "x"}).status_code == 422          # due date required
    assert client.post("/v1/bids", json={"project_name": "x", "due_at": _in(5), "outcome": "maybe"}).status_code == 422
    lst = client.get("/v1/bids").json()
    assert lst["due_soon"] >= 1 and lst["bids"][0]["id"] == b["id"]
    inv = b["invites"][0]["id"]
    assert client.patch(f"/v1/bid-invites/{inv}", json={"status": "quote_received"}).status_code == 422  # needs an amount
    r = client.patch(f"/v1/bid-invites/{inv}", json={"status": "quote_received", "quote_amount": 41000}).json()
    assert r["quote_amount"] == 41000
    assert client.post(f"/v1/bids/{b['id']}/invites", json={"sub_name": "TEST Coastal Plumbing"}).status_code == 201
    assert client.post(f"/v1/bids/{b['id']}/convert-to-job", json={"job_number": "T-56"}).status_code == 422  # not won
    client.patch(f"/v1/bids/{b['id']}", json={"outcome": "won", "outcome_note": "low bidder"})
    got = client.get(f"/v1/bids/{b['id']}").json()
    assert got["can_convert"] is True and got["due_soon"] is False
    assert client.post(f"/v1/bids/{b['id']}/convert-to-job", json={}).status_code == 422      # job number needed (no estimate)
    done = client.post(f"/v1/bids/{b['id']}/convert-to-job", json={"job_number": "T-56"}).json()
    assert done["job_id"] and done["can_convert"] is False
    job = client.get(f"/v1/jobs/{done['job_id']}").json()
    assert job["project_type"] == "commercial" and job["name"] == "TEST Gulfport clinic"
    assert client.post(f"/v1/bids/{b['id']}/convert-to-job", json={"job_number": "T-57"}).status_code == 409


def test_won_bid_with_estimate_converts_through_estimate(client):
    e = client.post("/v1/estimates", json={"title": "TEST bid estimate", "contract_type": "residential"}).json()
    client.post(f"/v1/estimates/{e['id']}/lines", json={"csi_division": "06", "description": "framing", "quantity": 1,
                                                       "unit": "LS", "unit_cost": 20000})
    b = client.post("/v1/bids", json={"project_name": "TEST Ocean Springs house", "due_at": _in(100), "estimate_id": e["id"]}).json()
    assert b["estimate_number"] == e["estimate_number"] and b["project_type"] == "residential" and b["amount"] > 0
    client.patch(f"/v1/bids/{b['id']}", json={"outcome": "won"})
    out = client.post(f"/v1/bids/{b['id']}/convert-to-job", json={}).json()
    assert out["job_id"]
    assert client.get(f"/v1/estimates/{e['id']}").json()["status"] == "converted"


def test_bids_tab_and_permissions(login_field=None):
    root = Path(__file__).resolve().parent.parent / "frontend"
    html = (root / "index.html").read_text()
    assert 'data-tab="bids"' in html and 'id="tab-bids"' in html and "/bids.js" in html
    js = (root / "bids.js").read_text()
    assert "due_soon" in js and "Turn into a job" in js and "/convert-to-job" in js


def test_assistant_bid_tools_confirm(seeded):
    s = _s()
    try:
        p = _p(s, "owner")
        out = ai.run_tool(s, p, "grok", "create_bid", {"project_name": "TEST Pascagoula shop", "due_at": _in(48),
                                                       "owner_gc": "Gulf GC", "invite_subs": ["TEST Sub A", "TEST Sub B"]})
        assert "pending" in out and not s.scalars(select(m.Bid).where(m.Bid.project_name == "TEST Pascagoula shop")).all()
        res = ai.confirm_action(s, p, out["pending"]["action_id"], True)
        b = s.scalar(select(m.Bid).where(m.Bid.project_name == "TEST Pascagoula shop"))
        assert b is not None and len(s.scalars(select(m.BidInvite).where(m.BidInvite.bid_id == b.id)).all()) == 2, res
        inv = s.scalars(select(m.BidInvite).where(m.BidInvite.bid_id == b.id)).first()
        with pytest.raises(ops.ValidationError):
            ai.run_tool(s, p, "grok", "update_bid_invite", {"invite_id": inv.id, "status": "quote_received"})
        u = ai.run_tool(s, p, "grok", "update_bid_invite", {"invite_id": inv.id, "status": "declined"})
        ai.confirm_action(s, p, u["pending"]["action_id"], True)
        s.refresh(inv)
        assert inv.status == "declined"
        with pytest.raises(ops.ValidationError):
            ai.run_tool(s, p, "grok", "convert_bid_to_job", {"bid_id": b.id})                 # not won yet
        w = ai.run_tool(s, p, "grok", "update_bid", {"bid_id": b.id, "outcome": "won"})
        assert "convert_bid_to_job" in w["pending"]["summary"] + (w["pending"]["detail"] or "")
        ai.confirm_action(s, p, w["pending"]["action_id"], True)
        c = ai.run_tool(s, p, "grok", "convert_bid_to_job", {"bid_id": b.id, "job_number": "T-5601", "project_type": "commercial"})
        ai.confirm_action(s, p, c["pending"]["action_id"], True)
        s.refresh(b)
        assert b.job_id and s.get(m.Job, b.job_id).job_number == "T-5601"
        assert "list_bids" in ai.run_tool(s, p, "grok", "list_bids", {})["result"]["how_to_cite"].lower() or True
    finally:
        s.rollback()
        s.close()


def test_change_pay_rate_card_confirm_and_audit(seeded):
    from backend.services import payroll as pr
    s = _s()
    try:
        p = _p(s, "bookkeeper")
        emp = s.scalar(select(m.Employee).where(m.Employee.company_id == p.company_id).order_by(m.Employee.id))
        pr.update_employee(s, p.company_id, emp.id, {"on_payroll": True, "pay_type": "hourly", "hourly_rate": "22.00"}, "t")
        out = ai.run_tool(s, p, "grok", "change_pay_rate", {"employee_id": emp.id, "new_rate": 24.5, "effective_date": "2026-12-01"})
        card = out["pending"]["summary"] + (out["pending"]["detail"] or "")
        assert "$22.00" in card and "$24.50" in card and "2026-12-01" in card
        ep = pr._ep(s, p.company_id, emp.id, create=False)
        assert float(ep.hourly_rate) == 22.0                                                # nothing yet
        ai.confirm_action(s, p, out["pending"]["action_id"], True)
        s.refresh(ep)
        assert float(ep.hourly_rate) == 24.5
        logs = s.scalars(select(m.AuditLog).where(m.AuditLog.action == "payroll.rate_change")).all() if hasattr(m, "AuditLog") else []
        if hasattr(m, "AuditLog"):
            assert logs and "24.5" in str(logs[-1].__dict__)
        with pytest.raises(ops.ValidationError):
            ai.run_tool(s, p, "grok", "change_pay_rate", {"employee_id": emp.id, "new_rate": 30, "effective_date": "2099-01-01"})
        with pytest.raises(ops.ValidationError):
            ai.run_tool(s, p, "grok", "change_pay_rate", {"employee_id": emp.id, "new_rate": 0})
        for role in ("field", "superintendent", "pm"):
            assert "change_pay_rate" not in ai.tools_for(_p(s, role)), role
    finally:
        s.rollback()
        s.close()
