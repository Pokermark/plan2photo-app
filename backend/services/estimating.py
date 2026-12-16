"""Phase 17 (v8.2.0): Estimating & branded Calhoun & Co proposals.

- Estimates (standalone prospect bids or tied to an existing job) with CSI division takeoff lines: material, labor,
  subcontract, equipment, allowance and other; qty x unit cost (half-up to the cent) or a lump sum.
- Pricing (deterministic, Decimal, half-up 2 places):
    direct_cost        = sum(line_cost)
    allowances_total   = sum(line_cost of allowance lines)          (already inside direct_cost)
    overhead_amount    = round(direct_cost * overhead_pct / 100, 2)
    profit_amount      = round((direct_cost + overhead_amount) * profit_pct / 100, 2)
    contingency_amount = round(direct_cost * contingency_pct / 100, 2)
    pre_tax_total      = round(direct + overhead + profit + contingency, 2)
    ms_contractor_tax  = round(pre_tax_total * 0.0362694, 2)  only when commercial AND pre_tax_total > 10,000 AND
                         ms_tax_enabled; otherwise 0.00 (residential is never taxed)
    grand_total        = round(pre_tax_total + ms_contractor_tax, 2)
- Seed an estimate from a job's existing budget lines and budget / takeoff entries.
- Convert an estimate into a live job budget: creates (or updates the linked) Job with the pre-tax contract amount and
  writes every estimate line as a Phase 16 budget cost-code entry, so the Job Cost Ledger and WIP show the full bid.
- Branded PDF proposal (reportlab).
"""
from __future__ import annotations

import io
import re
from collections import defaultdict
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Optional
from xml.sax.saxutils import escape as _xml

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models as m
from .csi import ALL_CSI_TITLES
from .operations import ConflictError, NotFoundError, ValidationError, audit, get_job, normalize_csi_code

ZERO = Decimal("0")
HUNDRED = Decimal("100")
CENT = Decimal("0.01")
MS_TAX_RATE = Decimal("0.0362694")
MS_TAX_THRESHOLD = Decimal("10000")
TYPE_REQUIRED = ("Choose a contract type: commercial or residential (Mississippi contractor's tax depends on it; "
                 "it is never assumed)")


def require_type(e) -> None:
    """v8.55.0: block pricing outputs (proposal, approval, convert to job) until a contract type is chosen."""
    if (getattr(e, "contract_type", "") or "") not in ("commercial", "residential"):
        raise ValidationError(TYPE_REQUIRED)
STATUSES = m.ESTIMATE_STATUSES
LINE_COST_TYPES = m.ESTIMATE_COST_TYPES
CT_LABEL = {"material": "Material", "labor": "Labor", "subcontract": "Subcontract", "equipment": "Equipment",
            "allowance": "Allowance", "other": "Other"}
NAVY, IVORY, TAUPE = "#002366", "#F6F2EA", "#A6977F"
# Letterhead contact line on every branded Calhoun & Co PDF (proposals, lien waivers)
LETTERHEAD_CONTACT = "Hobbs Mize  |  (601) 519-8189  |  hobbs@calhounco.net"


def r2(v: Any) -> Decimal:
    return (v if isinstance(v, Decimal) else Decimal(str(v))).quantize(CENT, rounding=ROUND_HALF_UP)


def _f(v: Any) -> float:
    return float(r2(v if v is not None else 0))


def _division(v: Any) -> str:
    try:
        code = normalize_csi_code(v)
    except ValueError:
        code = ""
    if not code or code not in ALL_CSI_TITLES:
        raise ValidationError("csi_division must be a CSI MasterFormat division 01-33 (e.g. '03')")
    return code


def div_title(code: str) -> str:
    return ALL_CSI_TITLES.get(code, "")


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


def _pct(v: Any, field: str) -> float:
    f = _nonneg(v, field)
    if f > 100:
        raise ValidationError(f"{field} must be between 0 and 100")
    return f


def _cost_type(v: Any) -> str:
    ct = str(v or "material").strip().lower()
    ct = {"materials": "material", "sub": "subcontract", "subs": "subcontract", "equip": "equipment",
          "labour": "labor", "allow": "allowance"}.get(ct, ct)
    if ct not in LINE_COST_TYPES:
        raise ValidationError(f"cost_type must be one of: {', '.join(LINE_COST_TYPES)}")
    return ct


def _txt(v: Any, mx: int) -> Optional[str]:
    s = str(v or "").strip()
    return s[:mx] or None


def _date_str(v: Any) -> Optional[str]:
    if v in (None, ""):
        return None
    if isinstance(v, date):
        return v.isoformat()
    try:
        return date.fromisoformat(str(v)[:10]).isoformat()
    except ValueError:
        raise ValidationError("valid_until must be a date (YYYY-MM-DD)")


# ----------------------------------------------------------------------------- pricing
def calc_line_cost(qty: Any, unit_cost: Any) -> Decimal:
    return (Decimal(str(qty)) * Decimal(str(unit_cost))).quantize(CENT, rounding=ROUND_HALF_UP)


def price(lines: list, contract_type: str, overhead_pct: Any, profit_pct: Any, contingency_pct: Any,
          ms_tax_enabled: bool) -> dict:
    """Deterministic estimate pricing. lines: objects with line_cost / is_allowance (or dicts with those keys)."""
    def g(x, k):
        return x.get(k) if isinstance(x, dict) else getattr(x, k)
    direct = sum((r2(g(x, "line_cost") or 0) for x in lines), ZERO)
    allow = sum((r2(g(x, "line_cost") or 0) for x in lines if g(x, "is_allowance")), ZERO)
    oh_p, pr_p, ct_p = (Decimal(str(p or 0)) for p in (overhead_pct, profit_pct, contingency_pct))
    overhead = r2(direct * oh_p / HUNDRED)
    profit = r2((direct + overhead) * pr_p / HUNDRED)
    contingency = r2(direct * ct_p / HUNDRED)
    pre_tax = r2(direct + overhead + profit + contingency)
    ctype = (contract_type or "").strip().lower()
    chosen = ctype in ("commercial", "residential")          # v8.55.0: a blank type is never treated as commercial
    commercial = ctype == "commercial"
    applies = bool(commercial and pre_tax > MS_TAX_THRESHOLD and ms_tax_enabled)
    tax = r2(pre_tax * MS_TAX_RATE) if applies else ZERO
    grand = r2(pre_tax + tax)
    if not chosen:
        reason = "Choose a contract type (commercial or residential) before pricing - no tax figured yet"
    elif applies:
        reason = "Commercial contract over $10,000: pre-tax total x 3.62694% (x 1.0362694)"
    elif not commercial:
        reason = "Residential contract: no Mississippi contractor's tax"
    elif not ms_tax_enabled:
        reason = "Mississippi contractor's tax turned off for this estimate"
    else:
        reason = "Commercial contract of $10,000 or less: no Mississippi contractor's tax"
    return {"direct_cost": float(direct), "allowances_total": float(allow), "overhead_pct": float(oh_p),
            "overhead_amount": float(overhead), "profit_pct": float(pr_p), "profit_amount": float(profit),
            "contingency_pct": float(ct_p), "contingency_amount": float(contingency), "pre_tax_total": float(pre_tax),
            "ms_tax_applies": applies, "ms_tax_rate_pct": "3.62694", "ms_contractor_tax": float(tax),
            "grand_total": float(grand), "ms_tax_note": reason, "contract_type_missing": not chosen,
            "markup_total": float(r2(overhead + profit + contingency))}


def estimate_pricing(e: m.Estimate, lines: list) -> dict:
    return price(lines, e.contract_type, e.overhead_pct, e.profit_pct, e.contingency_pct, bool(e.ms_tax_enabled))


def division_summary(lines: list[m.EstimateLine]) -> list[dict]:
    groups: dict[str, list[m.EstimateLine]] = defaultdict(list)
    for ln in lines:
        groups[ln.csi_division].append(ln)
    direct = sum((r2(ln.line_cost or 0) for ln in lines), ZERO)
    out = []
    for code in sorted(groups):
        rows = groups[code]
        tot = sum((r2(x.line_cost or 0) for x in rows), ZERO)
        by_ct: dict[str, Decimal] = defaultdict(lambda: ZERO)
        for x in rows:
            by_ct[x.cost_type] += r2(x.line_cost or 0)
        out.append({"csi_division": code, "title": div_title(code), "label": f"{code} {div_title(code)}".strip(),
                    "line_count": len(rows), "total": float(tot),
                    "allowances": float(sum((r2(x.line_cost or 0) for x in rows if x.is_allowance), ZERO)),
                    "by_cost_type": {k: float(v) for k, v in by_ct.items()},
                    "pct_of_direct": float((tot / direct * HUNDRED).quantize(Decimal("0.1"))) if direct > 0 else None})
    return out


# ----------------------------------------------------------------------------- serialize / get
def serialize_line(ln: m.EstimateLine) -> dict:
    return {"id": ln.id, "estimate_id": ln.estimate_id, "csi_division": ln.csi_division,
            "csi_label": f"{ln.csi_division} {div_title(ln.csi_division)}".strip(), "subcode_id": ln.subcode_id,
            "cost_type": ln.cost_type, "description": ln.description, "quantity": float(ln.quantity or 0),
            "unit": ln.unit, "unit_cost": float(ln.unit_cost or 0), "line_cost": _f(ln.line_cost),
            "is_allowance": bool(ln.is_allowance), "vendor_name": ln.vendor_name, "notes": ln.notes,
            "sort_order": ln.sort_order or 0,
            "created_at": ln.created_at.isoformat() if ln.created_at else None,
            "updated_at": ln.updated_at.isoformat() if ln.updated_at else None}


def _lines(session: Session, estimate_id: int) -> list[m.EstimateLine]:
    return list(session.scalars(select(m.EstimateLine).where(m.EstimateLine.estimate_id == estimate_id)
                                .order_by(m.EstimateLine.csi_division, m.EstimateLine.sort_order, m.EstimateLine.id)))


def serialize_estimate(e: m.Estimate, lines: list[m.EstimateLine], detail: bool = False) -> dict:
    out = {"id": e.id, "company_id": e.company_id, "job_id": e.job_id, "estimate_number": e.estimate_number,
           "title": e.title, "client_name": e.client_name, "client_email": e.client_email,
           "client_phone": e.client_phone, "project_address": e.project_address, "contract_type": e.contract_type,
           "status": e.status, "overhead_pct": float(e.overhead_pct or 0), "profit_pct": float(e.profit_pct or 0),
           "contingency_pct": float(e.contingency_pct or 0), "ms_tax_enabled": bool(e.ms_tax_enabled),
           "valid_until": e.valid_until, "scope_summary": e.scope_summary, "exclusions": e.exclusions,
           "payment_terms": e.payment_terms, "notes": e.notes,
           "approved_at": e.approved_at.isoformat() if e.approved_at else None, "approved_by": e.approved_by,
           "converted_job_id": e.converted_job_id, "created_by": e.created_by,
           "created_at": e.created_at.isoformat() if e.created_at else None,
           "updated_at": e.updated_at.isoformat() if e.updated_at else None,
           "line_count": len(lines), "pricing": estimate_pricing(e, lines)}
    out["grand_total"] = out["pricing"]["grand_total"]
    out["pre_tax_total"] = out["pricing"]["pre_tax_total"]
    if detail:
        out["lines"] = [serialize_line(x) for x in lines]
        out["divisions"] = division_summary(lines)
    return out


def get_estimate(session: Session, company_id: int, estimate_id: int) -> m.Estimate:
    e = session.get(m.Estimate, int(estimate_id))
    if e is None or e.company_id != company_id:
        raise NotFoundError(f"Estimate {estimate_id} not found")
    return e


def estimate_json(session: Session, e: m.Estimate) -> dict:
    return serialize_estimate(e, _lines(session, e.id), detail=True)


def list_estimates(session: Session, company_id: int, status: Optional[str] = None,
                   job_id: Optional[int] = None) -> list[dict]:
    q = select(m.Estimate).where(m.Estimate.company_id == company_id)
    if status:
        if status not in STATUSES:
            raise ValidationError(f"status must be one of: {', '.join(STATUSES)}")
        q = q.where(m.Estimate.status == status)
    if job_id:
        q = q.where((m.Estimate.job_id == int(job_id)) | (m.Estimate.converted_job_id == int(job_id)))
    rows = list(session.scalars(q.order_by(m.Estimate.id.desc())))
    by_est: dict[int, list] = defaultdict(list)
    if rows:
        for ln in session.scalars(select(m.EstimateLine).where(m.EstimateLine.estimate_id.in_([r.id for r in rows]))):
            by_est[ln.estimate_id].append(ln)
    return [serialize_estimate(r, by_est.get(r.id, [])) for r in rows]


# ----------------------------------------------------------------------------- estimate CRUD
def _next_number(session: Session, company_id: int) -> str:
    hi = 1000
    for num in session.scalars(select(m.Estimate.estimate_number).where(m.Estimate.company_id == company_id)):
        mt = re.fullmatch(r"EST-(\d+)", str(num or "").strip().upper())
        if mt:
            hi = max(hi, int(mt.group(1)))
    return f"EST-{hi + 1}"


def _check_job(session: Session, company_id: int, job_id: Any) -> Optional[int]:
    if job_id in (None, "", 0):
        return None
    return get_job(session, company_id, int(job_id)).id


def _apply_header(e: m.Estimate, data: dict, session: Session, company_id: int, actor: str) -> None:
    if "title" in data and data["title"] is not None:
        t = str(data["title"]).strip()
        if not t:
            raise ValidationError("title is required")
        e.title = t[:200]
    if "job_id" in data:
        e.job_id = _check_job(session, company_id, data["job_id"])
    if data.get("estimate_number") not in (None, ""):
        e.estimate_number = str(data["estimate_number"]).strip()[:40]
    for f, mx in (("client_name", 200), ("client_email", 200), ("client_phone", 60), ("project_address", 300)):
        if f in data:
            setattr(e, f, _txt(data[f], mx))
    if data.get("contract_type") is not None:
        ct = str(data["contract_type"]).strip().lower()
        if ct not in m.PROJECT_TYPES:
            raise ValidationError("contract_type must be 'commercial' or 'residential'")
        e.contract_type = ct
    for f in ("overhead_pct", "profit_pct", "contingency_pct"):
        if data.get(f) is not None:
            setattr(e, f, _pct(data[f], f))
    if data.get("ms_tax_enabled") is not None:
        e.ms_tax_enabled = bool(data["ms_tax_enabled"])
    if "valid_until" in data:
        e.valid_until = _date_str(data["valid_until"])
    for f in ("scope_summary", "exclusions", "payment_terms", "notes"):
        if f in data:
            setattr(e, f, (str(data[f]).strip() or None) if data[f] is not None else None)
    if data.get("status") is not None:
        st = str(data["status"]).strip().lower()
        if st not in STATUSES:
            raise ValidationError(f"status must be one of: {', '.join(STATUSES)}")
        if st == "converted" and e.status != "converted":
            raise ValidationError("Use 'Convert to Live Job Budget' (POST /v1/estimates/{id}/convert-to-job) to convert")
        if st == "approved" and e.status != "approved":
            require_type(e)
            e.approved_at, e.approved_by = datetime.now().astimezone(), (actor or "unknown")[:120]
        e.status = st


def create_estimate(session: Session, company_id: int, data: dict, actor: str = "unknown",
                    channel: str = "api") -> m.Estimate:
    data = dict(data)
    seed = data.pop("seed_from_job_id", None)
    if not str(data.get("title") or "").strip():
        raise ValidationError("title is required")
    allow_untyped = bool(data.pop("_allow_untyped", False))
    e = m.Estimate(company_id=company_id, title="", contract_type="", status="draft", overhead_pct=10.0,
                   profit_pct=10.0, contingency_pct=0.0, ms_tax_enabled=True, created_by=(actor or "unknown")[:120])
    status = data.pop("status", None)
    _apply_header(e, data, session, company_id, actor)
    if not e.contract_type and not allow_untyped:
        raise ValidationError(TYPE_REQUIRED)
    if status:
        _apply_header(e, {"status": status}, session, company_id, actor)
    if not e.estimate_number:
        e.estimate_number = _next_number(session, company_id)
    session.add(e)
    session.flush()
    n = 0
    if seed:
        n = import_job_lines(session, company_id, e.id, int(seed), actor, channel)["imported"]
    audit(session, company_id, "estimate.create", "estimate", e.id, actor, channel,
          {"estimate_number": e.estimate_number, "title": e.title, "seeded_from_job_id": seed, "seeded_lines": n})
    return e


def update_estimate(session: Session, company_id: int, estimate_id: int, changes: dict, actor: str = "unknown",
                    channel: str = "api") -> m.Estimate:
    e = get_estimate(session, company_id, estimate_id)
    _apply_header(e, changes, session, company_id, actor)
    e.updated_at = datetime.now().astimezone()
    session.flush()
    audit(session, company_id, "estimate.update", "estimate", e.id, actor, channel,
          {k: (v.isoformat() if isinstance(v, date) else v) for k, v in changes.items()})
    return e


def delete_estimate(session: Session, company_id: int, estimate_id: int, actor: str = "unknown",
                    channel: str = "api") -> dict:
    e = get_estimate(session, company_id, estimate_id)
    info = {"id": e.id, "estimate_number": e.estimate_number, "title": e.title}
    for ln in _lines(session, e.id):
        session.delete(ln)
    session.flush()
    session.delete(e)
    session.flush()
    audit(session, company_id, "estimate.delete", "estimate", info["id"], actor, channel, info)
    return {"deleted": True, "id": info["id"]}


# ----------------------------------------------------------------------------- lines
def get_line(session: Session, company_id: int, line_id: int) -> tuple[m.EstimateLine, m.Estimate]:
    ln = session.get(m.EstimateLine, int(line_id))
    if ln is None:
        raise NotFoundError(f"Estimate line {line_id} not found")
    e = session.get(m.Estimate, ln.estimate_id)
    if e is None or e.company_id != company_id:
        raise NotFoundError(f"Estimate line {line_id} not found")
    return ln, e


def _check_subcode(session: Session, company_id: int, subcode_id: Any, div: str) -> Optional[int]:
    if subcode_id in (None, "", 0):
        return None
    sc = session.get(m.CostSubcode, int(subcode_id))
    if sc is None or sc.company_id != company_id:
        raise NotFoundError(f"Sub-code {subcode_id} not found")
    if sc.csi_division != div:
        raise ValidationError(f"Sub-code {sc.code} belongs to division {sc.csi_division}, not {div}")
    return sc.id


def _apply_line(ln: m.EstimateLine, data: dict, creating: bool) -> None:
    has_q, has_u, has_t = (data.get(k) is not None for k in ("quantity", "unit_cost", "line_cost"))
    if creating:
        ln.quantity = _nonneg(data["quantity"], "quantity") if has_q else 1.0
        ln.unit_cost = _nonneg(data["unit_cost"], "unit_cost") if has_u else 0.0
    else:
        if has_q:
            ln.quantity = _nonneg(data["quantity"], "quantity")
        if has_u:
            ln.unit_cost = _nonneg(data["unit_cost"], "unit_cost")
    if has_t and not has_u:
        total = r2(_nonneg(data["line_cost"], "line_cost"))
        ln.line_cost = total
        ln.unit_cost = round(float(total) / ln.quantity, 6) if ln.quantity and ln.quantity > 0 else 0.0
    elif creating or has_q or has_u:
        ln.line_cost = calc_line_cost(ln.quantity, ln.unit_cost)


def _line_fields(ln: m.EstimateLine, data: dict) -> None:
    if data.get("cost_type") is not None:
        ln.cost_type = _cost_type(data["cost_type"])
    if "description" in data and data["description"] is not None:
        d = str(data["description"]).strip()
        if not d:
            raise ValidationError("description is required")
        ln.description = d[:300]
    if data.get("unit") is not None:
        ln.unit = (str(data["unit"]).strip().upper()[:12] or "EA")
    if "vendor_name" in data:
        ln.vendor_name = _txt(data["vendor_name"], 200)
    if "notes" in data:
        ln.notes = (str(data["notes"]).strip() or None) if data["notes"] is not None else None
    if data.get("sort_order") is not None:
        ln.sort_order = int(data["sort_order"])
    if data.get("is_allowance") is not None:
        ln.is_allowance = bool(data["is_allowance"])
    if ln.cost_type == "allowance":
        ln.is_allowance = True


def add_line(session: Session, company_id: int, estimate_id: int, data: dict, actor: str = "unknown",
             channel: str = "api", _audit: bool = True) -> m.EstimateLine:
    e = get_estimate(session, company_id, estimate_id)
    if not str(data.get("description") or "").strip():
        raise ValidationError("description is required (e.g. '3000 psi slab on grade')")
    div = _division(data.get("csi_division"))
    ln = m.EstimateLine(estimate_id=e.id, csi_division=div, cost_type="material", description="", unit="EA",
                        is_allowance=False, sort_order=0)
    ln.subcode_id = _check_subcode(session, company_id, data.get("subcode_id"), div)
    _line_fields(ln, data)
    _apply_line(ln, data, creating=True)
    session.add(ln)
    e.updated_at = datetime.now().astimezone()
    session.flush()
    if _audit:
        audit(session, company_id, "estimate_line.create", "estimate_line", ln.id, actor, channel,
              {"estimate_id": e.id, "csi_division": div, "description": ln.description, "line_cost": str(ln.line_cost)})
    return ln


def update_line(session: Session, company_id: int, line_id: int, changes: dict, actor: str = "unknown",
                channel: str = "api") -> m.EstimateLine:
    ln, e = get_line(session, company_id, line_id)
    if changes.get("csi_division") not in (None, ""):
        ln.csi_division = _division(changes["csi_division"])
        if "subcode_id" not in changes and ln.subcode_id:
            sc = session.get(m.CostSubcode, ln.subcode_id)
            if sc is None or sc.csi_division != ln.csi_division:
                ln.subcode_id = None
    if "subcode_id" in changes:
        ln.subcode_id = _check_subcode(session, company_id, changes["subcode_id"], ln.csi_division)
    if changes.get("cost_type") is not None and _cost_type(changes["cost_type"]) != "allowance" \
            and ln.cost_type == "allowance" and changes.get("is_allowance") is None:
        ln.is_allowance = False
    _line_fields(ln, changes)
    _apply_line(ln, changes, creating=False)
    e.updated_at = datetime.now().astimezone()
    session.flush()
    audit(session, company_id, "estimate_line.update", "estimate_line", ln.id, actor, channel,
          {**changes, "line_cost_now": str(ln.line_cost)})
    return ln


def delete_line(session: Session, company_id: int, line_id: int, actor: str = "unknown", channel: str = "api") -> dict:
    ln, e = get_line(session, company_id, line_id)
    info = {"id": ln.id, "estimate_id": e.id, "description": ln.description, "line_cost": str(ln.line_cost)}
    session.delete(ln)
    e.updated_at = datetime.now().astimezone()
    session.flush()
    audit(session, company_id, "estimate_line.delete", "estimate_line", info["id"], actor, channel, info)
    return {"deleted": True, "id": info["id"]}


# ----------------------------------------------------------------------------- seed from a job's budget / takeoff
def import_job_lines(session: Session, company_id: int, estimate_id: int, job_id: int, actor: str = "unknown",
                     channel: str = "api") -> dict:
    """Copy a job's budget lines (lump sums) and Phase 16 budget / takeoff entries (qty x unit cost) into the estimate."""
    e = get_estimate(session, company_id, estimate_id)
    job = get_job(session, company_id, job_id)
    n = 0
    start = len(_lines(session, e.id))
    for bl in session.scalars(select(m.JobBudgetLine).where(m.JobBudgetLine.company_id == company_id,
                                                            m.JobBudgetLine.job_id == job.id)
                              .order_by(m.JobBudgetLine.csi_code, m.JobBudgetLine.id)):
        if bl.csi_code not in ALL_CSI_TITLES:
            continue
        amt = r2(bl.budget_amount or 0)
        desc = (bl.description or "").strip() or f"{div_title(bl.csi_code)} (budget)"
        ln = add_line(session, company_id, e.id, {"csi_division": bl.csi_code, "description": desc, "quantity": 1,
                                                  "unit": "LS", "line_cost": 0, "sort_order": start + n,
                                                  "notes": f"Imported from job {job.job_number} budget"},
                      actor, channel, _audit=False)
        ln.line_cost, ln.unit_cost = amt, float(amt)     # exact budget amount (change-order deducts may be negative)
        n += 1
    for ce in session.scalars(select(m.CostCodeEntry).where(m.CostCodeEntry.company_id == company_id,
                                                            m.CostCodeEntry.job_id == job.id,
                                                            m.CostCodeEntry.entry_kind == "budget")
                              .order_by(m.CostCodeEntry.division_code, m.CostCodeEntry.id)):
        ln = add_line(session, company_id, e.id, {
            "csi_division": ce.division_code, "subcode_id": ce.sub_code_id, "cost_type": ce.cost_type,
            "description": ce.description, "quantity": float(ce.quantity or 0), "unit": ce.unit,
            "unit_cost": float(ce.unit_cost or 0), "vendor_name": ce.vendor_name, "sort_order": start + n,
            "notes": ce.notes or f"Imported from job {job.job_number} takeoff"}, actor, channel, _audit=False)
        ln.line_cost = r2(ce.total_cost or 0)          # keep the job's exact takeoff total (lump sums included)
        n += 1
    session.flush()
    audit(session, company_id, "estimate.import_job", "estimate", e.id, actor, channel,
          {"job_id": job.id, "job_number": job.job_number, "imported": n})
    return {"imported": n, "job_id": job.id, "job_number": job.job_number}


# ----------------------------------------------------------------------------- convert to a live job budget
def _unique_job_number(session: Session, company_id: int, base: str) -> str:
    base = base[:36] or "JOB"
    cand, i = base, 2
    while session.scalar(select(m.Job.id).where(m.Job.company_id == company_id, m.Job.job_number == cand)):
        cand, i = f"{base}-{i}", i + 1
    return cand


def convert_to_job(session: Session, company_id: int, estimate_id: int, data: Optional[dict] = None,
                   actor: str = "unknown", channel: str = "api") -> dict:
    from . import operations as ops
    data = data or {}
    e = get_estimate(session, company_id, estimate_id)
    if e.status == "converted":
        raise ConflictError(f"Estimate {e.estimate_number} was already converted to job {e.converted_job_id}")
    require_type(e)
    if e.status == "declined":
        raise ValidationError("A declined estimate can't be converted - set it back to draft or approved first")
    lines = _lines(session, e.id)
    if not lines:
        raise ValidationError("Add at least one takeoff line before converting to a job budget")
    p = estimate_pricing(e, lines)
    pre_tax = Decimal(str(p["pre_tax_total"]))
    created = False
    if e.job_id:
        job = get_job(session, company_id, e.job_id)
        changes: dict = {"pre_tax_contract_amount": pre_tax, "project_type": e.contract_type}
        if e.client_name and not job.client_name:
            changes["client_name"] = e.client_name
        if data.get("job_status"):
            changes["status"] = data["job_status"]
        job = ops.update_job(session, company_id, job.id, changes, actor, channel)
        # re-converting the same estimate number replaces its earlier budget lines instead of doubling them
        for old in session.scalars(select(m.CostCodeEntry).where(m.CostCodeEntry.company_id == company_id,
                                                                 m.CostCodeEntry.job_id == job.id,
                                                                 m.CostCodeEntry.entry_kind == "budget",
                                                                 m.CostCodeEntry.invoice_number == e.estimate_number)):
            session.delete(old)
    else:
        base = str(data.get("job_number") or "").strip() or re.sub(r"^EST-", "JOB-", e.estimate_number or "JOB")
        job = ops.create_job(session, company_id, {
            "job_number": _unique_job_number(session, company_id, base), "name": e.title,
            "client_name": e.client_name or "", "city_state": (e.project_address or "")[:120],
            "project_type": e.contract_type, "pre_tax_contract_amount": pre_tax,
            "status": data.get("job_status") or "active"}, actor, channel)
        created = True
    n = 0
    for ln in lines:
        sc_id = None
        if ln.subcode_id:
            sc = session.get(m.CostSubcode, ln.subcode_id)
            if sc is not None and sc.company_id == company_id and sc.csi_division == ln.csi_division \
                    and sc.job_id in (None, job.id):
                sc_id = sc.id
        desc = ("[Allowance] " if ln.is_allowance else "") + ln.description
        session.add(m.CostCodeEntry(
            company_id=company_id, job_id=job.id, division_code=ln.csi_division, sub_code_id=sc_id,
            entry_kind="budget", cost_type=ln.cost_type if ln.cost_type in m.COST_TYPES else "other",
            description=desc[:300], quantity=float(ln.quantity or 0), unit=ln.unit or "EA",
            unit_cost=float(ln.unit_cost or 0), total_cost=r2(ln.line_cost or 0), vendor_name=ln.vendor_name,
            invoice_number=e.estimate_number, entry_date=date.today(),
            notes=f"From estimate {e.estimate_number}" + (f" - {ln.notes}" if ln.notes else ""),
            created_by=(actor or "unknown")[:120]))
        n += 1
    if p["contingency_amount"] > 0:
        session.add(m.CostCodeEntry(
            company_id=company_id, job_id=job.id, division_code="01", entry_kind="budget", cost_type="other",
            description=f"Estimate contingency ({p['contingency_pct']:g}%)", quantity=1.0, unit="LS",
            unit_cost=p["contingency_amount"], total_cost=r2(p["contingency_amount"]),
            invoice_number=e.estimate_number, entry_date=date.today(),
            notes=f"From estimate {e.estimate_number}", created_by=(actor or "unknown")[:120]))
        n += 1
    e.status = "converted"
    e.converted_job_id = job.id
    e.job_id = job.id
    if not e.approved_at:
        e.approved_at, e.approved_by = datetime.now().astimezone(), (actor or "unknown")[:120]
    e.updated_at = datetime.now().astimezone()
    session.flush()
    audit(session, company_id, "estimate.convert", "estimate", e.id, actor, channel,
          {"job_id": job.id, "job_number": job.job_number, "created_job": created, "budget_lines": n,
           "pre_tax_total": p["pre_tax_total"], "grand_total": p["grand_total"]})
    return {"estimate": estimate_json(session, e), "job": ops.serialize_job(job), "job_id": job.id,
            "job_number": job.job_number, "created_job": created, "budget_lines_created": n}


# ----------------------------------------------------------------------------- branded PDF proposal
def _today_local() -> date:
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("America/Chicago")).date()
    except Exception:  # noqa: BLE001
        return date.today()


def _fmt_date(s: Optional[str]) -> str:
    if not s:
        return "-"
    try:
        return date.fromisoformat(str(s)[:10]).strftime("%B %d, %Y").replace(" 0", " ")
    except ValueError:
        return str(s)


def _usd(v: Any) -> str:
    d = r2(v or 0)
    return ("-$" if d < 0 else "$") + f"{abs(d):,.2f}"


def _qty(v: Any) -> str:
    f = float(v or 0)
    return f"{f:,.4f}".rstrip("0").rstrip(".")


def proposal_pdf(session: Session, company_id: int, estimate_id: int) -> tuple[bytes, str]:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_RIGHT
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    require_type(get_estimate(session, company_id, estimate_id))   # v8.55.0: no proposal until a contract type is chosen

    e = get_estimate(session, company_id, estimate_id)
    lines = _lines(session, e.id)
    p = estimate_pricing(e, lines)
    company = session.get(m.Company, company_id)
    co_name = "Calhoun & Co"
    navy, ivory, taupe = colors.HexColor(NAVY), colors.HexColor(IVORY), colors.HexColor(TAUPE)
    ink = colors.HexColor("#1F2430")
    ss = getSampleStyleSheet()
    base = ParagraphStyle("b", parent=ss["Normal"], fontName="Helvetica", fontSize=9.5, leading=13, textColor=ink)
    small = ParagraphStyle("s", parent=base, fontSize=8, leading=10.5, textColor=colors.HexColor("#555B66"))
    h2 = ParagraphStyle("h2", parent=base, fontName="Times-Bold", fontSize=13, leading=16, textColor=navy,
                        spaceBefore=10, spaceAfter=4)
    right = ParagraphStyle("r", parent=base, alignment=TA_RIGHT)
    cell = ParagraphStyle("c", parent=base, fontSize=8.8, leading=11.5)
    cellb = ParagraphStyle("cb", parent=cell, fontName="Helvetica-Bold", textColor=navy)
    cellr = ParagraphStyle("cr", parent=cell, alignment=TA_RIGHT)
    cellrb = ParagraphStyle("crb", parent=cellr, fontName="Helvetica-Bold", textColor=navy)

    def P(text: Any, st=base) -> Paragraph:
        return Paragraph(_xml(str(text or "")).replace("\n", "<br/>"), st)

    W = 7.3 * inch
    story: list = []
    # header plaque
    plaque = Table([[Paragraph("<font name='Times-Bold' size='24' color='%s'>CALHOUN &amp; CO</font>" % IVORY,
                               ParagraphStyle("t", alignment=TA_CENTER, leading=28)),],
                    [Paragraph("<font name='Helvetica' size='9' color='%s'>CONSTRUCTION PROPOSAL &nbsp;&#183;&nbsp; "
                               "MISSISSIPPI GULF COAST</font>" % IVORY, ParagraphStyle("t2", alignment=TA_CENTER,
                                                                                         leading=12))],
                    [Paragraph("<font name='Helvetica' size='8.5' color='%s'>%s</font>" % (IVORY, _xml(LETTERHEAD_CONTACT)),
                               ParagraphStyle("t3", alignment=TA_CENTER, leading=11))]],
                   colWidths=[W])
    plaque.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), navy), ("TOPPADDING", (0, 0), (-1, 0), 16),
                                ("BOTTOMPADDING", (0, -1), (-1, -1), 14), ("LINEBELOW", (0, -1), (-1, -1), 3, taupe),
                                ("BOX", (0, 0), (-1, -1), 0.8, navy)]))
    story += [plaque, Spacer(1, 10)]
    # proposal meta + client
    badge = "COMMERCIAL" if e.contract_type == "commercial" else "RESIDENTIAL"
    meta_l = [P(e.title, ParagraphStyle("tt", parent=base, fontName="Times-Bold", fontSize=15, leading=19,
                                        textColor=navy)),
              Paragraph(f"<font name='Helvetica-Bold' size='8' color='{IVORY}' backColor='{TAUPE}'>&nbsp;{badge}"
                        f"&nbsp;</font>", base), Spacer(1, 4),
              Paragraph("<b>Prepared for:</b> " + _xml(e.client_name or "-"), base)]
    if e.client_email or e.client_phone:
        meta_l.append(P(" / ".join(x for x in (e.client_email, e.client_phone) if x), small))
    meta_l.append(Paragraph("<b>Project address:</b> " + _xml(e.project_address or "-"), base))
    meta_r = [Paragraph(f"<b>Proposal #</b> {_xml(e.estimate_number or '')}", right),
              Paragraph(f"<b>Date:</b> {_fmt_date(_today_local().isoformat())}", right),
              Paragraph(f"<b>Valid until:</b> {_fmt_date(e.valid_until)}", right)]
    meta = Table([[meta_l, meta_r]], colWidths=[W * 0.62, W * 0.38])
    meta.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("BACKGROUND", (0, 0), (-1, -1), ivory),
                              ("BOX", (0, 0), (-1, -1), 0.6, taupe), ("LEFTPADDING", (0, 0), (-1, -1), 10),
                              ("RIGHTPADDING", (0, 0), (-1, -1), 10), ("TOPPADDING", (0, 0), (-1, -1), 8),
                              ("BOTTOMPADDING", (0, 0), (-1, -1), 8)]))
    story += [meta]
    # scope
    story += [P("Scope of Work", h2), P(e.scope_summary or "Per the CSI division breakdown below.")]
    # division breakdown
    story.append(P("CSI Division Cost Breakdown", h2))
    rows = [[P("Division / Item", cellb), P("Type", cellb), P("Qty / Unit", cellb), P("Amount", cellrb)]]
    style = [("BACKGROUND", (0, 0), (-1, 0), ivory), ("LINEBELOW", (0, 0), (-1, 0), 1.2, navy),
             ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("TOPPADDING", (0, 0), (-1, -1), 3),
             ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]
    groups: dict[str, list[m.EstimateLine]] = defaultdict(list)
    for ln in lines:
        groups[ln.csi_division].append(ln)
    for code in sorted(groups):
        tot = sum((r2(x.line_cost or 0) for x in groups[code]), ZERO)
        rows.append([P(f"Division {code} - {div_title(code)}", cellb), "", "", P(_usd(tot), cellrb)])
        style += [("BACKGROUND", (0, len(rows) - 1), (-1, len(rows) - 1), colors.HexColor("#ECE6DA")),
                  ("SPAN", (0, len(rows) - 1), (2, len(rows) - 1))]
        for x in groups[code]:
            d = _xml(x.description)
            if x.is_allowance:
                d += f" &nbsp;<font name='Helvetica-Bold' size='7' color='{IVORY}' backColor='{TAUPE}'>&nbsp;ALLOWANCE&nbsp;</font>"
            rows.append([Paragraph("&nbsp;&nbsp;&nbsp;" + d, cell), P(CT_LABEL.get(x.cost_type, x.cost_type), cell),
                         P(f"{_qty(x.quantity)} {x.unit}", cell), P(_usd(x.line_cost), cellr)])
            style.append(("LINEBELOW", (0, len(rows) - 1), (-1, len(rows) - 1), 0.25, colors.HexColor("#D9D2C3")))
    if not groups:
        rows.append([P("No line items yet.", cell), "", "", ""])
    rows.append([P("Total Direct Cost", cellb), "", "", P(_usd(p["direct_cost"]), cellrb)])
    style += [("LINEABOVE", (0, len(rows) - 1), (-1, len(rows) - 1), 1.2, navy), ("SPAN", (0, len(rows) - 1), (2, len(rows) - 1))]
    bt = Table(rows, colWidths=[W * 0.55, W * 0.14, W * 0.13, W * 0.18], repeatRows=1)
    bt.setStyle(TableStyle(style))
    story.append(bt)
    if p["allowances_total"] > 0:
        story.append(P(f"Allowances included above: {_usd(p['allowances_total'])}. Allowance items are budget "
                       f"amounts; final cost is adjusted up or down to actual selections.", small))
    # pricing summary
    prs = [["Direct Cost", _usd(p["direct_cost"])],
           [f"Overhead ({p['overhead_pct']:g}%)", _usd(p["overhead_amount"])],
           [f"Profit ({p['profit_pct']:g}%)", _usd(p["profit_amount"])]]
    if p["contingency_amount"] > 0 or p["contingency_pct"] > 0:
        prs.append([f"Contingency ({p['contingency_pct']:g}%)", _usd(p["contingency_amount"])])
    prs.append(["Pre-Tax Total", _usd(p["pre_tax_total"])])
    if p["ms_tax_applies"]:
        prs.append(["Mississippi Contractor's Tax (3.62694%)", _usd(p["ms_contractor_tax"])])
    else:
        prs.append(["Mississippi Contractor's Tax (not applicable)", _usd(0)])
    prs.append(["GRAND TOTAL", _usd(p["grand_total"])])
    pt_rows = [[P(a, cellb if a in ("Pre-Tax Total",) else cell), P(b, cellrb if a == "Pre-Tax Total" else cellr)]
               for a, b in prs[:-1]]
    pt_rows.append([Paragraph(f"<font name='Helvetica-Bold' size='11' color='{IVORY}'>GRAND TOTAL</font>", base),
                    Paragraph(f"<font name='Helvetica-Bold' size='12' color='{IVORY}'>{_usd(p['grand_total'])}</font>",
                              right)])
    pt = Table(pt_rows, colWidths=[W * 0.40, W * 0.22], hAlign="RIGHT")
    pt.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.6, taupe), ("BACKGROUND", (0, 0), (-1, -2), ivory),
                            ("BACKGROUND", (0, -1), (-1, -1), navy), ("LINEABOVE", (0, -1), (-1, -1), 2, taupe),
                            ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                            ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
    story.append(KeepTogether([P("Pricing Summary", h2), pt, Spacer(1, 3), P(p["ms_tax_note"], small)]))
    # exclusions & terms
    story += [P("Exclusions", h2), P(e.exclusions or "None stated."),
              P("Payment Terms", h2), P(e.payment_terms or "Per the agreed contract terms.")]
    if e.notes:
        story += [P("Notes", h2), P(e.notes)]
    # acceptance
    accept = [P("Client Acceptance", h2),
              P(f"The above prices, specifications and conditions are satisfactory and are hereby accepted. "
                f"{co_name} is authorized to do the work as specified. Payment will be made as outlined above. "
                f"This proposal may be withdrawn if not accepted by {_fmt_date(e.valid_until)}."
                if e.valid_until else
                f"The above prices, specifications and conditions are satisfactory and are hereby accepted. "
                f"{co_name} is authorized to do the work as specified. Payment will be made as outlined above."),
              Spacer(1, 18)]
    sig = Table([[P(co_name, cellb), "", P("Client: " + (e.client_name or ""), cellb)],
                 [P("Signature: ____________________________", cell), "", P("Signature: ____________________________", cell)],
                 [P("Name / Title: _________________________", cell), "", P("Name / Title: _________________________", cell)],
                 [P("Date: ________________", cell), "", P("Date: ________________", cell)]],
                colWidths=[W * 0.47, W * 0.06, W * 0.47])
    sig.setStyle(TableStyle([("TOPPADDING", (0, 0), (-1, -1), 9), ("LINEABOVE", (0, 0), (0, 0), 1.5, navy),
                             ("LINEABOVE", (2, 0), (2, 0), 1.5, navy)]))
    accept.append(sig)
    story.append(KeepTogether(accept))

    def _frame(canvas, doc):
        canvas.saveState()
        canvas.setStrokeColor(taupe)
        canvas.setLineWidth(0.6)
        canvas.line(0.6 * inch, 0.55 * inch, 7.9 * inch, 0.55 * inch)
        canvas.setFont("Helvetica", 7.5)
        canvas.setFillColor(colors.HexColor("#555B66"))
        canvas.drawString(0.6 * inch, 0.4 * inch, f"{co_name}  |  Proposal {e.estimate_number}  |  {e.title[:70]}")
        canvas.drawRightString(7.9 * inch, 0.4 * inch, f"Page {doc.page}")
        canvas.restoreState()

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=letter, leftMargin=0.6 * inch, rightMargin=0.6 * inch,
                            topMargin=0.5 * inch, bottomMargin=0.75 * inch,
                            title=f"{co_name} Proposal {e.estimate_number}", author=co_name,
                            subject=e.title, creator=(company.name if company else co_name))
    doc.build(story, onFirstPage=_frame, onLaterPages=_frame)
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", f"Calhoun-Co-Proposal-{e.estimate_number}").strip("-")
    return buf.getvalue(), f"{safe}.pdf"
