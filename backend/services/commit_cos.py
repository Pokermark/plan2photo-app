"""v8.28.0: change-order log for POs / commitments (PCO-001, PCO-002 ... per commitment).

Same rules as the sub change orders (services/contracts.py): a change is pending until approved; approving adds its amount
to the commitment's approved_co_amount (and keeps the amount before); voiding an approved change takes it back out; nothing
is deleted. A commitment's committed cost = original_amount + approved_co_amount, so job cost vs budget follows the log.

Commitments that already had a typed approved_co_amount before v8.28.0 keep it untouched: it shows as "typed before the
log" (approved_co_amount minus the approved log total). Once a commitment has a log entry the typed number is locked.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import models as m
from .operations import ConflictError, NotFoundError, ValidationError, audit, to_decimal
from .tax import money

ZERO = Decimal("0")


def _iso(dt):
    return dt.isoformat() if dt else None


def _f(v) -> float:
    return float(Decimal(v or 0))


def get_commitment(session: Session, cid: int, commitment_id: int) -> m.Commitment:
    c = session.get(m.Commitment, int(commitment_id))
    if c is None or c.company_id != cid:
        raise NotFoundError(f"Commitment {commitment_id} not found")
    return c


def serialize(c: m.CommitmentChangeOrder) -> dict:
    cm = c.commitment
    return {"id": c.id, "commitment_id": c.commitment_id, "job_id": c.job_id, "pco_number": c.pco_number,
            "label": f"PCO-{c.pco_number:03d}", "commitment_number": cm.number if cm else "", "kind": cm.kind if cm else "",
            "vendor_name": cm.vendor_name if cm else "", "csi_division": cm.csi_division if cm else "",
            "description": c.description, "amount": _f(c.amount), "status": c.status,
            "changes_before": _f(c.changes_before) if c.changes_before is not None else None,
            "committed_before": _f(Decimal(cm.original_amount or 0) + Decimal(c.changes_before)) if (cm and c.changes_before is not None) else None,
            "committed_after": _f(Decimal(cm.original_amount or 0) + Decimal(c.changes_before) + Decimal(c.amount)) if (cm and c.changes_before is not None) else None,
            "approved_by": c.approved_by, "approved_at": _iso(c.approved_at), "void_note": c.void_note,
            "voided_by": c.voided_by, "voided_at": _iso(c.voided_at), "created_by": c.created_by, "created_at": _iso(c.created_at)}


def get_co(session: Session, cid: int, pco_id: int) -> m.CommitmentChangeOrder:
    c = session.get(m.CommitmentChangeOrder, int(pco_id))
    if c is None or c.company_id != cid:
        raise NotFoundError(f"PO change order {pco_id} not found")
    return c


def list_cos(session: Session, cid: int, job_id: Optional[int] = None, commitment_id: Optional[int] = None,
             status: Optional[str] = None) -> list[dict]:
    q = select(m.CommitmentChangeOrder).where(m.CommitmentChangeOrder.company_id == cid)
    if job_id is not None:
        q = q.where(m.CommitmentChangeOrder.job_id == int(job_id))
    if commitment_id is not None:
        q = q.where(m.CommitmentChangeOrder.commitment_id == int(commitment_id))
    if status:
        q = q.where(m.CommitmentChangeOrder.status == status)
    return [serialize(c) for c in session.scalars(q.order_by(m.CommitmentChangeOrder.commitment_id, m.CommitmentChangeOrder.pco_number))]


def log_totals(session: Session, cid: int, commitment_id: int) -> dict:
    rows = list(session.scalars(select(m.CommitmentChangeOrder).where(m.CommitmentChangeOrder.company_id == cid,
                                                                      m.CommitmentChangeOrder.commitment_id == int(commitment_id))))
    appr = sum((Decimal(r.amount) for r in rows if r.status == "approved"), ZERO)
    pend = sum((Decimal(r.amount) for r in rows if r.status == "pending"), ZERO)
    return {"count": len(rows), "approved": appr, "approved_count": sum(1 for r in rows if r.status == "approved"),
            "pending": pend, "pending_count": sum(1 for r in rows if r.status == "pending")}


def totals_by_commitment(session: Session, cid: int, ids) -> dict[int, dict]:
    ids = [int(i) for i in ids]
    out: dict[int, dict] = {i: {"count": 0, "approved": ZERO, "pending": ZERO, "approved_count": 0, "pending_count": 0} for i in ids}
    if not ids:
        return out
    for r in session.scalars(select(m.CommitmentChangeOrder).where(m.CommitmentChangeOrder.company_id == cid,
                                                                   m.CommitmentChangeOrder.commitment_id.in_(ids))):
        t = out[r.commitment_id]
        t["count"] += 1
        if r.status == "approved":
            t["approved"] += Decimal(r.amount); t["approved_count"] += 1
        elif r.status == "pending":
            t["pending"] += Decimal(r.amount); t["pending_count"] += 1
    return out


def enrich(row: dict, t: dict) -> dict:
    """Add the log fields to a serialized commitment."""
    typed = Decimal(str(row.get("approved_co_amount") or 0)) - t["approved"]
    row.update({"co_log_count": t["count"], "co_log_approved": _f(t["approved"]), "co_log_approved_count": t["approved_count"],
                "co_log_pending": _f(t["pending"]), "co_log_pending_count": t["pending_count"],
                "co_typed_before_log": _f(typed), "co_locked": t["count"] > 0})
    return row


def create_co(session: Session, cid: int, commitment_id: int, *, amount: Any, description: str, actor: str = "Office",
              channel: str = "api") -> m.CommitmentChangeOrder:
    c = get_commitment(session, cid, commitment_id)
    if c.status in ("void", "cancelled"):
        raise ValidationError("This commitment is void - change orders can't be added")
    amt = money(to_decimal(amount, "amount"))
    if amt == 0:
        raise ValidationError("Enter the change amount (use - for a deduct)")
    desc = (description or "").strip()
    if not desc:
        raise ValidationError("Describe the change (what was added or taken out)")
    n = (session.scalar(select(func.max(m.CommitmentChangeOrder.pco_number))
                        .where(m.CommitmentChangeOrder.commitment_id == c.id)) or 0) + 1
    co = m.CommitmentChangeOrder(company_id=cid, commitment_id=c.id, job_id=c.job_id, pco_number=n, description=desc[:2000],
                                 amount=amt, status="pending", created_by=(actor or "")[:120])
    session.add(co)
    session.flush()
    audit(session, cid, "commitment_co.create", "commitment_change_order", co.id, actor, channel,
          {"commitment_id": c.id, "number": c.number, "pco": n, "amount": str(amt)})
    return co


def _check_revised(c: m.Commitment, new_changes: Decimal, what: str) -> None:
    revised = money(Decimal(c.original_amount or 0) + new_changes)
    if revised < 0:
        raise ValidationError(f"{what} would take {c.number} to {revised:,.2f} - it can't go below zero")
    if revised < Decimal(c.billed_to_date or 0):
        raise ValidationError(f"{what} would put {c.number} ({revised:,.2f}) below what is already billed "
                              f"({Decimal(c.billed_to_date or 0):,.2f})")


def approve_co(session: Session, cid: int, pco_id: int, actor: str = "Office", channel: str = "api") -> m.CommitmentChangeOrder:
    co = get_co(session, cid, pco_id)
    if co.status != "pending":
        raise ConflictError(f"PCO-{co.pco_number:03d} is {co.status} - only a pending change can be approved")
    c = co.commitment
    before = money(Decimal(c.approved_co_amount or 0))
    after = money(before + Decimal(co.amount))
    _check_revised(c, after, "This change")
    c.approved_co_amount = after
    co.changes_before, co.status = before, "approved"
    co.approved_by, co.approved_at = (actor or "")[:120], datetime.now(timezone.utc)
    session.flush()
    audit(session, cid, "commitment_co.approve", "commitment_change_order", co.id, actor, channel,
          {"commitment_id": c.id, "amount": str(co.amount), "changes_before": str(before), "changes_after": str(after)})
    return co


def void_co(session: Session, cid: int, pco_id: int, note: Optional[str] = None, actor: str = "Office",
            channel: str = "api") -> m.CommitmentChangeOrder:
    co = get_co(session, cid, pco_id)
    if co.status == "void":
        raise ConflictError(f"PCO-{co.pco_number:03d} is already void")
    c = co.commitment
    detail = {"commitment_id": c.id, "amount": str(co.amount), "was": co.status}
    if co.status == "approved":
        before = money(Decimal(c.approved_co_amount or 0))
        after = money(before - Decimal(co.amount))
        _check_revised(c, after, "Voiding this change")
        c.approved_co_amount = after
        detail.update(changes_before=str(before), changes_after=str(after))
    co.status, co.void_note = "void", (note or "")[:1000] or None
    co.voided_by, co.voided_at = (actor or "")[:120], datetime.now(timezone.utc)
    session.flush()
    audit(session, cid, "commitment_co.void", "commitment_change_order", co.id, actor, channel, detail)
    return co
