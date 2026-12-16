"""v8.64.0: bid proposal built from a leveled bid (picked subs per CSI division, self-performed items, general conditions,
overhead / markup / fee / contingency, Mississippi contractor's tax rule), branded proposal PDF, assistant tools, and bid
leveling polish (scope when inviting)."""
import io
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from backend import models as m
from backend.services import ai_assistant as ai

CT = ZoneInfo("America/Chicago")
ROOT = Path(__file__).resolve().parents[1]
NO_ADDONS = {"overhead_pct": 0, "markup_pct": 0, "fee_pct": 0, "contingency_pct": 0}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    ai._RATE.clear()


def _in(hours):
    return (datetime.now(CT) + timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M")


def _bid(client, ptype="commercial", name="TEST Proposal clinic"):
    body = {"project_name": name, "owner_gc": "Coastal Health", "due_at": _in(72), "amount": 300000}
    if ptype:
        body["project_type"] = ptype
    return client.post("/v1/bids", json=body).json()["id"]


def _plain(client, ptype, pre_tax):
    """Bid with no subs; general conditions alone make the pre-tax total (all percentages zero)."""
    bid = _bid(client, ptype)
    r = client.patch(f"/v1/bids/{bid}/proposal", json={**NO_ADDONS, "general_conditions": pre_tax})
    assert r.status_code == 200, r.text
    return r.json()


def test_tax_residential_gets_no_tax(client):
    P = _plain(client, "residential", 250000)
    assert P["pre_tax_total"] == 250000
    assert P["ms_tax_applies"] is False and P["ms_contractor_tax"] == 0 and P["total"] == 250000


def test_tax_commercial_at_or_under_10000_gets_no_tax(client):
    for amt in (10000, 9999.99, 4500):
        P = _plain(client, "commercial", amt)
        assert P["pre_tax_total"] == amt
        assert P["ms_tax_applies"] is False and P["ms_contractor_tax"] == 0 and P["total"] == amt


def test_tax_commercial_over_10000_gets_tax(client):
    P = _plain(client, "commercial", 10000.01)
    assert P["ms_tax_applies"] is True
    want = float((Decimal("10000.01") * Decimal("0.0362694")).quantize(Decimal("0.01"), ROUND_HALF_UP))
    assert P["ms_contractor_tax"] == want
    assert P["total"] == pytest.approx(10000.01 + want, abs=0.005)
    assert P["ms_tax_label"] == "MS contractor's tax (3.5%, incl. tax on tax)"
    P = _plain(client, "", 50000)          # contract type not chosen: no tax figured
    assert P["ms_tax_applies"] is False and P["contract_type_missing"] is True


def test_proposal_from_leveled_bid_with_addons(client):
    bid = _bid(client)
    ids = {}
    for name, div, amt in [("TEST Elec A", "26", 84200), ("TEST Elec B", "26", 91500), ("TEST Plumb A", "22", 54900)]:
        ids[name] = client.post(f"/v1/bids/{bid}/invites", json={"sub_name": name, "csi_division": div,
                                                                  "status": "quote_received", "quote_amount": amt}).json()["id"]
    client.patch(f"/v1/bid-invites/{ids['TEST Elec B']}/leveling", json={"selected": True, "exclusions": "Fire alarm devices"})
    P = client.get(f"/v1/bids/{bid}/proposal").json()
    d = {x["csi_division"]: x for x in P["divisions"]}
    assert d["26"]["subs"][0]["sub_name"] == "TEST Elec B" and d["26"]["subs"][0]["basis"] == "picked"
    assert d["22"]["subs"][0]["amount"] == 54900 and "low quote" in d["22"]["subs"][0]["basis"]
    assert P["subs_total"] == 91500 + 54900
    assert any("Fire alarm devices" in x for x in P["exclusions"])
    r = client.patch(f"/v1/bids/{bid}/proposal", json={
        "overhead_pct": 10, "markup_pct": 5, "fee_pct": 3, "contingency_pct": 2, "general_conditions": 18500,
        "self_items": [{"description": "TEST supervision", "csi_division": "01", "amount": 12000}],
        "alternates": [{"description": "TEST deduct", "amount": -2100}, {"description": "TEST add", "amount": 6850}],
        "validity_days": 45})
    assert r.status_code == 200, r.text
    P = r.json()
    cost = Decimal("91500") + Decimal("54900") + Decimal("12000") + Decimal("18500")
    q = lambda v: v.quantize(Decimal("0.01"), ROUND_HALF_UP)
    oh = q(cost * Decimal("0.10"))
    mk = q((cost + oh) * Decimal("0.05"))
    fee = q((cost + oh + mk) * Decimal("0.03"))
    ct = q(cost * Decimal("0.02"))
    pre = cost + oh + mk + fee + ct
    tax = q(pre * Decimal("0.0362694"))
    assert P["cost_subtotal"] == float(cost) and P["pre_tax_total"] == float(pre)
    assert P["ms_contractor_tax"] == float(tax) and P["total"] == float(pre + tax)
    assert P["self_performed_total"] == 12000 and P["validity_days"] == 45
    assert [a["amount"] for a in P["alternates"]] == [-2100, 6850]
    assert client.patch(f"/v1/bids/{bid}/proposal", json={"overhead_pct": 150}).status_code == 422
    assert client.patch(f"/v1/bids/{bid}/proposal",
                        json={"self_items": [{"description": "x", "amount": -5}]}).status_code == 422


def test_proposal_pdf_is_branded(client):
    bid = _bid(client)
    client.post(f"/v1/bids/{bid}/invites", json={"sub_name": "TEST Elec A", "csi_division": "26",
                                                 "status": "quote_received", "quote_amount": 84200})
    client.patch(f"/v1/bids/{bid}/proposal", json={"alternates": [{"description": "TEST alt", "amount": 1000}]})
    r = client.get(f"/v1/bids/{bid}/proposal.pdf")
    assert r.status_code == 200 and r.content[:4] == b"%PDF" and "bid-proposal-" in r.headers["content-disposition"]
    from pypdf import PdfReader
    text = "".join(p.extract_text() for p in PdfReader(io.BytesIO(r.content)).pages)
    for needle in ("CALHOUN", "CONSTRUCTION PROPOSAL", "Division Summary", "Inclusions", "Exclusions", "Alternates",
                   "TEST alt", "Validity", "signature", "MS contractor's tax (3.5%, incl. tax on tax)", "TEST Elec A"):
        assert needle in text, needle


def test_scope_can_be_set_when_inviting(client):
    bid = _bid(client)
    r = client.post(f"/v1/bids/{bid}/invites", json={"sub_name": "TEST Drywall", "csi_division": "09", "scope": "Drywall & ACT"})
    assert r.status_code in (200, 201), r.text
    assert r.json()["scope"] == "Drywall & ACT"
    L = client.get(f"/v1/bids/{bid}/leveling").json()
    assert any(g["scope"] == "Drywall & ACT" for g in L["groups"])


def test_polish_and_proposal_ui_present():
    js = (ROOT / "frontend" / "bids.js").read_text(encoding="utf-8")
    css = (ROOT / "frontend" / "styles.css").read_text(encoding="utf-8")
    assert "name='scope'" in js and "bid-scroll-hint" in js and "data-prop=" in js and "/proposal.pdf" in js
    assert "bid-lvl-table" in js and "position:sticky" in css and ".bid-scroll-hint{display:block}" in css


def test_assistant_proposal_read_and_confirm(seeded):
    from backend.database import SessionLocal
    from backend import auth
    import backend.api.main  # noqa: F401
    s = SessionLocal()
    try:
        p = auth.principal_for_user(s.scalar(select(m.UserAccount).where(m.UserAccount.role == "owner")))
        b = m.Bid(company_id=p.company_id, project_name="TEST AI proposal", owner_gc="", location="", project_type="commercial",
                  outcome="pending", due_at=datetime.now(CT) + timedelta(days=3), created_by="test")
        s.add(b)
        s.flush()
        s.add(m.BidInvite(company_id=p.company_id, bid_id=b.id, sub_name="TEST AI sub", csi_division="26",
                          status="quote_received", quote_amount=50000))
        s.flush()
        out = ai.run_tool(s, p, "grok", "bid_proposal", {"bid_id": b.id})["result"]
        assert out["subs_total"] == 50000 and out["ms_tax_applies"] is True
        u = ai.run_tool(s, p, "grok", "update_bid_proposal", {"bid_id": b.id, "markup_pct": 5, "general_conditions": 2000})
        assert "pending" in u
        s.refresh(b)
        assert b.proposal_json is None                                   # nothing changes before Confirm
        assert "Markup %: 0.0 -> 5" in u["pending"]["detail"]
        ai.confirm_action(s, p, u["pending"]["action_id"], True)
        s.refresh(b)
        assert b.proposal_json and '"markup_pct": 5' in b.proposal_json
    finally:
        s.rollback()
        s.close()
