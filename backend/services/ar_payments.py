"""v8.55.0: customer payments and deposits against progress invoices, including partial payments.

Each payment is its own record (amount, date received, method, reference, deposit account). The GL posts each one
(Dr the deposit cash account, Cr 1110 AR). When the payments reach the invoice's net amount the invoice is marked paid
through the normal update path; the invoice's own 'paid' cash entry is then skipped because the payments already posted it.
AR aging subtracts payments received on or before the as-of date. Nothing is deleted."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models as m
from . import accounting as acct
from .operations import ValidationError, audit

ZERO = Decimal("0.00")
METHODS = ("check", "ach", "wire", "card", "cash", "other")


def _d(v) -> Decimal:
    return Decimal(str(v or 0)).quantize(Decimal("0.01"))


def usd(v) -> str:
    return "$" + format(_d(v), ",.2f")


def payments_for(session: Session, company_id: int, invoice_id: int) -> list:
    q = select(m.CustomerPayment).where(m.CustomerPayment.company_id == company_id, m.CustomerPayment.invoice_id == invoice_id,
                                        m.CustomerPayment.voided.is_(False))
    return list(session.scalars(q.order_by(m.CustomerPayment.received_date, m.CustomerPayment.id)))


def paid_total(session: Session, company_id: int, invoice_id: int, as_of: Optional[date] = None) -> Decimal:
    tot = ZERO
    for p in payments_for(session, company_id, invoice_id):
        if as_of is None or p.received_date <= as_of:
            tot += _d(p.amount)
    return tot


def serialize(p) -> dict:
    return {"id": p.id, "invoice_id": p.invoice_id, "job_id": p.job_id, "amount": float(_d(p.amount)),
            "received_date": p.received_date.isoformat(), "method": p.method, "reference": p.reference or "",
            "deposit_account": p.deposit_account, "notes": p.notes or "", "voided": bool(p.voided), "created_by": p.created_by}


def preview(session: Session, company_id: int, invoice_id: int, data: dict) -> dict:
    """Validate and figure the numbers for the summary card. Changes nothing."""
    inv = acct.get_invoice(session, company_id, int(invoice_id))
    label = inv.invoice_number or str(inv.id)
    if inv.status in ("void", "draft"):
        raise ValidationError(f"Invoice {label} is {inv.status} - send it before recording a payment")
    try:
        amt = _d(data.get("amount"))
    except Exception:
        raise ValidationError("amount must be a number")
    if amt <= 0:
        raise ValidationError("amount must be more than $0")
    net = _d(inv.net_amount)
    before = paid_total(session, company_id, inv.id)
    balance = net - before
    if balance <= 0:
        raise ValidationError(f"Invoice {label} is already paid in full")
    if amt > balance:
        raise ValidationError(f"{usd(amt)} is more than the {usd(balance)} still due on invoice {label}")
    rd = data.get("received_date") or date.today().isoformat()
    try:
        rd = date.fromisoformat(str(rd)[:10])
    except ValueError:
        raise ValidationError("received_date must be YYYY-MM-DD")
    if rd > date.today():
        raise ValidationError("received_date can't be in the future")
    method = str(data.get("method") or "check").strip().lower()
    if method not in METHODS:
        raise ValidationError(f"method must be one of: {', '.join(METHODS)}")
    try:
        acct_no = int(data.get("deposit_account") or 1000)
    except (TypeError, ValueError):
        raise ValidationError("deposit_account must be a cash account number, e.g. 1000")
    from . import gl
    accts = gl._accounts(session, company_id)
    if not accts:                                   # chart not set up yet: the GL screens make the default chart the same way
        gl.ensure_gl(session, company_id)
        accts = gl._accounts(session, company_id)
    a = accts.get(acct_no)
    if a is None or getattr(a, "account_type", None) != "cash":
        raise ValidationError(f"Deposit account {acct_no} isn't a cash account in the chart of accounts")
    return {"invoice": inv, "label": label, "amount": amt, "net": net, "paid_before": before, "balance_after": balance - amt,
            "received_date": rd, "method": method, "reference": str(data.get("reference") or "")[:60],
            "deposit_account": acct_no, "deposit_account_name": getattr(a, "short_name", ""), "notes": str(data.get("notes") or "")[:500]}


def record(session: Session, company_id: int, invoice_id: int, data: dict, actor: str, channel: str = "api") -> dict:
    pv = preview(session, company_id, invoice_id, data)
    inv = pv["invoice"]
    p = m.CustomerPayment(company_id=company_id, invoice_id=inv.id, job_id=inv.job_id, amount=pv["amount"],
                          received_date=pv["received_date"], method=pv["method"], reference=pv["reference"] or None,
                          deposit_account=pv["deposit_account"], notes=pv["notes"] or None, voided=False,
                          created_by=(actor or "unknown")[:120])
    session.add(p)
    session.flush()
    audit(session, company_id, "invoice.payment", "customer_invoice", inv.id, actor, channel,
          {"payment_id": p.id, "amount": str(pv["amount"]), "received_date": pv["received_date"].isoformat(),
           "method": pv["method"], "balance_after": str(pv["balance_after"])})
    if pv["balance_after"] <= 0:
        acct.update_invoice(session, company_id, inv.id, {"status": "paid", "paid_date": pv["received_date"].isoformat()},
                            actor, channel)
    return {"payment": serialize(p), "invoice_id": inv.id, "invoice_number": inv.invoice_number,
            "net_amount": float(pv["net"]), "paid_to_date": float(pv["paid_before"] + pv["amount"]),
            "balance_due": float(pv["balance_after"]), "invoice_status": inv.status}
