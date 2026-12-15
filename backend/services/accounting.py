"""Phase 15 (v8.0.0): deep job costing + construction accounting ledger.
Phase 16 (v8.1.0): interactive cost-code entries (Hobbs adds / edits / deletes his own budget-takeoff and actual material
lines under any CSI division or sub-code; they roll into the ledger, WIP and the CSV).

- CSI sub-codes (line items under a division, e.g. 03-100 Footings) with a cost type and line-item budget.
- Commitments: purchase orders and subcontracts (original + approved COs = revised; billed / paid / retainage held).
- Customer progress billing (AIA-style draws): gross, retainage withheld, net due; pushes to QuickBooks as an Invoice.
- Unified job cost drill-down ledger: every receipt, JobTread vendor bill, sub pay app, labor entry, commitment and
  change order on a job, grouped by CSI division, with budget / committed / actual / projected and cost-type splits.
- WIP report (job + company): contract, earned revenue (cost-to-cost), billed, over / under billing, gross margin.

Money conventions (accounting-grade, so they differ on purpose from the live Job Costing dashboard):
- ACTUAL cost = APPROVED receipts / vendor bills + APPROVED or PAID sub pay apps (gross) + APPROVED labor.
  Pending field submissions are listed (status 'pending') and summed separately as 'pending', never in actual.
  Flagged items are excluded.
- COMMITTED = open + closed commitments (revised amount) + the existing Subcontracts (contract amount). Draft and void
  commitments are listed but not committed.
- Budget: original = budget lines that did not come from a change order; approved COs = change-order budget lines.
- Projected final cost (per division) = max(revised budget, actual + open commitments), where open commitments =
  committed amount not yet billed (commitment revised - billed to date; subcontract value - approved/paid pay apps).
- Contract and revenue are PRE-TAX (the Mississippi contractor's tax is a pass-through, shown separately: commercial
  contracts over $10,000 only, pre-tax x 1.0362694 = +3.62694%).
"""
from __future__ import annotations

import csv
import io
from collections import defaultdict
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Iterable, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import models as m
from .csi import ALL_CSI_TITLES
from .operations import (NotFoundError, ValidationError, audit, contract_summary, get_job, normalize_csi_code, num,
                         to_date, to_decimal)
from .tax import MS_CONTRACTORS_TAX_MULTIPLIER, calculate_ms_contractors_tax, money

ZERO = Decimal("0")
HUNDRED = Decimal("100")
COST_TYPES = m.COST_TYPES
SOURCES = ("receipt", "vendor_bill", "sub_pay_app", "labor", "commitment", "subcontract", "change_order", "manual_entry")
SOURCE_LABELS = {"receipt": "Receipt", "vendor_bill": "Vendor Bill", "sub_pay_app": "Sub Pay App", "labor": "Field Labor",
                 "commitment": "Commitment", "subcontract": "Subcontract", "change_order": "Change Order",
                 "manual_entry": "Manual Entry"}
ENTRY_KINDS = m.ENTRY_KINDS
ENTRY_UNITS = m.ENTRY_UNITS
MS_TAX_NOTE = ("Mississippi contractor's tax: commercial contracts over $10,000 only - pre-tax total x 1.0362694 "
               "(3.5% including tax on the tax = +3.62694%). Residential contracts are not taxed.")


def _d(v: Any) -> Decimal:
    return Decimal(str(v)) if v is not None else ZERO


def _f(v: Any) -> float:
    return float(money(_d(v)))


def _pct(part: Decimal, whole: Decimal) -> Optional[float]:
    if whole <= 0:
        return None
    return float((part / whole * HUNDRED).quantize(Decimal("0.1")))


def _iso(d: Optional[date]) -> Optional[str]:
    return d.isoformat() if d else None


def _opt_date(v: Any, field: str) -> Optional[date]:
    if v in (None, ""):
        return None
    return to_date(v, field)


def _money_in(v: Any, field: str, allow_negative: bool = False) -> Decimal:
    try:
        d = money(to_decimal(v, field))
    except (ValueError, ArithmeticError):
        raise ValidationError(f"{field} must be a dollar amount")
    if d < 0 and not allow_negative:
        raise ValidationError(f"{field} cannot be negative")
    return d


def _pct_in(v: Any, field: str = "retainage_pct") -> Decimal:
    try:
        d = Decimal(str(v))
    except Exception:  # noqa: BLE001
        raise ValidationError(f"{field} must be a number")
    if d < 0 or d > 100:
        raise ValidationError(f"{field} must be between 0 and 100")
    return d.quantize(Decimal("0.01"))


def _cost_type(v: Any, allowed: Iterable[str] = COST_TYPES) -> str:
    ct = str(v or "").strip().lower()
    aliases = {"materials": "material", "sub": "subcontract", "subs": "subcontract", "subcontractor": "subcontract",
               "equip": "equipment", "lab": "labor", "labour": "labor"}
    ct = aliases.get(ct, ct)
    allowed = tuple(allowed)
    if ct not in allowed:
        raise ValidationError(f"cost_type must be one of: {', '.join(allowed)}")
    return ct


def _division(v: Any) -> str:
    try:
        code = normalize_csi_code(v)
    except ValueError:
        code = ""
    if not code or code not in ALL_CSI_TITLES:
        raise ValidationError("csi_division must be a CSI MasterFormat division 01-33 (e.g. '03')")
    return code


def _choice(v: Any, allowed: tuple[str, ...], field: str) -> str:
    s = str(v or "").strip().lower()
    if s not in allowed:
        raise ValidationError(f"{field} must be one of: {', '.join(allowed)}")
    return s


def div_label(code: str) -> str:
    return f"{code} {ALL_CSI_TITLES.get(code, '')}".strip()


def budget_cost_type(line: m.JobBudgetLine) -> Optional[str]:
    """JobTread budget lines carry their cost type in external_ref 'jobtread:<job>:<div>:<type>'."""
    ref = line.external_ref or ""
    if not ref.startswith("jobtread:"):
        return None
    t = ref.rsplit(":", 1)[-1].lower()
    for key, ct in (("lab", "labor"), ("sub", "subcontract"), ("equip", "equipment"), ("mat", "material")):
        if t.startswith(key):
            return ct
    return "other"


# ============================================================================= sub-codes
def serialize_subcode(s: m.CostSubcode) -> dict:
    return {"id": s.id, "company_id": s.company_id, "job_id": s.job_id, "csi_division": s.csi_division,
            "csi_label": div_label(s.csi_division), "code": s.code, "name": s.name, "cost_type": s.cost_type,
            "budget_amount": _f(s.budget_amount), "notes": s.notes or "", "created_at": s.created_at.isoformat() if s.created_at else None,
            "label": f"{s.code} {s.name}".strip()}


def get_subcode(session: Session, company_id: int, subcode_id: int) -> m.CostSubcode:
    s = session.get(m.CostSubcode, int(subcode_id))
    if s is None or s.company_id != company_id:
        raise NotFoundError(f"Sub-code {subcode_id} not found")
    return s


def _check_subcode_for_job(session: Session, company_id: int, job_id: int, subcode_id: Any) -> Optional[int]:
    if subcode_id in (None, "", 0, "0"):
        return None
    s = get_subcode(session, company_id, int(subcode_id))
    if s.job_id is not None and s.job_id != job_id:
        raise ValidationError(f"Sub-code {s.code} belongs to a different job")
    return s.id


def list_subcodes(session: Session, company_id: int, job_id: int, include_templates: bool = True) -> list[dict]:
    get_job(session, company_id, job_id)
    q = select(m.CostSubcode).where(m.CostSubcode.company_id == company_id)
    q = q.where((m.CostSubcode.job_id == job_id) | (m.CostSubcode.job_id.is_(None))) if include_templates else \
        q.where(m.CostSubcode.job_id == job_id)
    rows = session.scalars(q.order_by(m.CostSubcode.csi_division, m.CostSubcode.code, m.CostSubcode.id))
    return [serialize_subcode(s) for s in rows]


def _next_subcode(session: Session, company_id: int, job_id: Optional[int], div: str) -> str:
    n = session.scalar(select(func.count()).select_from(m.CostSubcode).where(
        m.CostSubcode.company_id == company_id, m.CostSubcode.csi_division == div,
        (m.CostSubcode.job_id == job_id) if job_id is not None else m.CostSubcode.job_id.is_(None))) or 0
    return f"{div}-{(int(n) + 1) * 100:03d}"


def create_subcode(session: Session, company_id: int, job_id: Optional[int], data: dict, actor: str = "unknown",
                   channel: str = "api") -> m.CostSubcode:
    if job_id is not None:
        get_job(session, company_id, job_id)
    div = _division(data.get("csi_division"))
    name = str(data.get("name") or "").strip()
    if not name:
        raise ValidationError("name is required (e.g. 'Footings')")
    code = str(data.get("code") or "").strip() or _next_subcode(session, company_id, job_id, div)
    if not code.startswith(div):
        raise ValidationError(f"code must start with its CSI division {div} (e.g. '{div}-100')")
    dup = session.scalar(select(m.CostSubcode.id).where(
        m.CostSubcode.company_id == company_id, m.CostSubcode.code == code,
        (m.CostSubcode.job_id == job_id) if job_id is not None else m.CostSubcode.job_id.is_(None)))
    if dup:
        raise ValidationError(f"Sub-code {code} already exists on this job")
    s = m.CostSubcode(company_id=company_id, job_id=job_id, csi_division=div, code=code[:20], name=name[:200],
                      cost_type=_cost_type(data.get("cost_type") or "material"),
                      budget_amount=_money_in(data.get("budget_amount") or 0, "budget_amount"),
                      notes=(data.get("notes") or None))
    session.add(s)
    session.flush()
    audit(session, company_id, "subcode.create", "cost_subcode", s.id, actor, channel, serialize_subcode(s))
    return s


def update_subcode(session: Session, company_id: int, subcode_id: int, changes: dict, actor: str = "unknown",
                   channel: str = "api") -> m.CostSubcode:
    s = get_subcode(session, company_id, subcode_id)
    if "csi_division" in changes and changes["csi_division"] is not None:
        s.csi_division = _division(changes["csi_division"])
    if changes.get("code") is not None:
        code = str(changes["code"]).strip()
        if not code.startswith(s.csi_division):
            raise ValidationError(f"code must start with its CSI division {s.csi_division}")
        s.code = code[:20]
    if changes.get("name") is not None:
        if not str(changes["name"]).strip():
            raise ValidationError("name cannot be blank")
        s.name = str(changes["name"]).strip()[:200]
    if changes.get("cost_type") is not None:
        s.cost_type = _cost_type(changes["cost_type"])
    if changes.get("budget_amount") is not None:
        s.budget_amount = _money_in(changes["budget_amount"], "budget_amount")
    if "notes" in changes:
        s.notes = changes["notes"] or None
    session.flush()
    audit(session, company_id, "subcode.update", "cost_subcode", s.id, actor, channel, changes)
    return s


def delete_subcode(session: Session, company_id: int, subcode_id: int, actor: str = "unknown", channel: str = "api") -> dict:
    s = get_subcode(session, company_id, subcode_id)
    # detach (never delete) anything coded to it
    for model in (m.Receipt, m.Commitment):
        for row in session.scalars(select(model).where(model.company_id == company_id, model.subcode_id == s.id)):
            row.subcode_id = None
    for row in session.scalars(select(m.CostCodeEntry).where(m.CostCodeEntry.company_id == company_id,
                                                              m.CostCodeEntry.sub_code_id == s.id)):
        row.sub_code_id = None
    info = serialize_subcode(s)
    session.delete(s)
    session.flush()
    audit(session, company_id, "subcode.delete", "cost_subcode", info["id"], actor, channel, info)
    return {"deleted": True, "id": info["id"]}


# ============================================================================= commitments
def serialize_commitment(c: m.Commitment, subcode: Optional[m.CostSubcode] = None) -> dict:
    revised = _d(c.original_amount) + _d(c.approved_co_amount)
    billed = _d(c.billed_to_date)
    return {"id": c.id, "company_id": c.company_id, "job_id": c.job_id, "kind": c.kind,
            "kind_label": "Subcontract" if c.kind == "subcontract" else "Purchase Order", "number": c.number,
            "vendor_name": c.vendor_name, "csi_division": c.csi_division, "csi_label": div_label(c.csi_division),
            "subcode_id": c.subcode_id, "subcode": f"{subcode.code} {subcode.name}" if subcode else None,
            "cost_type": c.cost_type, "description": c.description or "",
            "original_amount": _f(c.original_amount), "approved_co_amount": _f(c.approved_co_amount),
            "revised_amount": _f(revised), "retainage_pct": float(_d(c.retainage_pct)),
            "billed_to_date": _f(billed), "paid_to_date": _f(c.paid_to_date), "retainage_held": _f(c.retainage_held),
            "remaining_commitment": _f(revised - billed), "unpaid_billed": _f(billed - _d(c.paid_to_date) - _d(c.retainage_held)),
            "percent_billed": _pct(billed, revised), "status": c.status, "issued_date": _iso(c.issued_date),
            "notes": c.notes or "", "created_at": c.created_at.isoformat() if c.created_at else None}


def get_commitment(session: Session, company_id: int, commitment_id: int) -> m.Commitment:
    c = session.get(m.Commitment, int(commitment_id))
    if c is None or c.company_id != company_id:
        raise NotFoundError(f"Commitment {commitment_id} not found")
    return c


def _subcode_map(session: Session, company_id: int, ids: Iterable[Optional[int]]) -> dict[int, m.CostSubcode]:
    ids = {i for i in ids if i}
    if not ids:
        return {}
    return {s.id: s for s in session.scalars(select(m.CostSubcode).where(m.CostSubcode.company_id == company_id,
                                                                       m.CostSubcode.id.in_(ids)))}


def list_commitments(session: Session, company_id: int, job_id: int, kind: Optional[str] = None,
                     status: Optional[str] = None) -> list[dict]:
    get_job(session, company_id, job_id)
    q = select(m.Commitment).where(m.Commitment.company_id == company_id, m.Commitment.job_id == job_id)
    if kind:
        q = q.where(m.Commitment.kind == kind)
    if status:
        q = q.where(m.Commitment.status == status)
    rows = list(session.scalars(q.order_by(m.Commitment.csi_division, m.Commitment.id)))
    subs = _subcode_map(session, company_id, (c.subcode_id for c in rows))
    from . import commit_cos                                  # v8.28.0: PO change-order log totals
    tots = commit_cos.totals_by_commitment(session, company_id, [c.id for c in rows])
    return [commit_cos.enrich(serialize_commitment(c, subs.get(c.subcode_id)), tots[c.id]) for c in rows]


def _next_commitment_number(session: Session, company_id: int, job_id: int, kind: str) -> str:
    n = session.scalar(select(func.count()).select_from(m.Commitment).where(
        m.Commitment.company_id == company_id, m.Commitment.job_id == job_id, m.Commitment.kind == kind)) or 0
    return f"{'SUB' if kind == 'subcontract' else 'PO'}-{101 + int(n)}"


def _apply_commitment_money(c: m.Commitment, data: dict, creating: bool) -> None:
    for f in ("original_amount", "billed_to_date", "paid_to_date"):
        if data.get(f) is not None:
            setattr(c, f, _money_in(data[f], f))
    if data.get("approved_co_amount") is not None:
        c.approved_co_amount = _money_in(data["approved_co_amount"], "approved_co_amount", allow_negative=True)
    if data.get("retainage_pct") is not None:
        c.retainage_pct = _pct_in(data["retainage_pct"])
    if data.get("retainage_held") is not None:
        c.retainage_held = _money_in(data["retainage_held"], "retainage_held")
    elif creating or "billed_to_date" in data or "retainage_pct" in data:
        c.retainage_held = money(_d(c.billed_to_date) * _d(c.retainage_pct) / HUNDRED)
    revised = _d(c.original_amount) + _d(c.approved_co_amount)
    if revised < 0:
        raise ValidationError("Revised amount (original + change orders) cannot be negative")
    if _d(c.paid_to_date) > _d(c.billed_to_date):
        raise ValidationError("paid_to_date cannot be more than billed_to_date")
    if _d(c.retainage_held) > _d(c.billed_to_date):
        raise ValidationError("retainage_held cannot be more than billed_to_date")


def create_commitment(session: Session, company_id: int, job_id: int, data: dict, actor: str = "unknown",
                      channel: str = "api") -> m.Commitment:
    job = get_job(session, company_id, job_id)
    kind = _choice(data.get("kind") or "po", m.COMMITMENT_KINDS, "kind")
    vendor = str(data.get("vendor_name") or "").strip()
    if not vendor:
        raise ValidationError("vendor_name is required")
    ct_default = "subcontract" if kind == "subcontract" else "material"
    c = m.Commitment(company_id=company_id, job_id=job.id, kind=kind,
                     number=(str(data.get("number") or "").strip() or _next_commitment_number(session, company_id, job.id, kind))[:40],
                     vendor_name=vendor[:200], csi_division=_division(data.get("csi_division")),
                     subcode_id=_check_subcode_for_job(session, company_id, job.id, data.get("subcode_id")),
                     cost_type=_cost_type(data.get("cost_type") or ct_default, ("material", "subcontract", "equipment", "other", "labor")),
                     description=str(data.get("description") or ""),
                     original_amount=ZERO, approved_co_amount=ZERO, billed_to_date=ZERO, paid_to_date=ZERO,
                     retainage_held=ZERO,
                     retainage_pct=_pct_in(data["retainage_pct"]) if data.get("retainage_pct") is not None else
                     (Decimal("10.00") if kind == "subcontract" else Decimal("0.00")),
                     status=_choice(data.get("status") or "open", m.COMMITMENT_STATUSES, "status"),
                     issued_date=_opt_date(data.get("issued_date"), "issued_date") or date.today(),
                     notes=data.get("notes") or None)
    data = {k: v for k, v in data.items() if k != "retainage_pct"}
    _apply_commitment_money(c, data, creating=True)
    session.add(c)
    session.flush()
    audit(session, company_id, "commitment.create", "commitment", c.id, actor, channel, serialize_commitment(c))
    return c


def update_commitment(session: Session, company_id: int, commitment_id: int, changes: dict, actor: str = "unknown",
                      channel: str = "api") -> m.Commitment:
    c = get_commitment(session, company_id, commitment_id)
    if changes.get("kind") is not None:
        c.kind = _choice(changes["kind"], m.COMMITMENT_KINDS, "kind")
    if changes.get("number") is not None:
        c.number = str(changes["number"]).strip()[:40]
    if changes.get("vendor_name") is not None:
        if not str(changes["vendor_name"]).strip():
            raise ValidationError("vendor_name cannot be blank")
        c.vendor_name = str(changes["vendor_name"]).strip()[:200]
    if changes.get("csi_division") is not None:
        c.csi_division = _division(changes["csi_division"])
    if "subcode_id" in changes:
        c.subcode_id = _check_subcode_for_job(session, company_id, c.job_id, changes["subcode_id"])
    if changes.get("cost_type") is not None:
        c.cost_type = _cost_type(changes["cost_type"], ("material", "subcontract", "equipment", "other", "labor"))
    if changes.get("description") is not None:
        c.description = str(changes["description"])
    if changes.get("status") is not None:
        c.status = _choice(changes["status"], m.COMMITMENT_STATUSES, "status")
    if "issued_date" in changes:
        c.issued_date = _opt_date(changes["issued_date"], "issued_date")
    if "notes" in changes:
        c.notes = changes["notes"] or None
    if changes.get("approved_co_amount") is not None:          # v8.28.0: once a PO has a change-order log, the log rules
        from . import commit_cos
        if commit_cos.log_totals(session, company_id, c.id)["count"] and \
                _money_in(changes["approved_co_amount"], "approved_co_amount", allow_negative=True) != money(_d(c.approved_co_amount)):
            raise ValidationError("This commitment has a change-order log - add a PO change order (PCO) instead of typing the amount")
    _apply_commitment_money(c, changes, creating=False)
    session.flush()
    audit(session, company_id, "commitment.update", "commitment", c.id, actor, channel, changes)
    return c


def delete_commitment(session: Session, company_id: int, commitment_id: int, actor: str = "unknown", channel: str = "api") -> dict:
    c = get_commitment(session, company_id, commitment_id)
    from . import commit_cos
    if commit_cos.log_totals(session, company_id, c.id)["count"]:     # v8.28.0: keep the change-order history
        raise ValidationError("This commitment has PO change orders - void it instead of deleting it")
    info = serialize_commitment(c)
    session.delete(c)
    session.flush()
    audit(session, company_id, "commitment.delete", "commitment", info["id"], actor, channel, info)
    return {"deleted": True, "id": info["id"]}


# ============================================================================= customer progress billing
def _qbo_link(session: Session, company_id: int, inv_id: int) -> Optional[m.QboEntityLink]:
    return session.scalar(select(m.QboEntityLink).where(m.QboEntityLink.company_id == company_id,
                                                        m.QboEntityLink.local_type == "invoice",
                                                        m.QboEntityLink.local_id == inv_id))


def serialize_invoice(inv: m.CustomerInvoice, job: Optional[m.Job] = None, link: Optional[m.QboEntityLink] = None) -> dict:
    job = job or inv.job
    gross = _d(inv.gross_amount)
    tax = calculate_ms_contractors_tax(job.pre_tax_contract_amount or 0, job.project_type) if job else None
    taxable = bool(tax and tax.taxable)
    ms_tax = money(gross * (MS_CONTRACTORS_TAX_MULTIPLIER - 1)) if taxable else ZERO
    qbo = None
    if link is not None:
        qbo = {"status": link.status, "qbo_id": link.qbo_id, "detail": link.detail,
               "last_synced_at": link.last_synced_at.isoformat() if link.last_synced_at else None}
    return {"id": inv.id, "company_id": inv.company_id, "job_id": inv.job_id, "invoice_number": inv.invoice_number,
            "draw_number": inv.draw_number, "period_start": _iso(inv.period_start), "period_end": _iso(inv.period_end),
            "description": inv.description or "", "gross_amount": _f(gross), "retainage_pct": float(_d(inv.retainage_pct)),
            "retainage_amount": _f(inv.retainage_amount), "net_amount": _f(inv.net_amount), "status": inv.status,
            "issued_date": _iso(inv.issued_date), "due_date": _iso(inv.due_date), "paid_date": _iso(inv.paid_date),
            "qbo_invoice_id": inv.qbo_invoice_id, "qbo_sync": qbo, "notes": inv.notes or "",
            "ms_tax_applies": taxable, "ms_contractors_tax_on_gross": _f(ms_tax),
            "ms_tax_note": ("Commercial job over $10,000: MS contractor's tax on this draw's gross (x 1.0362694) shown for "
                            "reference; contract amounts here are pre-tax." if taxable else "MS contractor's tax does not apply."),
            "created_at": inv.created_at.isoformat() if inv.created_at else None}


def get_invoice(session: Session, company_id: int, invoice_id: int) -> m.CustomerInvoice:
    inv = session.get(m.CustomerInvoice, int(invoice_id))
    if inv is None or inv.company_id != company_id:
        raise NotFoundError(f"Invoice {invoice_id} not found")
    return inv


def invoice_json(session: Session, inv: m.CustomerInvoice) -> dict:
    return serialize_invoice(inv, session.get(m.Job, inv.job_id), _qbo_link(session, inv.company_id, inv.id))


def list_invoices(session: Session, company_id: int, job_id: int) -> list[dict]:
    job = get_job(session, company_id, job_id)
    rows = list(session.scalars(select(m.CustomerInvoice).where(m.CustomerInvoice.company_id == company_id,
                                                                m.CustomerInvoice.job_id == job_id)
                                .order_by(m.CustomerInvoice.draw_number, m.CustomerInvoice.id)))
    links = {ln.local_id: ln for ln in session.scalars(select(m.QboEntityLink).where(
        m.QboEntityLink.company_id == company_id, m.QboEntityLink.local_type == "invoice",
        m.QboEntityLink.local_id.in_([r.id for r in rows] or [0])))}
    return [serialize_invoice(r, job, links.get(r.id)) for r in rows]


def _recalc_invoice(inv: m.CustomerInvoice, explicit_retainage: Optional[Any] = None) -> None:
    gross = _d(inv.gross_amount)
    if explicit_retainage is not None:
        ret = _money_in(explicit_retainage, "retainage_amount")
    else:
        ret = money(gross * _d(inv.retainage_pct) / HUNDRED)
    if ret > gross:
        raise ValidationError("retainage_amount cannot be more than gross_amount")
    inv.retainage_amount = ret
    inv.net_amount = money(gross - ret)


def _queue_qbo(session: Session, company_id: int, inv: m.CustomerInvoice) -> None:
    if inv.status in ("sent", "paid"):
        from . import qbo_sync
        qbo_sync.queue_auto_sync(session, company_id, "invoice", inv.id)


def create_invoice(session: Session, company_id: int, job_id: int, data: dict, actor: str = "unknown",
                   channel: str = "api") -> m.CustomerInvoice:
    job = get_job(session, company_id, job_id)
    used = set(session.scalars(select(m.CustomerInvoice.draw_number).where(
        m.CustomerInvoice.company_id == company_id, m.CustomerInvoice.job_id == job.id,
        m.CustomerInvoice.status != "void")))
    draw = int(data.get("draw_number") or (max(used) + 1 if used else 1))
    if draw < 1:
        raise ValidationError("draw_number must be 1 or more")
    if draw in used:
        raise ValidationError(f"Draw #{draw} already exists on this job")
    gross = _money_in(data.get("gross_amount") if data.get("gross_amount") is not None else 0, "gross_amount")
    if gross <= 0:
        raise ValidationError("gross_amount must be more than 0")
    inv = m.CustomerInvoice(company_id=company_id, job_id=job.id, draw_number=draw,
                            invoice_number=(str(data.get("invoice_number") or "").strip() or f"{job.job_number}-{draw:02d}")[:40],
                            period_start=_opt_date(data.get("period_start"), "period_start"),
                            period_end=_opt_date(data.get("period_end"), "period_end"),
                            description=str(data.get("description") or f"Progress billing - Draw #{draw}"),
                            gross_amount=gross,
                            retainage_pct=_pct_in(data["retainage_pct"]) if data.get("retainage_pct") is not None else Decimal("10.00"),
                            status=_choice(data.get("status") or "draft", m.INVOICE_STATUSES, "status"),
                            issued_date=_opt_date(data.get("issued_date"), "issued_date"),
                            due_date=_opt_date(data.get("due_date"), "due_date"),
                            paid_date=_opt_date(data.get("paid_date"), "paid_date"), notes=data.get("notes") or None)
    _recalc_invoice(inv, data.get("retainage_amount"))
    _status_dates(inv)
    session.add(inv)
    session.flush()
    audit(session, company_id, "invoice.create", "customer_invoice", inv.id, actor, channel,
          {"invoice_number": inv.invoice_number, "draw_number": draw, "gross_amount": str(inv.gross_amount),
           "status": inv.status})
    _queue_qbo(session, company_id, inv)
    return inv


def _status_dates(inv: m.CustomerInvoice) -> None:
    if inv.status in ("sent", "paid") and inv.issued_date is None:
        inv.issued_date = date.today()
    if inv.status == "paid" and inv.paid_date is None:
        inv.paid_date = date.today()


def update_invoice(session: Session, company_id: int, invoice_id: int, changes: dict, actor: str = "unknown",
                   channel: str = "api") -> m.CustomerInvoice:
    inv = get_invoice(session, company_id, invoice_id)
    synced = _qbo_link(session, company_id, inv.id)
    locked = synced is not None and synced.status == "synced"
    money_fields = ("gross_amount", "retainage_pct", "retainage_amount")
    if locked and any(changes.get(f) is not None for f in money_fields):
        raise ValidationError("This invoice is already in QuickBooks - change the amount there, or void it and create a new draw")
    if changes.get("draw_number") is not None and int(changes["draw_number"]) != inv.draw_number:
        d = int(changes["draw_number"])
        if d < 1 or session.scalar(select(m.CustomerInvoice.id).where(
                m.CustomerInvoice.company_id == company_id, m.CustomerInvoice.job_id == inv.job_id,
                m.CustomerInvoice.draw_number == d, m.CustomerInvoice.id != inv.id, m.CustomerInvoice.status != "void")):
            raise ValidationError(f"Draw #{d} already exists on this job")
        inv.draw_number = d
    for f in ("invoice_number", "description"):
        if changes.get(f) is not None:
            setattr(inv, f, str(changes[f])[:40] if f == "invoice_number" else str(changes[f]))
    for f in ("period_start", "period_end", "issued_date", "due_date", "paid_date"):
        if f in changes:
            setattr(inv, f, _opt_date(changes[f], f))
    if changes.get("gross_amount") is not None:
        g = _money_in(changes["gross_amount"], "gross_amount")
        if g <= 0:
            raise ValidationError("gross_amount must be more than 0")
        inv.gross_amount = g
    if changes.get("retainage_pct") is not None:
        inv.retainage_pct = _pct_in(changes["retainage_pct"])
    if any(changes.get(f) is not None for f in money_fields):
        _recalc_invoice(inv, changes.get("retainage_amount"))
    if "notes" in changes:
        inv.notes = changes["notes"] or None
    old = inv.status
    if changes.get("status") is not None:
        inv.status = _choice(changes["status"], m.INVOICE_STATUSES, "status")
    _status_dates(inv)
    session.flush()
    audit(session, company_id, "invoice.update", "customer_invoice", inv.id, actor, channel,
          {**{k: v for k, v in changes.items()}, "previous_status": old})
    if inv.status != old:
        _queue_qbo(session, company_id, inv)
    return inv


def delete_invoice(session: Session, company_id: int, invoice_id: int, actor: str = "unknown", channel: str = "api") -> dict:
    inv = get_invoice(session, company_id, invoice_id)
    ln = _qbo_link(session, company_id, inv.id)
    if ln is not None and ln.status == "synced":
        raise ValidationError("This invoice is already in QuickBooks - mark it Void instead of deleting it")
    info = {"id": inv.id, "invoice_number": inv.invoice_number, "draw_number": inv.draw_number,
            "gross_amount": str(inv.gross_amount)}
    session.delete(inv)
    session.flush()
    audit(session, company_id, "invoice.delete", "customer_invoice", info["id"], actor, channel, info)
    return {"deleted": True, "id": info["id"]}


# ============================================================================= Phase 16: cost-code entries (Hobbs's own lines)
def _calc_total(qty: Any, unit_cost: Any) -> Decimal:
    """total_cost = round(quantity * unit_cost, 2), half-up, done in Decimal so 2.675-style floats stay exact."""
    return (Decimal(str(qty)) * Decimal(str(unit_cost))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _nonneg(v: Any, field: str) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise ValidationError(f"{field} must be a number")
    if f != f or f in (float("inf"), float("-inf")):
        raise ValidationError(f"{field} must be a number")
    if f < 0:
        raise ValidationError(f"{field} cannot be negative")
    return f


def _unit(v: Any) -> str:
    u = str(v or "EA").strip().upper()[:12]
    return u or "EA"


def serialize_entry(e: m.CostCodeEntry, sc: Optional[m.CostSubcode] = None) -> dict:
    return {"id": e.id, "company_id": e.company_id, "job_id": e.job_id, "division_code": e.division_code,
            "csi_label": div_label(e.division_code), "sub_code_id": e.sub_code_id,
            "sub_code": f"{sc.code} {sc.name}" if sc else None, "entry_kind": e.entry_kind, "cost_type": e.cost_type,
            "description": e.description, "quantity": float(e.quantity if e.quantity is not None else 0),
            "unit": e.unit, "unit_cost": float(e.unit_cost if e.unit_cost is not None else 0), "total_cost": _f(e.total_cost),
            "vendor_name": e.vendor_name, "invoice_number": e.invoice_number, "entry_date": _iso(e.entry_date),
            "notes": e.notes, "created_by": e.created_by,
            "created_at": e.created_at.isoformat() if e.created_at else None,
            "updated_at": e.updated_at.isoformat() if e.updated_at else None}


def get_cost_entry(session: Session, company_id: int, entry_id: int) -> m.CostCodeEntry:
    e = session.get(m.CostCodeEntry, int(entry_id))
    if e is None or e.company_id != company_id:
        raise NotFoundError(f"Cost entry {entry_id} not found")
    return e


def entry_json(session: Session, e: m.CostCodeEntry) -> dict:
    return serialize_entry(e, session.get(m.CostSubcode, e.sub_code_id) if e.sub_code_id else None)


def list_cost_entries(session: Session, company_id: int, job_id: int, division_code: Optional[str] = None,
                      sub_code_id: Optional[int] = None, entry_kind: Optional[str] = None,
                      cost_type: Optional[str] = None) -> list[dict]:
    get_job(session, company_id, job_id)
    q = select(m.CostCodeEntry).where(m.CostCodeEntry.company_id == company_id, m.CostCodeEntry.job_id == job_id)
    if division_code:
        q = q.where(m.CostCodeEntry.division_code == _division(division_code))
    if sub_code_id:
        q = q.where(m.CostCodeEntry.sub_code_id == int(sub_code_id))
    if entry_kind:
        q = q.where(m.CostCodeEntry.entry_kind == _choice(entry_kind, ENTRY_KINDS, "entry_kind"))
    if cost_type:
        q = q.where(m.CostCodeEntry.cost_type == _cost_type(cost_type))
    rows = list(session.scalars(q.order_by(m.CostCodeEntry.division_code, m.CostCodeEntry.entry_date, m.CostCodeEntry.id)))
    subs = _subcode_map(session, company_id, (r.sub_code_id for r in rows))
    return [serialize_entry(r, subs.get(r.sub_code_id)) for r in rows]


def _apply_entry_amounts(e: m.CostCodeEntry, data: dict, creating: bool) -> None:
    """quantity x unit_cost drives total_cost. A lump sum (total_cost given without a unit_cost) is kept exactly and the
    unit cost is back-figured from it. Editing neither leaves the stored total alone."""
    has_q, has_u, has_t = (data.get(k) is not None for k in ("quantity", "unit_cost", "total_cost"))
    if creating:
        e.quantity = _nonneg(data["quantity"], "quantity") if has_q else 1.0
        e.unit_cost = _nonneg(data["unit_cost"], "unit_cost") if has_u else 0.0
    else:
        if has_q:
            e.quantity = _nonneg(data["quantity"], "quantity")
        if has_u:
            e.unit_cost = _nonneg(data["unit_cost"], "unit_cost")
    if has_t and not has_u:
        total = _money_in(data["total_cost"], "total_cost")
        e.total_cost = total
        e.unit_cost = round(float(total) / e.quantity, 6) if e.quantity and e.quantity > 0 else 0.0
    elif creating or has_q or has_u:
        e.total_cost = _calc_total(e.quantity, e.unit_cost)


def _entry_target(session: Session, company_id: int, job_id: int, data: dict, cur_div: Optional[str],
                  cur_sc: Optional[int]) -> tuple[str, Optional[int]]:
    sc_id = _check_subcode_for_job(session, company_id, job_id, data["sub_code_id"]) if "sub_code_id" in data else cur_sc
    sc = session.get(m.CostSubcode, sc_id) if sc_id else None
    div_in = data.get("division_code")
    div = _division(div_in) if div_in not in (None, "") else (cur_div or (sc.csi_division if sc else None))
    if not div:
        raise ValidationError("division_code is required (CSI division 01-33, e.g. '06')")
    if sc is not None and sc.csi_division != div:
        raise ValidationError(f"Sub-code {sc.code} belongs to division {sc.csi_division}, not {div}")
    return div, sc_id


def create_cost_entry(session: Session, company_id: int, job_id: int, data: dict, actor: str = "unknown",
                      channel: str = "api") -> m.CostCodeEntry:
    job = get_job(session, company_id, job_id)
    desc = str(data.get("description") or "").strip()
    if not desc:
        raise ValidationError("description is required (e.g. '3/4 Advantech subfloor sheets')")
    div, sc_id = _entry_target(session, company_id, job.id, data, None, None)
    e = m.CostCodeEntry(company_id=company_id, job_id=job.id, division_code=div, sub_code_id=sc_id,
                        entry_kind=_choice(data.get("entry_kind") or "actual", ENTRY_KINDS, "entry_kind"),
                        cost_type=_cost_type(data.get("cost_type") or "material"), description=desc[:300],
                        unit=_unit(data.get("unit")),
                        vendor_name=(str(data["vendor_name"]).strip()[:200] or None) if data.get("vendor_name") else None,
                        invoice_number=(str(data["invoice_number"]).strip()[:80] or None) if data.get("invoice_number") else None,
                        entry_date=_opt_date(data.get("entry_date"), "entry_date") or date.today(),
                        notes=data.get("notes") or None, created_by=(actor or "unknown")[:120])
    _apply_entry_amounts(e, data, creating=True)
    session.add(e)
    session.flush()
    audit(session, company_id, "cost_entry.create", "cost_code_entry", e.id, actor, channel,
          {"job_id": job.id, "division_code": div, "entry_kind": e.entry_kind, "description": e.description,
           "total_cost": str(e.total_cost)})
    return e


def update_cost_entry(session: Session, company_id: int, entry_id: int, changes: dict, actor: str = "unknown",
                      channel: str = "api") -> m.CostCodeEntry:
    e = get_cost_entry(session, company_id, entry_id)
    if "description" in changes:
        desc = str(changes["description"] or "").strip()
        if not desc:
            raise ValidationError("description cannot be blank")
        e.description = desc[:300]
    if "sub_code_id" in changes or changes.get("division_code") not in (None, ""):
        e.division_code, e.sub_code_id = _entry_target(session, company_id, e.job_id, changes, e.division_code, e.sub_code_id)
    if changes.get("entry_kind") is not None:
        e.entry_kind = _choice(changes["entry_kind"], ENTRY_KINDS, "entry_kind")
    if changes.get("cost_type") is not None:
        e.cost_type = _cost_type(changes["cost_type"])
    if changes.get("unit") is not None:
        e.unit = _unit(changes["unit"])
    for f, mx in (("vendor_name", 200), ("invoice_number", 80)):
        if f in changes:
            v = str(changes[f] or "").strip()
            setattr(e, f, v[:mx] or None)
    if "entry_date" in changes:
        e.entry_date = _opt_date(changes["entry_date"], "entry_date") or e.entry_date or date.today()
    if "notes" in changes:
        e.notes = changes["notes"] or None
    _apply_entry_amounts(e, changes, creating=False)
    session.flush()
    audit(session, company_id, "cost_entry.update", "cost_code_entry", e.id, actor, channel,
          {**changes, "total_cost_now": str(e.total_cost)})
    return e


def delete_cost_entry(session: Session, company_id: int, entry_id: int, actor: str = "unknown", channel: str = "api") -> dict:
    e = get_cost_entry(session, company_id, entry_id)
    info = {"id": e.id, "job_id": e.job_id, "division_code": e.division_code, "entry_kind": e.entry_kind,
            "description": e.description, "total_cost": str(e.total_cost)}
    session.delete(e)
    session.flush()
    audit(session, company_id, "cost_entry.delete", "cost_code_entry", info["id"], actor, channel, info)
    return {"deleted": True, "id": info["id"]}


# ============================================================================= unified ledger
def _receipt_cost_type(r: m.Receipt, subs: dict[int, m.CostSubcode]) -> str:
    if r.cost_type in COST_TYPES:
        return r.cost_type
    if r.subcode_id and r.subcode_id in subs:
        return subs[r.subcode_id].cost_type
    return "material"


def _item(source: str, d: Optional[date], who: str, desc: str, ct: str, subcode: Optional[m.CostSubcode], status: str,
          amount: Decimal, retainage: Decimal, ref_id: int, division: str, bucket: str) -> dict:
    return {"source": source, "source_label": SOURCE_LABELS[source], "date": _iso(d), "vendor_or_worker": who or "",
            "description": desc or "", "cost_type": ct, "subcode": f"{subcode.code} {subcode.name}" if subcode else None,
            "subcode_id": subcode.id if subcode else None, "status": status, "amount": _f(amount),
            "retainage": _f(retainage), "ref_id": ref_id, "csi_division": division, "bucket": bucket}


def labor_burden_pct(session: Session, company_id: int) -> Decimal:
    """Phase 19 (v8.4.0): the company's total payroll burden % (0 when never configured - read-only, no row created)."""
    row = session.scalar(select(m.LaborBurdenSettings).where(m.LaborBurdenSettings.company_id == company_id))
    return Decimal(str(row.total_burden_pct)) if row is not None else ZERO


def _burden_fields(data: dict) -> dict:
    """Extra ledger / WIP keys, only when a burden is configured (so 0% output is byte-for-byte v8.3.0)."""
    pct = data["burden_pct"]
    if pct <= 0:
        return {}
    L = data["labor"]
    return {"base_labor_cost": _f(L["actual_base"]), "labor_burden_pct": float(pct),
            "labor_burden_amount": _f(L["actual_burden"]), "loaded_labor_cost": _f(L["actual_base"] + L["actual_burden"]),
            "pending_base_labor_cost": _f(L["pending_base"]), "pending_labor_burden_amount": _f(L["pending_burden"])}


def _collect(session: Session, company_id: int, job: m.Job) -> dict:
    """Every cost record on a job, as ledger items + per-division buckets (Decimal)."""
    subs_all = {s.id: s for s in session.scalars(select(m.CostSubcode).where(
        m.CostSubcode.company_id == company_id,
        (m.CostSubcode.job_id == job.id) | (m.CostSubcode.job_id.is_(None))))}
    items: list[dict] = []
    B: dict[str, dict[str, Decimal]] = defaultdict(lambda: defaultdict(lambda: ZERO))
    by_type: dict[str, dict[str, Decimal]] = {k: defaultdict(lambda: ZERO) for k in ("actual", "committed", "budget", "pending")}
    burden_pct = labor_burden_pct(session, company_id)
    labor_tot: dict[str, Decimal] = defaultdict(lambda: ZERO)

    for ln in session.scalars(select(m.JobBudgetLine).where(m.JobBudgetLine.company_id == company_id,
                                                            m.JobBudgetLine.job_id == job.id)):
        amt = _d(ln.budget_amount)
        B[ln.csi_code]["budget_co" if ln.source == "change_order" else "budget_orig"] += amt
        ct = budget_cost_type(ln)
        if ct:
            by_type["budget"][ct] += amt

    for r in session.scalars(select(m.Receipt).where(m.Receipt.company_id == company_id, m.Receipt.job_id == job.id)
                             .order_by(m.Receipt.receipt_date, m.Receipt.id)):
        if r.status == "flagged":
            continue
        ct = _receipt_cost_type(r, subs_all)
        jt = (r.external_ref or "").startswith("jobtread:") or r.jobtread_document_id is not None
        bucket = "actual" if r.status == "approved" else "pending"
        B[r.csi_code][bucket] += _d(r.amount)
        by_type[bucket][ct] += _d(r.amount)
        if r.subcode_id:
            B[r.csi_code][f"sc_actual:{r.subcode_id}" if bucket == "actual" else f"sc_pending:{r.subcode_id}"] += _d(r.amount)
        items.append(_item("vendor_bill" if jt else "receipt", r.receipt_date, r.vendor,
                           r.description or ("JobTread vendor bill" if jt else ""), ct, subs_all.get(r.subcode_id or -1),
                           r.status, _d(r.amount), ZERO, r.id, r.csi_code, bucket))

    legacy_subs = {s.id: s for s in session.scalars(select(m.Subcontract).where(m.Subcontract.company_id == company_id,
                                                                               m.Subcontract.job_id == job.id))}
    for d in session.scalars(select(m.SubcontractorDraw).where(m.SubcontractorDraw.company_id == company_id,
                                                               m.SubcontractorDraw.job_id == job.id)
                             .order_by(m.SubcontractorDraw.invoice_date, m.SubcontractorDraw.id)):
        if d.status == "flagged":
            continue
        bucket = "actual" if d.status in ("approved", "paid") else "pending"
        sub = legacy_subs.get(d.subcontract_id)
        B[d.csi_code][bucket] += _d(d.gross_amount)
        by_type[bucket]["subcontract"] += _d(d.gross_amount)
        if bucket == "actual":
            B[d.csi_code]["retainage"] += _d(d.retainage_held)
            if sub is not None:
                B[d.csi_code]["sub_billed:%d" % sub.id] += _d(d.gross_amount)
        items.append(_item("sub_pay_app", d.invoice_date, sub.subcontractor_name if sub else "Subcontractor",
                           f"Pay app #{d.draw_number} - gross (net payable {_f(d.net_payable):,.2f})", "subcontract", None,
                           d.status, _d(d.gross_amount), _d(d.retainage_held), d.id, d.csi_code, bucket))

    for t in session.scalars(select(m.TimesheetEntry).where(m.TimesheetEntry.company_id == company_id,
                                                            m.TimesheetEntry.job_id == job.id)
                             .order_by(m.TimesheetEntry.work_date, m.TimesheetEntry.id)):
        if t.status == "flagged":
            continue
        bucket = "actual" if t.status == "approved" else "pending"
        hrs = _d(t.regular_hours) + _d(t.overtime_hours)
        base = _d(t.labor_cost)
        burden = money(base * burden_pct / HUNDRED) if burden_pct > 0 else ZERO     # Phase 19: loaded labor
        loaded = base + burden
        B[t.csi_code][bucket] += loaded
        by_type[bucket]["labor"] += loaded
        if burden_pct > 0:
            labor_tot[bucket + "_base"] += base
            labor_tot[bucket + "_burden"] += burden
        it = _item("labor", t.work_date, t.employee.name if t.employee else "Crew",
                   f"{float(hrs):g} hrs x {_f(t.hourly_rate_snapshot):,.2f}/hr" + (f" ({float(_d(t.overtime_hours)):g} OT)" if _d(t.overtime_hours) else "")
                   + (f" - {t.notes}" if t.notes else ""), "labor", None, t.status, loaded, ZERO, t.id,
                   t.csi_code, bucket)
        if burden_pct > 0:
            it.update({"base_labor_cost": _f(base), "labor_burden_pct": float(burden_pct), "labor_burden_amount": _f(burden)})
        items.append(it)

    for s in legacy_subs.values():                               # existing Subcontracts (COs & Subs tab) are commitments too
        B[s.csi_code]["committed"] += _d(s.contract_amount)
        B[s.csi_code]["open_committed"] += max(_d(s.contract_amount) - B[s.csi_code]["sub_billed:%d" % s.id], ZERO)
        by_type["committed"]["subcontract"] += _d(s.contract_amount)
        items.append(_item("subcontract", s.created_at.date() if s.created_at else None, s.subcontractor_name,
                           s.trade_description or "Subcontract", "subcontract", None, s.status, _d(s.contract_amount),
                           ZERO, s.id, s.csi_code, "committed"))

    for c in session.scalars(select(m.Commitment).where(m.Commitment.company_id == company_id, m.Commitment.job_id == job.id)
                             .order_by(m.Commitment.issued_date, m.Commitment.id)):
        revised = _d(c.original_amount) + _d(c.approved_co_amount)
        counts = c.status in ("open", "closed")
        if counts:
            B[c.csi_division]["committed"] += revised
            B[c.csi_division]["open_committed"] += max(revised - _d(c.billed_to_date), ZERO)
            B[c.csi_division]["retainage"] += _d(c.retainage_held)
            by_type["committed"][c.cost_type if c.cost_type in COST_TYPES else "other"] += revised
            if c.subcode_id:
                B[c.csi_division][f"sc_committed:{c.subcode_id}"] += revised
        items.append(_item("commitment", c.issued_date, c.vendor_name,
                           f"{'Subcontract' if c.kind == 'subcontract' else 'PO'} {c.number} - {c.description or ''}".strip(" -")
                           + f" (billed {_f(c.billed_to_date):,.2f})", c.cost_type, subs_all.get(c.subcode_id or -1), c.status,
                           revised, _d(c.retainage_held), c.id, c.csi_division, "committed" if counts else "info"))

    for co in session.scalars(select(m.ChangeOrder).where(m.ChangeOrder.company_id == company_id,
                                                          m.ChangeOrder.job_id == job.id).order_by(m.ChangeOrder.id)):
        div = co.csi_code or "01"
        items.append(_item("change_order", co.approved_at.date() if co.approved_at else (co.created_at.date() if co.created_at else None),
                           job.client_name or "Owner", f"{co.co_number} {co.title} - contract {_f(co.pre_tax_amount):,.2f} pre-tax",
                           "other", None, co.status, _d(co.budget_adjustment), ZERO, co.id, div,
                           "budget_co" if co.status == "approved" else "info"))

    for e in session.scalars(select(m.CostCodeEntry).where(m.CostCodeEntry.company_id == company_id,
                                                           m.CostCodeEntry.job_id == job.id)
                             .order_by(m.CostCodeEntry.entry_date, m.CostCodeEntry.id)):
        amt, ct, div = _d(e.total_cost), (e.cost_type if e.cost_type in COST_TYPES else "other"), e.division_code
        if e.entry_kind == "budget":
            bucket = "budget"
            B[div]["budget_orig"] += amt                     # additive on top of the JobTread / base budget lines
            B[div]["budget_manual"] += amt
            by_type["budget"][ct] += amt
            if e.sub_code_id:
                B[div][f"sc_budget_manual:{e.sub_code_id}"] += amt
                B[div][f"sc_entries:{e.sub_code_id}"] += 1
        else:
            bucket = "actual"
            B[div]["actual"] += amt
            by_type["actual"][ct] += amt
            if e.sub_code_id:
                B[div][f"sc_actual:{e.sub_code_id}"] += amt
                B[div][f"sc_entries:{e.sub_code_id}"] += 1
        it = _item("manual_entry", e.entry_date, e.vendor_name or "", e.description, ct, subs_all.get(e.sub_code_id or -1),
                   "approved", amt, ZERO, e.id, div, bucket)
        it.update({"entry_id": e.id, "entry_kind": e.entry_kind, "quantity": float(e.quantity or 0), "unit": e.unit,
                   "unit_cost": float(e.unit_cost or 0), "vendor_name": e.vendor_name, "invoice_number": e.invoice_number,
                   "notes": e.notes, "editable": True})
        items.append(it)
    return {"items": items, "B": B, "by_type": by_type, "subcodes": subs_all, "burden_pct": burden_pct, "labor": labor_tot}


def _match(it: dict, csi_division: Optional[str], cost_type: Optional[str], source: Optional[str], q: Optional[str]) -> bool:
    if csi_division and it["csi_division"] != csi_division:
        return False
    if cost_type and it["cost_type"] != cost_type:
        return False
    if source and it["source"] != source:
        return False
    if q:
        hay = " ".join(str(it.get(k) or "") for k in ("vendor_or_worker", "description", "subcode", "source_label", "status")).lower()
        if q.lower() not in hay:
            return False
    return True


def job_ledger(session: Session, company_id: int, job_id: int, csi_division: Optional[str] = None,
               cost_type: Optional[str] = None, source: Optional[str] = None, q: Optional[str] = None) -> dict:
    job = get_job(session, company_id, job_id)
    if csi_division:
        csi_division = _division(csi_division)
    if cost_type:
        cost_type = _cost_type(cost_type)
    if source and source not in SOURCES:
        raise ValidationError(f"source must be one of: {', '.join(SOURCES)}")
    data = _collect(session, company_id, job)
    B, items, subcodes = data["B"], data["items"], data["subcodes"]
    filtering = bool(csi_division or cost_type or source or q)
    sc_by_div: dict[str, list[m.CostSubcode]] = defaultdict(list)
    for s in subcodes.values():
        sc_by_div[s.csi_division].append(s)
    codes = sorted(set(B) | {i["csi_division"] for i in items} | set(sc_by_div))
    T = defaultdict(lambda: ZERO)
    divisions = []
    for code in codes:
        b = B[code]
        orig, co = b["budget_orig"], b["budget_co"]
        sc_budget = sum((_d(s.budget_amount) + b[f"sc_budget_manual:{s.id}"] for s in sc_by_div.get(code, [])), ZERO)
        revised = orig + co
        actual, pending, committed = b["actual"], b["pending"], b["committed"]
        open_committed = b["open_committed"]
        projected = max(revised, actual + open_committed)
        all_div = [i for i in items if i["csi_division"] == code]
        div_items = [i for i in all_div if i["bucket"] != "budget"]
        budget_lines = [i for i in all_div if i["bucket"] == "budget"]
        shown = [i for i in div_items if _match(i, csi_division, cost_type, source, q)]
        shown_budget = [i for i in budget_lines if _match(i, csi_division, cost_type, source, q)]
        if filtering and not shown and not shown_budget:
            for k, v in (("orig", orig), ("co", co), ("revised", revised), ("actual", actual), ("pending", pending),
                         ("committed", committed), ("projected", projected), ("retainage", b["retainage"]), ("open", open_committed)):
                T[k] += v
            continue
        if not div_items and not budget_lines and revised == 0 and sc_budget == 0:
            continue
        by_ct = defaultdict(lambda: ZERO)
        for i in div_items:
            if i["bucket"] == "actual":
                by_ct[i["cost_type"]] += _d(i["amount"])
        sc_rows = []
        for s in sorted(sc_by_div.get(code, []), key=lambda x: x.code):
            a = b[f"sc_actual:{s.id}"]
            sb = _d(s.budget_amount) + b[f"sc_budget_manual:{s.id}"]
            sc_rows.append({"id": s.id, "code": s.code, "name": s.name, "cost_type": s.cost_type, "job_id": s.job_id,
                            "budget": _f(sb), "manual_budget": _f(b[f"sc_budget_manual:{s.id}"]), "actual": _f(a),
                            "pending": _f(b[f"sc_pending:{s.id}"]), "committed": _f(b[f"sc_committed:{s.id}"]),
                            "remaining": _f(sb - a), "variance": _f(sb - a), "percent_spent": _pct(a, sb),
                            "entry_count": int(b[f"sc_entries:{s.id}"])})
        pct = _pct(actual, revised)
        alert = "over_budget" if (revised <= 0 and actual > 0) or (pct is not None and pct > 100) else \
            ("warning" if pct is not None and pct >= 85 else "ok")
        divisions.append({
            "csi_code": code, "csi_title": ALL_CSI_TITLES.get(code, ""), "label": div_label(code),
            "original_budget": _f(orig), "approved_changes": _f(co), "budget": _f(revised), "revised_budget": _f(revised),
            "subcode_budget": _f(sc_budget), "committed": _f(committed), "actual": _f(actual), "pending": _f(pending),
            "remaining": _f(revised - actual), "open_commitments": _f(open_committed),
            "projected_final_cost": _f(projected), "variance": _f(revised - projected), "percent_spent": pct,
            "alert": alert, "retainage_held": _f(b["retainage"]),
            "cost_types": {ct: _f(by_ct[ct]) for ct in COST_TYPES},
            "subcodes": sc_rows, "sub_codes": sc_rows, "item_count": len(shown),
            "items_total": _f(sum((_d(i["amount"]) for i in shown), ZERO)), "items": shown,
            "manual_budget": _f(b["budget_manual"]), "budget_item_count": len(shown_budget),
            "budget_items_total": _f(sum((_d(i["amount"]) for i in shown_budget), ZERO)), "budget_items": shown_budget,
        })
        for k, v in (("orig", orig), ("co", co), ("revised", revised), ("actual", actual), ("pending", pending),
                     ("committed", committed), ("projected", projected), ("retainage", b["retainage"]), ("open", open_committed)):
            T[k] += v
    bt = data["by_type"]
    cs = contract_summary(session, job)
    shown_all = [i for d in divisions for i in d["items"]]
    summary = {
        "original_budget": _f(T["orig"]), "approved_changes": _f(T["co"]), "revised_budget": _f(T["revised"]),
        "committed": _f(T["committed"]), "open_commitments": _f(T["open"]), "actual": _f(T["actual"]), "pending": _f(T["pending"]),
        "remaining_budget": _f(T["revised"] - T["actual"]), "projected_final_cost": _f(T["projected"]),
        "projected_variance": _f(T["revised"] - T["projected"]), "retainage_held": _f(T["retainage"]),
        "percent_spent": _pct(T["actual"], T["revised"]),
        "cost_types": {ct: {"actual": _f(bt["actual"][ct]), "pending": _f(bt["pending"][ct]),
                            "committed": _f(bt["committed"][ct]), "budget": _f(bt["budget"][ct])} for ct in COST_TYPES},
        "revised_contract_pre_tax": cs["revised_pre_tax"], "revised_ms_tax": cs["revised_ms_tax"],
        "revised_contract_total": cs["revised_total"],
    }
    summary.update(_burden_fields(data))
    return {"job": {"id": job.id, "job_number": job.job_number, "name": job.name, "project_type": job.project_type,
                    "status": job.status, "client_name": job.client_name},
            "filters": {"csi_division": csi_division, "cost_type": cost_type, "source": source, "q": q},
            "summary": summary, "divisions": divisions,
            "filtered": {"count": len(shown_all), "amount": _f(sum((_d(i["amount"]) for i in shown_all), ZERO))},
            "sources": [{"key": k, "label": SOURCE_LABELS[k]} for k in SOURCES], "cost_type_keys": list(COST_TYPES),
            "notes": ["Actual = approved receipts / vendor bills, approved or paid sub pay apps (gross) and approved labor. "
                      "Pending field submissions are listed but not in actual; flagged items are excluded.",
                      "Projected final cost = max(revised budget, actual + open (unbilled) commitments), per CSI division."]}


LEDGER_CSV_HEADER = ["Job", "CSI Division", "Division Title", "Source", "Date", "Vendor / Worker", "Description", "Cost Type",
                     "Sub-Code", "Status", "Bucket", "Amount", "Retainage", "Ref ID", "Quantity", "Unit", "Unit Cost", "Invoice #"]


def ledger_csv(session: Session, company_id: int, job_id: int, **filters) -> str:
    led = job_ledger(session, company_id, job_id, **filters)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(LEDGER_CSV_HEADER)
    jl = f"{led['job']['job_number']} {led['job']['name']}"
    for d in led["divisions"]:
        for i in [*d["items"], *d["budget_items"]]:
            manual = i["source"] == "manual_entry"
            w.writerow([jl, d["csi_code"], d["csi_title"], i["source_label"], i["date"] or "", i["vendor_or_worker"],
                        i["description"], i["cost_type"], i["subcode"] or "", i["status"], i["bucket"],
                        f"{i['amount']:.2f}", f"{i['retainage']:.2f}", i["ref_id"],
                        f"{i['quantity']:g}" if manual else "", i["unit"] if manual else "",
                        f"{i['unit_cost']:.4f}".rstrip("0").rstrip(".") if manual else "", (i.get("invoice_number") or "") if manual else ""])
    s = led["summary"]
    w.writerow([])
    w.writerow(["TOTALS", "", "", "", "", "", "Revised budget / committed / actual / projected", "", "", "", "",
                f"{s['revised_budget']:.2f}", "", "", "", "", "", ""])
    w.writerow(["", "", "", "", "", "", "Committed", "", "", "", "", f"{s['committed']:.2f}", "", "", "", "", "", ""])
    w.writerow(["", "", "", "", "", "", "Actual (approved)", "", "", "", "", f"{s['actual']:.2f}", f"{s['retainage_held']:.2f}", "", "", "", "", ""])
    w.writerow(["", "", "", "", "", "", "Projected final cost", "", "", "", "", f"{s['projected_final_cost']:.2f}", "", "", "", "", "", ""])
    return buf.getvalue()


# ============================================================================= WIP
def job_wip(session: Session, company_id: int, job_id: int) -> dict:
    job = get_job(session, company_id, job_id)
    led = job_ledger(session, company_id, job_id)
    s = led["summary"]
    cs = contract_summary(session, job)
    contract = _d(cs["revised_pre_tax"])
    projected = _d(s["projected_final_cost"])
    actual = _d(s["actual"])
    pct = min(actual / projected, Decimal("1")) if projected > 0 else ZERO
    earned = money(contract * pct)
    billed = retain = collected = ZERO
    n_inv = 0
    for inv in session.scalars(select(m.CustomerInvoice).where(m.CustomerInvoice.company_id == company_id,
                                                               m.CustomerInvoice.job_id == job.id,
                                                               m.CustomerInvoice.status.in_(("sent", "paid")))):
        n_inv += 1
        billed += _d(inv.gross_amount)
        retain += _d(inv.retainage_amount)
        if inv.status == "paid":
            collected += _d(inv.net_amount)
    gp = contract - projected
    over_under = billed - earned
    tax = calculate_ms_contractors_tax(contract, job.project_type)
    out = {
        "job_id": job.id, "job_number": job.job_number, "job_name": job.name, "client_name": job.client_name,
        "project_type": job.project_type, "status": job.status,
        "original_contract": cs["original_pre_tax"], "approved_change_orders": cs["approved_co_pre_tax"],
        "revised_contract": _f(contract), "original_budget": s["original_budget"], "revised_budget": s["revised_budget"],
        "committed": s["committed"], "actual_cost": s["actual"], "pending_cost": s["pending"],
        "projected_final_cost": s["projected_final_cost"], "estimated_gross_profit": _f(gp),
        "gross_margin_pct": _pct(gp, contract) if contract > 0 else None,
        "percent_complete": float((pct * HUNDRED).quantize(Decimal("0.1"))), "earned_revenue": _f(earned),
        "billed_to_date": _f(billed), "retainage_receivable": _f(retain), "collected_to_date": _f(collected),
        "over_under_billed": _f(over_under),
        "billing_position": "over_billed" if over_under > 0 else ("under_billed" if over_under < 0 else "even"),
        "invoice_count": n_inv, "cost_to_complete": _f(max(projected - actual, ZERO)),
        "ms_tax_applies": tax.taxable, "ms_contractors_tax": _f(tax.ms_contractors_tax),
        "revised_contract_with_tax": _f(tax.total_with_tax),
        "ms_tax_note": (f"Commercial over $10,000: {_f(contract):,.2f} x 1.0362694 = {_f(tax.total_with_tax):,.2f} "
                        f"(+3.62694% = {_f(tax.ms_contractors_tax):,.2f} MS contractor's tax). Revenue and margin are pre-tax."
                        if tax.taxable else tax.reason),
    }
    for k in ("base_labor_cost", "labor_burden_pct", "labor_burden_amount", "loaded_labor_cost"):
        if k in s:
            out[k] = s[k]
    return out


def company_wip(session: Session, company_id: int, include_completed: bool = False) -> dict:
    statuses = ("active", "completed") if include_completed else ("active",)
    jobs = list(session.scalars(select(m.Job).where(m.Job.company_id == company_id, m.Job.status.in_(statuses))
                                .order_by(m.Job.job_number)))
    rows = [job_wip(session, company_id, j.id) for j in jobs]
    keys = ("original_contract", "approved_change_orders", "revised_contract", "revised_budget", "committed", "actual_cost",
            "projected_final_cost", "estimated_gross_profit", "earned_revenue", "billed_to_date", "retainage_receivable",
            "collected_to_date", "over_under_billed", "ms_contractors_tax", "cost_to_complete")
    tot = {k: _f(sum((_d(r[k]) for r in rows), ZERO)) for k in keys}
    tot["gross_margin_pct"] = _pct(_d(tot["estimated_gross_profit"]), _d(tot["revised_contract"]))
    tot["over_billed"] = _f(sum((_d(r["over_under_billed"]) for r in rows if r["over_under_billed"] > 0), ZERO))
    tot["under_billed"] = _f(sum((_d(r["over_under_billed"]) for r in rows if r["over_under_billed"] < 0), ZERO))
    return {"as_of": date.today().isoformat(), "jobs": rows, "totals": tot, "job_count": len(rows),
            "ms_tax_note": MS_TAX_NOTE,
            "method": "Cost-to-cost % complete = actual cost / projected final cost; earned revenue = revised pre-tax "
                      "contract x % complete; over / under billed = billed to date - earned revenue "
                      "(positive = over-billed liability, negative = under-billed asset)."}


WIP_CSV_HEADER = ["Job #", "Job", "Type", "Original Contract", "Approved COs", "Revised Contract", "Revised Budget", "Committed",
                  "Actual Cost", "Projected Final Cost", "Est. Gross Profit", "Gross Margin %", "% Complete", "Earned Revenue",
                  "Billed to Date", "Retainage Receivable", "Collected", "Over/(Under) Billed", "MS Tax Applies",
                  "MS Contractor's Tax", "Revised Contract w/ Tax"]


def wip_csv(session: Session, company_id: int, include_completed: bool = False) -> str:
    w_ = company_wip(session, company_id, include_completed)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(WIP_CSV_HEADER)

    def row(r: dict, label: str, name: str, typ: str) -> list:
        return [label, name, typ, *(f"{r[k]:.2f}" for k in ("original_contract", "approved_change_orders", "revised_contract",
                                                              "revised_budget", "committed", "actual_cost", "projected_final_cost",
                                                              "estimated_gross_profit")),
                "" if r.get("gross_margin_pct") is None else f"{r['gross_margin_pct']:.1f}",
                "" if r.get("percent_complete") is None else f"{r['percent_complete']:.1f}",
                *(f"{r[k]:.2f}" for k in ("earned_revenue", "billed_to_date", "retainage_receivable", "collected_to_date",
                                         "over_under_billed")),
                ("Yes" if r.get("ms_tax_applies") else "No") if "ms_tax_applies" in r else "",
                f"{r['ms_contractors_tax']:.2f}", f"{r['revised_contract_with_tax']:.2f}" if "revised_contract_with_tax" in r else ""]
    for r in w_["jobs"]:
        w.writerow(row(r, r["job_number"], r["job_name"], r["project_type"]))
    w.writerow(row({**w_["totals"], "percent_complete": None}, "TOTAL", f"{w_['job_count']} jobs", ""))
    return buf.getvalue()
