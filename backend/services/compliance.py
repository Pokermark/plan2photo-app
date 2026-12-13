"""Phase 18 (v8.3.0): Sub compliance holds & lien waivers.

- Compliance docs per subcontractor (GL / WC / Auto COI, W-9, Mississippi contractor license, other) with
  valid / expiring_soon / expired status math against today.
- Subcontractor evaluation (hold / expiring_soon / compliant) with plain-English hold reasons.
- Automatic payment hold on sub draws: an EXPIRED doc always blocks approve / pay; with enforce_payment_holds on,
  missing required docs and a missing received / verified lien waiver block too. Owner-only override (audited).
- Lien waivers (conditional / unconditional, progress / final) + printable Mississippi waiver PDF (ReportLab).
Subcontractors are matched by name, case-insensitively, across subcontracts, sub commitments, draws, docs and waivers.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models as m
from .operations import NotFoundError, ValidationError, audit

DOC_LABELS = {"coi_gl": "General Liability COI", "coi_wc": "Workers' Comp COI", "coi_auto": "Auto Liability COI",
              "w9": "W-9", "ms_license": "Mississippi Contractor License", "other": "Other Document"}
WAIVER_LABELS = {"conditional_progress": "Conditional Waiver and Release on Progress Payment",
                 "unconditional_progress": "Unconditional Waiver and Release on Progress Payment",
                 "conditional_final": "Conditional Waiver and Release on Final Payment",
                 "unconditional_final": "Unconditional Waiver and Release on Final Payment"}
SETTING_FIELDS = ("enforce_payment_holds", "require_coi_gl", "require_coi_wc", "require_w9", "require_ms_license",
                  "require_lien_waiver", "expiring_warning_days")
DOC_FIELDS = ("subcontractor_name", "subcontractor_id", "doc_type", "policy_number", "carrier_name", "coverage_amount",
              "effective_date", "expiration_date", "verified", "notes", "file_name")
WAIVER_FIELDS = ("job_id", "subcontract_id", "draw_id", "subcontractor_name", "waiver_type", "through_date", "amount",
                 "status", "signed_by", "signed_date", "check_or_ref", "notes")
PAY_STATUSES = ("approved", "paid")


class ComplianceHold(Exception):
    """Raised when a draw may not be approved / paid. .detail is the structured JSON body for the 409."""

    def __init__(self, detail: dict):
        super().__init__(detail.get("message", "Compliance hold"))
        self.detail = detail


def norm(name: Optional[str]) -> str:
    return " ".join((name or "").lower().split())


def _iso(dt) -> Optional[str]:
    return dt.isoformat() if dt else None


def _date(v: Any, field: str, required: bool = False) -> Optional[str]:
    if v in (None, ""):
        if required:
            raise ValidationError(f"{field} is required (YYYY-MM-DD)")
        return None
    if isinstance(v, date):
        return v.isoformat()
    try:
        return date.fromisoformat(str(v)[:10]).isoformat()
    except ValueError:
        raise ValidationError(f"{field} must be a date (YYYY-MM-DD)")


def today() -> date:
    return date.today()


# ----------------------------------------------------------------------------- settings
def get_settings(session: Session, company_id: int) -> m.ComplianceSettings:
    s = session.scalar(select(m.ComplianceSettings).where(m.ComplianceSettings.company_id == company_id))
    if s is None:
        s = m.ComplianceSettings(company_id=company_id, enforce_payment_holds=False, require_coi_gl=True,
                                 require_coi_wc=True, require_w9=True, require_ms_license=False,
                                 require_lien_waiver=True, expiring_warning_days=30)
        session.add(s)
        session.flush()
    return s


def settings_json(s: m.ComplianceSettings) -> dict:
    out = {f: getattr(s, f) for f in SETTING_FIELDS}
    out.update(company_id=s.company_id, updated_at=_iso(s.updated_at))
    return out


def update_settings(session: Session, company_id: int, data: dict, actor: str = "Office", channel: str = "api") -> m.ComplianceSettings:
    s = get_settings(session, company_id)
    changed = {}
    for k, v in data.items():
        if k not in SETTING_FIELDS or v is None:
            continue
        if k == "expiring_warning_days":
            v = int(v)
            if v < 0 or v > 365:
                raise ValidationError("expiring_warning_days must be between 0 and 365")
        else:
            v = bool(v)
        if getattr(s, k) != v:
            changed[k] = {"from": getattr(s, k), "to": v}
            setattr(s, k, v)
    session.flush()
    if changed:
        audit(session, company_id, "compliance.settings", "compliance_settings", s.id, actor, channel, changed)
    return s


def required_types(s: m.ComplianceSettings) -> list[str]:
    return [t for t, on in (("coi_gl", s.require_coi_gl), ("coi_wc", s.require_coi_wc), ("w9", s.require_w9),
                            ("ms_license", s.require_ms_license)) if on]


# ----------------------------------------------------------------------------- docs
def doc_status(expiration_date: Optional[str], warning_days: int = 30, ref: Optional[date] = None) -> str:
    if not expiration_date:
        return "valid"
    ref = ref or today()
    exp = date.fromisoformat(expiration_date)
    if exp < ref:
        return "expired"
    if exp <= ref + timedelta(days=warning_days):
        return "expiring_soon"
    return "valid"


def serialize_doc(d: m.SubComplianceDoc, warning_days: int = 30) -> dict:
    st = doc_status(d.expiration_date, warning_days)
    days = (date.fromisoformat(d.expiration_date) - today()).days if d.expiration_date else None
    return {"id": d.id, "company_id": d.company_id, "subcontractor_name": d.subcontractor_name,
            "subcontractor_id": d.subcontractor_id, "doc_type": d.doc_type, "doc_label": DOC_LABELS[d.doc_type],
            "policy_number": d.policy_number, "carrier_name": d.carrier_name, "coverage_amount": d.coverage_amount,
            "effective_date": d.effective_date, "expiration_date": d.expiration_date, "verified": bool(d.verified),
            "notes": d.notes, "file_name": d.file_name, "status": st, "days_to_expiration": days,
            "created_by": d.created_by, "created_at": _iso(d.created_at), "updated_at": _iso(d.updated_at)}


def _clean_doc(session: Session, company_id: int, data: dict, partial: bool) -> dict:
    out = {k: v for k, v in data.items() if k in DOC_FIELDS}
    if "subcontractor_name" in out or not partial:
        name = " ".join(str(out.get("subcontractor_name") or "").split())
        if not name:
            raise ValidationError("subcontractor_name is required")
        out["subcontractor_name"] = name[:200]
    if "doc_type" in out or not partial:
        if out.get("doc_type") not in m.COMPLIANCE_DOC_TYPES:
            raise ValidationError(f"doc_type must be one of {', '.join(m.COMPLIANCE_DOC_TYPES)}")
    for f in ("effective_date", "expiration_date"):
        if f in out:
            out[f] = _date(out[f], f)
    if out.get("effective_date") and out.get("expiration_date") and out["expiration_date"] < out["effective_date"]:
        raise ValidationError("expiration_date can't be before effective_date")
    if out.get("coverage_amount") is not None and float(out["coverage_amount"]) < 0:
        raise ValidationError("coverage_amount can't be negative")
    if out.get("subcontractor_id") is not None:
        u = session.get(m.UserAccount, out["subcontractor_id"])
        if u is None or u.company_id != company_id:
            raise NotFoundError(f"Subcontractor login {out['subcontractor_id']} not found")
    return out


def list_docs(session: Session, company_id: int, subcontractor_name: Optional[str] = None,
              doc_type: Optional[str] = None) -> list[dict]:
    wd = get_settings(session, company_id).expiring_warning_days
    q = select(m.SubComplianceDoc).where(m.SubComplianceDoc.company_id == company_id)
    if doc_type:
        q = q.where(m.SubComplianceDoc.doc_type == doc_type)
    rows = session.scalars(q.order_by(m.SubComplianceDoc.subcontractor_name, m.SubComplianceDoc.doc_type,
                                      m.SubComplianceDoc.id))
    key = norm(subcontractor_name) if subcontractor_name else None
    return [serialize_doc(d, wd) for d in rows if key is None or norm(d.subcontractor_name) == key]


def get_doc(session: Session, company_id: int, doc_id: int) -> m.SubComplianceDoc:
    d = session.get(m.SubComplianceDoc, doc_id)
    if d is None or d.company_id != company_id:
        raise NotFoundError(f"Compliance document {doc_id} not found")
    return d


def create_doc(session: Session, company_id: int, data: dict, actor: str = "Office", channel: str = "api") -> m.SubComplianceDoc:
    clean = _clean_doc(session, company_id, data, partial=False)
    clean.setdefault("verified", True)
    d = m.SubComplianceDoc(company_id=company_id, created_by=actor[:120], **clean)
    session.add(d)
    session.flush()
    audit(session, company_id, "compliance_doc.create", "sub_compliance_doc", d.id, actor, channel,
          {"subcontractor": d.subcontractor_name, "doc_type": d.doc_type, "expiration_date": d.expiration_date})
    return d


def update_doc(session: Session, company_id: int, doc_id: int, data: dict, actor: str = "Office", channel: str = "api") -> m.SubComplianceDoc:
    d = get_doc(session, company_id, doc_id)
    clean = _clean_doc(session, company_id, data, partial=True)
    eff = clean.get("effective_date", d.effective_date)
    exp = clean.get("expiration_date", d.expiration_date)
    if eff and exp and exp < eff:
        raise ValidationError("expiration_date can't be before effective_date")
    for k, v in clean.items():
        if k == "verified" and v is None:
            continue
        setattr(d, k, v)
    session.flush()
    audit(session, company_id, "compliance_doc.update", "sub_compliance_doc", d.id, actor, channel, clean)
    return d


def delete_doc(session: Session, company_id: int, doc_id: int, actor: str = "Office", channel: str = "api") -> dict:
    d = get_doc(session, company_id, doc_id)
    audit(session, company_id, "compliance_doc.delete", "sub_compliance_doc", d.id, actor, channel,
          {"subcontractor": d.subcontractor_name, "doc_type": d.doc_type})
    session.delete(d)
    session.flush()
    return {"deleted": True, "id": doc_id}


# ----------------------------------------------------------------------------- evaluation
def _docs_for(session: Session, company_id: int, name: str) -> list[m.SubComplianceDoc]:
    key = norm(name)
    return [d for d in session.scalars(select(m.SubComplianceDoc).where(m.SubComplianceDoc.company_id == company_id))
            if norm(d.subcontractor_name) == key]


def _best(docs: list[m.SubComplianceDoc]) -> Optional[m.SubComplianceDoc]:
    """The doc that currently counts for a type: no expiration beats any date; otherwise the latest expiration
    (a renewed COI replaces the old one, so an expired certificate that has been renewed doesn't hold payment)."""
    if not docs:
        return None
    return sorted(docs, key=lambda d: (d.expiration_date is None, d.expiration_date or "", d.id))[-1]


def evaluate_sub_compliance(session: Session, company_id: int, subcontractor_name: str,
                            settings: Optional[m.ComplianceSettings] = None) -> dict:
    s = settings or get_settings(session, company_id)
    wd = s.expiring_warning_days
    docs = _docs_for(session, company_id, subcontractor_name)
    req = required_types(s)
    by_type: dict[str, list] = {}
    for d in docs:
        by_type.setdefault(d.doc_type, []).append(d)
    hold, missing, expired, warnings, summary = [], [], [], [], {}
    for t in m.COMPLIANCE_DOC_TYPES:
        best = _best(by_type.get(t, []))
        if best is None:
            summary[t] = {"doc_type": t, "label": DOC_LABELS[t], "status": "missing", "required": t in req,
                          "doc_id": None, "expiration_date": None, "verified": None}
            if t in req:
                msg = f"{DOC_LABELS[t]} missing"
                hold.append(msg)
                missing.append(msg)
            continue
        st = doc_status(best.expiration_date, wd)
        summary[t] = {"doc_type": t, "label": DOC_LABELS[t], "status": st, "required": t in req, "doc_id": best.id,
                      "expiration_date": best.expiration_date, "verified": bool(best.verified)}
        if st == "expired":
            msg = f"{DOC_LABELS[t]} expired {best.expiration_date}"
            hold.append(msg)
            expired.append(msg)
        elif st == "expiring_soon":
            warnings.append(f"{DOC_LABELS[t]} expires {best.expiration_date}")
        if not best.verified:
            warnings.append(f"{DOC_LABELS[t]} not verified yet")
    status = "hold" if hold else ("expiring_soon" if any(v["status"] == "expiring_soon" for v in summary.values())
                                  else "compliant")
    return {"subcontractor_name": subcontractor_name, "status": status, "hold_reasons": hold,
            "missing_reasons": missing, "expired_reasons": expired, "warnings": warnings, "docs": summary,
            "doc_count": len(docs), "documents": [serialize_doc(d, wd) for d in sorted(docs, key=lambda x: (x.doc_type, x.id))]}


def all_sub_names(session: Session, company_id: int) -> list[str]:
    names: dict[str, str] = {}

    def add(n):
        k = norm(n)
        if k and k not in names:
            names[k] = " ".join(n.split())
    for n in session.scalars(select(m.Subcontract.subcontractor_name).where(m.Subcontract.company_id == company_id)):
        add(n)
    for n in session.scalars(select(m.Commitment.vendor_name).where(m.Commitment.company_id == company_id,
                                                                    m.Commitment.kind == "subcontract")):
        add(n)
    for n in session.scalars(select(m.SubComplianceDoc.subcontractor_name).where(m.SubComplianceDoc.company_id == company_id)):
        add(n)
    for n in session.scalars(select(m.LienWaiver.subcontractor_name).where(m.LienWaiver.company_id == company_id)):
        add(n)
    return sorted(names.values(), key=str.lower)


def summary(session: Session, company_id: int) -> dict:
    s = get_settings(session, company_id)
    matrix = [evaluate_sub_compliance(session, company_id, n, s) for n in all_sub_names(session, company_id)]
    pending = session.scalars(select(m.LienWaiver).where(m.LienWaiver.company_id == company_id,
                                                         m.LienWaiver.status == "requested")).all()
    return {"kpis": {"total_subs": len(matrix), "compliant": sum(r["status"] == "compliant" for r in matrix),
                     "expiring_soon": sum(r["status"] == "expiring_soon" for r in matrix),
                     "on_hold": sum(r["status"] == "hold" for r in matrix), "pending_waivers": len(pending)},
            "settings": settings_json(s), "required_doc_types": required_types(s), "matrix": matrix,
            "as_of": today().isoformat()}


# ----------------------------------------------------------------------------- draw payment hold
def _draw(session: Session, company_id: int, draw_id: int) -> m.SubcontractorDraw:
    d = session.get(m.SubcontractorDraw, draw_id)
    if d is None or d.company_id != company_id:
        raise NotFoundError(f"Draw {draw_id} not found")
    return d


def waiver_status_for_draw(session: Session, company_id: int, d: m.SubcontractorDraw) -> str:
    """Best lien waiver status for this draw: one linked to the draw, or an unlinked one for the same sub + job."""
    name = norm(d.subcontract.subcontractor_name if d.subcontract else "")
    rows = session.scalars(select(m.LienWaiver).where(m.LienWaiver.company_id == company_id,
                                                      m.LienWaiver.job_id == d.job_id)).all()
    cands = [w for w in rows if w.draw_id == d.id or (w.draw_id is None and norm(w.subcontractor_name) == name)]
    rank = {"verified": 3, "received": 2, "requested": 1}
    if not cands:
        return "missing"
    return max(cands, key=lambda w: rank[w.status]).status


def check_draw(session: Session, company_id: int, draw_id: int) -> dict:
    d = _draw(session, company_id, draw_id)
    s = get_settings(session, company_id)
    name = d.subcontract.subcontractor_name if d.subcontract else ""
    ev = evaluate_sub_compliance(session, company_id, name, s)
    reasons = list(ev["expired_reasons"])                       # expired always blocks
    if s.enforce_payment_holds:
        reasons += ev["missing_reasons"]
    ws = waiver_status_for_draw(session, company_id, d)
    warnings = list(ev["warnings"])
    if s.require_lien_waiver and ws not in ("received", "verified"):
        msg = (f"Lien waiver for draw #{d.draw_number} not received yet (requested)" if ws == "requested"
               else f"Lien waiver for draw #{d.draw_number} missing")
        if s.enforce_payment_holds:
            reasons.append(msg)
        else:
            warnings.append(msg)
    if not s.enforce_payment_holds:
        warnings += [f"{r} (not enforced)" for r in ev["missing_reasons"]]
    return {"draw_id": d.id, "draw_number": d.draw_number, "job_id": d.job_id, "subcontractor_name": name,
            "allowed": not reasons, "hold_reasons": reasons, "warnings": warnings, "waiver_status": ws,
            "compliance_status": ev["status"], "enforce_payment_holds": s.enforce_payment_holds}


def guard_draw_status(session: Session, company_id: int, draw_id: int, new_status: str, role: str,
                      override_hold: bool = False, override_reason: Optional[str] = None,
                      actor: str = "Office", channel: str = "api") -> Optional[dict]:
    """Call before approving / paying a draw. Raises ComplianceHold (409) or PermissionError (403, non-owner
    override). Returns the check result when an owner override was used (and audited), else None."""
    if new_status not in PAY_STATUSES:
        return None
    d = _draw(session, company_id, draw_id)
    if d.status == new_status:
        return None
    chk = check_draw(session, company_id, draw_id)
    if chk["allowed"]:
        return None
    if override_hold:
        if role != "owner":
            raise PermissionError("Only the Owner can override a compliance payment hold")
        audit(session, company_id, "draw.compliance_override", "subcontractor_draw", d.id, actor, channel,
              {"to": new_status, "hold_reasons": chk["hold_reasons"], "override_reason": (override_reason or "")[:500],
               "subcontractor": chk["subcontractor_name"]})
        return chk
    raise ComplianceHold({"code": "compliance_hold",
                          "message": f"Payment hold on {chk['subcontractor_name']}: " + "; ".join(chk["hold_reasons"]),
                          "draw_id": d.id, "subcontractor_name": chk["subcontractor_name"],
                          "hold_reasons": chk["hold_reasons"], "warnings": chk["warnings"],
                          "waiver_status": chk["waiver_status"], "can_override": role == "owner"})


# ----------------------------------------------------------------------------- lien waivers
def serialize_waiver(w: m.LienWaiver) -> dict:
    return {"id": w.id, "company_id": w.company_id, "job_id": w.job_id,
            "job_number": w.job.job_number if w.job else None, "job_name": w.job.name if w.job else None,
            "subcontract_id": w.subcontract_id, "draw_id": w.draw_id, "subcontractor_name": w.subcontractor_name,
            "waiver_type": w.waiver_type, "waiver_label": WAIVER_LABELS[w.waiver_type],
            "through_date": w.through_date, "amount": round(float(w.amount or 0), 2), "status": w.status,
            "signed_by": w.signed_by, "signed_date": w.signed_date, "check_or_ref": w.check_or_ref, "notes": w.notes,
            "created_by": w.created_by, "created_at": _iso(w.created_at), "updated_at": _iso(w.updated_at)}


def get_waiver(session: Session, company_id: int, waiver_id: int) -> m.LienWaiver:
    w = session.get(m.LienWaiver, waiver_id)
    if w is None or w.company_id != company_id:
        raise NotFoundError(f"Lien waiver {waiver_id} not found")
    return w


def list_waivers(session: Session, company_id: int, job_id: Optional[int] = None, status: Optional[str] = None,
                 subcontractor_name: Optional[str] = None, draw_id: Optional[int] = None) -> list[dict]:
    q = select(m.LienWaiver).where(m.LienWaiver.company_id == company_id)
    if job_id is not None:
        q = q.where(m.LienWaiver.job_id == job_id)
    if status:
        q = q.where(m.LienWaiver.status == status)
    if draw_id is not None:
        q = q.where(m.LienWaiver.draw_id == draw_id)
    key = norm(subcontractor_name) if subcontractor_name else None
    rows = session.scalars(q.order_by(m.LienWaiver.through_date.desc(), m.LienWaiver.id.desc()))
    return [serialize_waiver(w) for w in rows if key is None or norm(w.subcontractor_name) == key]


def _apply_waiver(session: Session, company_id: int, w: m.LienWaiver, data: dict) -> None:
    clean = {k: v for k, v in data.items() if k in WAIVER_FIELDS}
    if clean.get("draw_id") is not None:
        d = _draw(session, company_id, clean["draw_id"])
        clean.setdefault("job_id", d.job_id)
        if clean["job_id"] != d.job_id:
            raise ValidationError("draw_id belongs to a different job")
        clean.setdefault("subcontract_id", d.subcontract_id)
        if not clean.get("subcontractor_name") and d.subcontract:
            clean["subcontractor_name"] = d.subcontract.subcontractor_name
        if clean.get("amount") is None and w.amount in (None, 0):
            clean["amount"] = float(d.net_payable)
        if not clean.get("through_date") and not w.through_date:
            clean["through_date"] = d.invoice_date.isoformat()
    if clean.get("subcontract_id") is not None:
        s = session.get(m.Subcontract, clean["subcontract_id"])
        if s is None or s.company_id != company_id:
            raise NotFoundError(f"Subcontract {clean['subcontract_id']} not found")
        clean.setdefault("job_id", s.job_id)
        if clean["job_id"] != s.job_id:
            raise ValidationError("subcontract_id belongs to a different job")
        if not clean.get("subcontractor_name") and not w.subcontractor_name:
            clean["subcontractor_name"] = s.subcontractor_name
    if "job_id" in clean:
        j = session.get(m.Job, clean["job_id"]) if clean["job_id"] is not None else None
        if j is None or j.company_id != company_id:
            raise NotFoundError(f"Job {clean['job_id']} not found")
    if "subcontractor_name" in clean:
        n = " ".join(str(clean["subcontractor_name"] or "").split())
        if not n:
            raise ValidationError("subcontractor_name is required")
        clean["subcontractor_name"] = n[:200]
    if "waiver_type" in clean and clean["waiver_type"] not in m.WAIVER_TYPES:
        raise ValidationError(f"waiver_type must be one of {', '.join(m.WAIVER_TYPES)}")
    if "status" in clean and clean["status"] not in m.WAIVER_STATUSES:
        raise ValidationError(f"status must be one of {', '.join(m.WAIVER_STATUSES)}")
    if "through_date" in clean:
        clean["through_date"] = _date(clean["through_date"], "through_date", required=True)
    if "signed_date" in clean:
        clean["signed_date"] = _date(clean["signed_date"], "signed_date")
    if "amount" in clean:
        if clean["amount"] is None or float(clean["amount"]) < 0:
            raise ValidationError("amount must be zero or more")
        clean["amount"] = round(float(clean["amount"]), 2)
    for k, v in clean.items():
        setattr(w, k, v)
    if not w.job_id:
        raise ValidationError("job_id is required (or pass a draw_id / subcontract_id)")
    if not w.subcontractor_name:
        raise ValidationError("subcontractor_name is required")
    if not w.through_date:
        raise ValidationError("through_date is required (YYYY-MM-DD)")


def create_waiver(session: Session, company_id: int, data: dict, actor: str = "Office", channel: str = "api") -> m.LienWaiver:
    w = m.LienWaiver(company_id=company_id, waiver_type="conditional_progress", status="requested", amount=0.0,
                     created_by=actor[:120])
    _apply_waiver(session, company_id, w, data)
    session.add(w)
    session.flush()
    audit(session, company_id, "lien_waiver.create", "lien_waiver", w.id, actor, channel,
          {"subcontractor": w.subcontractor_name, "type": w.waiver_type, "amount": w.amount, "draw_id": w.draw_id})
    return w


def update_waiver(session: Session, company_id: int, waiver_id: int, data: dict, actor: str = "Office", channel: str = "api") -> m.LienWaiver:
    w = get_waiver(session, company_id, waiver_id)
    old = w.status
    _apply_waiver(session, company_id, w, data)
    session.flush()
    audit(session, company_id, "lien_waiver.update", "lien_waiver", w.id, actor, channel,
          {**{k: v for k, v in data.items() if k in WAIVER_FIELDS}, "status_from": old})
    return w


def delete_waiver(session: Session, company_id: int, waiver_id: int, actor: str = "Office", channel: str = "api") -> dict:
    w = get_waiver(session, company_id, waiver_id)
    audit(session, company_id, "lien_waiver.delete", "lien_waiver", w.id, actor, channel,
          {"subcontractor": w.subcontractor_name, "type": w.waiver_type, "amount": w.amount})
    session.delete(w)
    session.flush()
    return {"deleted": True, "id": waiver_id}


# ----------------------------------------------------------------------------- printable waiver PDF
def _release_text(w: m.LienWaiver, owner: str, project: str, amount: str, through: str) -> list[str]:
    sub = w.subcontractor_name
    conditional = w.waiver_type.startswith("conditional")
    final = w.waiver_type.endswith("final")
    cond = ("This waiver and release is CONDITIONED UPON and becomes effective only when the undersigned has actually "
            f"received payment of {amount} in good and collected funds" + (" (check / reference: " + w.check_or_ref + ")"
                                                                          if w.check_or_ref else "") +
            ". If payment is not received, this document is void.")
    uncond = (f"The undersigned has been paid and has received payment in full of {amount}" +
              (" (check / reference: " + w.check_or_ref + ")" if w.check_or_ref else "") +
              ". This is an UNCONDITIONAL release, effective on signing whether or not the funds have cleared.")
    scope = (f"all labor, services, equipment and materials furnished through {through}" if not final else
             "all labor, services, equipment and materials furnished for the Project, including all retainage")
    body = [
        cond if conditional else uncond,
        f"Upon the effectiveness stated above, {sub} (the undersigned) waives and releases any and all lien rights, "
        f"stop notice / notice-to-owner claims under Miss. Code Ann. § 85-7-181, construction lien rights under "
        f"Miss. Code Ann. § 85-7-401 et seq., and any claim against any payment or performance bond, that the "
        f"undersigned has on the above Project owned by {owner}, for {scope}"
        + (", and this is a FINAL waiver: no further amounts are owed to the undersigned for this Project." if final
           else ". This release covers progress payment only and does not cover retainage, pending change orders, "
                "or work performed after the through date."),
        "The undersigned warrants that all of its laborers, suppliers, sub-subcontractors and equipment lessors have "
        "been paid in full for work and materials covered by this waiver (or will be paid from the payment above), "
        "and agrees to indemnify and hold harmless Calhoun & Co, the owner and the surety against any lien or claim "
        "by any of them.",
    ]
    return body


def lien_waiver_pdf(session: Session, company_id: int, waiver_id: int) -> tuple[bytes, str]:
    import io

    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    from .estimating import IVORY, LETTERHEAD_CONTACT, NAVY, TAUPE, _fmt_date, _usd, _xml

    w = get_waiver(session, company_id, waiver_id)
    job = w.job
    navy, ivory, taupe = colors.HexColor(NAVY), colors.HexColor(IVORY), colors.HexColor(TAUPE)
    ink = colors.HexColor("#1F2430")
    ss = getSampleStyleSheet()
    base = ParagraphStyle("b", parent=ss["Normal"], fontName="Helvetica", fontSize=9.6, leading=13.4, textColor=ink)
    small = ParagraphStyle("s", parent=base, fontSize=7.8, leading=10, textColor=colors.HexColor("#555B66"))
    h2 = ParagraphStyle("h2", parent=base, fontName="Times-Bold", fontSize=12.5, leading=16, textColor=navy,
                        spaceBefore=8, spaceAfter=4)
    title = ParagraphStyle("t", parent=base, fontName="Times-Bold", fontSize=15, leading=19, textColor=navy,
                           alignment=TA_CENTER)
    W = 7.3 * inch

    def P(t, st=base):
        return Paragraph(_xml(str(t or "")).replace("\n", "<br/>"), st)

    story: list = []
    plaque = Table([[Paragraph(f"<font name='Times-Bold' size='24' color='{IVORY}'>CALHOUN &amp; CO</font>",
                               ParagraphStyle("p1", alignment=TA_CENTER, leading=28))],
                    [Paragraph(f"<font name='Helvetica' size='9' color='{IVORY}'>LIEN WAIVER &amp; RELEASE &nbsp;&#183;&nbsp; "
                               f"MISSISSIPPI GULF COAST</font>", ParagraphStyle("p2", alignment=TA_CENTER, leading=12))],
                    [Paragraph(f"<font name='Helvetica' size='8.5' color='{IVORY}'>{_xml(LETTERHEAD_CONTACT)}</font>",
                               ParagraphStyle("p3", alignment=TA_CENTER, leading=11))]], colWidths=[W])
    plaque.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), navy), ("TOPPADDING", (0, 0), (-1, 0), 16),
                                ("BOTTOMPADDING", (0, -1), (-1, -1), 12), ("LINEBELOW", (0, -1), (-1, -1), 3, taupe)]))
    story += [plaque, Spacer(1, 12), P(WAIVER_LABELS[w.waiver_type].upper(), title), Spacer(1, 8)]
    project = job.name if job else "-"
    address = (job.city_state if job and job.city_state else "-")
    owner = (job.client_name if job and job.client_name else "the Owner")
    amount, through = _usd(w.amount), _fmt_date(w.through_date)
    rows = [["Project", f"{job.job_number} - {project}" if job else "-"], ["Project address", address],
            ["Owner", owner], ["General contractor", "Calhoun & Co"], ["Subcontractor / claimant", w.subcontractor_name],
            ["Through date", through], ["Payment amount", amount]]
    if w.check_or_ref:
        rows.append(["Check / reference", w.check_or_ref])
    meta = Table([[P(a, ParagraphStyle("lb", parent=base, fontName="Helvetica-Bold", textColor=navy)), P(b)] for a, b in rows],
                 colWidths=[W * 0.32, W * 0.68])
    meta.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), ivory), ("BOX", (0, 0), (-1, -1), 0.6, taupe),
                              ("LINEBELOW", (0, 0), (-1, -2), 0.3, taupe), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                              ("LEFTPADDING", (0, 0), (-1, -1), 8), ("TOPPADDING", (0, 0), (-1, -1), 4),
                              ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
    story += [meta, P("Waiver and Release", h2)]
    for para in _release_text(w, owner, f"{project}", amount, through):
        story += [P(para), Spacer(1, 5)]
    story.append(P("Signature", h2))
    sig = Table([[P("Subcontractor: " + w.subcontractor_name), P("Date: " + (_fmt_date(w.signed_date) if w.signed_date else "______________"))],
                 [P("By (signature): ______________________________"), P("Printed name / title: " + (w.signed_by or "______________________"))]],
                colWidths=[W * 0.55, W * 0.45])
    sig.setStyle(TableStyle([("TOPPADDING", (0, 0), (-1, -1), 10), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    story += [sig, P("Notary Acknowledgment", h2),
              P("STATE OF MISSISSIPPI\nCOUNTY OF ______________________"),
              Spacer(1, 4),
              P("Personally appeared before me, the undersigned authority in and for the said county and state, on this "
                "____ day of ______________, 20____, within my jurisdiction, the within named "
                "______________________________, who acknowledged that he/she is the ____________________ of "
                f"{w.subcontractor_name}, and that for and on behalf of said entity, and as its act and deed, he/she "
                "executed the above and foregoing instrument, after first having been duly authorized to do so."),
              Spacer(1, 14),
              P("______________________________ NOTARY PUBLIC          My commission expires: ______________"),
              Spacer(1, 4), P("(SEAL)", small), Spacer(1, 10),
              P(f"Waiver #{w.id} &#183; status: {w.status}".replace("&#183;", "-") + (f" - draw #{w.draw_id}" if w.draw_id else ""), small),
              P("Mississippi does not prescribe a mandatory statutory lien waiver form; this release follows customary "
                "Mississippi construction practice. Have counsel review before relying on it for a final payment.", small)]
    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=letter, leftMargin=0.6 * inch, rightMargin=0.6 * inch, topMargin=0.5 * inch,
                      bottomMargin=0.5 * inch, title=WAIVER_LABELS[w.waiver_type], author="Calhoun & Co").build(story)
    safe = "".join(c if c.isalnum() else "-" for c in w.subcontractor_name).strip("-")[:40] or "sub"
    return buf.getvalue(), f"Calhoun-Co-Lien-Waiver-{w.id}-{safe}.pdf"
