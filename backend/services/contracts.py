"""Change orders, subcontracts (sub POs) and subcontractor draws / pay applications.

Change-order MS contractor's tax (commercial only, contract over $10,000):
  revised contract = original pre-tax + all APPROVED change orders.
  CO tax delta = tax(revised incl. this CO) - tax(revised before this CO), where tax(x) = x * 0.0362694 when x > 10,000
  (i.e. total = x * 1.0362694), else 0. The delta is frozen on approval so the job's revised MS tax always equals the
  sum of original tax + every approved CO's tax delta, to the penny. Residential = always $0.
Retainage: retainage_held = gross * retainage_pct / 100 (rounded to cents), net_payable = gross - retainage.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import models as m
from .csi import CSI_TITLES
from .operations import (ConflictError, NotFoundError, ValidationError, _iso, audit, contract_summary, get_job, num,
                         require_cost_code, to_date, to_decimal)
from .tax import calculate_ms_contractors_tax, money

ZERO = Decimal("0")


# ============================================================================= change orders
def _approved_total(session: Session, job: m.Job, exclude_id: Optional[int] = None) -> Decimal:
    q = select(func.coalesce(func.sum(m.ChangeOrder.pre_tax_amount), 0)).where(
        m.ChangeOrder.company_id == job.company_id, m.ChangeOrder.job_id == job.id, m.ChangeOrder.status == "approved")
    if exclude_id is not None:
        q = q.where(m.ChangeOrder.id != exclude_id)
    return Decimal(str(session.scalar(q)))


def co_tax_impact(session: Session, job: m.Job, amount: Any, exclude_id: Optional[int] = None) -> dict:
    """What approving a CO of 'amount' (pre-tax) would do to the contract right now."""
    amt = money(to_decimal(amount, "pre_tax_amount"))
    base = money(Decimal(job.pre_tax_contract_amount or 0) + _approved_total(session, job, exclude_id))
    after = base + amt
    if after < 0:
        raise ValidationError(f"This deduct would make the revised contract negative ({after:,.2f})")
    t0 = calculate_ms_contractors_tax(base, job.project_type)
    t1 = calculate_ms_contractors_tax(after, job.project_type)
    tax = money(t1.ms_contractors_tax - t0.ms_contractors_tax)
    return {"job_id": job.id, "project_type": job.project_type, "pre_tax_amount": num(amt),
            "ms_contractors_tax": num(tax), "total_amount": num(amt + tax),
            "revised_pre_tax_before": num(base), "revised_pre_tax_after": num(after),
            "revised_ms_tax_after": num(t1.ms_contractors_tax), "revised_total_after": num(t1.total_with_tax),
            "ms_tax_applies": t1.taxable, "reason": t1.reason}


def serialize_change_order(session: Session, co: m.ChangeOrder) -> dict:
    d = {"id": co.id, "company_id": co.company_id, "job_id": co.job_id, "job_name": co.job.name if co.job else None,
         "job_number": co.job.job_number if co.job else None, "co_number": co.co_number, "title": co.title,
         "description": co.description, "csi_code": co.csi_code,
         "csi_title": CSI_TITLES.get(co.csi_code or "", "") if co.csi_code else None,
         "pre_tax_amount": num(co.pre_tax_amount), "budget_adjustment": num(co.budget_adjustment),
         "ms_contractors_tax": num(co.ms_contractors_tax), "total_amount": num(co.total_amount),
         "status": co.status, "submitted_at": _iso(co.submitted_at), "approved_by": co.approved_by,
         "approved_at": _iso(co.approved_at), "review_note": co.review_note, "budget_line_id": co.budget_line_id,
         "created_by": co.created_by, "created_at": _iso(co.created_at)}
    if co.status in ("draft", "submitted"):
        try:
            imp = co_tax_impact(session, co.job, co.pre_tax_amount, exclude_id=co.id)
            d.update(ms_contractors_tax=imp["ms_contractors_tax"], total_amount=imp["total_amount"],
                     tax_basis="projected if approved now")
        except ValidationError as e:
            d["tax_basis"] = str(e)
    else:
        d["tax_basis"] = "frozen at approval" if co.status == "approved" else "rejected (no contract impact)"
    return d


def get_change_order(session: Session, company_id: int, co_id: int) -> m.ChangeOrder:
    co = session.get(m.ChangeOrder, int(co_id))
    if co is None or co.company_id != company_id:
        raise NotFoundError(f"Change order {co_id} not found")
    return co


def _next_co_number(session: Session, company_id: int, job_id: int) -> str:
    n = session.scalar(select(func.count(m.ChangeOrder.id)).where(m.ChangeOrder.company_id == company_id,
                                                                    m.ChangeOrder.job_id == job_id)) or 0
    while True:
        n += 1
        num_ = f"CO-{n:03d}"
        if not session.scalar(select(m.ChangeOrder.id).where(m.ChangeOrder.company_id == company_id,
                                                              m.ChangeOrder.job_id == job_id,
                                                              m.ChangeOrder.co_number == num_)):
            return num_


def create_change_order(session: Session, company_id: int, *, job_id: int, title: str, pre_tax_amount: Any,
                        description: str = "", csi_code: Any = None, budget_adjustment: Any = 0,
                        status: str = "draft", actor: str = "Office", channel: str = "api") -> m.ChangeOrder:
    job = get_job(session, company_id, job_id)
    if not (title or "").strip():
        raise ValidationError("title is required")
    amt = money(to_decimal(pre_tax_amount, "pre_tax_amount"))
    if amt == 0:
        raise ValidationError("pre_tax_amount cannot be zero (use a negative amount for a deductive CO)")
    code = require_cost_code(session, company_id, csi_code) if csi_code not in (None, "") else None
    badj = money(to_decimal(budget_adjustment or 0, "budget_adjustment"))
    if badj != 0 and code is None:
        raise ValidationError("budget_adjustment needs a csi_code (which division's budget to revise)")
    if status not in ("draft", "submitted"):
        raise ValidationError("A new change order starts as 'draft' or 'submitted'; approve it afterwards")
    imp = co_tax_impact(session, job, amt)
    co = m.ChangeOrder(company_id=company_id, job_id=job.id, co_number=_next_co_number(session, company_id, job.id),
                       title=title.strip()[:200], description=description or "", csi_code=code, pre_tax_amount=amt,
                       budget_adjustment=badj, ms_contractors_tax=Decimal(str(imp["ms_contractors_tax"])),
                       total_amount=Decimal(str(imp["total_amount"])), status=status,
                       submitted_at=datetime.now(timezone.utc) if status == "submitted" else None,
                       created_by=(actor or "")[:120])
    session.add(co)
    session.flush()
    audit(session, company_id, "change_order.create", "change_order", co.id, actor, channel,
          {"job_id": job.id, "co_number": co.co_number, "pre_tax_amount": str(amt), "csi_code": code,
           "budget_adjustment": str(badj), "status": status})
    return co


def update_change_order(session: Session, company_id: int, co_id: int, changes: dict, actor: str = "Office",
                        channel: str = "api") -> m.ChangeOrder:
    co = get_change_order(session, company_id, co_id)
    if co.status not in ("draft", "submitted"):
        raise ConflictError(f"{co.co_number} is {co.status}; approved/rejected change orders are locked")
    changes = {k: v for k, v in changes.items() if v is not None}
    if "title" in changes:
        if not str(changes["title"]).strip():
            raise ValidationError("title is required")
        co.title = str(changes["title"]).strip()[:200]
    if "description" in changes:
        co.description = changes["description"]
    if "csi_code" in changes:
        co.csi_code = require_cost_code(session, company_id, changes["csi_code"]) if changes["csi_code"] != "" else None
    if "pre_tax_amount" in changes:
        amt = money(to_decimal(changes["pre_tax_amount"], "pre_tax_amount"))
        if amt == 0:
            raise ValidationError("pre_tax_amount cannot be zero")
        co.pre_tax_amount = amt
    if "budget_adjustment" in changes:
        co.budget_adjustment = money(to_decimal(changes["budget_adjustment"], "budget_adjustment"))
    if co.budget_adjustment != 0 and not co.csi_code:
        raise ValidationError("budget_adjustment needs a csi_code")
    imp = co_tax_impact(session, co.job, co.pre_tax_amount, exclude_id=co.id)
    co.ms_contractors_tax = Decimal(str(imp["ms_contractors_tax"]))
    co.total_amount = Decimal(str(imp["total_amount"]))
    session.flush()
    audit(session, company_id, "change_order.update", "change_order", co.id, actor, channel,
          {k: str(v) for k, v in changes.items()})
    return co


_CO_FLOW = {"draft": {"submitted", "approved", "rejected"}, "submitted": {"draft", "approved", "rejected"},
            "approved": set(), "rejected": set()}


def set_change_order_status(session: Session, company_id: int, co_id: int, status: str,
                            approved_by: Optional[str] = None, note: Optional[str] = None,
                            channel: str = "api") -> m.ChangeOrder:
    co = get_change_order(session, company_id, co_id)
    if status not in m.CO_STATUSES:
        raise ValidationError(f"status must be one of {', '.join(m.CO_STATUSES)}")
    if status == co.status:
        return co
    if status not in _CO_FLOW[co.status]:
        raise ConflictError(f"{co.co_number} is {co.status}; cannot move to {status}")
    who = (approved_by or "Office").strip()[:120]
    old = co.status
    now = datetime.now(timezone.utc)
    if status == "submitted":
        co.submitted_at = now
    if status == "approved":
        imp = co_tax_impact(session, co.job, co.pre_tax_amount, exclude_id=co.id)   # frozen tax delta
        co.ms_contractors_tax = Decimal(str(imp["ms_contractors_tax"]))
        co.total_amount = Decimal(str(imp["total_amount"]))
        co.approved_by, co.approved_at = who, now
        if co.csi_code and co.budget_adjustment != 0:
            line = m.JobBudgetLine(company_id=company_id, job_id=co.job_id, csi_code=co.csi_code,
                                   description=f"{co.co_number}: {co.title}"[:300],
                                   budget_amount=co.budget_adjustment, source="change_order")
            session.add(line)
            session.flush()
            co.budget_line_id = line.id
    if status == "rejected":
        co.approved_by, co.approved_at = None, None
        co.review_note = note or co.review_note
    if note:
        co.review_note = note
    co.status = status
    session.flush()
    audit(session, company_id, f"change_order.{status}", "change_order", co.id, who, channel,
          {"from": old, "to": status, "co_number": co.co_number, "ms_contractors_tax": str(co.ms_contractors_tax),
           "budget_line_id": co.budget_line_id, "note": note})
    return co


def list_change_orders(session: Session, company_id: int, job_id: Optional[int] = None,
                       status: Optional[str] = None) -> list[dict]:
    q = select(m.ChangeOrder).where(m.ChangeOrder.company_id == company_id)
    if job_id is not None:
        q = q.where(m.ChangeOrder.job_id == job_id)
    if status:
        q = q.where(m.ChangeOrder.status == status)
    return [serialize_change_order(session, c) for c in session.scalars(q.order_by(m.ChangeOrder.job_id, m.ChangeOrder.co_number))]


def job_contract(session: Session, company_id: int, job_id: int) -> dict:
    job = get_job(session, company_id, job_id)
    return {"job_id": job.id, "job_number": job.job_number, "project_type": job.project_type,
            **contract_summary(session, job), "change_orders": list_change_orders(session, company_id, job.id)}


# ============================================================================= subcontracts
def default_retainage(project_type: str) -> Decimal:
    return Decimal("10") if project_type == "commercial" else Decimal("0")


def _billing(session: Session, sub_id: int) -> dict[str, Decimal]:
    out = {s: ZERO for s in m.DRAW_STATUSES}
    ret = ZERO
    for st, gross, r in session.execute(
            select(m.SubcontractorDraw.status, func.sum(m.SubcontractorDraw.gross_amount),
                   func.sum(m.SubcontractorDraw.retainage_held))
            .where(m.SubcontractorDraw.subcontract_id == sub_id).group_by(m.SubcontractorDraw.status)):
        out[st] = Decimal(str(gross or 0))
        if st in ("approved", "paid"):
            ret += Decimal(str(r or 0))
    out["retainage"] = ret
    return out


def _sco_totals(session: Session, sub_id: int) -> dict:
    out = {"approved": ZERO, "pending": ZERO, "approved_count": 0, "pending_count": 0}
    for st, amt, n in session.execute(select(m.SubcontractChangeOrder.status, func.coalesce(func.sum(m.SubcontractChangeOrder.amount), 0),
                                             func.count()).where(m.SubcontractChangeOrder.subcontract_id == sub_id)
                                      .group_by(m.SubcontractChangeOrder.status)):
        if st in ("approved", "pending"):
            out[st] = Decimal(str(amt))
            out[st + "_count"] = n
    return out


def serialize_subcontract(session: Session, s: m.Subcontract) -> dict:
    b = _billing(session, s.id)
    billed = b["approved"] + b["paid"] + b["pending"]
    sc = _sco_totals(session, s.id)
    return {"id": s.id, "company_id": s.company_id, "job_id": s.job_id, "job_name": s.job.name if s.job else None,
            "job_number": s.job.job_number if s.job else None, "csi_code": s.csi_code,
            "csi_title": CSI_TITLES.get(s.csi_code, ""), "subcontractor_name": s.subcontractor_name,
            "trade_description": s.trade_description, "contract_amount": num(s.contract_amount),
            "retainage_pct": float(s.retainage_pct), "status": s.status, "notes": s.notes,
            "billed_approved": num(b["approved"] + b["paid"]), "billed_pending": num(b["pending"]),
            "billed_flagged": num(b["flagged"]), "paid_gross": num(b["paid"]), "billed_to_date": num(billed),
            "retainage_held_to_date": num(b["retainage"]),
            "original_amount": num(money(Decimal(s.contract_amount) - sc["approved"])), "approved_changes": num(sc["approved"]),
            "approved_change_count": sc["approved_count"], "pending_changes": num(sc["pending"]),
            "pending_change_count": sc["pending_count"],
            "balance_to_finish": num(money(Decimal(s.contract_amount) - billed)),
            "percent_billed": float((billed / Decimal(s.contract_amount) * 100).quantize(Decimal("0.1"))) if s.contract_amount else None,
            "created_at": _iso(s.created_at)}


def get_subcontract(session: Session, company_id: int, sub_id: int) -> m.Subcontract:
    s = session.get(m.Subcontract, int(sub_id))
    if s is None or s.company_id != company_id:
        raise NotFoundError(f"Subcontract {sub_id} not found")
    return s


def _pct(v: Any) -> Decimal:
    p = to_decimal(v, "retainage_pct")
    if p < 0 or p > 50:
        raise ValidationError("retainage_pct must be between 0 and 50")
    return p.quantize(Decimal("0.01"))


def create_subcontract(session: Session, company_id: int, *, job_id: int, csi_code: Any, subcontractor_name: str,
                       contract_amount: Any, trade_description: str = "", retainage_pct: Any = None,
                       status: str = "active", notes: str = "", actor: str = "Office",
                       channel: str = "api") -> m.Subcontract:
    job = get_job(session, company_id, job_id)
    code = require_cost_code(session, company_id, csi_code)
    if not (subcontractor_name or "").strip():
        raise ValidationError("subcontractor_name is required")
    amt = money(to_decimal(contract_amount, "contract_amount"))
    if amt <= 0:
        raise ValidationError("contract_amount must be greater than zero")
    if status not in m.SUB_STATUSES:
        raise ValidationError(f"status must be one of {', '.join(m.SUB_STATUSES)}")
    pct = default_retainage(job.project_type) if retainage_pct in (None, "") else _pct(retainage_pct)
    s = m.Subcontract(company_id=company_id, job_id=job.id, csi_code=code,
                      subcontractor_name=subcontractor_name.strip()[:200], trade_description=(trade_description or "")[:300],
                      contract_amount=amt, retainage_pct=pct, status=status, notes=notes or "")
    session.add(s)
    session.flush()
    audit(session, company_id, "subcontract.create", "subcontract", s.id, actor, channel,
          {"job_id": job.id, "csi_code": code, "sub": s.subcontractor_name, "amount": str(amt), "retainage_pct": str(pct)})
    return s


def update_subcontract(session: Session, company_id: int, sub_id: int, changes: dict, actor: str = "Office",
                       channel: str = "api") -> m.Subcontract:
    s = get_subcontract(session, company_id, sub_id)
    changes = {k: v for k, v in changes.items() if v is not None}
    if "subcontractor_name" in changes:
        s.subcontractor_name = str(changes["subcontractor_name"]).strip()[:200]
    if "trade_description" in changes:
        s.trade_description = str(changes["trade_description"])[:300]
    if "csi_code" in changes:
        s.csi_code = require_cost_code(session, company_id, changes["csi_code"])
    if "contract_amount" in changes:
        amt = money(to_decimal(changes["contract_amount"], "contract_amount"))
        b = _billing(session, s.id)
        if amt < b["approved"] + b["paid"] + b["pending"]:
            raise ValidationError("contract_amount cannot be below what has already been billed")
        s.contract_amount = amt
    if "retainage_pct" in changes:
        s.retainage_pct = _pct(changes["retainage_pct"])
    if "status" in changes:
        if changes["status"] not in m.SUB_STATUSES:
            raise ValidationError("invalid status")
        s.status = changes["status"]
    if "notes" in changes:
        s.notes = changes["notes"]
    session.flush()
    audit(session, company_id, "subcontract.update", "subcontract", s.id, actor, channel, {k: str(v) for k, v in changes.items()})
    return s


def list_subcontracts(session: Session, company_id: int, job_id: Optional[int] = None) -> list[dict]:
    q = select(m.Subcontract).where(m.Subcontract.company_id == company_id)
    if job_id is not None:
        q = q.where(m.Subcontract.job_id == job_id)
    return [serialize_subcontract(session, s) for s in session.scalars(q.order_by(m.Subcontract.job_id, m.Subcontract.csi_code, m.Subcontract.id))]


# ============================================================================= draws
def serialize_draw(d: m.SubcontractorDraw) -> dict:
    s = d.subcontract
    return {"id": d.id, "company_id": d.company_id, "subcontract_id": d.subcontract_id, "job_id": d.job_id,
            "job_number": s.job.job_number if s and s.job else None,
            "subcontractor_name": s.subcontractor_name if s else None, "csi_code": d.csi_code,
            "csi_title": CSI_TITLES.get(d.csi_code, ""), "draw_number": d.draw_number,
            "invoice_date": d.invoice_date.isoformat(), "gross_amount": num(d.gross_amount),
            "retainage_pct": float(s.retainage_pct) if s else None, "retainage_held": num(d.retainage_held),
            "net_payable": num(d.net_payable), "status": d.status, "notes": d.notes, "approved_by": d.approved_by,
            "approved_at": _iso(d.approved_at), "paid_at": _iso(d.paid_at), "review_note": d.review_note,
            "created_by": d.created_by, "created_at": _iso(d.created_at)}


def retainage_split(gross: Decimal, pct: Decimal) -> tuple[Decimal, Decimal]:
    ret = money(gross * pct / Decimal("100"))
    return ret, money(gross - ret)


def create_draw(session: Session, company_id: int, *, subcontract_id: int, gross_amount: Any,
                invoice_date: Any = None, notes: str = "", actor: str = "Office", channel: str = "api") -> m.SubcontractorDraw:
    s = get_subcontract(session, company_id, subcontract_id)
    if s.status == "closed":
        raise ConflictError(f"Subcontract with {s.subcontractor_name} is closed")
    gross = money(to_decimal(gross_amount, "gross_amount"))
    if gross <= 0:
        raise ValidationError("gross_amount must be greater than zero")
    b = _billing(session, s.id)
    billed = b["approved"] + b["paid"] + b["pending"]
    if billed + gross > Decimal(s.contract_amount):
        raise ValidationError(f"Draw would bill {billed + gross:,.2f} against a {Decimal(s.contract_amount):,.2f} subcontract "
                              f"(remaining {Decimal(s.contract_amount) - billed:,.2f}). Issue a sub change order first.")
    ret, net = retainage_split(gross, Decimal(s.retainage_pct))
    n = (session.scalar(select(func.max(m.SubcontractorDraw.draw_number)).where(m.SubcontractorDraw.subcontract_id == s.id)) or 0) + 1
    d = m.SubcontractorDraw(company_id=company_id, subcontract_id=s.id, job_id=s.job_id, csi_code=s.csi_code,
                            draw_number=n, invoice_date=to_date(invoice_date or date.today(), "invoice_date"),
                            gross_amount=gross, retainage_held=ret, net_payable=net, status="pending",
                            notes=notes or "", created_by=(actor or "")[:120])
    session.add(d)
    session.flush()
    audit(session, company_id, "draw.create", "subcontractor_draw", d.id, actor, channel,
          {"subcontract_id": s.id, "draw_number": n, "gross": str(gross), "retainage": str(ret), "net": str(net)})
    return d


def get_draw(session: Session, company_id: int, draw_id: int) -> m.SubcontractorDraw:
    d = session.get(m.SubcontractorDraw, int(draw_id))
    if d is None or d.company_id != company_id:
        raise NotFoundError(f"Draw {draw_id} not found")
    return d


_DRAW_FLOW = {"pending": {"approved", "flagged"}, "flagged": {"pending", "approved"},
              "approved": {"paid", "flagged", "pending"}, "paid": set()}


def set_draw_status(session: Session, company_id: int, draw_id: int, status: str, reviewed_by: Optional[str] = None,
                    note: Optional[str] = None, channel: str = "api") -> m.SubcontractorDraw:
    d = get_draw(session, company_id, draw_id)
    if status not in m.DRAW_STATUSES:
        raise ValidationError(f"status must be one of {', '.join(m.DRAW_STATUSES)}")
    if status == d.status:
        return d
    if status not in _DRAW_FLOW[d.status]:
        raise ConflictError(f"Draw #{d.draw_number} is {d.status}; cannot move to {status}" +
                            (" (approve it before marking paid)" if status == "paid" else ""))
    who = (reviewed_by or "Office").strip()[:120]
    old = d.status
    now = datetime.now(timezone.utc)
    if status == "approved":
        d.approved_by, d.approved_at = who, now
    elif status == "paid":
        d.paid_at = now
    elif status in ("pending", "flagged"):
        d.approved_by, d.approved_at = None, None
    d.status = status
    d.review_note = note or d.review_note
    session.flush()
    audit(session, company_id, f"draw.{status}", "subcontractor_draw", d.id, who, channel,
          {"from": old, "to": status, "note": note})
    if status == "approved" and old != "approved":          # Phase 13: auto-push to QuickBooks AFTER commit (fail-open)
        from .qbo_sync import queue_auto_sync
        queue_auto_sync(session, company_id, "sub_draw", d.id)
    return d


def list_draws(session: Session, company_id: int, job_id: Optional[int] = None, subcontract_id: Optional[int] = None,
               status: Optional[str] = None) -> list[dict]:
    q = select(m.SubcontractorDraw).where(m.SubcontractorDraw.company_id == company_id)
    if job_id is not None:
        q = q.where(m.SubcontractorDraw.job_id == job_id)
    if subcontract_id is not None:
        q = q.where(m.SubcontractorDraw.subcontract_id == subcontract_id)
    if status:
        q = q.where(m.SubcontractorDraw.status == status)
    q = q.order_by(m.SubcontractorDraw.invoice_date.desc(), m.SubcontractorDraw.id.desc())
    return [serialize_draw(d) for d in session.scalars(q)]



# ============================================================================= v8.27.0: subcontract change orders
def serialize_sub_co(c: m.SubcontractChangeOrder) -> dict:
    s = c.subcontract
    return {"id": c.id, "company_id": c.company_id, "subcontract_id": c.subcontract_id, "job_id": c.job_id,
            "subcontractor_name": s.subcontractor_name if s else None, "csi_code": s.csi_code if s else None,
            "sco_number": c.sco_number, "label": f"SCO-{c.sco_number:03d}", "description": c.description, "amount": num(c.amount),
            "status": c.status, "contract_before": num(c.contract_before) if c.contract_before is not None else None,
            "contract_after": num(money(Decimal(c.contract_before) + Decimal(c.amount))) if c.contract_before is not None else None,
            "approved_by": c.approved_by, "approved_at": _iso(c.approved_at), "void_note": c.void_note, "voided_by": c.voided_by,
            "voided_at": _iso(c.voided_at), "created_by": c.created_by, "created_at": _iso(c.created_at)}


def get_sub_co(session: Session, company_id: int, sco_id: int) -> m.SubcontractChangeOrder:
    c = session.get(m.SubcontractChangeOrder, int(sco_id))
    if c is None or c.company_id != company_id:
        raise NotFoundError(f"Sub change order {sco_id} not found")
    return c


def list_sub_cos(session: Session, company_id: int, job_id: Optional[int] = None, subcontract_id: Optional[int] = None) -> list[dict]:
    q = select(m.SubcontractChangeOrder).where(m.SubcontractChangeOrder.company_id == company_id)
    if job_id is not None:
        q = q.where(m.SubcontractChangeOrder.job_id == job_id)
    if subcontract_id is not None:
        q = q.where(m.SubcontractChangeOrder.subcontract_id == subcontract_id)
    return [serialize_sub_co(c) for c in session.scalars(q.order_by(m.SubcontractChangeOrder.subcontract_id,
                                                                    m.SubcontractChangeOrder.sco_number))]


def create_sub_co(session: Session, company_id: int, sub_id: int, *, amount: Any, description: str, actor: str = "Office",
                  channel: str = "api") -> m.SubcontractChangeOrder:
    s = get_subcontract(session, company_id, sub_id)
    if s.status == "closed":
        raise ValidationError("This subcontract is closed - reopen it before adding a change")
    amt = money(to_decimal(amount, "amount"))
    if amt == 0:
        raise ValidationError("Enter the change amount (use - for a deduct)")
    desc = (description or "").strip()
    if not desc:
        raise ValidationError("Describe the change (what was added or taken out)")
    n = (session.scalar(select(func.max(m.SubcontractChangeOrder.sco_number))
                        .where(m.SubcontractChangeOrder.subcontract_id == s.id)) or 0) + 1
    c = m.SubcontractChangeOrder(company_id=company_id, subcontract_id=s.id, job_id=s.job_id, sco_number=n,
                                 description=desc[:2000], amount=amt, status="pending", created_by=actor[:120])
    session.add(c)
    session.flush()
    audit(session, company_id, "sub_co.create", "subcontract_change_order", c.id, actor, channel,
          {"subcontract_id": s.id, "sub": s.subcontractor_name, "number": n, "amount": str(amt)})
    return c


def approve_sub_co(session: Session, company_id: int, sco_id: int, actor: str = "Office", channel: str = "api") -> m.SubcontractChangeOrder:
    c = get_sub_co(session, company_id, sco_id)
    if c.status != "pending":
        raise ConflictError(f"SCO-{c.sco_number:03d} is {c.status} - only a pending change can be approved")
    s = c.subcontract
    before = money(Decimal(s.contract_amount))
    after = money(before + Decimal(c.amount))
    b = _billing(session, s.id)
    billed = b["approved"] + b["paid"] + b["pending"]
    if after <= 0:
        raise ValidationError(f"This deduct would take the subcontract to {after:,.2f} - it must stay above zero")
    if after < billed:
        raise ValidationError(f"This deduct would put the subcontract ({after:,.2f}) below what is already billed ({billed:,.2f})")
    s.contract_amount = after
    c.contract_before, c.status = before, "approved"
    c.approved_by, c.approved_at = actor[:120], datetime.now(timezone.utc)
    session.flush()
    audit(session, company_id, "sub_co.approve", "subcontract_change_order", c.id, actor, channel,
          {"subcontract_id": s.id, "amount": str(c.amount), "contract_before": str(before), "contract_after": str(after)})
    return c


def void_sub_co(session: Session, company_id: int, sco_id: int, note: Optional[str] = None, actor: str = "Office",
                channel: str = "api") -> m.SubcontractChangeOrder:
    c = get_sub_co(session, company_id, sco_id)
    if c.status == "void":
        raise ConflictError(f"SCO-{c.sco_number:03d} is already void")
    s = c.subcontract
    detail = {"subcontract_id": s.id, "amount": str(c.amount), "was": c.status}
    if c.status == "approved":
        before = money(Decimal(s.contract_amount))
        after = money(before - Decimal(c.amount))
        b = _billing(session, s.id)
        billed = b["approved"] + b["paid"] + b["pending"]
        if after <= 0 or after < billed:
            raise ValidationError(f"Voiding this change would put the subcontract ({after:,.2f}) below what is already billed "
                                  f"({billed:,.2f}). Add a deduct change instead.")
        s.contract_amount = after
        detail.update(contract_before=str(before), contract_after=str(after))
    c.status, c.void_note = "void", (note or "")[:1000] or None
    c.voided_by, c.voided_at = actor[:120], datetime.now(timezone.utc)
    session.flush()
    audit(session, company_id, "sub_co.void", "subcontract_change_order", c.id, actor, channel, detail)
    return c

