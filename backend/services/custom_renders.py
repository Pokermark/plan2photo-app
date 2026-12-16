"""v8.26.1 (Phase 38, Layer 3): custom render requests - work the render service can't build (one-off features, custom geometry)
handed to Chief of Staff, who models it in Blender and delivers the finished picture back onto the job.

Flow: Ask AI says plainly the service can't build it and offers to send it -> the person taps Confirm -> a CustomRenderRequest
row (status requested) with a structured render brief (job, view, every known parameter, notes, attached reference pictures).
The app has NO outbound email, so Chief of Staff polls the authenticated list route
(GET /v1/custom-renders?status=open). Statuses: requested -> in_progress -> delivered (or cancelled).
An owner-only route uploads the finished render: it is saved into the job's photos and the request is marked delivered.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models as m
from . import operations as ops
from . import photos as photo_svc
from . import rendering

STATUSES = ("requested", "in_progress", "delivered", "cancelled")
OPEN = ("requested", "in_progress")
HANDLER = "Chief of Staff"


def _iso(d: Optional[datetime]) -> Optional[str]:
    return d.replace(tzinfo=d.tzinfo or timezone.utc).isoformat() if d else None


def serialize(r: m.CustomRenderRequest) -> dict:
    job = r.job
    return {"id": r.id, "job_id": r.job_id, "job_number": job.job_number if job else None, "job_name": job.name if job else None,
            "status": r.status, "title": r.title, "view": r.view, "scene_type": r.scene_type,
            "scene_label": rendering.SCENE_LABELS.get(r.scene_type or "", r.scene_type) if r.scene_type else None,
            "parameters": r.parameters or {}, "cannot_build": r.cannot_build or [], "notes": r.notes,
            "reference_photo_ids": r.reference_photo_ids or [],
            "reference_images": [photo_svc.image_url(i) for i in (r.reference_photo_ids or [])],
            "brief": r.brief or {}, "requested_by": r.requested_by, "channel": r.channel, "handler": HANDLER,
            "created_at": _iso(r.created_at), "updated_at": _iso(r.updated_at), "delivered_at": _iso(r.delivered_at),
            "delivered_photo_id": r.delivered_photo_id,
            "delivered_image": photo_svc.image_url(r.delivered_photo_id) if r.delivered_photo_id else None,
            "status_note": r.status_note}


def _check_req(db: Session, p, r: m.CustomRenderRequest) -> m.CustomRenderRequest:
    from . import tester_feedback
    tester_feedback.check_job_access(db, p, r.job_id)       # v8.30.0 tester isolation
    return r


def _get(db: Session, cid: int, rid: int) -> m.CustomRenderRequest:
    r = db.get(m.CustomRenderRequest, int(rid))
    if r is None or r.company_id != cid:
        raise ops.NotFoundError("Custom render request not found")
    return r


def _photos_ok(db: Session, cid: int, job_id: int, ids) -> list[int]:
    out = []
    for i in ids or []:
        try:
            ph = db.get(m.JobPhoto, int(i))
        except (TypeError, ValueError):
            continue
        if ph is not None and ph.company_id == cid and ph.job_id == job_id and ph.id not in out:
            out.append(ph.id)
    return out[:10]


def build_brief(job: m.Job, *, title: str, view: str, scene_type: Optional[str], parameters: dict, cannot_build: list, notes: str,
                photo_ids: list[int], requested_by: str) -> dict:
    return {"job": {"id": job.id, "number": job.job_number, "name": job.name},
            "what": title, "view": view or "not stated",
            "closest_service_scene": scene_type or None,
            "parameters": parameters, "cannot_build_with_the_service": cannot_build,
            "notes": notes or "", "reference_images": [photo_svc.image_url(i) for i in photo_ids],
            "requested_by": requested_by, "deliver_to": "this request (POST /v1/custom-renders/{id}/deliver) -> the job's photos",
            "stage_rule": "Chief of Staff renders a draft for review first; the Full HD final only after the client approves."}


def create(db: Session, p, actor: str, channel: str, *, job_id, title: str, view: str = "", scene_type: Optional[str] = None,
           parameters: Optional[dict] = None, cannot_build: Optional[list] = None, notes: str = "",
           reference_photo_ids: Optional[list] = None) -> dict:
    job = ops.get_job(db, p.company_id, int(job_id))
    from . import tester_feedback
    tester_feedback.check_job_access(db, p, job.id)          # v8.30.0
    title = str(title or "").strip()[:200]
    if not title:
        raise ops.ValidationError("Say what needs to be rendered")
    params = {str(k)[:60]: v for k, v in (parameters or {}).items()} if isinstance(parameters, dict) else {}
    cb = [str(x)[:200] for x in (cannot_build or [])][:20]
    ids = _photos_ok(db, p.company_id, job.id, reference_photo_ids)
    now = datetime.now(timezone.utc)
    r = m.CustomRenderRequest(company_id=p.company_id, job_id=job.id, status="requested", title=title, view=str(view or "")[:120],
                              scene_type=(scene_type or None), parameters=params, cannot_build=cb, notes=str(notes or "")[:2000],
                              reference_photo_ids=ids, requested_by=actor[:120], requested_by_user_id=getattr(p, "user_id", None),
                              channel=channel[:10], created_at=now, updated_at=now)
    r.brief = build_brief(job, title=title, view=r.view, scene_type=r.scene_type, parameters=params, cannot_build=cb,
                          notes=r.notes, photo_ids=ids, requested_by=r.requested_by)
    db.add(r)
    db.flush()
    ops.audit(db, p.company_id, "custom_render.requested", "custom_render", r.id, actor, channel,
              {"job_id": job.id, "title": title, "photo_ids": ids})
    return serialize(r)


def list_requests(db: Session, p, status: Optional[str] = None, job_id: Optional[int] = None) -> dict:
    q = select(m.CustomRenderRequest).where(m.CustomRenderRequest.company_id == p.company_id)
    if status == "open":
        q = q.where(m.CustomRenderRequest.status.in_(OPEN))
    elif status and status != "all":
        if status not in STATUSES:
            raise ops.ValidationError("status must be open, all or one of: " + ", ".join(STATUSES))
        q = q.where(m.CustomRenderRequest.status == status)
    if job_id:
        q = q.where(m.CustomRenderRequest.job_id == int(job_id))
    from . import tester_feedback
    tjobs = tester_feedback.tester_job_ids(db, p.company_id)
    if tester_feedback.is_tester(p):
        q = q.where(m.CustomRenderRequest.job_id.in_({j for j in tjobs if tester_feedback._tester_job_owner(db, p.company_id, j) == p.user_id} or {-1}))
    rows = list(db.scalars(q.order_by(m.CustomRenderRequest.id.desc()).limit(200)))
    return {"requests": [serialize(r) for r in rows], "open": sum(1 for r in rows if r.status in OPEN), "handler": HANDLER,
            "notification": "polling - the app has no outbound email; Chief of Staff checks GET /v1/custom-renders?status=open"}


def get(db: Session, p, rid: int) -> dict:
    return serialize(_check_req(db, p, _get(db, p.company_id, rid)))


def set_status(db: Session, p, actor: str, rid: int, status: str, note: Optional[str] = None) -> dict:
    r = _check_req(db, p, _get(db, p.company_id, rid))
    if status not in ("requested", "in_progress", "cancelled"):
        raise ops.ValidationError("status must be requested, in_progress or cancelled (delivered happens when the render is uploaded)")
    if r.status == "delivered":
        raise ops.ConflictError("This request was already delivered")
    r.status, r.status_note, r.updated_at = status, (str(note or "").strip()[:500] or r.status_note), datetime.now(timezone.utc)
    ops.audit(db, p.company_id, f"custom_render.{status}", "custom_render", r.id, actor, "web", {"job_id": r.job_id, "note": note})
    db.commit()
    return serialize(r)


def deliver(db: Session, p, actor: str, rid: int, data: bytes, note: Optional[str] = None) -> dict:
    """Owner only (checked by the route): the finished render goes into the job's photos and the request is delivered."""
    r = _check_req(db, p, _get(db, p.company_id, rid))
    if r.status == "cancelled":
        raise ops.ConflictError("This request was cancelled")
    img = photo_svc.decode_photo(raw=data)
    ph = photo_svc.upload(db, p, actor, job_id=r.job_id, photo=img, category="other",
                          caption=f"Rendering - custom (request #{r.id}): {r.title}"[:500])
    now = datetime.now(timezone.utc)
    r.status, r.delivered_photo_id, r.delivered_at, r.updated_at = "delivered", ph["id"], now, now
    if note:
        r.status_note = str(note).strip()[:500]
    ops.audit(db, p.company_id, "custom_render.delivered", "custom_render", r.id, actor, "web", {"job_id": r.job_id, "photo_id": ph["id"]})
    db.commit()
    return serialize(r)
