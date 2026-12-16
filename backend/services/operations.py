"""Shared service layer.

The REST API, the web UI (through the REST API) and the MCP server (Grok) all call
these same functions, so people and AI assistants get identical validation, identical math
and one audit log.
"""
from __future__ import annotations

import math
import os
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterable, Optional

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from .. import models as m
from ..database import uploads_dir
from . import geofence
from .csi import ALL_CSI_TITLES, CSI_DIVISIONS, CSI_TITLES, classify_text, normalize_csi_code
from .tax import calculate_ms_contractors_tax, money


class ServiceError(Exception):
    status_code = 400


class NotFoundError(ServiceError):
    status_code = 404


class ValidationError(ServiceError):
    status_code = 422


class ConflictError(ServiceError):
    status_code = 409


ALLOWED_UPLOADS = {
    "image/jpeg": ".jpg", "image/jpg": ".jpg", "image/png": ".png", "image/webp": ".webp",
    "image/heic": ".heic", "image/heif": ".heif", "application/pdf": ".pdf",
}
MAX_UPLOAD_BYTES = 15 * 1024 * 1024

DEFAULT_COMPANY_SETTINGS = {
    "cost_code_system": "CSI MasterFormat divisions 01-33",
    "default_overtime_multiplier": "1.5",
    "budget_warning_percent": 85,
    "timezone": "America/Chicago",
}


# ----------------------------------------------------------------------------- helpers
def to_decimal(value: Any, field: str = "amount") -> Decimal:
    if isinstance(value, Decimal):
        d = value
    else:
        s = str(value if value is not None else "").strip().replace("$", "").replace(",", "")
        if s.startswith("(") and s.endswith(")"):
            s = "-" + s[1:-1]
        try:
            d = Decimal(s)
        except InvalidOperation:
            raise ValidationError(f"{field} must be a number (got {value!r})")
    if not d.is_finite():
        raise ValidationError(f"{field} must be a finite number")
    return d


def to_date(value: Any, field: str = "date") -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        raise ValidationError(f"{field} must be a date like 2026-12-11 (got {value!r})")


def num(d: Optional[Decimal]) -> Optional[float]:
    return None if d is None else float(money(d))


def _jsonable(v: Any) -> Any:
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    if isinstance(v, dict):
        return {k: _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    return v


def _iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat() if dt else None


def audit(session: Session, company_id: int, action: str, entity_type: str, entity_id: Optional[int] = None,
          actor: Optional[str] = None, channel: str = "api", detail: Optional[dict] = None) -> None:
    session.add(m.AuditLog(company_id=company_id, actor=(actor or "unknown")[:120], channel=channel[:20],
                           action=action, entity_type=entity_type, entity_id=entity_id,
                           detail=_jsonable(detail or {})))


def list_audit_log(session: Session, company_id: int, limit: int = 100) -> list[dict]:
    rows = session.scalars(select(m.AuditLog).where(m.AuditLog.company_id == company_id)
                           .order_by(m.AuditLog.id.desc()).limit(min(limit, 1000)))
    return [{"id": r.id, "actor": r.actor, "channel": r.channel, "action": r.action, "entity_type": r.entity_type,
             "entity_id": r.entity_id, "detail": r.detail, "created_at": _iso(r.created_at)} for r in rows]


# ----------------------------------------------------------------------------- companies
def seed_cost_codes(session: Session, company_id: int) -> int:
    existing = set(session.scalars(select(m.CostCode.code).where(m.CostCode.company_id == company_id)))
    added = 0
    for code, title in CSI_DIVISIONS:
        if code not in existing:
            session.add(m.CostCode(company_id=company_id, code=code, title=title))
            added += 1
    session.flush()
    return added


def create_company(session: Session, name: str, state: str = "MS", settings: Optional[dict] = None,
                   actor: str = "system", channel: str = "api") -> m.Company:
    if not (name or "").strip():
        raise ValidationError("Company name is required")
    c = m.Company(name=name.strip(), state=(state or "MS").strip().upper()[:2],
                  settings={**DEFAULT_COMPANY_SETTINGS, **(settings or {})})
    session.add(c)
    session.flush()
    seed_cost_codes(session, c.id)
    audit(session, c.id, "company.create", "company", c.id, actor, channel, {"name": c.name})
    return c


def serialize_company(c: m.Company) -> dict:
    return {"id": c.id, "name": c.name, "state": c.state, "settings": c.settings, "created_at": _iso(c.created_at)}


def update_company(session: Session, company_id: int, name: Optional[str] = None, state: Optional[str] = None,
                   actor: str = "system", channel: str = "api") -> m.Company:
    c = session.get(m.Company, company_id)
    if c is None:
        raise NotFoundError(f"Company {company_id} not found")
    changes = {}
    if name is not None:
        n = " ".join(name.split())
        if not n:
            raise ValidationError("Company name is required")
        if n != c.name:
            changes["name"] = {"from": c.name, "to": n}
            c.name = n[:200]
    if state is not None:
        st = state.strip().upper()[:2]
        if len(st) != 2 or not st.isalpha():
            raise ValidationError("state must be a 2-letter code")
        if st != c.state:
            changes["state"] = {"from": c.state, "to": st}
            c.state = st
    session.flush()
    if changes:
        audit(session, c.id, "company.update", "company", c.id, actor, channel, changes)
    return c


def list_companies(session: Session) -> list[dict]:
    return [serialize_company(c) for c in session.scalars(select(m.Company).order_by(m.Company.id))]


def resolve_company_id(session: Session, company_id: Optional[int] = None) -> int:
    """Explicit company id (header/param) > CONTRACTOR_OPS_COMPANY_ID env > first company."""
    if company_id is not None:
        if session.get(m.Company, int(company_id)) is None:
            raise NotFoundError(f"Company {company_id} not found")
        return int(company_id)
    env = os.environ.get("CONTRACTOR_OPS_COMPANY_ID")
    if env:
        return resolve_company_id(session, int(env))
    cid = session.scalar(select(func.min(m.Company.id)))
    if cid is None:
        raise ConflictError("No company set up yet. Run 'python -m backend.seed --reset-empty' or POST /v1/companies.")
    return cid


def ensure_default_company(session: Session) -> None:
    if session.scalar(select(func.count(m.Company.id))) == 0:
        create_company(session, os.environ.get("CONTRACTOR_OPS_COMPANY_NAME", "My Company"), "MS",
                       actor="system", channel="startup")


# ----------------------------------------------------------------------------- cost codes
def list_cost_codes(session: Session, company_id: int) -> list[dict]:
    rows = session.scalars(select(m.CostCode).where(m.CostCode.company_id == company_id).order_by(m.CostCode.code))
    return [{"code": r.code, "title": r.title, "label": f"{r.code} {r.title}", "active": r.active} for r in rows]


def require_cost_code(session: Session, company_id: int, raw: Any) -> str:
    try:
        code = normalize_csi_code(raw)
    except ValueError as exc:
        raise ValidationError(str(exc))
    cc = session.scalar(select(m.CostCode).where(m.CostCode.company_id == company_id, m.CostCode.code == code))
    if cc is None or not cc.active:
        raise ValidationError(f"CSI division {code} is not active for this company")
    return code


def auto_classify(session: Session, company_id: int, text: str, vendor: str = "") -> tuple[str, str]:
    """Plain-English text (+ optional vendor) -> (active CSI division code, confidence 'high'|'medium'|'low')."""
    text = (text or "").strip()
    res = classify_text(f"{text} {vendor or ''}".strip(), use_ai=False)
    if res["confidence"] == "low" and vendor:
        from .ocr import VENDOR_HINTS                       # a known supplier name is a good hint (e.g. Sherwin-Williams)
        import re as _re
        for pat, code in VENDOR_HINTS:
            if _re.search(pat, vendor, _re.I):
                res = {"csi_division": code, "confidence": "medium"}
                break
    if res["confidence"] == "low" and (text or vendor):
        res = classify_text(f"{text} {vendor or ''}".strip(), use_ai=True, budget_key=f"company:{company_id}")
    try:
        return require_cost_code(session, company_id, res["csi_division"]), res["confidence"]
    except ValidationError:                                   # that division is switched off for this company
        return require_cost_code(session, company_id, "01"), "low"


def budget_codes(session: Session, company_id: int, job_id: int) -> list[dict]:
    """The CSI divisions in this job's budget (active divisions only), with the plain title and the budget total (server use only)."""
    rows: dict[str, Decimal] = {}
    for ln in session.scalars(select(m.JobBudgetLine).where(m.JobBudgetLine.company_id == company_id, m.JobBudgetLine.job_id == job_id)):
        rows[ln.csi_code] = rows.get(ln.csi_code, Decimal("0")) + (ln.budget_amount or Decimal("0"))
    active = {c.code: c.title for c in session.scalars(select(m.CostCode).where(m.CostCode.company_id == company_id, m.CostCode.active.is_(True)))}
    return [{"code": c, "title": active[c] if c in active else ALL_CSI_TITLES.get(c, ""), "budget": rows[c]} for c in sorted(rows) if c in active]


def classify_for_job(session: Session, company_id: int, job_id: int, text: str, vendor: str = "", use_ai: bool = True) -> dict:
    """Plain-English text -> a CSI code taken from THIS JOB'S BUDGET (Auto-CSI, then narrowed to the budget).
    1. run the normal Auto-CSI; if its division is in the budget, use it.
    2. otherwise use the budgeted division whose trade words match the text best (confidence 'low' so the office checks it).
    3. otherwise 01 General Requirements when budgeted, else the biggest budget line (confidence 'low').
    A job with no budget lines keeps the plain Auto-CSI answer (in_budget False)."""
    codes = budget_codes(session, company_id, job_id)
    text = (text or "").strip()
    if use_ai:
        code, conf = auto_classify(session, company_id, text, vendor)
    else:
        res = classify_text(f"{text} {vendor or ''}".strip(), use_ai=False)
        try:
            code, conf = require_cost_code(session, company_id, res["csi_division"]), res["confidence"]
        except ValidationError:
            code, conf = require_cost_code(session, company_id, "01"), "low"
    have = {c["code"]: c for c in codes}
    if not have:
        return {"code": code, "title": CSI_TITLES.get(code, ALL_CSI_TITLES.get(code, "")), "confidence": conf, "in_budget": False,
                "reason": "This job has no budget lines yet - assigned from all CSI divisions"}
    if code in have:
        return {"code": code, "title": have[code]["title"], "confidence": conf, "in_budget": True, "reason": "Matched the job budget"}
    scores = classify_text(f"{text} {vendor or ''}".strip(), use_ai=False).get("all_scores") or {}
    best = sorted(((s, c) for c, s in scores.items() if c in have), key=lambda x: (-x[0], x[1]))
    if best:
        pick, why = best[0][1], "Closest budget code for those words (check it)"
    elif "01" in have:
        pick, why = "01", "No trade words matched a budget code - General Requirements (check it)"
    else:
        pick, why = max(have.values(), key=lambda c: (c["budget"], c["code"]))["code"], "No match in the job budget - biggest budget code used (check it)"
    return {"code": pick, "title": have[pick]["title"], "confidence": "low", "in_budget": True, "reason": why}


# ----------------------------------------------------------------------------- employees
def serialize_employee(e: m.Employee) -> dict:
    return {"id": e.id, "company_id": e.company_id, "name": e.name, "role": e.role,
            "burdened_hourly_rate": num(e.burdened_hourly_rate), "overtime_multiplier": float(e.overtime_multiplier),
            "active": e.active}


def get_employee(session: Session, company_id: int, employee_id: int) -> m.Employee:
    e = session.get(m.Employee, int(employee_id))
    if e is None or e.company_id != company_id:
        raise NotFoundError(f"Employee {employee_id} not found")
    return e


def list_employees(session: Session, company_id: int, active_only: bool = False) -> list[dict]:
    q = select(m.Employee).where(m.Employee.company_id == company_id)
    if active_only:
        q = q.where(m.Employee.active.is_(True))
    return [serialize_employee(e) for e in session.scalars(q.order_by(m.Employee.name))]


def _validate_employee_fields(data: dict) -> None:
    if "role" in data and data["role"] not in m.EMPLOYEE_ROLES:
        raise ValidationError(f"role must be one of {', '.join(m.EMPLOYEE_ROLES)}")
    if "burdened_hourly_rate" in data:
        data["burdened_hourly_rate"] = money(to_decimal(data["burdened_hourly_rate"], "burdened_hourly_rate"))
        if data["burdened_hourly_rate"] < 0:
            raise ValidationError("burdened_hourly_rate cannot be negative")
    if "overtime_multiplier" in data:
        data["overtime_multiplier"] = to_decimal(data["overtime_multiplier"], "overtime_multiplier")
        if not (Decimal("1") <= data["overtime_multiplier"] <= Decimal("3")):
            raise ValidationError("overtime_multiplier must be between 1.0 and 3.0")


def create_employee(session: Session, company_id: int, data: dict, actor: str = "unknown",
                    channel: str = "api") -> m.Employee:
    data = {k: v for k, v in data.items() if v is not None}
    if not str(data.get("name", "")).strip():
        raise ValidationError("Employee name is required")
    data.setdefault("role", "field")
    data.setdefault("overtime_multiplier", Decimal("1.5"))
    data.setdefault("burdened_hourly_rate", Decimal("0"))
    _validate_employee_fields(data)
    e = m.Employee(company_id=company_id, name=str(data["name"]).strip(), role=data["role"],
                   burdened_hourly_rate=data["burdened_hourly_rate"], overtime_multiplier=data["overtime_multiplier"],
                   active=bool(data.get("active", True)))
    session.add(e)
    session.flush()
    audit(session, company_id, "employee.create", "employee", e.id, actor, channel, serialize_employee(e))
    return e


def update_employee(session: Session, company_id: int, employee_id: int, changes: dict, actor: str = "unknown",
                    channel: str = "api") -> m.Employee:
    e = get_employee(session, company_id, employee_id)
    changes = {k: v for k, v in changes.items() if v is not None}
    _validate_employee_fields(changes)
    if "name" in changes and not str(changes["name"]).strip():
        raise ValidationError("Employee name cannot be blank")
    before = serialize_employee(e)
    for k in ("name", "role", "burdened_hourly_rate", "overtime_multiplier", "active"):
        if k in changes:
            setattr(e, k, changes[k])
    session.flush()
    audit(session, company_id, "employee.update", "employee", e.id, actor, channel,
          {"changes": changes, "before": before,
           "note": "Existing timesheets keep their snapshotted rate; new rate applies to new entries only"})
    return e


# ----------------------------------------------------------------------------- jobs
def _apply_tax(job: m.Job) -> None:
    r = calculate_ms_contractors_tax(job.pre_tax_contract_amount or 0, job.project_type)
    job.pre_tax_contract_amount = r.pre_tax_amount
    job.ms_contractors_tax = r.ms_contractors_tax
    job.total_contract_amount = r.total_with_tax


def contract_summary(session: Optional[Session], job: m.Job) -> dict:
    """Original contract + approved change orders = revised contract (MS tax recomputed on the revised total)."""
    approved = pending = Decimal("0")
    n_app = n_pend = 0
    if session is not None and job.id is not None:
        rows = session.execute(select(m.ChangeOrder.status, func.coalesce(func.sum(m.ChangeOrder.pre_tax_amount), 0),
                                      func.count()).where(m.ChangeOrder.company_id == job.company_id,
                                                          m.ChangeOrder.job_id == job.id)
                               .group_by(m.ChangeOrder.status)).all()
        for st, amt, n in rows:
            if st == "approved":
                approved, n_app = Decimal(str(amt)), n
            elif st in ("draft", "submitted"):
                pending += Decimal(str(amt))
                n_pend += n
    orig = calculate_ms_contractors_tax(job.pre_tax_contract_amount or 0, job.project_type)
    rev = calculate_ms_contractors_tax(max(Decimal(orig.pre_tax_amount) + approved, Decimal("0")), job.project_type)
    return {
        "original_pre_tax": num(orig.pre_tax_amount), "original_ms_tax": num(orig.ms_contractors_tax),
        "original_total": num(orig.total_with_tax),
        "approved_co_count": n_app, "approved_co_pre_tax": num(money(approved)),
        "approved_co_ms_tax": num(money(rev.ms_contractors_tax - orig.ms_contractors_tax)),
        "approved_co_total": num(money(rev.total_with_tax - orig.total_with_tax)),
        "revised_pre_tax": num(rev.pre_tax_amount), "revised_ms_tax": num(rev.ms_contractors_tax),
        "revised_total": num(rev.total_with_tax), "revised_ms_tax_applies": rev.taxable,
        "pending_co_count": n_pend, "pending_co_pre_tax": num(money(pending)),
    }


def serialize_job(job: m.Job) -> dict:
    from sqlalchemy.orm import object_session
    r = calculate_ms_contractors_tax(job.pre_tax_contract_amount or 0, job.project_type)
    cs = contract_summary(object_session(job), job)
    return {
        "id": job.id, "company_id": job.company_id, "job_number": job.job_number, "name": job.name,
        "client_name": job.client_name, "city_state": job.city_state, "project_type": job.project_type,
        "status": job.status, "jobtread_job_id": job.jobtread_job_id,
        "site_lat": job.site_lat, "site_lng": job.site_lng,
        "geofence_radius_ft": job.geofence_radius_ft or geofence.DEFAULT_RADIUS_FT,
        "has_geofence": job.site_lat is not None and job.site_lng is not None,
        "pre_tax_contract_amount": num(job.pre_tax_contract_amount),
        "ms_contractors_tax": num(job.ms_contractors_tax),
        "total_contract_amount": num(job.total_contract_amount),
        "ms_tax_applies": r.taxable, "ms_tax_note": r.reason,
        "approved_co_count": cs["approved_co_count"], "approved_co_pre_tax": cs["approved_co_pre_tax"],
        "revised_pre_tax_contract": cs["revised_pre_tax"], "revised_ms_contractors_tax": cs["revised_ms_tax"],
        "revised_total_contract": cs["revised_total"], "pending_co_count": cs["pending_co_count"],
        "pending_co_pre_tax": cs["pending_co_pre_tax"],
        "created_at": _iso(job.created_at), "updated_at": _iso(job.updated_at),
    }


def get_job(session: Session, company_id: int, job_id: int) -> m.Job:
    job = session.get(m.Job, int(job_id))
    if job is None or job.company_id != company_id:      # never reveal other companies' jobs
        raise NotFoundError(f"Job {job_id} not found")
    return job


def list_jobs(session: Session, company_id: int, status: Optional[str] = None) -> list[dict]:
    q = select(m.Job).where(m.Job.company_id == company_id, m.Job.tester_user_id.is_(None))   # v8.30.0: hide tester projects
    if status:
        q = q.where(m.Job.status == status)
    return [serialize_job(j) for j in session.scalars(q.order_by(m.Job.job_number))]


def _validate_job_fields(data: dict) -> None:
    for key, lo, hi, nice in (("site_lat", -90, 90, "Latitude"), ("site_lng", -180, 180, "Longitude")):
        if data.get(key) is not None:
            try:
                v = float(data[key])
            except (TypeError, ValueError):
                raise ValidationError(f"{nice} must be a number")
            if not math.isfinite(v) or not lo <= v <= hi:
                raise ValidationError(f"{nice} must be between {lo} and {hi}")
            data[key] = v
    if data.get("geofence_radius_ft") is not None:
        try:
            r = int(data["geofence_radius_ft"])
        except (TypeError, ValueError):
            raise ValidationError("Geofence radius must be a whole number of feet")
        if not geofence.MIN_RADIUS_FT <= r <= geofence.MAX_RADIUS_FT:
            raise ValidationError(f"Geofence radius must be between {geofence.MIN_RADIUS_FT} and {geofence.MAX_RADIUS_FT} ft")
        data["geofence_radius_ft"] = r
    if "project_type" in data and data["project_type"] not in m.PROJECT_TYPES:
        raise ValidationError("project_type must be 'commercial' or 'residential'")
    if "status" in data and data["status"] not in m.JOB_STATUSES:
        raise ValidationError(f"status must be one of {', '.join(m.JOB_STATUSES)}")
    if "pre_tax_contract_amount" in data:
        data["pre_tax_contract_amount"] = money(to_decimal(data["pre_tax_contract_amount"], "pre_tax_contract_amount"))
        if data["pre_tax_contract_amount"] < 0:
            raise ValidationError("pre_tax_contract_amount cannot be negative")


def create_job(session: Session, company_id: int, data: dict, actor: str = "unknown", channel: str = "api") -> m.Job:
    data = {k: v for k, v in data.items() if v is not None}
    for req in ("job_number", "name", "project_type"):
        if not str(data.get(req, "")).strip():
            raise ValidationError(f"{req} is required")
    data.setdefault("status", "bidding")
    data.setdefault("pre_tax_contract_amount", Decimal("0"))
    _validate_job_fields(data)
    if (data.get("site_lat") is None) != (data.get("site_lng") is None):
        raise ValidationError("Send site_lat and site_lng together")
    dup = session.scalar(select(m.Job.id).where(m.Job.company_id == company_id,
                                                m.Job.job_number == str(data["job_number"]).strip()))
    if dup:
        raise ConflictError(f"Job number {data['job_number']} already exists")
    job = m.Job(company_id=company_id, job_number=str(data["job_number"]).strip(), name=str(data["name"]).strip(),
                client_name=data.get("client_name", ""), city_state=data.get("city_state", ""),
                project_type=data["project_type"], pre_tax_contract_amount=data["pre_tax_contract_amount"],
                status=data["status"], jobtread_job_id=data.get("jobtread_job_id"),
                site_lat=data.get("site_lat"), site_lng=data.get("site_lng"),
                geofence_radius_ft=data.get("geofence_radius_ft") or geofence.DEFAULT_RADIUS_FT)
    _apply_tax(job)
    session.add(job)
    session.flush()
    audit(session, company_id, "job.create", "job", job.id, actor, channel, serialize_job(job))
    return job


def update_job(session: Session, company_id: int, job_id: int, changes: dict, actor: str = "unknown",
               channel: str = "api") -> m.Job:
    job = get_job(session, company_id, job_id)
    clear_geofence = changes.get("site_lat", 1) is None and changes.get("site_lng", 1) is None    # both explicitly null
    changes = {k: v for k, v in changes.items() if v is not None}
    _validate_job_fields(changes)
    if clear_geofence:
        changes["site_lat"] = changes["site_lng"] = None
    if (changes["site_lat"] is None if "site_lat" in changes else job.site_lat is None) != \
            (changes["site_lng"] is None if "site_lng" in changes else job.site_lng is None):
        raise ValidationError("Send site_lat and site_lng together (or null for both to remove the geofence)")
    if "job_number" in changes and changes["job_number"] != job.job_number:
        dup = session.scalar(select(m.Job.id).where(m.Job.company_id == company_id,
                                                    m.Job.job_number == changes["job_number"]))
        if dup:
            raise ConflictError(f"Job number {changes['job_number']} already exists")
    for k in ("job_number", "name", "client_name", "city_state", "project_type", "pre_tax_contract_amount",
              "status", "jobtread_job_id", "site_lat", "site_lng", "geofence_radius_ft"):
        if k in changes:
            setattr(job, k, changes[k])
    _apply_tax(job)
    session.flush()
    audit(session, company_id, "job.update", "job", job.id, actor, channel, changes)
    return job


# ----------------------------------------------------------------------------- budget lines
def serialize_budget_line(b: m.JobBudgetLine) -> dict:
    return {"id": b.id, "job_id": b.job_id, "csi_code": b.csi_code, "csi_title": ALL_CSI_TITLES.get(b.csi_code, ""),
            "description": b.description, "budget_amount": num(b.budget_amount), "source": b.source}


def list_budget_lines(session: Session, company_id: int, job_id: int) -> list[dict]:
    get_job(session, company_id, job_id)
    rows = session.scalars(select(m.JobBudgetLine).where(m.JobBudgetLine.company_id == company_id,
                                                         m.JobBudgetLine.job_id == job_id)
                           .order_by(m.JobBudgetLine.csi_code, m.JobBudgetLine.id))
    return [serialize_budget_line(b) for b in rows]


def add_budget_line(session: Session, company_id: int, job_id: int, csi_code: Any, description: str,
                    budget_amount: Any, source: str = "manual", actor: str = "unknown",
                    channel: str = "api", _audit: bool = True) -> m.JobBudgetLine:
    get_job(session, company_id, job_id)
    code = require_cost_code(session, company_id, csi_code)
    amt = money(to_decimal(budget_amount, "budget_amount"))
    b = m.JobBudgetLine(company_id=company_id, job_id=job_id, csi_code=code, description=(description or "")[:300],
                        budget_amount=amt, source=source)
    session.add(b)
    session.flush()
    if _audit:
        audit(session, company_id, "budget_line.create", "job_budget_line", b.id, actor, channel,
              serialize_budget_line(b))
    return b


def get_budget_line(session: Session, company_id: int, job_id: int, line_id: int) -> m.JobBudgetLine:
    b = session.get(m.JobBudgetLine, int(line_id))
    if b is None or b.company_id != company_id or b.job_id != int(job_id):
        raise NotFoundError(f"Budget line {line_id} not found")
    return b


def update_budget_line(session: Session, company_id: int, job_id: int, line_id: int, changes: dict,
                       actor: str = "unknown", channel: str = "api") -> m.JobBudgetLine:
    b = get_budget_line(session, company_id, job_id, line_id)
    changes = {k: v for k, v in changes.items() if v is not None}
    before = serialize_budget_line(b)
    if "csi_code" in changes:
        b.csi_code = require_cost_code(session, company_id, changes["csi_code"])
    if "description" in changes:
        b.description = str(changes["description"])[:300]
    if "budget_amount" in changes:
        b.budget_amount = money(to_decimal(changes["budget_amount"], "budget_amount"))
    session.flush()
    audit(session, company_id, "budget_line.update", "job_budget_line", b.id, actor, channel,
          {"before": before, "after": serialize_budget_line(b)})
    return b


def delete_budget_line(session: Session, company_id: int, job_id: int, line_id: int, actor: str = "unknown",
                       channel: str = "api") -> dict:
    b = get_budget_line(session, company_id, job_id, line_id)
    snap = serialize_budget_line(b)
    session.delete(b)
    session.flush()
    audit(session, company_id, "budget_line.delete", "job_budget_line", int(line_id), actor, channel, snap)
    return {"deleted": True, "budget_line": snap}


def import_estimate(session: Session, company_id: int, job_id: int, lines: Iterable[dict], mode: str = "replace",
                    set_contract_from_total: bool = False, contract_amount: Any = None,
                    source: str = "estimate_import", actor: str = "unknown", channel: str = "api") -> dict:
    """Load CSI MasterFormat line items as the job budget. mode='replace' clears existing budget lines first."""
    job = get_job(session, company_id, job_id)
    if mode not in ("replace", "append"):
        raise ValidationError("mode must be 'replace' or 'append'")
    lines = list(lines)
    if not lines:
        raise ValidationError("Estimate has no line items")
    prepared = []
    for i, ln in enumerate(lines, start=1):
        try:
            code = require_cost_code(session, company_id, ln.get("csi_code"))
        except ValidationError as exc:
            raise ValidationError(f"Line {i}: {exc}")
        prepared.append((code, str(ln.get("description") or "")[:300], money(to_decimal(ln.get("amount"), f"line {i} amount"))))
    if mode == "replace":
        session.execute(delete(m.JobBudgetLine).where(m.JobBudgetLine.company_id == company_id,
                                                      m.JobBudgetLine.job_id == job.id))
    for code, desc, amt in prepared:
        session.add(m.JobBudgetLine(company_id=company_id, job_id=job.id, csi_code=code, description=desc,
                                    budget_amount=amt, source=source))
    session.flush()
    imported_total = sum((a for _, _, a in prepared), Decimal("0"))
    if contract_amount not in (None, ""):
        job.pre_tax_contract_amount = money(to_decimal(contract_amount, "contract_amount"))
        _apply_tax(job)
    elif set_contract_from_total:
        job.pre_tax_contract_amount = imported_total
        _apply_tax(job)
    by_div: dict[str, Decimal] = {}
    for code, _, amt in prepared:
        by_div[code] = by_div.get(code, Decimal("0")) + amt
    budget_total = session.scalar(select(func.coalesce(func.sum(m.JobBudgetLine.budget_amount), 0))
                                  .where(m.JobBudgetLine.company_id == company_id, m.JobBudgetLine.job_id == job.id))
    result = {
        "job_id": job.id, "mode": mode, "lines_imported": len(prepared), "imported_total": num(imported_total),
        "by_division": [{"csi_code": c, "csi_title": ALL_CSI_TITLES.get(c, ""), "amount": num(a)} for c, a in sorted(by_div.items())],
        "job_budget_total": num(Decimal(str(budget_total))), "job": serialize_job(job),
    }
    audit(session, company_id, "estimate.import", "job", job.id, actor, channel,
          {"mode": mode, "lines": len(prepared), "imported_total": str(imported_total)})
    return result


# ----------------------------------------------------------------------------- receipts
def serialize_receipt(r: m.Receipt) -> dict:
    return {
        "id": r.id, "company_id": r.company_id, "job_id": r.job_id,
        "job_name": r.job.name if r.job else None, "job_number": r.job.job_number if r.job else None,
        "csi_code": r.csi_code, "csi_title": ALL_CSI_TITLES.get(r.csi_code, ""), "csi_auto_confidence": r.csi_auto_confidence,
        "submitted_by": r.submitted_by,
        "submitted_by_user_id": r.submitted_by_user_id,
        "vendor": r.vendor, "receipt_date": r.receipt_date.isoformat(), "amount": num(r.amount),
        "payment_method": r.payment_method, "description": r.description, "has_file": bool(r.file_path),
        "file_url": f"/v1/receipts/{r.id}/file" if r.file_path else None, "status": r.status,
        "approved_by": r.approved_by, "reviewed_by": r.reviewed_by, "reviewed_at": _iso(r.reviewed_at),
        "review_note": r.review_note, "created_at": _iso(r.created_at),
        "invoice_number": r.invoice_number, "due_date": r.due_date.isoformat() if r.due_date else None,
    }


def get_receipt(session: Session, company_id: int, receipt_id: int) -> m.Receipt:
    r = session.get(m.Receipt, int(receipt_id))
    if r is None or r.company_id != company_id:
        raise NotFoundError(f"Receipt {receipt_id} not found")
    return r


def receipt_file_path(r: m.Receipt) -> Optional[Path]:
    if not r.file_path:
        return None
    p = (uploads_dir() / r.file_path).resolve()
    if uploads_dir().resolve() not in p.parents or not p.exists():
        return None
    return p


def _save_upload(company_id: int, data: bytes, filename: Optional[str], content_type: Optional[str]) -> str:
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValidationError("Receipt file is larger than 15 MB")
    if not data:
        raise ValidationError("Receipt file is empty")
    ct = (content_type or "").split(";")[0].strip().lower()
    ext = ALLOWED_UPLOADS.get(ct)
    if ext is None and filename:
        suffix = Path(filename).suffix.lower()
        if suffix in set(ALLOWED_UPLOADS.values()) | {".jpeg"}:
            ext = ".jpg" if suffix == ".jpeg" else suffix
    if ext is None:
        raise ValidationError("Receipt file must be a photo (JPG, PNG, WEBP, HEIC) or PDF")
    rel = Path(f"company_{company_id}") / "receipts" / f"{uuid.uuid4().hex}{ext}"
    dest = uploads_dir() / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return rel.as_posix()


def create_receipt(session: Session, company_id: int, *, job_id: int, csi_code: Any = None, vendor: str, amount: Any,
                   receipt_date: Any, submitted_by: str, payment_method: str = "company_card",
                   description: str = "", file_bytes: Optional[bytes] = None, file_name: Optional[str] = None,
                   content_type: Optional[str] = None, actor: Optional[str] = None, channel: str = "api",
                   status: str = "pending", submitted_by_user_id: Optional[int] = None,
                   csi_auto: Optional[str] = None) -> m.Receipt:
    job = get_job(session, company_id, job_id)
    if not (vendor or "").strip():
        raise ValidationError("vendor is required")
    auto_conf = None
    if csi_code is None or str(csi_code).strip() == "":
        code, auto_conf = auto_classify(session, company_id, description or "", vendor)
    else:
        code = require_cost_code(session, company_id, csi_code)
        auto_conf = csi_auto                        # field app: the suggested code the worker kept stays tagged Auto-CSI
    amt = money(to_decimal(amount, "amount"))
    if amt == 0:
        raise ValidationError("amount cannot be zero (use a negative amount for returns/credits)")
    pm = (payment_method or "company_card").strip().lower()
    if pm not in m.PAYMENT_METHODS:
        raise ValidationError(f"payment_method must be one of {', '.join(m.PAYMENT_METHODS)}")
    if status not in m.REVIEW_STATUSES:
        raise ValidationError("invalid status")
    rel = _save_upload(company_id, file_bytes, file_name, content_type) if file_bytes else None
    r = m.Receipt(company_id=company_id, job_id=job.id, csi_code=code, submitted_by=(submitted_by or "").strip()[:120],
                  vendor=vendor.strip()[:200], receipt_date=to_date(receipt_date, "receipt_date"), amount=amt,
                  payment_method=pm, description=description or "", file_path=rel, status=status,
                  submitted_by_user_id=submitted_by_user_id, csi_auto_confidence=auto_conf)
    session.add(r)
    session.flush()
    audit(session, company_id, "receipt.create", "receipt", r.id, actor or submitted_by, channel,
          {"job_id": job.id, "csi_code": code, "vendor": r.vendor, "amount": str(amt), "has_file": bool(rel),
           **({"csi_auto": auto_conf} if auto_conf else {})})
    return r


def _review(obj, status: str, reviewed_by: Optional[str], note: Optional[str]) -> None:
    if status not in m.REVIEW_STATUSES:
        raise ValidationError("status must be 'pending', 'approved' or 'flagged'")
    who = (reviewed_by or "Office").strip()[:120]
    obj.status = status
    obj.reviewed_by = who if status != "pending" else None
    obj.reviewed_at = datetime.now(timezone.utc) if status != "pending" else None
    obj.approved_by = who if status == "approved" else None
    obj.review_note = note or None


def _apply_csi_override(session: Session, company_id: int, obj, entity: str, csi_code: Any, who: str,
                        channel: str) -> Optional[dict]:
    """Reviewer picked a different CSI division: change it and leave a separate audit row. Returns {from,to} or None."""
    if csi_code is None or str(csi_code).strip() == "":
        return None
    new = require_cost_code(session, company_id, csi_code)
    if new == obj.csi_code:
        return None
    change = {"from": obj.csi_code, "to": new}
    obj.csi_code = new
    obj.csi_auto_confidence = None                          # a person has now chosen it
    session.flush()
    audit(session, company_id, f"{entity}.csi_override", entity if entity != "timesheet" else "timesheet_entry", obj.id,
          who, channel, change)
    return change


def set_receipt_status(session: Session, company_id: int, receipt_id: int, status: str,
                       reviewed_by: Optional[str] = None, note: Optional[str] = None,
                       channel: str = "api", csi_code: Any = None) -> m.Receipt:
    r = get_receipt(session, company_id, receipt_id)
    old = r.status
    _review(r, status, reviewed_by, note)
    change = _apply_csi_override(session, company_id, r, "receipt", csi_code, reviewed_by or "Office", channel)
    if status == "approved":                                 # v8.28.0: remember the vendor's confirmed cost code (suggestion only)
        try:
            from .cost_coding import learn
            with session.begin_nested():
                learn(session, company_id, r.vendor, r.csi_code, reviewed_by or "Office")
        except Exception:                                    # never block an approval on the suggestion memory
            pass
    session.flush()
    audit(session, company_id, f"receipt.{status}", "receipt", r.id, reviewed_by or "Office", channel,
          {"from": old, "to": status, "note": note, **({"csi_override": change} if change else {})})
    if status == "approved" and old != "approved":          # Phase 13: auto-push to QuickBooks AFTER commit (fail-open)
        from .qbo_sync import queue_auto_sync
        queue_auto_sync(session, company_id, "receipt", r.id)
    return r


def list_receipts(session: Session, company_id: int, job_id: Optional[int] = None, status: Optional[str] = None,
                  limit: int = 200, submitted_by_user_id: Optional[int] = None) -> list[dict]:
    q = select(m.Receipt).where(m.Receipt.company_id == company_id)
    if submitted_by_user_id is not None:
        q = q.where(m.Receipt.submitted_by_user_id == submitted_by_user_id)
    if job_id is not None:
        q = q.where(m.Receipt.job_id == job_id)
    if status:
        q = q.where(m.Receipt.status == status)
    q = q.order_by(m.Receipt.receipt_date.desc(), m.Receipt.id.desc()).limit(min(limit, 2000))
    return [serialize_receipt(r) for r in session.scalars(q)]


# ----------------------------------------------------------------------------- timesheets
def labor_cost(regular_hours: Decimal, overtime_hours: Decimal, rate: Decimal, ot_multiplier: Decimal) -> Decimal:
    """Burdened labor cost = reg x rate + OT x rate x OT multiplier (rounded to cents)."""
    return money(regular_hours * rate + overtime_hours * rate * ot_multiplier)


def serialize_timesheet(t: m.TimesheetEntry, punch: Optional[dict] = None) -> dict:
    return {
        "id": t.id, "company_id": t.company_id, "job_id": t.job_id,
        "job_name": t.job.name if t.job else None, "job_number": t.job.job_number if t.job else None,
        "csi_code": t.csi_code, "csi_title": ALL_CSI_TITLES.get(t.csi_code, ""), "csi_auto_confidence": t.csi_auto_confidence,
        "employee_id": t.employee_id,
        "employee_name": t.employee.name if t.employee else None, "work_date": t.work_date.isoformat(),
        "regular_hours": float(t.regular_hours), "overtime_hours": float(t.overtime_hours),
        "hourly_rate_snapshot": num(t.hourly_rate_snapshot),
        "overtime_multiplier_snapshot": float(t.overtime_multiplier_snapshot), "labor_cost": num(t.labor_cost),
        "notes": t.notes, "status": t.status, "approved_by": t.approved_by, "reviewed_by": t.reviewed_by,
        "reviewed_at": _iso(t.reviewed_at), "review_note": t.review_note, "created_at": _iso(t.created_at),
        "punch": punch,                       # time-clock details incl. GPS when the hours came from a punch, else None
    }


def get_timesheet(session: Session, company_id: int, entry_id: int) -> m.TimesheetEntry:
    t = session.get(m.TimesheetEntry, int(entry_id))
    if t is None or t.company_id != company_id:
        raise NotFoundError(f"Timesheet entry {entry_id} not found")
    return t


def create_timesheet(session: Session, company_id: int, *, job_id: int, csi_code: Any = None, employee_id: int,
                     work_date: Any, regular_hours: Any = 0, overtime_hours: Any = 0, notes: str = "",
                     actor: Optional[str] = None, channel: str = "api", status: str = "pending",
                     created_by_user_id: Optional[int] = None, csi_auto: Optional[str] = None) -> m.TimesheetEntry:
    job = get_job(session, company_id, job_id)
    if csi_code is None or str(csi_code).strip() == "":
        if not (notes or "").strip():
            raise ValidationError("Pick a CSI division or describe the work in the notes so it can be classified")
        code, csi_auto = auto_classify(session, company_id, notes)
    else:
        code = require_cost_code(session, company_id, csi_code)
    emp = get_employee(session, company_id, employee_id)
    if not emp.active:
        raise ValidationError(f"Employee {emp.name} is inactive")
    reg = to_decimal(regular_hours or 0, "regular_hours")
    ot = to_decimal(overtime_hours or 0, "overtime_hours")
    if reg < 0 or ot < 0:
        raise ValidationError("hours cannot be negative")
    if reg + ot == 0:
        raise ValidationError("enter regular and/or overtime hours")
    if reg + ot > 24:
        raise ValidationError("regular + overtime hours cannot exceed 24 in one day")
    if status not in m.REVIEW_STATUSES:
        raise ValidationError("invalid status")
    rate = money(emp.burdened_hourly_rate)
    mult = Decimal(emp.overtime_multiplier)
    t = m.TimesheetEntry(company_id=company_id, job_id=job.id, csi_code=code, employee_id=emp.id,
                         work_date=to_date(work_date, "work_date"), regular_hours=reg, overtime_hours=ot,
                         hourly_rate_snapshot=rate, overtime_multiplier_snapshot=mult,
                         labor_cost=labor_cost(reg, ot, rate, mult), notes=notes or "", status=status,
                         created_by_user_id=created_by_user_id, csi_auto_confidence=csi_auto)
    session.add(t)
    session.flush()
    audit(session, company_id, "timesheet.create", "timesheet_entry", t.id, actor or emp.name, channel,
          {"job_id": job.id, "employee": emp.name, "reg": str(reg), "ot": str(ot), "labor_cost": str(t.labor_cost),
           "csi_code": code, **({"csi_auto": csi_auto} if csi_auto else {})})
    return t


def set_timesheet_status(session: Session, company_id: int, entry_id: int, status: str,
                         reviewed_by: Optional[str] = None, note: Optional[str] = None,
                         channel: str = "api", csi_code: Any = None) -> m.TimesheetEntry:
    t = get_timesheet(session, company_id, entry_id)
    old = t.status
    _review(t, status, reviewed_by, note)
    change = _apply_csi_override(session, company_id, t, "timesheet", csi_code, reviewed_by or "Office", channel)
    if change:                                              # keep the punch the hours came from in step
        for punch in session.scalars(select(m.TimePunch).where(m.TimePunch.timesheet_id == t.id)):
            punch.csi_division, punch.csi_confidence = t.csi_code, "manual"
    session.flush()
    audit(session, company_id, f"timesheet.{status}", "timesheet_entry", t.id, reviewed_by or "Office", channel,
          {"from": old, "to": status, "note": note, **({"csi_override": change} if change else {})})
    if status == "approved" and old != "approved":          # Phase 13: auto-push to QuickBooks AFTER commit (fail-open)
        from .qbo_sync import queue_auto_sync
        queue_auto_sync(session, company_id, "timesheet", t.id)
    return t


def list_timesheets(session: Session, company_id: int, job_id: Optional[int] = None, status: Optional[str] = None,
                    employee_id: Optional[int] = None, limit: int = 200) -> list[dict]:
    q = select(m.TimesheetEntry).where(m.TimesheetEntry.company_id == company_id)
    if job_id is not None:
        q = q.where(m.TimesheetEntry.job_id == job_id)
    if status:
        q = q.where(m.TimesheetEntry.status == status)
    if employee_id is not None:
        q = q.where(m.TimesheetEntry.employee_id == employee_id)
    q = q.order_by(m.TimesheetEntry.work_date.desc(), m.TimesheetEntry.id.desc()).limit(min(limit, 2000))
    rows = list(session.scalars(q))
    punches: dict[int, dict] = {}
    if rows:
        from .timeclock import punch_brief
        for pu in session.scalars(select(m.TimePunch).where(m.TimePunch.timesheet_id.in_([t.id for t in rows]))):
            punches[pu.timesheet_id] = punch_brief(pu)
    return [serialize_timesheet(t, punches.get(t.id)) for t in rows]


def pending_approvals(session: Session, company_id: int, job_id: Optional[int] = None) -> dict:
    rec = list_receipts(session, company_id, job_id, "pending")
    ts = list_timesheets(session, company_id, job_id, "pending")
    return {"receipts": rec, "timesheets": ts, "counts": {"receipts": len(rec), "timesheets": len(ts),
                                                           "total": len(rec) + len(ts)}}
