"""v8.56.0: Bids - the bids we are chasing (project, owner / GC, due date and time, estimate and amount), the subs invited
on each (invited, bidding, declined, quote received with amount) and the outcome (pending, won, lost, no-bid).
Bids due within DUE_SOON_HOURS are flagged; a won bid can be turned into a job (through the estimate when one is linked,
so the budget comes across; otherwise a new active job)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models as m
from .operations import ConflictError, NotFoundError, ValidationError, audit

LOCAL = ZoneInfo("America/Chicago")
OUTCOMES = ("pending", "won", "lost", "no_bid")
INVITE_STATUSES = ("invited", "bidding", "declined", "quote_received")
DUE_SOON_HOURS = 72


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _money(v: Any, name: str) -> Optional[Decimal]:
    if v in (None, ""):
        return None
    try:
        d = Decimal(str(v).replace("$", "").replace(",", "")).quantize(Decimal("0.01"))
    except InvalidOperation:
        raise ValidationError(f"{name} must be a number")
    if d < 0:
        raise ValidationError(f"{name} can't be negative")
    return d


def _due(v: Any) -> datetime:
    """'2026-12-18 14:00' / ISO / date only (5:00 PM Central). Stored in UTC."""
    if isinstance(v, datetime):
        dt = v
    else:
        s = str(v or "").strip().replace("T", " ")
        if not s:
            raise ValidationError("due date and time are required (YYYY-MM-DD HH:MM, Central)")
        try:
            dt = datetime.fromisoformat(s) if len(s) > 10 else datetime.fromisoformat(s + " 17:00")
        except ValueError:
            raise ValidationError("due must be YYYY-MM-DD HH:MM (Central time)")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=LOCAL)
    return dt.astimezone(timezone.utc)


def get_bid(session: Session, cid: int, bid_id: int) -> m.Bid:
    b = session.get(m.Bid, int(bid_id))
    if b is None or b.company_id != cid:
        raise NotFoundError(f"Bid {bid_id} not found")
    return b


def get_invite(session: Session, cid: int, invite_id: int) -> m.BidInvite:
    i = session.get(m.BidInvite, int(invite_id))
    if i is None or i.company_id != cid:
        raise NotFoundError(f"Bid invite {invite_id} not found")
    return i


def _invites(session: Session, bid_id: int) -> list[m.BidInvite]:
    return list(session.scalars(select(m.BidInvite).where(m.BidInvite.bid_id == bid_id).order_by(m.BidInvite.id)))


def serialize_invite(i: m.BidInvite) -> dict:
    return {"id": i.id, "bid_id": i.bid_id, "sub_name": i.sub_name, "csi_division": i.csi_division, "contact": i.contact,
            "status": i.status, "quote_amount": float(i.quote_amount) if i.quote_amount is not None else None, "notes": i.notes,
            "scope": i.scope, "inclusions": i.inclusions, "exclusions": i.exclusions, "selected": bool(i.selected)}


def serialize_bid(session: Session, b: m.Bid, now: Optional[datetime] = None) -> dict:
    now = now or _now()
    due = b.due_at if b.due_at.tzinfo else b.due_at.replace(tzinfo=timezone.utc)
    hours = (due - now).total_seconds() / 3600
    inv = _invites(session, b.id)
    est = session.get(m.Estimate, b.estimate_id) if b.estimate_id else None
    return {"id": b.id, "project_name": b.project_name, "owner_gc": b.owner_gc, "project_type": b.project_type,
            "location": b.location, "due_at": due.astimezone(LOCAL).isoformat(timespec="minutes"),
            "due_local": due.astimezone(LOCAL).strftime("%a %b %d, %Y %I:%M %p CT").replace(" 0", " "),
            "hours_until_due": round(hours, 1), "overdue": b.outcome == "pending" and hours < 0,
            "due_soon": b.outcome == "pending" and 0 <= hours <= DUE_SOON_HOURS,
            "estimate_id": b.estimate_id, "estimate_number": est.estimate_number if est else None,
            "amount": float(b.amount) if b.amount is not None else None, "outcome": b.outcome, "outcome_note": b.outcome_note,
            "job_id": b.job_id, "can_convert": b.outcome == "won" and not b.job_id, "notes": b.notes,
            "invites": [serialize_invite(i) for i in inv],
            "invite_counts": {s: sum(1 for i in inv if i.status == s) for s in INVITE_STATUSES}}


def list_bids(session: Session, cid: int, outcome: Optional[str] = None) -> dict:
    q = select(m.Bid).where(m.Bid.company_id == cid)
    if outcome:
        q = q.where(m.Bid.outcome == outcome)
    rows = [serialize_bid(session, b) for b in session.scalars(q.order_by(m.Bid.due_at))]
    rows.sort(key=lambda r: (r["outcome"] != "pending", r["due_at"]))
    return {"bids": rows, "due_soon": sum(r["due_soon"] for r in rows), "overdue": sum(r["overdue"] for r in rows),
            "due_soon_hours": DUE_SOON_HOURS}


def _apply(session: Session, cid: int, b: m.Bid, data: dict) -> None:
    if "project_name" in data and data["project_name"] is not None:
        t = str(data["project_name"]).strip()
        if not t:
            raise ValidationError("project name is required")
        b.project_name = t[:200]
    for f in ("owner_gc", "location"):
        if f in data and data[f] is not None:
            setattr(b, f, str(data[f]).strip()[:200])
    if data.get("project_type") not in (None, ""):
        if data["project_type"] not in m.PROJECT_TYPES:
            raise ValidationError("project_type must be commercial or residential")
        b.project_type = data["project_type"]
    if data.get("due_at") not in (None, ""):
        b.due_at = _due(data["due_at"])
    if "estimate_id" in data:
        eid = data["estimate_id"]
        if eid in (None, ""):
            b.estimate_id = None
        else:
            e = session.get(m.Estimate, int(eid))
            if e is None or e.company_id != cid:
                raise NotFoundError(f"Estimate {eid} not found")
            b.estimate_id = e.id
            if b.amount is None and "amount" not in data:
                from . import estimating as est
                b.amount = Decimal(str(est.estimate_pricing(e, est._lines(session, e.id)).get("grand_total") or 0)) or None
            if not b.project_type and e.contract_type in m.PROJECT_TYPES:
                b.project_type = e.contract_type
    if "amount" in data:
        b.amount = _money(data["amount"], "amount")
    if data.get("outcome") not in (None, ""):
        if data["outcome"] not in OUTCOMES:
            raise ValidationError("outcome must be pending, won, lost or no_bid")
        b.outcome = data["outcome"]
    for f in ("outcome_note", "notes"):
        if f in data:
            setattr(b, f, (str(data[f]).strip() or None) if data[f] is not None else None)


def create_bid(session: Session, cid: int, data: dict, actor: str = "unknown", channel: str = "api") -> dict:
    if not str(data.get("project_name") or "").strip():
        raise ValidationError("project name is required")
    b = m.Bid(company_id=cid, project_name="", owner_gc="", location="", project_type="", outcome="pending",
              due_at=_due(data.get("due_at")), created_by=(actor or "unknown")[:120])
    _apply(session, cid, b, data)
    session.add(b)
    session.flush()
    for inv in data.get("invites") or []:
        add_invite(session, cid, b.id, inv, actor, channel)
    audit(session, cid, "bid.create", "bid", b.id, actor, channel, {"project_name": b.project_name, "due_at": b.due_at.isoformat()})
    return serialize_bid(session, b)


def update_bid(session: Session, cid: int, bid_id: int, data: dict, actor: str = "unknown", channel: str = "api") -> dict:
    b = get_bid(session, cid, bid_id)
    old = b.outcome
    _apply(session, cid, b, data)
    session.flush()
    audit(session, cid, "bid.update", "bid", b.id, actor, channel, {**{k: str(v) for k, v in data.items()}, "previous_outcome": old})
    return serialize_bid(session, b)


def add_invite(session: Session, cid: int, bid_id: int, data: dict, actor: str = "unknown", channel: str = "api") -> dict:
    b = get_bid(session, cid, bid_id)
    name = " ".join(str(data.get("sub_name") or "").split())
    if not name:
        raise ValidationError("sub name is required")
    i = m.BidInvite(company_id=cid, bid_id=b.id, sub_name=name[:200], status="invited")
    _apply_invite(i, data)
    session.add(i)
    session.flush()
    audit(session, cid, "bid.invite", "bid", b.id, actor, channel, {"sub_name": name, "status": i.status})
    return serialize_invite(i)


def _apply_invite(i: m.BidInvite, data: dict) -> None:
    for f, mx in (("csi_division", 20), ("contact", 200), ("scope", 120)):   # v8.64.0: scope can be set when inviting
        if f in data:
            setattr(i, f, (str(data[f]).strip()[:mx] or None) if data[f] is not None else None)
    if "notes" in data:
        i.notes = (str(data["notes"]).strip() or None) if data["notes"] is not None else None
    if data.get("status") not in (None, ""):
        if data["status"] not in INVITE_STATUSES:
            raise ValidationError("status must be invited, bidding, declined or quote_received")
        i.status = data["status"]
    if "quote_amount" in data:
        i.quote_amount = _money(data["quote_amount"], "quote_amount")
    if i.status == "quote_received" and i.quote_amount is None:
        raise ValidationError("Enter the quote amount when a quote is received")


def update_invite(session: Session, cid: int, invite_id: int, data: dict, actor: str = "unknown", channel: str = "api") -> dict:
    i = get_invite(session, cid, invite_id)
    if data.get("sub_name"):
        i.sub_name = " ".join(str(data["sub_name"]).split())[:200]
    _apply_invite(i, data)
    session.flush()
    audit(session, cid, "bid.invite_update", "bid", i.bid_id, actor, channel, {"invite_id": i.id, **{k: str(v) for k, v in data.items()}})
    return serialize_invite(i)


def convert_to_job(session: Session, cid: int, bid_id: int, data: Optional[dict] = None, actor: str = "unknown",
                   channel: str = "api") -> dict:
    """Won bid -> job. With a linked estimate the estimate's own convert runs (budget lines + MS tax by contract type)."""
    data = data or {}
    b = get_bid(session, cid, bid_id)
    if b.outcome != "won":
        raise ValidationError("Only a won bid can become a job - mark it won first")
    if b.job_id:
        raise ConflictError(f"This bid is already job {b.job_id}")
    if b.estimate_id:
        from . import estimating as est
        e = session.get(m.Estimate, b.estimate_id)
        if e is not None and e.status == "converted" and e.converted_job_id:
            b.job_id = e.converted_job_id
        else:
            out = est.convert_to_job(session, cid, b.estimate_id, data, actor, channel)
            b.job_id = out.get("job_id") or (out.get("job") or {}).get("id")
    else:
        from . import operations as ops
        ptype = data.get("project_type") or b.project_type
        if ptype not in m.PROJECT_TYPES:
            raise ValidationError("Choose commercial or residential for the new job (Mississippi contractor's tax depends on it)")
        num = str(data.get("job_number") or "").strip()
        if not num:
            raise ValidationError("job_number is required")
        j = ops.create_job(session, cid, {"job_number": num, "name": b.project_name, "client_name": b.owner_gc,
                                          "city_state": b.location, "project_type": ptype, "status": "active",
                                          "pre_tax_contract_amount": b.amount or 0}, actor, channel)
        b.job_id = j.id
    session.flush()
    audit(session, cid, "bid.convert", "bid", b.id, actor, channel, {"job_id": b.job_id})
    return serialize_bid(session, b)
