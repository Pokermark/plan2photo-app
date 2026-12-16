"""v8.64.0: bid leveling - quotes side by side by CSI division / scope, low quote and spread, inclusions / exclusions,
picked sub per scope, branded Bid leveling sheet PDF, and assistant tools (read + confirm-gated change)."""
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from backend import models as m
from backend.services import ai_assistant as ai

CT = ZoneInfo("America/Chicago")
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    ai._RATE.clear()


def _in(hours):
    return (datetime.now(CT) + timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M")


def _bid(client):
    b = client.post("/v1/bids", json={"project_name": "TEST Leveling clinic", "owner_gc": "Coastal Health",
                                      "due_at": _in(72), "amount": 300000, "project_type": "commercial"}).json()
    ids = {}
    for name, div, status, amt in [("TEST Elec A", "26", "quote_received", 84200), ("TEST Elec B", "26", "quote_received", 91500),
                                   ("TEST Elec C", "26", "bidding", None), ("TEST Plumb A", "22", "quote_received", 56300),
                                   ("TEST Plumb B", "22", "quote_received", 54900)]:
        body = {"sub_name": name, "csi_division": div, "status": status}
        if amt is not None:
            body["quote_amount"] = amt
        ids[name] = client.post(f"/v1/bids/{b['id']}/invites", json=body).json()["id"]
    return b["id"], ids


def test_leveling_groups_low_spread_and_pick(client):
    bid, ids = _bid(client)
    L = client.get(f"/v1/bids/{bid}/leveling").json()
    g = {x["csi_division"]: x for x in L["groups"]}
    assert g["26"]["low_quote"] == 84200 and g["26"]["spread"] == 7300 and g["26"]["low_subs"] == ["TEST Elec A"]
    assert g["22"]["low_quote"] == 54900 and g["22"]["spread"] == 1400
    assert [s["sub_name"] for s in g["26"]["subs"]][-1] == "TEST Elec C"          # no quote sorts last
    assert L["low_total"] == 84200 + 54900
    r = client.patch(f"/v1/bid-invites/{ids['TEST Elec B']}/leveling",
                     json={"selected": True, "exclusions": "Fire alarm", "inclusions": "Gear and fixtures"})
    assert r.status_code == 200, r.text
    r = client.patch(f"/v1/bid-invites/{ids['TEST Elec A']}/leveling", json={"selected": True}).json()
    g = {x["csi_division"]: x for x in r["groups"]}
    picked = {s["sub_name"]: s["selected"] for s in g["26"]["subs"]}
    assert picked["TEST Elec A"] and not picked["TEST Elec B"]                   # one picked sub per scope
    b = next(s for s in g["26"]["subs"] if s["sub_name"] == "TEST Elec B")
    assert b["exclusions"] == "Fire alarm" and b["inclusions"] == "Gear and fixtures"
    r = client.patch(f"/v1/bid-invites/{ids['TEST Plumb A']}/leveling", json={"scope": "Site utilities"}).json()
    assert len([x for x in r["groups"] if x["csi_division"] == "22"]) == 2       # scope splits the division
    assert client.patch(f"/v1/bid-invites/{ids['TEST Plumb A']}/leveling", json={}).status_code == 422


def test_leveling_pdf_is_branded(client):
    bid, ids = _bid(client)
    r = client.get(f"/v1/bids/{bid}/leveling.pdf")
    assert r.status_code == 200 and r.content[:4] == b"%PDF" and "bid-leveling-" in r.headers["content-disposition"]
    import io
    from pypdf import PdfReader
    text = "".join(p.extract_text() for p in PdfReader(io.BytesIO(r.content)).pages)
    assert "CALHOUN" in text and "BID LEVELING SHEET" in text and "TEST Elec A" in text and "Spread" in text


def test_leveling_ui_present():
    js = (ROOT / "frontend" / "bids.js").read_text(encoding="utf-8")
    assert "data-level=" in js and "/leveling.pdf" in js and "data-lvlpick" in js


def test_assistant_leveling_read_and_confirm(seeded):
    from backend.database import SessionLocal
    from backend import auth
    import backend.api.main  # noqa: F401
    s = SessionLocal()
    try:
        p = auth.principal_for_user(s.scalar(select(m.UserAccount).where(m.UserAccount.role == "owner")))
        b = m.Bid(company_id=p.company_id, project_name="TEST AI leveling", owner_gc="", location="", project_type="commercial",
                  outcome="pending", due_at=datetime.now(CT) + timedelta(days=3), created_by="test")
        s.add(b)
        s.flush()
        i1 = m.BidInvite(company_id=p.company_id, bid_id=b.id, sub_name="TEST AI sub 1", csi_division="26",
                         status="quote_received", quote_amount=1000)
        i2 = m.BidInvite(company_id=p.company_id, bid_id=b.id, sub_name="TEST AI sub 2", csi_division="26",
                         status="quote_received", quote_amount=1200)
        s.add_all([i1, i2])
        s.flush()
        out = ai.run_tool(s, p, "grok", "bid_leveling", {"bid_id": b.id})["result"]
        assert out["groups"][0]["low_quote"] == 1000 and out["groups"][0]["spread"] == 200
        u = ai.run_tool(s, p, "grok", "update_bid_leveling", {"invite_id": i2.id, "selected": True, "exclusions": "Permits"})
        assert "pending" in u
        s.refresh(i2)
        assert not i2.selected and i2.exclusions is None                         # nothing changes before Confirm
        assert "TEST AI sub 2" in u["pending"]["summary"]
        ai.confirm_action(s, p, u["pending"]["action_id"], True)
        s.refresh(i2)
        assert i2.selected and i2.exclusions == "Permits"
    finally:
        s.rollback()
        s.close()
