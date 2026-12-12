"""Phase 8: subcontractor portal.

A 'subcontractor' login sees ONLY the jobs it is assigned to (SubcontractorJobAccess) and only a safe subset of each
job (no contract value, budget, costs, margins or payroll). It can upload COIs, W-9s, invoices and progress photos to
those jobs (bytes stored in the database) and see / download its OWN uploads. Office roles with subs.view see every
upload on a job; subs.manage assigns jobs.
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import auth
from .. import models as m
from ..auth import Principal
from .chat import TooLargeError, sniff_image
from .operations import NotFoundError, ServiceError, ValidationError, audit, get_job


class ForbiddenError(ServiceError):
    status_code = 403


MAX_DOC_BYTES = 10 * 1024 * 1024
DOC_TYPES = {"pdf": "application/pdf", "jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp"}
ALLOWED_MIME = set(DOC_TYPES.values())
DOC_LABELS = {"coi": "Certificate of Insurance (COI)", "w9": "W-9", "invoice": "Invoice / Pay App", "photo": "Progress Photo",
              "other": "Other"}
SAFE_JOB_KEYS = ("id", "code", "name", "city", "state", "status", "start_date", "target_end_date")


def is_sub(p: Principal) -> bool:
    return p.role == "subcontractor"


def require_sub(p: Principal) -> int:
    if not is_sub(p) or p.kind != "user" or p.user_id is None:
        raise ForbiddenError("The subcontractor portal is for subcontractor logins")
    return int(p.user_id)


def assigned_job_ids(db: Session, user_id: Optional[int], company_id: int) -> set[int]:
    if user_id is None:
        return set()
    return set(db.scalars(select(m.SubcontractorJobAccess.job_id).where(
        m.SubcontractorJobAccess.user_id == user_id, m.SubcontractorJobAccess.company_id == company_id)))


def require_assigned(db: Session, p: Principal, job_id: int) -> m.Job:
    uid = require_sub(p)
    if int(job_id) not in assigned_job_ids(db, uid, p.company_id):
        raise ForbiddenError("You are not assigned to this job")
    return get_job(db, p.company_id, job_id)


def safe_job(job: m.Job, vendor_name: str = "") -> dict:
    city, _, state = (job.city_state or "").partition(",")
    return {"id": job.id, "code": job.job_number, "name": job.name, "city": city.strip(), "state": state.strip(),
            "status": job.status, "start_date": None, "target_end_date": None, "vendor_name": vendor_name}


def my_jobs(db: Session, p: Principal) -> list[dict]:
    uid = require_sub(p)
    rows = db.scalars(select(m.SubcontractorJobAccess).where(m.SubcontractorJobAccess.user_id == uid,
                                                             m.SubcontractorJobAccess.company_id == p.company_id))
    out = [safe_job(a.job, a.vendor_name) for a in rows if a.job is not None and a.job.company_id == p.company_id]
    return sorted(out, key=lambda j: j["code"])


# ----------------------------------------------------------------------------- assignments (office)
def _sub_user(db: Session, company_id: int, user_id: int) -> m.UserAccount:
    u = auth.get_user(db, company_id, user_id)
    if u.role != "subcontractor":
        raise ValidationError(f"{u.display_name or u.username} is not a subcontractor login")
    return u


def assign_jobs(db: Session, company_id: int, user_id: int, job_ids: list[int], vendor_name: str = "",
                actor: str = "office") -> list[int]:
    _sub_user(db, company_id, user_id)
    have = assigned_job_ids(db, user_id, company_id)
    added = []
    for j in sorted({int(x) for x in job_ids}):
        get_job(db, company_id, j)                    # 404 for other companies' jobs
        if j in have:
            continue
        db.add(m.SubcontractorJobAccess(company_id=company_id, user_id=user_id, job_id=j, vendor_name=(vendor_name or "")[:200]))
        try:
            db.flush()
        except IntegrityError:                         # pragma: no cover - concurrent double assign
            db.rollback()
            continue
        added.append(j)
    if added:
        audit(db, company_id, "subportal.assign", "user_account", user_id, actor, "api", {"job_ids": added})
    return added


def unassign_job(db: Session, company_id: int, user_id: int, job_id: int, actor: str = "office") -> None:
    _sub_user(db, company_id, user_id)
    row = db.scalar(select(m.SubcontractorJobAccess).where(m.SubcontractorJobAccess.user_id == user_id,
                                                           m.SubcontractorJobAccess.job_id == int(job_id),
                                                           m.SubcontractorJobAccess.company_id == company_id))
    if row is None:
        raise NotFoundError("That subcontractor is not assigned to this job")
    db.delete(row)
    db.flush()
    audit(db, company_id, "subportal.unassign", "user_account", user_id, actor, "api", {"job_id": int(job_id)})


def list_subcontractors(db: Session, company_id: int) -> list[dict]:
    subs = db.scalars(select(m.UserAccount).where(m.UserAccount.company_id == company_id, m.UserAccount.role == "subcontractor")
                      .order_by(m.UserAccount.display_name))
    out = []
    for u in subs:
        rows = db.scalars(select(m.SubcontractorJobAccess).where(m.SubcontractorJobAccess.user_id == u.id))
        out.append({"user_id": u.id, "display_name": u.display_name, "email": u.username, "active": u.active,
                    "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None,
                    "jobs": sorted(({"job_id": a.job_id, "job_number": a.job.job_number, "name": a.job.name,
                                     "vendor_name": a.vendor_name} for a in rows if a.job), key=lambda x: x["job_number"])})
    return out


# ----------------------------------------------------------------------------- documents
def sniff_doc(data: bytes) -> Optional[str]:
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    t = sniff_image(data)
    return t if t in ALLOWED_MIME else None


def serialize_doc(d: m.SubcontractorDocument) -> dict:
    return {"id": d.id, "job_id": d.job_id, "job_number": d.job.job_number if d.job else None, "doc_type": d.doc_type,
            "doc_type_label": DOC_LABELS.get(d.doc_type, d.doc_type), "title": d.title, "notes": d.notes,
            "file_name": d.file_name, "file_mime": d.file_mime, "file_size": d.file_size, "uploader_name": d.uploader_name,
            "uploaded_by_user_id": d.uploaded_by_user_id, "created_at": d.created_at.isoformat(),
            "file_url": f"/v1/sub-docs/{d.id}/file"}


def upload_doc(db: Session, p: Principal, job_id: int, *, doc_type: str, title: str = "", notes: str = "",
               file_bytes: Optional[bytes], file_name: Optional[str], content_type: Optional[str]) -> m.SubcontractorDocument:
    uid = require_sub(p)
    job = require_assigned(db, p, job_id)
    if doc_type not in m.SUB_DOC_TYPES:
        raise ValidationError("doc_type must be one of coi, w9, invoice, photo, other")
    if not file_bytes:
        raise ValidationError("Attach the file (PDF, JPEG, PNG or WebP)")
    if len(file_bytes) > MAX_DOC_BYTES:
        raise TooLargeError("File is too large (max 10 MB)")
    declared = (content_type or "").split(";")[0].strip().lower()
    if declared not in ALLOWED_MIME:
        raise ValidationError("Only PDF, JPEG, PNG or WebP files can be uploaded")
    real = sniff_doc(file_bytes)
    if real != declared:
        raise ValidationError("That file doesn't look like a valid " + declared.split("/")[-1].upper())
    if len(title or "") > 200 or len(notes or "") > 2000:
        raise ValidationError("Title max 200 characters, notes max 2,000")
    base = (file_name or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    base = "".join(ch for ch in base if ch.isprintable() and ch not in '<>:"|?*')[:150] or f"{doc_type}.{real.split('/')[-1]}"
    d = m.SubcontractorDocument(company_id=p.company_id, job_id=job.id, uploaded_by_user_id=uid,
                                uploader_name=(p.display_name or p.username)[:120], doc_type=doc_type,
                                title=(title or "").strip() or DOC_LABELS[doc_type], notes=(notes or "").strip(),
                                file_name=base, file_mime=real, file_bytes=file_bytes, file_size=len(file_bytes))
    db.add(d)
    db.flush()
    audit(db, p.company_id, "subportal.upload", "subcontractor_document", d.id, p.display_name, "web",
          {"job_id": job.id, "doc_type": doc_type, "file_name": base, "size": len(file_bytes)})
    return d


def my_docs(db: Session, p: Principal, job_id: int) -> list[dict]:
    """A sub sees only ITS OWN uploads (other subs' W-9s / COIs on the same job are private)."""
    uid = require_sub(p)
    require_assigned(db, p, job_id)
    rows = db.scalars(select(m.SubcontractorDocument).where(m.SubcontractorDocument.job_id == int(job_id),
                                                            m.SubcontractorDocument.uploaded_by_user_id == uid)
                      .order_by(m.SubcontractorDocument.id.desc()))
    return [serialize_doc(d) for d in rows]


def job_docs(db: Session, company_id: int, job_id: int) -> list[dict]:
    get_job(db, company_id, job_id)
    rows = db.scalars(select(m.SubcontractorDocument).where(m.SubcontractorDocument.company_id == company_id,
                                                            m.SubcontractorDocument.job_id == int(job_id))
                      .order_by(m.SubcontractorDocument.id.desc()))
    return [serialize_doc(d) for d in rows]


def get_doc_for(db: Session, p: Principal, doc_id: int) -> m.SubcontractorDocument:
    d = db.get(m.SubcontractorDocument, int(doc_id))
    if d is None or d.company_id != p.company_id:
        raise NotFoundError(f"Document {doc_id} not found")
    if is_sub(p):
        uid = require_sub(p)
        if d.job_id not in assigned_job_ids(db, uid, p.company_id) or d.uploaded_by_user_id != uid:
            raise ForbiddenError("You don't have access to this document")
        return d
    if not p.can("subs.view"):
        raise ForbiddenError(f"Your role ({p.role}) is not allowed to see subcontractor documents")
    return d
