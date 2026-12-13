"""Phase 21 (v8.6.0): RFIs, submittals & punch lists (commercial closeout).

- RFIs: numbered RFI-001, RFI-002 .. per job. Question to the architect / engineer / consultant, due date (default
  date submitted + 7 days), official response, cost / schedule impact. Any OPEN RFI past its due date (America/Chicago
  local date) is flagged is_overdue and counted in the KPIs. Branded Calhoun & Co RFI Log PDF (every RFI on the job) and
  an Official RFI PDF (one RFI: question, response, impact, signature lines).
- Submittals: numbered SUB-001 .. per job with CSI division, spec section, vendor / sub, revision (bumped on resubmit),
  review dates and status. KPIs (total, pending / submitted, approved incl. approved-as-noted, revise / rejected,
  overdue) plus procurement risk: order-by date = required on site - lead time.
- Punch lists: numbered PL-001 .. per job by room / location and trade, assigned subcontractor (a subcontractor
  login assigned to the job, or a free-text name), priority, issue / sign-off photos (job_photos). Retainage release
  gate: open_count = open + in progress + ready for review; retainage_release_ready only when open_count == 0 (and at
  least one item exists). Branded Calhoun & Co Punch List PDF grouped by room / location with a sign-off column.
  Subcontractors see their own assigned items in the Sub Portal (internal notes hidden) and may only move them to
  in_progress / ready_for_review - never signed_off, never delete.
"""
from __future__ import annotations

import io
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models as m
from .csi import ALL_CSI_TITLES
from .field_ops import LOCAL_TZ, _clean_text, _d, _iso, today_local
from .operations import ConflictError, NotFoundError, ServiceError, ValidationError, audit, get_job


class ForbiddenError(ServiceError):
    status_code = 403


RFI_FIELDS = ("subject", "question", "csi_division", "spec_section", "assigned_to", "submitted_by", "date_submitted",
              "due_date", "status", "official_response", "responded_by", "responded_date", "cost_impact",
              "cost_impact_amount", "schedule_impact", "schedule_impact_days", "notes")
SUBMITTAL_FIELDS = ("title", "csi_division", "spec_section", "vendor_or_sub", "revision", "submitted_date", "due_date",
                    "reviewed_date", "reviewed_by", "status", "reviewer_notes", "lead_time_days", "required_on_site_date", "notes")
PUNCH_FIELDS = ("description", "room_location", "trade", "csi_division", "assigned_sub_id", "assigned_sub_name", "priority",
                "status", "due_date", "photo_id", "signoff_photo_id", "notes")
RFI_LABELS = {"open": "Open", "answered": "Answered", "closed": "Closed", "void": "Void"}
SUBMITTAL_LABELS = {"pending": "Pending", "submitted": "Submitted", "approved": "Approved", "approved_as_noted": "Approved as Noted",
                    "revise_resubmit": "Revise & Resubmit", "rejected": "Rejected"}
PUNCH_LABELS = {"open": "Open", "in_progress": "In Progress", "ready_for_review": "Ready for Review", "signed_off": "Signed Off"}
PRIORITY_LABELS = {"low": "Low", "normal": "Normal", "high": "High", "critical": "Critical"}
PRIORITY_RANK = {"critical": 0, "high": 1, "normal": 2, "low": 3}
RFI_DEFAULT_DAYS = 7
SUBMITTAL_DEFAULT_DAYS = 14
OPEN_PUNCH = ("open", "in_progress", "ready_for_review")
SUB_PUNCH_STATUSES = ("in_progress", "ready_for_review")
SUB_HIDDEN_KEYS = ("notes", "created_by")


def _today(as_of: Optional[str] = None) -> str:
    return (_d(as_of, "as_of") if as_of else today_local()).isoformat()


def _plus(day: str, n: int) -> str:
    return (_d(day) + timedelta(days=int(n))).isoformat()


def csi_division(v: Any) -> Optional[str]:
    """'08', '8', '08 71 00', 'Div 08' -> '08'; must be a MasterFormat division this app knows (ALL_CSI_TITLES)."""
    s = _clean_text(v)
    if s is None:
        return None
    mt = re.match(r"^\s*(?:div(?:ision)?\s*[.#:\-]?\s*)?(\d{1,2})", s, re.I)
    if not mt:
        raise ValidationError("csi_division must be a 2-digit CSI MasterFormat division (e.g. 03, 08, 09)")
    code = mt.group(1).zfill(2)
    if code not in ALL_CSI_TITLES:
        raise ValidationError(f"Division {code} is not a CSI MasterFormat division in this app")
    return code


def _csi_title(code: Optional[str]) -> str:
    return ALL_CSI_TITLES.get(code, "") if code else ""


def next_number(session: Session, model: Any, column: str, job_id: int, prefix: str) -> str:
    """Next per-job number: RFI-001, SUB-001, PL-001 ... (max existing + 1, never reuses a higher number)."""
    col = getattr(model, column)
    hi = 0
    for (num,) in session.execute(select(col).where(model.job_id == job_id)):
        mt = re.match(rf"^{prefix}-(\d+)$", num or "")
        if mt:
            hi = max(hi, int(mt.group(1)))
    return f"{prefix}-{hi + 1:03d}"


def _check_date(data: dict, *keys: str) -> None:
    for k in keys:
        if data.get(k) is not None:
            _d(data[k], k)


def _job_head(job: m.Job) -> dict:
    return {"job_id": job.id, "job_number": job.job_number, "job_name": job.name}


# ============================================================================= RFIs
def get_rfi(session: Session, company_id: int, rfi_id: int) -> m.Rfi:
    r = session.get(m.Rfi, int(rfi_id))
    if r is None or r.company_id != company_id:
        raise NotFoundError(f"RFI {rfi_id} not found")
    return r


def serialize_rfi(r: m.Rfi, today: Optional[str] = None) -> dict:
    today = today or _today()
    overdue = r.status == "open" and bool(r.due_date) and r.due_date < today
    days_open = None
    try:
        end = r.responded_date if r.status != "open" and r.responded_date else today
        days_open = max((_d(end) - _d(r.date_submitted)).days, 0)
    except ValidationError:
        pass
    return {"id": r.id, "job_id": r.job_id, "rfi_number": r.rfi_number, "subject": r.subject,
            "csi_division": r.csi_division, "csi_title": _csi_title(r.csi_division), "spec_section": r.spec_section,
            "question": r.question, "assigned_to": r.assigned_to, "submitted_by": r.submitted_by,
            "date_submitted": r.date_submitted, "due_date": r.due_date, "status": r.status,
            "status_label": RFI_LABELS.get(r.status, r.status), "official_response": r.official_response,
            "responded_by": r.responded_by, "responded_date": r.responded_date, "cost_impact": bool(r.cost_impact),
            "cost_impact_amount": r.cost_impact_amount, "schedule_impact": bool(r.schedule_impact),
            "schedule_impact_days": r.schedule_impact_days, "notes": r.notes, "is_overdue": overdue,
            "days_overdue": (_d(today) - _d(r.due_date)).days if overdue else 0, "days_open": days_open,
            "created_by": r.created_by, "created_at": _iso(r.created_at), "updated_at": _iso(r.updated_at)}


def rfi_summary(rows: list[dict]) -> dict:
    cnt = {s: sum(1 for r in rows if r["status"] == s) for s in m.RFI_STATUSES}
    impact = [r for r in rows if r["cost_impact"] and r["status"] != "void"]
    return {"total": len(rows), **cnt, "overdue": sum(1 for r in rows if r["is_overdue"]),
            "cost_impact_count": len(impact),
            "cost_impact_total": round(sum(float(r["cost_impact_amount"] or 0) for r in impact), 2),
            "schedule_impact_count": sum(1 for r in rows if r["schedule_impact"] and r["status"] != "void"),
            "schedule_impact_days": sum(int(r["schedule_impact_days"] or 0) for r in rows if r["schedule_impact"] and r["status"] != "void")}


def list_rfis(session: Session, company_id: int, job_id: int, status: Optional[str] = None,
              csi: Optional[str] = None, as_of: Optional[str] = None) -> dict:
    job = get_job(session, company_id, job_id)
    today = _today(as_of)
    if status and status not in m.RFI_STATUSES and status != "overdue":
        raise ValidationError(f"status must be one of {', '.join(m.RFI_STATUSES)} or overdue")
    code = csi_division(csi) if csi else None
    rows = [serialize_rfi(r, today) for r in session.scalars(
        select(m.Rfi).where(m.Rfi.company_id == company_id, m.Rfi.job_id == job.id).order_by(m.Rfi.rfi_number, m.Rfi.id))]
    items = [r for r in rows if (not status or (r["is_overdue"] if status == "overdue" else r["status"] == status))
             and (not code or r["csi_division"] == code)]
    return {**_job_head(job), "as_of": today, "summary": rfi_summary(rows), "rfis": items}


def _apply_rfi(r: m.Rfi, data: dict, creating: bool) -> None:
    _check_date(data, "date_submitted", "due_date", "responded_date")
    for k in ("subject", "question"):
        if k in data:
            v = (data[k] or "").strip()
            if not v:
                raise ValidationError(f"{k} is required")
            setattr(r, k, v[:200] if k == "subject" else v)
    if "csi_division" in data:
        r.csi_division = csi_division(data["csi_division"])
    for k in ("spec_section", "assigned_to", "responded_by", "notes"):
        if k in data:
            setattr(r, k, _clean_text(data[k]))
    if data.get("submitted_by") is not None:
        r.submitted_by = _clean_text(data["submitted_by"])
    if data.get("date_submitted"):
        r.date_submitted = data["date_submitted"]
    if "due_date" in data:
        r.due_date = data["due_date"]
    if creating and not r.due_date:
        r.due_date = _plus(r.date_submitted, RFI_DEFAULT_DAYS)
    if r.due_date and r.date_submitted and r.due_date < r.date_submitted:
        raise ValidationError("due_date can't be before date_submitted")
    if "official_response" in data:
        r.official_response = _clean_text(data["official_response"])
        if r.official_response and data.get("status") is None and r.status == "open":
            r.status = "answered"
    if data.get("status") is not None:
        if data["status"] not in m.RFI_STATUSES:
            raise ValidationError(f"status must be one of {', '.join(m.RFI_STATUSES)}")
        r.status = data["status"]
    if r.status == "answered" and not r.official_response:
        raise ValidationError("Enter the official response before marking the RFI answered")
    if "responded_date" in data:
        r.responded_date = data["responded_date"]
    if r.official_response and r.status in ("answered", "closed") and not r.responded_date:
        r.responded_date = today_local().isoformat()
    if r.responded_date and r.date_submitted and r.responded_date < r.date_submitted:
        raise ValidationError("responded_date can't be before date_submitted")
    # cost / schedule impact
    if data.get("cost_impact") is not None:
        r.cost_impact = bool(data["cost_impact"])
    if "cost_impact_amount" in data:
        r.cost_impact_amount = None if data["cost_impact_amount"] is None else round(float(data["cost_impact_amount"]), 2)
        if r.cost_impact_amount and data.get("cost_impact") is None:
            r.cost_impact = True
    if not r.cost_impact:
        r.cost_impact_amount = None
    if data.get("schedule_impact") is not None:
        r.schedule_impact = bool(data["schedule_impact"])
    if "schedule_impact_days" in data:
        r.schedule_impact_days = None if data["schedule_impact_days"] is None else int(data["schedule_impact_days"])
        if r.schedule_impact_days and data.get("schedule_impact") is None:
            r.schedule_impact = True
    if not r.schedule_impact:
        r.schedule_impact_days = None


def create_rfi(session: Session, company_id: int, job_id: int, data: dict, actor: str = "Office", channel: str = "api") -> dict:
    job = get_job(session, company_id, job_id)
    data = {k: v for k, v in data.items() if k in RFI_FIELDS}
    r = m.Rfi(company_id=company_id, job_id=job.id, status="open", cost_impact=False, schedule_impact=False,
              date_submitted=data.get("date_submitted") or today_local().isoformat(),
              submitted_by=_clean_text(data.get("submitted_by")) or (actor or "")[:120] or None, created_by=(actor or "")[:120] or None)
    _apply_rfi(r, data, creating=True)
    r.rfi_number = next_number(session, m.Rfi, "rfi_number", job.id, "RFI")
    session.add(r)
    session.flush()
    audit(session, company_id, "rfi.create", "rfi", r.id, actor, channel, {"job_id": job.id, "rfi_number": r.rfi_number, "subject": r.subject})
    return serialize_rfi(r)


def update_rfi(session: Session, company_id: int, rfi_id: int, changes: dict, actor: str = "Office", channel: str = "api") -> dict:
    r = get_rfi(session, company_id, rfi_id)
    changes = {k: v for k, v in changes.items() if k in RFI_FIELDS}
    _apply_rfi(r, changes, creating=False)
    session.flush()
    audit(session, company_id, "rfi.update", "rfi", r.id, actor, channel, {"fields": sorted(changes), "status": r.status})
    return serialize_rfi(r)


def delete_rfi(session: Session, company_id: int, rfi_id: int, actor: str = "Office", channel: str = "api") -> dict:
    r = get_rfi(session, company_id, rfi_id)
    audit(session, company_id, "rfi.delete", "rfi", r.id, actor, channel, {"job_id": r.job_id, "rfi_number": r.rfi_number})
    session.delete(r)
    session.flush()
    return {"deleted": True, "id": int(rfi_id)}


# ============================================================================= submittals
APPROVED = ("approved", "approved_as_noted")
REVIEWED = ("approved", "approved_as_noted", "revise_resubmit", "rejected")


def get_submittal(session: Session, company_id: int, sub_id: int) -> m.Submittal:
    s = session.get(m.Submittal, int(sub_id))
    if s is None or s.company_id != company_id:
        raise NotFoundError(f"Submittal {sub_id} not found")
    return s


def serialize_submittal(s: m.Submittal, today: Optional[str] = None) -> dict:
    today = today or _today()
    overdue = s.status in ("pending", "submitted") and bool(s.due_date) and s.due_date < today
    order_by = None
    if s.required_on_site_date and s.lead_time_days is not None:
        try:
            order_by = _plus(s.required_on_site_date, -int(s.lead_time_days))
        except ValidationError:
            order_by = None
    risk = bool(order_by) and s.status not in APPROVED and order_by < today
    return {"id": s.id, "job_id": s.job_id, "submittal_number": s.submittal_number, "title": s.title,
            "csi_division": s.csi_division, "csi_title": _csi_title(s.csi_division), "spec_section": s.spec_section,
            "vendor_or_sub": s.vendor_or_sub, "revision": int(s.revision or 0),
            "label": f"{s.submittal_number} Rev {int(s.revision or 0)}", "submitted_date": s.submitted_date,
            "due_date": s.due_date, "reviewed_date": s.reviewed_date, "reviewed_by": s.reviewed_by, "status": s.status,
            "status_label": SUBMITTAL_LABELS.get(s.status, s.status), "reviewer_notes": s.reviewer_notes,
            "lead_time_days": s.lead_time_days, "required_on_site_date": s.required_on_site_date, "order_by_date": order_by,
            "procurement_at_risk": risk, "is_overdue": overdue,
            "days_overdue": (_d(today) - _d(s.due_date)).days if overdue else 0, "notes": s.notes,
            "created_by": s.created_by, "created_at": _iso(s.created_at), "updated_at": _iso(s.updated_at)}


def submittal_summary(rows: list[dict]) -> dict:
    return {"total": len(rows), "pending": sum(1 for r in rows if r["status"] == "pending"),
            "submitted": sum(1 for r in rows if r["status"] == "submitted"),
            "pending_submitted": sum(1 for r in rows if r["status"] in ("pending", "submitted")),
            "approved": sum(1 for r in rows if r["status"] in APPROVED),
            "approved_as_noted": sum(1 for r in rows if r["status"] == "approved_as_noted"),
            "revise_rejected": sum(1 for r in rows if r["status"] in ("revise_resubmit", "rejected")),
            "overdue": sum(1 for r in rows if r["is_overdue"]),
            "procurement_at_risk": sum(1 for r in rows if r["procurement_at_risk"])}


def list_submittals(session: Session, company_id: int, job_id: int, status: Optional[str] = None,
                    csi: Optional[str] = None, as_of: Optional[str] = None) -> dict:
    job = get_job(session, company_id, job_id)
    today = _today(as_of)
    if status and status not in m.SUBMITTAL_STATUSES and status != "overdue":
        raise ValidationError(f"status must be one of {', '.join(m.SUBMITTAL_STATUSES)} or overdue")
    code = csi_division(csi) if csi else None
    rows = [serialize_submittal(s, today) for s in session.scalars(
        select(m.Submittal).where(m.Submittal.company_id == company_id, m.Submittal.job_id == job.id)
        .order_by(m.Submittal.csi_division, m.Submittal.submittal_number, m.Submittal.id))]
    items = [r for r in rows if (not status or (r["is_overdue"] if status == "overdue" else r["status"] == status))
             and (not code or r["csi_division"] == code)]
    return {**_job_head(job), "as_of": today, "summary": submittal_summary(rows), "submittals": items}


def _apply_submittal(s: m.Submittal, data: dict, creating: bool) -> None:
    _check_date(data, "submitted_date", "due_date", "reviewed_date", "required_on_site_date")
    if "title" in data:
        t = (data["title"] or "").strip()
        if not t:
            raise ValidationError("title is required")
        s.title = t[:200]
    if "csi_division" in data:
        s.csi_division = csi_division(data["csi_division"])
    for k in ("spec_section", "vendor_or_sub", "reviewed_by", "reviewer_notes", "notes"):
        if k in data:
            setattr(s, k, _clean_text(data[k]))
    for k in ("submitted_date", "due_date", "reviewed_date", "required_on_site_date"):
        if k in data:
            setattr(s, k, data[k])
    if data.get("revision") is not None:
        s.revision = int(data["revision"])
    if "lead_time_days" in data:
        s.lead_time_days = None if data["lead_time_days"] is None else int(data["lead_time_days"])
    if data.get("status") is not None:
        if data["status"] not in m.SUBMITTAL_STATUSES:
            raise ValidationError(f"status must be one of {', '.join(m.SUBMITTAL_STATUSES)}")
        s.status = data["status"]
    if s.status == "submitted" and not s.submitted_date:
        s.submitted_date = today_local().isoformat()
    if s.status in REVIEWED and not s.reviewed_date and data.get("status") is not None:
        s.reviewed_date = today_local().isoformat()
    if s.status in ("pending", "submitted") and data.get("status") is not None and "reviewed_date" not in data:
        s.reviewed_date = None
    if s.submitted_date and not s.due_date and (creating or "submitted_date" in data or data.get("status") == "submitted"):
        s.due_date = _plus(s.submitted_date, SUBMITTAL_DEFAULT_DAYS)
    if s.submitted_date and s.due_date and s.due_date < s.submitted_date:
        raise ValidationError("due_date can't be before submitted_date")
    if s.submitted_date and s.reviewed_date and s.reviewed_date < s.submitted_date:
        raise ValidationError("reviewed_date can't be before submitted_date")


def create_submittal(session: Session, company_id: int, job_id: int, data: dict, actor: str = "Office", channel: str = "api") -> dict:
    job = get_job(session, company_id, job_id)
    data = {k: v for k, v in data.items() if k in SUBMITTAL_FIELDS}
    s = m.Submittal(company_id=company_id, job_id=job.id, status="pending", revision=0, created_by=(actor or "")[:120] or None)
    _apply_submittal(s, data, creating=True)
    s.submittal_number = next_number(session, m.Submittal, "submittal_number", job.id, "SUB")
    session.add(s)
    session.flush()
    audit(session, company_id, "submittal.create", "submittal", s.id, actor, channel,
          {"job_id": job.id, "submittal_number": s.submittal_number, "title": s.title})
    return serialize_submittal(s)


def update_submittal(session: Session, company_id: int, sub_id: int, changes: dict, actor: str = "Office", channel: str = "api") -> dict:
    s = get_submittal(session, company_id, sub_id)
    changes = {k: v for k, v in changes.items() if k in SUBMITTAL_FIELDS}
    _apply_submittal(s, changes, creating=False)
    session.flush()
    audit(session, company_id, "submittal.update", "submittal", s.id, actor, channel,
          {"fields": sorted(changes), "status": s.status, "revision": s.revision})
    return serialize_submittal(s)


def resubmit_submittal(session: Session, company_id: int, sub_id: int, data: dict, actor: str = "Office", channel: str = "api") -> dict:
    """Revise & resubmit: revision + 1, status submitted, new submitted / due dates, review fields cleared."""
    s = get_submittal(session, company_id, sub_id)
    if s.status not in ("revise_resubmit", "rejected"):
        raise ConflictError(f"Only a submittal marked Revise & Resubmit or Rejected can be resubmitted (this one is {SUBMITTAL_LABELS.get(s.status, s.status)})")
    _check_date(data, "submitted_date", "due_date")
    s.revision = int(s.revision or 0) + 1
    s.status = "submitted"
    s.submitted_date = data.get("submitted_date") or today_local().isoformat()
    s.due_date = data.get("due_date") or _plus(s.submitted_date, SUBMITTAL_DEFAULT_DAYS)
    if s.due_date < s.submitted_date:
        raise ValidationError("due_date can't be before submitted_date")
    s.reviewed_date = None
    s.reviewed_by = None
    if data.get("notes"):
        s.notes = _clean_text(data["notes"])
    session.flush()
    audit(session, company_id, "submittal.resubmit", "submittal", s.id, actor, channel, {"revision": s.revision})
    return serialize_submittal(s)


def delete_submittal(session: Session, company_id: int, sub_id: int, actor: str = "Office", channel: str = "api") -> dict:
    s = get_submittal(session, company_id, sub_id)
    audit(session, company_id, "submittal.delete", "submittal", s.id, actor, channel, {"job_id": s.job_id, "submittal_number": s.submittal_number})
    session.delete(s)
    session.flush()
    return {"deleted": True, "id": int(sub_id)}


# ============================================================================= punch lists
def get_punch(session: Session, company_id: int, item_id: int) -> m.PunchItem:
    p = session.get(m.PunchItem, int(item_id))
    if p is None or p.company_id != company_id:
        raise NotFoundError(f"Punch item {item_id} not found")
    return p


def assignable_subs(session: Session, company_id: int, job_id: int) -> list[dict]:
    """Subcontractor logins assigned to the job (Sub Portal job access) - who a punch item can be assigned to."""
    rows = session.execute(select(m.UserAccount, m.SubcontractorJobAccess.vendor_name)
                           .join(m.SubcontractorJobAccess, m.SubcontractorJobAccess.user_id == m.UserAccount.id)
                           .where(m.SubcontractorJobAccess.company_id == company_id, m.SubcontractorJobAccess.job_id == job_id,
                                  m.UserAccount.role == "subcontractor", m.UserAccount.active.is_(True)))
    out = [{"user_id": u.id, "display_name": u.display_name, "vendor_name": vendor or "",
            "label": (vendor or u.display_name) + (f" ({u.display_name})" if vendor and u.display_name and vendor != u.display_name else "")}
           for u, vendor in rows]
    return sorted(out, key=lambda x: x["label"].lower())


def serialize_punch(p: m.PunchItem, today: Optional[str] = None) -> dict:
    today = today or _today()
    overdue = p.status in OPEN_PUNCH and bool(p.due_date) and p.due_date < today
    return {"id": p.id, "job_id": p.job_id, "item_number": p.item_number, "room_location": p.room_location, "trade": p.trade,
            "csi_division": p.csi_division, "csi_title": _csi_title(p.csi_division), "assigned_sub_id": p.assigned_sub_id,
            "assigned_sub_name": p.assigned_sub_name, "description": p.description, "priority": p.priority,
            "priority_label": PRIORITY_LABELS.get(p.priority, p.priority), "status": p.status,
            "status_label": PUNCH_LABELS.get(p.status, p.status), "due_date": p.due_date, "is_overdue": overdue,
            "photo_id": p.photo_id, "photo_url": f"/v1/job-photos/{p.photo_id}/image" if p.photo_id else None,
            "signoff_photo_id": p.signoff_photo_id,
            "signoff_photo_url": f"/v1/job-photos/{p.signoff_photo_id}/image" if p.signoff_photo_id else None,
            "signed_off_by": p.signed_off_by, "signed_off_at": _iso(p.signed_off_at), "notes": p.notes,
            "created_by": p.created_by, "created_at": _iso(p.created_at), "updated_at": _iso(p.updated_at)}


def punch_summary(rows: list[dict]) -> dict:
    cnt = {s: sum(1 for r in rows if r["status"] == s) for s in m.PUNCH_STATUSES}
    open_count = cnt["open"] + cnt["in_progress"] + cnt["ready_for_review"]
    total = len(rows)
    ready = open_count == 0
    if total == 0:
        msg = "No punch items yet - walk the job and add the punch list before releasing final retainage."
    elif ready:
        msg = f"All {total} punch item{'s' if total != 1 else ''} signed off - punch list complete. Final retainage can be released."
    else:
        msg = (f"HOLD final retainage: {open_count} of {total} punch item{'s' if total != 1 else ''} still open"
               f" ({cnt['ready_for_review']} ready for review).")
    return {"total": total, "open": cnt["open"], "in_progress": cnt["in_progress"], "ready_for_review": cnt["ready_for_review"],
            "signed_off": cnt["signed_off"], "open_count": open_count, "signed_off_count": cnt["signed_off"],
            "critical_open": sum(1 for r in rows if r["priority"] == "critical" and r["status"] in OPEN_PUNCH),
            "overdue": sum(1 for r in rows if r["is_overdue"]),
            "percent_complete": round(cnt["signed_off"] * 100.0 / total, 1) if total else 0.0,
            "retainage_release_ready": ready, "retainage_status": msg}


def _punch_rows(session: Session, company_id: int, job_id: int) -> list[m.PunchItem]:
    return list(session.scalars(select(m.PunchItem).where(m.PunchItem.company_id == company_id, m.PunchItem.job_id == job_id)
                                .order_by(m.PunchItem.item_number, m.PunchItem.id)))


def list_punch(session: Session, company_id: int, job_id: int, status: Optional[str] = None, trade: Optional[str] = None,
               room: Optional[str] = None, priority: Optional[str] = None, assigned_sub_id: Optional[int] = None,
               csi: Optional[str] = None, as_of: Optional[str] = None) -> dict:
    job = get_job(session, company_id, job_id)
    today = _today(as_of)
    if status and status not in m.PUNCH_STATUSES and status not in ("open_all", "overdue"):
        raise ValidationError(f"status must be one of {', '.join(m.PUNCH_STATUSES)}, open_all or overdue")
    if priority and priority not in m.PUNCH_PRIORITIES:
        raise ValidationError(f"priority must be one of {', '.join(m.PUNCH_PRIORITIES)}")
    code = csi_division(csi) if csi else None
    rows = [serialize_punch(p, today) for p in _punch_rows(session, company_id, job.id)]

    def keep(r: dict) -> bool:
        if status == "open_all" and r["status"] not in OPEN_PUNCH:
            return False
        if status == "overdue" and not r["is_overdue"]:
            return False
        if status and status not in ("open_all", "overdue") and r["status"] != status:
            return False
        if trade and (r["trade"] or "").lower() != trade.strip().lower():
            return False
        if room and (r["room_location"] or "").lower() != room.strip().lower():
            return False
        if priority and r["priority"] != priority:
            return False
        if assigned_sub_id is not None and r["assigned_sub_id"] != int(assigned_sub_id):
            return False
        return not code or r["csi_division"] == code
    return {**_job_head(job), "as_of": today, "summary": punch_summary(rows), "items": [r for r in rows if keep(r)],
            "rooms": sorted({r["room_location"] for r in rows if r["room_location"]}, key=str.lower),
            "trades": sorted({r["trade"] for r in rows if r["trade"]}, key=str.lower),
            "assignable_subs": assignable_subs(session, company_id, job.id)}


def _photo_ref(session: Session, item: m.PunchItem, pid: Any, name: str) -> Optional[int]:
    if pid in (None, 0, ""):
        return None
    ph = session.get(m.JobPhoto, int(pid))
    if ph is None or ph.company_id != item.company_id or ph.job_id != item.job_id:
        raise ValidationError(f"{name} must be a photo from this job (Job Photos)")
    return ph.id


def _apply_punch(session: Session, p: m.PunchItem, data: dict, can_signoff: bool, actor: str) -> None:
    if not can_signoff:
        if p.status == "signed_off" and data:
            raise ForbiddenError("This punch item is signed off - only an owner, PM or superintendent can reopen or change it")
        if data.get("status") == "signed_off":
            raise ForbiddenError("Only an owner, PM or superintendent can sign off a punch item")
        if data.get("signoff_photo_id") is not None:
            raise ForbiddenError("Only an owner, PM or superintendent can attach the sign-off photo")
    _check_date(data, "due_date")
    if "description" in data:
        d = (data["description"] or "").strip()
        if not d:
            raise ValidationError("Describe the punch item")
        p.description = d
    for k in ("room_location", "trade", "notes"):
        if k in data:
            setattr(p, k, _clean_text(data[k]))
    if "csi_division" in data:
        p.csi_division = csi_division(data["csi_division"])
    if "due_date" in data:
        p.due_date = data["due_date"]
    if data.get("priority") is not None:
        if data["priority"] not in m.PUNCH_PRIORITIES:
            raise ValidationError(f"priority must be one of {', '.join(m.PUNCH_PRIORITIES)}")
        p.priority = data["priority"]
    if "assigned_sub_id" in data:
        sid = data["assigned_sub_id"]
        if sid in (None, 0):
            p.assigned_sub_id = None
            if "assigned_sub_name" not in data:
                p.assigned_sub_name = None
        else:
            match = next((s for s in assignable_subs(session, p.company_id, p.job_id) if s["user_id"] == int(sid)), None)
            if match is None:
                raise ValidationError("assigned_sub_id must be a subcontractor login assigned to this job (Sub Portal)")
            p.assigned_sub_id = match["user_id"]
            if not _clean_text(data.get("assigned_sub_name")):
                p.assigned_sub_name = (match["vendor_name"] or match["display_name"])[:200]
    if "assigned_sub_name" in data and _clean_text(data["assigned_sub_name"]) is not None:
        p.assigned_sub_name = _clean_text(data["assigned_sub_name"])[:200]
    elif "assigned_sub_name" in data and p.assigned_sub_id is None:
        p.assigned_sub_name = None
    if "photo_id" in data:
        p.photo_id = _photo_ref(session, p, data["photo_id"], "photo_id")
    if "signoff_photo_id" in data:
        p.signoff_photo_id = _photo_ref(session, p, data["signoff_photo_id"], "signoff_photo_id")
    if data.get("status") is not None:
        st = data["status"]
        if st not in m.PUNCH_STATUSES:
            raise ValidationError(f"status must be one of {', '.join(m.PUNCH_STATUSES)}")
        if st == "signed_off" and p.status != "signed_off":
            p.signed_off_by = (actor or "")[:120] or None
            p.signed_off_at = datetime.now(timezone.utc)
        elif st != "signed_off":
            p.signed_off_by = None
            p.signed_off_at = None
        p.status = st


def create_punch(session: Session, company_id: int, job_id: int, data: dict, can_signoff: bool = True,
                 actor: str = "Office", channel: str = "api") -> dict:
    job = get_job(session, company_id, job_id)
    data = {k: v for k, v in data.items() if k in PUNCH_FIELDS}
    if not (data.get("description") or "").strip():
        raise ValidationError("Describe the punch item")
    p = m.PunchItem(company_id=company_id, job_id=job.id, status="open", priority="normal", created_by=(actor or "")[:120] or None)
    p.item_number = next_number(session, m.PunchItem, "item_number", job.id, "PL")
    _apply_punch(session, p, data, can_signoff, actor)
    session.add(p)
    session.flush()
    audit(session, company_id, "punch_item.create", "punch_item", p.id, actor, channel,
          {"job_id": job.id, "item_number": p.item_number, "status": p.status})
    return serialize_punch(p)


def update_punch(session: Session, company_id: int, item_id: int, changes: dict, can_signoff: bool = True,
                 actor: str = "Office", channel: str = "api") -> dict:
    p = get_punch(session, company_id, item_id)
    changes = {k: v for k, v in changes.items() if k in PUNCH_FIELDS}
    _apply_punch(session, p, changes, can_signoff, actor)
    session.flush()
    audit(session, company_id, "punch_item.update", "punch_item", p.id, actor, channel, {"fields": sorted(changes), "status": p.status})
    return serialize_punch(p)


def sign_off_punch(session: Session, company_id: int, item_id: int, data: dict, actor: str = "Office", channel: str = "api") -> dict:
    p = get_punch(session, company_id, item_id)
    if p.status == "signed_off":
        raise ConflictError(f"{p.item_number} is already signed off")
    changes: dict = {"status": "signed_off"}
    if data.get("signoff_photo_id") is not None:
        changes["signoff_photo_id"] = data["signoff_photo_id"]
    if data.get("notes"):
        changes["notes"] = data["notes"]
    _apply_punch(session, p, changes, True, _clean_text(data.get("signed_off_by")) or actor)
    session.flush()
    audit(session, company_id, "punch_item.sign_off", "punch_item", p.id, actor, channel,
          {"item_number": p.item_number, "signed_off_by": p.signed_off_by, "signoff_photo_id": p.signoff_photo_id})
    return serialize_punch(p)


def delete_punch(session: Session, company_id: int, item_id: int, actor: str = "Office", channel: str = "api") -> dict:
    p = get_punch(session, company_id, item_id)
    audit(session, company_id, "punch_item.delete", "punch_item", p.id, actor, channel, {"job_id": p.job_id, "item_number": p.item_number})
    session.delete(p)
    session.flush()
    return {"deleted": True, "id": int(item_id)}


# ----------------------------------------------------------------------------- Sub Portal (subcontractor logins)
def _sub_view(d: dict) -> dict:
    return {k: v for k, v in d.items() if k not in SUB_HIDDEN_KEYS}


def sub_punch_items(session: Session, user_id: int, company_id: int, job_ids: set[int], job_id: Optional[int] = None) -> dict:
    """Punch items assigned to this subcontractor on jobs it is still assigned to (internal notes hidden)."""
    if job_id is not None and int(job_id) not in job_ids:
        raise ForbiddenError("You are not assigned to this job")
    wanted = {int(job_id)} if job_id is not None else job_ids
    if not wanted:
        return {"summary": punch_summary([]), "items": []}
    jobs = {j.id: j for j in session.scalars(select(m.Job).where(m.Job.id.in_(wanted)))}
    rows = session.scalars(select(m.PunchItem).where(m.PunchItem.company_id == company_id, m.PunchItem.assigned_sub_id == user_id,
                                                     m.PunchItem.job_id.in_(wanted))
                           .order_by(m.PunchItem.job_id, m.PunchItem.item_number))
    today = _today()
    items = []
    for p in rows:
        d = _sub_view(serialize_punch(p, today))
        j = jobs.get(p.job_id)
        d["job_number"], d["job_name"] = (j.job_number, j.name) if j else ("", "")
        items.append(d)
    items.sort(key=lambda d: (d["status"] == "signed_off", PRIORITY_RANK.get(d["priority"], 9), d["job_number"], d["item_number"]))
    return {"summary": punch_summary(items), "items": items}


def sub_update_punch(session: Session, user_id: int, company_id: int, job_ids: set[int], item_id: int, status: str,
                     actor: str = "Subcontractor", channel: str = "subportal") -> dict:
    p = session.get(m.PunchItem, int(item_id))
    if p is None or p.company_id != company_id or p.assigned_sub_id != user_id or p.job_id not in job_ids:
        raise NotFoundError(f"Punch item {item_id} not found")
    if status not in SUB_PUNCH_STATUSES:
        raise ForbiddenError("Subcontractors can only mark punch items In Progress or Ready for Review")
    if p.status == "signed_off":
        raise ConflictError(f"{p.item_number} is already signed off")
    old = p.status
    p.status = status
    session.flush()
    audit(session, company_id, "punch_item.sub_update", "punch_item", p.id, actor, channel,
          {"item_number": p.item_number, "from": old, "to": status})
    return _sub_view(serialize_punch(p))


# ============================================================================= branded Calhoun & Co PDFs
def _pdf_kit():
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_RIGHT
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.platypus import Paragraph, Table, TableStyle

    from .estimating import IVORY, LETTERHEAD_CONTACT, NAVY, TAUPE, _xml
    k: dict = {"colors": colors, "Paragraph": Paragraph, "Table": Table, "TableStyle": TableStyle, "PS": ParagraphStyle,
               "navy": colors.HexColor(NAVY), "ivory": colors.HexColor(IVORY), "taupe": colors.HexColor(TAUPE),
               "ink": colors.HexColor("#1F2430"), "soft": colors.HexColor("#555B66"), "IVORY": IVORY, "xml": _xml,
               "LETTERHEAD_CONTACT": LETTERHEAD_CONTACT}
    ss = getSampleStyleSheet()
    base = ParagraphStyle("b", parent=ss["Normal"], fontName="Helvetica", fontSize=8.4, leading=10.6, textColor=k["ink"])
    k["base"] = base
    k["bold"] = ParagraphStyle("bb", parent=base, fontName="Helvetica-Bold")
    k["small"] = ParagraphStyle("s", parent=base, fontSize=7.2, leading=9, textColor=k["soft"])
    k["lb"] = ParagraphStyle("lb", parent=k["bold"], textColor=k["navy"])
    k["th"] = ParagraphStyle("th", parent=k["bold"], textColor=k["ivory"])
    k["h2"] = ParagraphStyle("h2", parent=base, fontName="Times-Bold", fontSize=12, leading=15, textColor=k["navy"], spaceBefore=8, spaceAfter=4)
    k["title"] = ParagraphStyle("t", parent=base, fontName="Times-Bold", fontSize=15, leading=19, textColor=k["navy"], alignment=TA_CENTER)
    k["sub"] = ParagraphStyle("st", parent=base, alignment=TA_CENTER, textColor=k["soft"])
    k["kv"] = ParagraphStyle("kv", parent=base, fontName="Times-Bold", fontSize=15, leading=18, textColor=k["navy"], alignment=TA_CENTER)
    k["kl"] = ParagraphStyle("kl", parent=k["small"], alignment=TA_CENTER)
    k["right"] = ParagraphStyle("r", parent=base, alignment=TA_RIGHT)

    def P(t, st=None):
        return Paragraph(_xml(str(t if t is not None else "")).replace("\n", "<br/>"), st or base)
    k["P"] = P
    return k


def _plaque(k: dict, width: float, kind: str):
    T, PS, Pg = k["Table"], k["PS"], k["Paragraph"]
    from reportlab.lib.enums import TA_CENTER
    pl = T([[Pg(f"<font name='Times-Bold' size='20' color='{k['IVORY']}'>CALHOUN &amp; CO</font>", PS("p1", alignment=TA_CENTER, leading=24))],
            [Pg(f"<font name='Helvetica' size='8.5' color='{k['IVORY']}'>{k['xml'](kind)} &nbsp;&#183;&nbsp; MISSISSIPPI GULF COAST</font>",
                PS("p2", alignment=TA_CENTER, leading=11))],
            [Pg(f"<font name='Helvetica' size='8' color='{k['IVORY']}'>{k['xml'](k['LETTERHEAD_CONTACT'])}</font>",
                PS("p3", alignment=TA_CENTER, leading=10))]], colWidths=[width])
    pl.setStyle(k["TableStyle"]([("BACKGROUND", (0, 0), (-1, -1), k["navy"]), ("TOPPADDING", (0, 0), (-1, 0), 10),
                                  ("BOTTOMPADDING", (0, -1), (-1, -1), 8), ("LINEBELOW", (0, -1), (-1, -1), 3, k["taupe"])]))
    return pl


def _meta_table(k: dict, width: float, rows: list[list[str]]):
    P = k["P"]
    t = k["Table"]([[P(r[0], k["lb"]), P(r[1]), P(r[2], k["lb"]), P(r[3])] for r in rows],
                   colWidths=[width * .15, width * .37, width * .15, width * .33])
    t.setStyle(k["TableStyle"]([("BACKGROUND", (0, 0), (-1, -1), k["ivory"]), ("BOX", (0, 0), (-1, -1), .6, k["taupe"]),
                                ("LINEBELOW", (0, 0), (-1, -2), .3, k["taupe"]), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                                ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
    return t


def _kpi_table(k: dict, width: float, kpis: list[tuple[str, Any]]):
    P = k["P"]
    t = k["Table"]([[P(v, k["kv"]) for _, v in kpis], [P(lbl, k["kl"]) for lbl, _ in kpis]], colWidths=[width / len(kpis)] * len(kpis))
    t.setStyle(k["TableStyle"]([("BOX", (0, 0), (-1, -1), .6, k["taupe"]), ("INNERGRID", (0, 0), (-1, -1), .3, k["taupe"]),
                                ("BACKGROUND", (0, 0), (-1, -1), k["ivory"]), ("TOPPADDING", (0, 0), (-1, -1), 4),
                                ("BOTTOMPADDING", (0, 0), (-1, -1), 4), ("LINEBELOW", (0, -1), (-1, -1), 2, k["navy"])]))
    return t


def _grid_style(k: dict, n_rows: int, empty: bool) -> list:
    st = [("BACKGROUND", (0, 0), (-1, 0), k["navy"]), ("BOX", (0, 0), (-1, -1), .6, k["taupe"]),
          ("LINEBELOW", (0, 0), (-1, -1), .3, k["taupe"]), ("VALIGN", (0, 0), (-1, -1), "TOP"),
          ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]
    for i in range(1, n_rows):
        if i % 2 == 0:
            st.append(("BACKGROUND", (0, i), (-1, i), k["colors"].HexColor("#FBF9F4")))
    if empty:
        st.append(("SPAN", (0, 1), (-1, 1)))
    return st


def _build(story: list, footer: str, title: str, landscape_page: bool = False) -> bytes:
    from reportlab.lib.pagesizes import landscape, letter
    from reportlab.lib.units import inch
    from reportlab.platypus import SimpleDocTemplate
    size = landscape(letter) if landscape_page else letter
    taupe_hex, soft_hex = "#A6977F", "#555B66"

    def _footer(canvas, doc):
        from reportlab.lib import colors
        canvas.saveState()
        canvas.setStrokeColor(colors.HexColor(taupe_hex))
        canvas.setLineWidth(.6)
        canvas.line(0.5 * inch, 0.55 * inch, size[0] - 0.5 * inch, 0.55 * inch)
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(colors.HexColor(soft_hex))
        canvas.drawString(0.5 * inch, 0.4 * inch, footer)
        canvas.drawRightString(size[0] - 0.5 * inch, 0.4 * inch, f"Page {doc.page}")
        canvas.restoreState()

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=size, leftMargin=0.5 * inch, rightMargin=0.5 * inch, topMargin=0.5 * inch,
                            bottomMargin=0.75 * inch, title=title, author="Calhoun & Co")
    doc.build(story, onFirstPage=_footer, onLaterPages=_footer)
    return buf.getvalue()


def _local_date(iso: Optional[str]) -> Optional[str]:
    """UTC ISO timestamp -> Gulf Coast local (America/Chicago) YYYY-MM-DD."""
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return iso[:10]
    return dt.replace(tzinfo=dt.tzinfo or timezone.utc).astimezone(LOCAL_TZ).date().isoformat()


def _safe(s: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in (s or "job"))


def _money(v: Optional[float]) -> str:
    if v is None:
        return "-"
    return ("-$" if v < 0 else "$") + f"{abs(v):,.2f}"


def rfi_log_pdf(session: Session, company_id: int, job_id: int) -> tuple[bytes, str]:
    from reportlab.lib.units import inch
    from reportlab.platypus import Spacer

    from .estimating import _fmt_date
    job = get_job(session, company_id, job_id)
    data = list_rfis(session, company_id, job.id)
    k = _pdf_kit()
    P, W = k["P"], 10.0 * inch
    s = data["summary"]
    story: list = [_plaque(k, W, "REQUEST FOR INFORMATION LOG"), Spacer(1, 8), P("RFI LOG", k["title"]),
                   P(f"{job.job_number} - {job.name}", k["sub"]), Spacer(1, 6),
                   _meta_table(k, W, [["Project", f"{job.job_number} - {job.name}", "Owner / client", job.client_name or "-"],
                                      ["Location", job.city_state or "-", "Generated", _fmt_date(data["as_of"])]]), Spacer(1, 6),
                   _kpi_table(k, W, [("Total RFIs", s["total"]), ("Open", s["open"]), ("Overdue", s["overdue"]), ("Answered", s["answered"]),
                                     ("Closed", s["closed"]), ("Cost Impact", _money(s["cost_impact_total"])),
                                     ("Schedule Impact", f"{s['schedule_impact_days']} day(s)")]), P("RFIs", k["h2"])]
    rows = [[P(h, k["th"]) for h in ("RFI #", "Subject / Question", "CSI / Spec", "Assigned To", "Submitted", "Due", "Status", "Response / Impact")]]
    for r in data["rfis"]:
        status = r["status_label"] + (f"\nOVERDUE {r['days_overdue']}d" if r["is_overdue"] else "")
        resp = []
        if r["official_response"]:
            resp.append(r["official_response"] + (f"\n- {r['responded_by']}" if r["responded_by"] else "") +
                        (f", {_fmt_date(r['responded_date'])}" if r["responded_date"] else ""))
        if r["cost_impact"]:
            resp.append("Cost impact: " + _money(r["cost_impact_amount"]) if r["cost_impact_amount"] is not None else "Cost impact: TBD")
        if r["schedule_impact"]:
            resp.append(f"Schedule impact: {r['schedule_impact_days'] or 'TBD'} day(s)")
        rows.append([P(r["rfi_number"], k["bold"]), P(r["subject"] + "\n" + r["question"]),
                     P(" ".join(x for x in (r["csi_division"] and f"Div {r['csi_division']}", r["spec_section"]) if x) or "-"),
                     P(r["assigned_to"] or "-"), P(_fmt_date(r["date_submitted"])), P(_fmt_date(r["due_date"]) if r["due_date"] else "-"),
                     P(status, k["bold"] if r["is_overdue"] else k["base"]), P("\n".join(resp) or "-")])
    if not data["rfis"]:
        rows.append([P("No RFIs have been issued on this job.", k["small"])] + [""] * 7)
    t = k["Table"](rows, colWidths=[W * x for x in (.07, .30, .09, .12, .08, .08, .09, .17)], repeatRows=1)
    t.setStyle(k["TableStyle"](_grid_style(k, len(rows), not data["rfis"])))
    story += [t, Spacer(1, 8), P("Questions about this log? Contact " + k["LETTERHEAD_CONTACT"] + ".", k["small"])]
    pdf = _build(story, f"Calhoun & Co  |  RFI Log  |  {job.job_number}  |  {_fmt_date(data['as_of'])}",
                 f"RFI Log - {job.job_number}", landscape_page=True)
    return pdf, f"Calhoun-Co-RFI-Log-{_safe(job.job_number)}.pdf"


def rfi_pdf(session: Session, company_id: int, rfi_id: int) -> tuple[bytes, str]:
    from reportlab.lib.units import inch
    from reportlab.platypus import KeepTogether, Spacer

    from .estimating import _fmt_date
    r0 = get_rfi(session, company_id, rfi_id)
    job = get_job(session, company_id, r0.job_id)
    r = serialize_rfi(r0)
    k = _pdf_kit()
    P, W, T, TS = k["P"], 7.5 * inch, k["Table"], k["TableStyle"]
    story: list = [_plaque(k, W, "REQUEST FOR INFORMATION"), Spacer(1, 8), P(f"{r['rfi_number']}: {r['subject']}", k["title"]),
                   P(f"{job.job_number} - {job.name}", k["sub"]), Spacer(1, 8),
                   _meta_table(k, W, [["Project", f"{job.job_number} - {job.name}", "RFI #", r["rfi_number"]],
                                      ["To", r["assigned_to"] or "-", "From", r["submitted_by"] or "Calhoun & Co"],
                                      ["Date submitted", _fmt_date(r["date_submitted"]), "Response due",
                                       (_fmt_date(r["due_date"]) if r["due_date"] else "-") + ("  (OVERDUE)" if r["is_overdue"] else "")],
                                      ["CSI division", (f"{r['csi_division']} - {r['csi_title']}" if r["csi_division"] else "-"),
                                       "Spec section", r["spec_section"] or "-"],
                                      ["Status", r["status_label"], "Owner / client", job.client_name or "-"]])]

    def box(label: str, body: str, min_h: float):
        bt = T([[P(label, k["th"])], [P(body or " ")]], colWidths=[W], rowHeights=[None, None])
        bt.setStyle(TS([("BACKGROUND", (0, 0), (-1, 0), k["navy"]), ("BOX", (0, 0), (-1, -1), .6, k["taupe"]),
                        ("TOPPADDING", (0, 1), (-1, 1), 6), ("BOTTOMPADDING", (0, 1), (-1, 1), max(min_h, 6)), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
        return bt
    story += [Spacer(1, 10), box("QUESTION / REQUEST", r["question"], 24), Spacer(1, 10),
              box("OFFICIAL RESPONSE" + (f" - {r['responded_by']}" if r["responded_by"] else "") +
                  (f", {_fmt_date(r['responded_date'])}" if r["responded_date"] else ""),
                  r["official_response"] or "", 10 if r["official_response"] else 90), Spacer(1, 10)]
    chk = lambda on: "[X]" if on else "[  ]"  # noqa: E731
    imp = T([[P("Cost impact", k["lb"]), P(f"{chk(r['cost_impact'])} Yes   {chk(not r['cost_impact'])} No"),
              P("Amount", k["lb"]), P(_money(r["cost_impact_amount"]) if r["cost_impact"] else "-")],
             [P("Schedule impact", k["lb"]), P(f"{chk(r['schedule_impact'])} Yes   {chk(not r['schedule_impact'])} No"),
              P("Days", k["lb"]), P(str(r["schedule_impact_days"]) if r["schedule_impact"] and r["schedule_impact_days"] is not None else "-")]],
            colWidths=[W * .18, W * .32, W * .15, W * .35])
    imp.setStyle(TS([("BACKGROUND", (0, 0), (-1, -1), k["ivory"]), ("BOX", (0, 0), (-1, -1), .6, k["taupe"]),
                     ("LINEBELOW", (0, 0), (-1, 0), .3, k["taupe"]), ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
    story += [imp, Spacer(1, 6), P("A cost or schedule impact noted here is not authorized until approved by change order.", k["small"]), Spacer(1, 18)]
    sig = T([[P("Submitted by (Calhoun & Co)", k["small"]), "", P("Response by (Architect / Engineer)", k["small"])],
             [P("Signature / Date", k["small"]), "", P("Signature / Date", k["small"])]],
            colWidths=[W * .45, W * .10, W * .45], rowHeights=[28, 16])
    sig.setStyle(TS([("LINEABOVE", (0, 1), (0, 1), .8, k["ink"]), ("LINEABOVE", (2, 1), (2, 1), .8, k["ink"]), ("VALIGN", (0, 0), (-1, -1), "BOTTOM")]))
    story.append(KeepTogether([sig]))
    if r["notes"]:
        story += [Spacer(1, 10), P("Notes: " + r["notes"], k["small"])]
    pdf = _build(story, f"Calhoun & Co  |  {r['rfi_number']}  |  {job.job_number}  |  {k['LETTERHEAD_CONTACT']}", f"{r['rfi_number']} - {job.job_number}")
    return pdf, f"Calhoun-Co-{r['rfi_number']}-{_safe(job.job_number)}.pdf"


def punch_list_pdf(session: Session, company_id: int, job_id: int, include_signed_off: bool = True) -> tuple[bytes, str]:
    from reportlab.lib.units import inch
    from reportlab.platypus import Spacer

    from .estimating import _fmt_date
    job = get_job(session, company_id, job_id)
    data = list_punch(session, company_id, job.id)
    s = data["summary"]
    items = [x for x in data["items"] if include_signed_off or x["status"] != "signed_off"]
    k = _pdf_kit()
    P, W, colors = k["P"], 10.0 * inch, k["colors"]
    story: list = [_plaque(k, W, "PUNCH LIST"), Spacer(1, 8), P("PUNCH LIST", k["title"]), P(f"{job.job_number} - {job.name}", k["sub"]), Spacer(1, 6),
                   _meta_table(k, W, [["Project", f"{job.job_number} - {job.name}", "Owner / client", job.client_name or "-"],
                                      ["Location", job.city_state or "-", "Generated", _fmt_date(data["as_of"])]]), Spacer(1, 6),
                   _kpi_table(k, W, [("Total Items", s["total"]), ("Open", s["open"]), ("In Progress", s["in_progress"]),
                                     ("Ready for Review", s["ready_for_review"]), ("Signed Off", s["signed_off_count"]),
                                     ("Critical Open", s["critical_open"]), ("Complete", f"{s['percent_complete']:g}%")]), Spacer(1, 6)]
    ok = s["retainage_release_ready"] and s["total"] > 0
    ban = k["Table"]([[P(("RETAINAGE RELEASE: READY - " if ok else "RETAINAGE RELEASE: HOLD - ") + s["retainage_status"], k["bold"])]], colWidths=[W])
    ban.setStyle(k["TableStyle"]([("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#E7F3EA" if ok else "#FBEDEA")),
                                  ("BOX", (0, 0), (-1, -1), .8, colors.HexColor("#2E7D4F" if ok else "#B23B3B")),
                                  ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
    story.append(ban)
    groups: dict[str, list[dict]] = {}
    for it in items:
        groups.setdefault(it["room_location"] or "General / Unassigned Location", []).append(it)
    hdr = ("Item #", "Trade / CSI", "Description", "Assigned Sub", "Priority", "Due", "Status", "Sign-Off")
    widths = [W * x for x in (.07, .12, .29, .14, .07, .08, .09, .14)]
    for room in sorted(groups, key=str.lower):
        rows = [[P(h, k["th"]) for h in hdr]]
        for it in sorted(groups[room], key=lambda x: ((x["trade"] or "").lower(), x["item_number"])):
            so = (f"{it['signed_off_by'] or 'Signed'}\n{_fmt_date(_local_date(it['signed_off_at']))}" if it["status"] == "signed_off"
                  else "Initials: ______\nDate: ________")
            trade = " / ".join(x for x in (it["trade"], it["csi_division"] and f"Div {it['csi_division']}") if x) or "-"
            rows.append([P(it["item_number"], k["bold"]), P(trade), P(it["description"]), P(it["assigned_sub_name"] or "-"),
                         P(it["priority_label"], k["bold"] if it["priority"] in ("high", "critical") else k["base"]),
                         P(_fmt_date(it["due_date"]) if it["due_date"] else "-"),
                         P(it["status_label"] + ("\nOVERDUE" if it["is_overdue"] else "")), P(so, k["small"])])
        t = k["Table"](rows, colWidths=widths, repeatRows=1)
        t.setStyle(k["TableStyle"](_grid_style(k, len(rows), False)))
        story += [P(f"{room}  ({len(groups[room])} item{'s' if len(groups[room]) != 1 else ''})", k["h2"]), t]
    if not items:
        story += [Spacer(1, 10), P("No punch items on this job.", k["small"])]
    story += [Spacer(1, 10), P("Final retainage is released only after every punch item is signed off by Calhoun & Co. "
                               "Questions? Contact " + k["LETTERHEAD_CONTACT"] + ".", k["small"])]
    pdf = _build(story, f"Calhoun & Co  |  Punch List  |  {job.job_number}  |  {_fmt_date(data['as_of'])}",
                 f"Punch List - {job.job_number}", landscape_page=True)
    return pdf, f"Calhoun-Co-Punch-List-{_safe(job.job_number)}.pdf"
