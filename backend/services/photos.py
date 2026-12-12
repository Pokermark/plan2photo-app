"""Phase 12 (v7.4.0): Job Photos - field crew snap a picture of the job and send it in; the office browses them.

Photos live in the database itself (job_photos.photo_bytes) so they survive Railway redeploys. Metadata is returned
everywhere; the bytes are only ever served by GET /v1/job-photos/{id}/image (authenticated, RBAC'd, company-isolated).
Rules: office roles (photos.view_all) see every company photo; field users only their own; subcontractors nothing
(they are also refused by the /v1 subcontractor guard). Delete: owner, PM, or the person who uploaded the photo.
"""
from __future__ import annotations

import base64
import binascii
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session, defer

from .. import models as m
from ..auth import Principal
from . import operations as ops
from .timeclock import sniff_image

MAX_PHOTO_BYTES = 10 * 1024 * 1024
CATEGORIES = ("progress", "issue", "delivery", "inspection", "safety", "before_after", "other")
DEFAULT_CATEGORY = "progress"
MAX_CAPTION = 500


class PhotoTooLarge(ops.ServiceError):
    status_code = 413


def image_url(photo_id: int) -> str:
    return f"/v1/job-photos/{photo_id}/image"


def decode_photo(raw: Optional[bytes] = None, b64: Optional[str] = None) -> tuple[bytes, str]:
    """bytes (multipart) or base64 / data-URL (JSON) -> (bytes, mime sniffed from the magic bytes). Raises on bad input."""
    if raw is None and b64:
        s = str(b64).strip()
        if s.startswith("data:") and "," in s:
            s = s.split(",", 1)[1]
        if len(s) > (MAX_PHOTO_BYTES * 4) // 3 + 16:
            raise PhotoTooLarge("That photo is too large (max 10 MB)")
        try:
            raw = base64.b64decode(s, validate=False)
        except (binascii.Error, ValueError):
            raise ops.ValidationError("The photo could not be read (bad base64)")
    if not raw:
        raise ops.ValidationError("A photo is required")
    if len(raw) > MAX_PHOTO_BYTES:
        raise PhotoTooLarge("That photo is too large (max 10 MB)")
    mime = sniff_image(raw)
    if mime is None:
        raise ops.ValidationError("The photo must be a JPEG, PNG, WebP or GIF image")
    return raw, mime


def _coord(v, lo: float, hi: float, what: str) -> Optional[float]:
    if v is None or (isinstance(v, str) and v.strip() == ""):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise ops.ValidationError(f"{what} must be a number")
    if not (lo <= f <= hi) or f != f:
        raise ops.ValidationError(f"{what} must be between {lo:g} and {hi:g}")
    return f


def serialize(ph: m.JobPhoto, job: Optional[m.Job] = None) -> dict:
    job = job or ph.job
    return {"id": ph.id, "job_id": ph.job_id, "job_name": job.name if job else None, "job_number": job.job_number if job else None,
            "uploaded_by_user_id": ph.uploaded_by_user_id, "uploaded_by_name": ph.uploaded_by_name,
            "category": ph.category, "caption": ph.caption, "lat": ph.lat, "lng": ph.lng, "photo_mime": ph.photo_mime,
            "created_at": ph.created_at.replace(tzinfo=ph.created_at.tzinfo or timezone.utc).isoformat() if ph.created_at else None,
            "image_url": image_url(ph.id)}


def upload(session: Session, p: Principal, actor_name: str, *, job_id, photo: tuple[bytes, str], category: Optional[str] = None,
           caption: Optional[str] = None, lat=None, lng=None) -> dict:
    try:
        jid = int(job_id)
    except (TypeError, ValueError):
        raise ops.ValidationError("job_id is required")
    job = ops.get_job(session, p.company_id, jid)                        # 404 for another company's job
    cat = (str(category).strip().lower() if category not in (None, "") else DEFAULT_CATEGORY)
    if cat not in CATEGORIES:
        raise ops.ValidationError("category must be one of: " + ", ".join(CATEGORIES))
    cap = (str(caption).strip() if caption not in (None, "") else "") or None
    if cap and len(cap) > MAX_CAPTION:
        raise ops.ValidationError(f"caption is too long (max {MAX_CAPTION} characters)")
    ph = m.JobPhoto(company_id=p.company_id, job_id=job.id, uploaded_by_user_id=p.user_id,
                    uploaded_by_name=(actor_name or p.display_name or "Unknown")[:120], category=cat, caption=cap,
                    photo_bytes=photo[0], photo_mime=photo[1], lat=_coord(lat, -90, 90, "lat"), lng=_coord(lng, -180, 180, "lng"))
    session.add(ph)
    session.flush()
    ops.audit(session, p.company_id, "job_photo.upload", "job_photo", ph.id, ph.uploaded_by_name, "web",
              {"job_id": job.id, "category": cat})
    return serialize(ph, job)


def _day_start(d: date) -> datetime:
    return datetime.combine(d, time.min, tzinfo=timezone.utc)


def list_photos(session: Session, p: Principal, *, job_id: Optional[int] = None, category: Optional[str] = None,
                uploaded_by_user_id: Optional[int] = None, date_from: Optional[date] = None, date_to: Optional[date] = None,
                limit: int = 100) -> list[dict]:
    if category is not None and category not in CATEGORIES:
        raise ops.ValidationError("category must be one of: " + ", ".join(CATEGORIES))
    q = select(m.JobPhoto).options(defer(m.JobPhoto.photo_bytes)).where(m.JobPhoto.company_id == p.company_id)
    if not p.can("photos.view_all"):                                      # field: only their own uploads
        if p.user_id is None:
            return []
        q = q.where(m.JobPhoto.uploaded_by_user_id == p.user_id)
    if job_id is not None:
        q = q.where(m.JobPhoto.job_id == int(job_id))
    if category:
        q = q.where(m.JobPhoto.category == category)
    if uploaded_by_user_id is not None:
        q = q.where(m.JobPhoto.uploaded_by_user_id == int(uploaded_by_user_id))
    if date_from is not None:
        q = q.where(m.JobPhoto.created_at >= _day_start(date_from))
    if date_to is not None:
        q = q.where(m.JobPhoto.created_at < _day_start(date_to) + timedelta(days=1))
    limit = max(1, min(int(limit or 100), 500))
    rows = list(session.scalars(q.order_by(m.JobPhoto.created_at.desc(), m.JobPhoto.id.desc()).limit(limit)))
    jobs = {j.id: j for j in session.scalars(select(m.Job).where(m.Job.id.in_({r.job_id for r in rows})))} if rows else {}
    return [serialize(r, jobs.get(r.job_id)) for r in rows]


def get_photo(session: Session, p: Principal, photo_id: int, with_bytes: bool = False) -> m.JobPhoto:
    """Company-isolated lookup (404 for another company's photo) + field-isolation (403 for someone else's photo)."""
    q = select(m.JobPhoto).where(m.JobPhoto.id == int(photo_id))
    if not with_bytes:
        q = q.options(defer(m.JobPhoto.photo_bytes))
    ph = session.scalars(q).first()
    if ph is None or ph.company_id != p.company_id:
        raise ops.NotFoundError(f"Photo {photo_id} not found")
    if not p.can("photos.view_all") and (p.user_id is None or ph.uploaded_by_user_id != p.user_id):
        raise PermissionError("You can only see photos you sent in")
    return ph


def delete(session: Session, p: Principal, actor_name: str, photo_id: int) -> None:
    ph = get_photo(session, p, photo_id)
    mine = p.user_id is not None and ph.uploaded_by_user_id == p.user_id
    if p.role not in ("owner", "pm") and not mine:
        raise PermissionError("Only the owner, a PM or the person who sent the photo can delete it")
    ops.audit(session, p.company_id, "job_photo.delete", "job_photo", ph.id, actor_name, "web",
              {"job_id": ph.job_id, "category": ph.category})
    session.delete(ph)
