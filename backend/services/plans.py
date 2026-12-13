"""Phase 22 (v8.7.0): Plan Room - drawing sheets per job with revision history and the PE-stamp workflow.

- Sheets: sheet number (A-101, E-202, LS-100 ...), title, discipline, Rev 0 / Rev 1 ..., optional revision label,
  stamp status (draft -> out_for_pe_stamp -> stamped_ifc -> as_built; older revisions become superseded), engineer,
  stamped date, file (PDF, DXF, DWG, PNG, JPEG, WebP).
- Uploading a sheet number that already exists on the job (matched ignoring case, spaces and dashes) adds the next
  revision: the new upload is current, every older revision flips to is_current=False and stamp_status=superseded
  (the status it had is remembered so deleting the new revision can promote the old one back exactly as it was).
- Files are written under the app's uploads directory (uploads/plans/job-<id>/...) AND kept in the database
  (plan_sheets.file_bytes) so they survive Railway redeploys; downloads are authenticated and company-isolated.
- Sub Portal: an assigned subcontractor sees ONLY current sheets that are stamped_ifc or as_built on jobs they are
  assigned to - never draft / out for stamp / superseded - and internal notes are never sent to them.
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models as m
from ..database import uploads_dir
from .field_ops import today_local
from .operations import NotFoundError, ServiceError, ValidationError, audit, get_job


class FileTooLarge(ServiceError):
    status_code = 413


DISCIPLINES = m.PLAN_DISCIPLINES
STAMP_STATUSES = m.PLAN_STAMP_STATUSES
DISCIPLINE_LABELS = {"architectural": "Architectural", "structural": "Structural", "mechanical": "Mechanical",
                     "electrical": "Electrical", "plumbing": "Plumbing", "fire_life_safety": "Fire / Life Safety",
                     "civil": "Civil", "interior": "Interior", "other": "Other"}
STAMP_LABELS = {"draft": "Draft", "out_for_pe_stamp": "Out for PE Stamp", "stamped_ifc": "Stamped - IFC",
                "as_built": "As-Built", "superseded": "Superseded"}
SUB_VISIBLE = ("stamped_ifc", "as_built")
UNSTAMPED = ("draft", "out_for_pe_stamp")
SUB_HIDDEN_KEYS = ("notes", "uploaded_by", "file_path", "prior_stamp_status")
MAX_PLAN_BYTES = 40 * 1024 * 1024
EXT_MIME = {".pdf": "application/pdf", ".dxf": "image/vnd.dxf", ".dwg": "image/vnd.dwg", ".png": "image/png",
            ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
INLINE_MIME = ("application/pdf", "image/png", "image/jpeg", "image/webp")
EDIT_FIELDS = ("title", "discipline", "stamp_status", "engineer_name", "stamped_date", "revision_label", "notes")
_DISC_ORDER = {d: i for i, d in enumerate(("civil", "architectural", "interior", "structural", "fire_life_safety", "plumbing",
                                           "mechanical", "electrical", "other"))}
_PREFIX_DISC = (("FP", "fire_life_safety"), ("FA", "fire_life_safety"), ("LS", "fire_life_safety"), ("ID", "interior"),
                ("A", "architectural"), ("S", "structural"), ("M", "mechanical"), ("E", "electrical"), ("P", "plumbing"),
                ("C", "civil"), ("I", "interior"), ("F", "fire_life_safety"))


# ----------------------------------------------------------------------------- helpers
def sheet_key(s: Any) -> str:
    return re.sub(r"[^A-Z0-9.]", "", str(s or "").upper())


def clean_sheet_number(s: Any) -> str:
    v = re.sub(r"\s+", "", str(s or "").strip().upper())
    v = re.sub(r"[^A-Z0-9.\-_/]", "", v)[:40]
    if not v or not sheet_key(v):
        raise ValidationError("sheet_number is required (e.g. A-101, E-202, LS-100)")
    return v


def guess_discipline(sheet_number: str) -> str:
    head = re.match(r"[A-Z]+", sheet_number.upper())
    letters = head.group(0) if head else ""
    for pre, disc in _PREFIX_DISC:
        if letters.startswith(pre) and (len(pre) > 1 or len(letters) <= 2):
            return disc
    return "other"


def _choice(v: Any, allowed: tuple, field: str) -> str:
    s = str(v or "").strip().lower().replace("-", "_").replace(" ", "_")
    s = {"fire": "fire_life_safety", "life_safety": "fire_life_safety", "fls": "fire_life_safety", "arch": "architectural",
         "mep": "mechanical", "ifc": "stamped_ifc", "stamped": "stamped_ifc", "out_for_stamp": "out_for_pe_stamp",
         "asbuilt": "as_built"}.get(s, s)
    if s not in allowed:
        raise ValidationError(f"{field} must be one of: {', '.join(allowed)}")
    return s


def _date(v: Any) -> Optional[str]:
    if v in (None, ""):
        return None
    s = str(v).strip()[:10]
    try:
        return datetime.strptime(s, "%Y-%m-%d").date().isoformat()
    except ValueError:
        raise ValidationError("stamped_date must be a date (YYYY-MM-DD)")


def _txt(v: Any, mx: int) -> Optional[str]:
    s = str(v if v is not None else "").strip()
    return s[:mx] or None


def safe_filename(name: str) -> str:
    base = Path(str(name or "").replace("\\", "/")).name
    base = re.sub(r"[^A-Za-z0-9._\- ]+", "_", base).strip(" .")
    return (base or "sheet")[:160]


def sniff_plan(data: bytes, ext: str) -> Optional[str]:
    """Magic-byte check that the bytes really are the kind of file the extension says. -> mime or None."""
    head = data[:16]
    if ext == ".pdf":
        return "application/pdf" if data[:1024].lstrip().startswith(b"%PDF-") else None
    if ext == ".png":
        return "image/png" if head.startswith(b"\x89PNG\r\n\x1a\n") else None
    if ext in (".jpg", ".jpeg"):
        return "image/jpeg" if head.startswith(b"\xff\xd8\xff") else None
    if ext == ".webp":
        return "image/webp" if head[:4] == b"RIFF" and head[8:12] == b"WEBP" else None
    if ext == ".dwg":
        return "image/vnd.dwg" if re.match(rb"AC1\d{3}", head) else None
    if ext == ".dxf":
        if data.startswith(b"AutoCAD Binary DXF"):
            return "image/vnd.dxf"
        sample = data[:65536]
        if b"\x00" in sample:
            return None
        txt = sample.decode("latin-1").upper()
        return "image/vnd.dxf" if "SECTION" in txt and ("ENTITIES" in txt or "HEADER" in txt) else None
    return None


def _iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat() if dt else None


def serialize(s: m.PlanSheet, revision_count: Optional[int] = None, job: Optional[m.Job] = None) -> dict:
    job = job or s.job
    stamped = s.stamp_status in SUB_VISIBLE
    if s.stamp_status == "stamped_ifc":
        badge = "STAMPED - IFC"
    elif s.stamp_status == "as_built":
        badge = "AS-BUILT"
    elif s.stamp_status == "superseded":
        badge = "SUPERSEDED - DO NOT USE"
    else:
        badge = "UNSTAMPED - NOT FOR CONSTRUCTION"
    return {"id": s.id, "company_id": s.company_id, "job_id": s.job_id,
            "job_number": job.job_number if job else None, "job_name": job.name if job else None,
            "sheet_number": s.sheet_number, "title": s.title, "discipline": s.discipline,
            "discipline_label": DISCIPLINE_LABELS.get(s.discipline, s.discipline),
            "revision_number": s.revision_number, "revision_display": f"Rev {s.revision_number}",
            "revision_label": s.revision_label, "stamp_status": s.stamp_status,
            "stamp_status_label": STAMP_LABELS.get(s.stamp_status, s.stamp_status), "status_badge": badge,
            "is_stamped": stamped, "not_for_construction": not stamped,
            "engineer_name": s.engineer_name, "stamped_date": s.stamped_date, "file_name": s.file_name,
            "file_path": s.file_path, "mime_type": s.mime_type, "file_size_bytes": s.file_size_bytes,
            "is_current": bool(s.is_current), "notes": s.notes, "uploaded_by": s.uploaded_by,
            "prior_stamp_status": s.prior_stamp_status,
            "revision_count": revision_count, "file_url": f"/v1/plans/{s.id}/file",
            "created_at": _iso(s.created_at), "updated_at": _iso(s.updated_at)}


def _sort_key(s: m.PlanSheet):
    nums = [int(x) for x in re.findall(r"\d+", s.sheet_number)] or [0]
    return (_DISC_ORDER.get(s.discipline, 99), re.sub(r"[^A-Z]", "", s.sheet_number.upper()), nums, -s.revision_number)


def _job_sheets(session: Session, company_id: int, job_id: int) -> list[m.PlanSheet]:
    return list(session.scalars(select(m.PlanSheet).where(m.PlanSheet.company_id == company_id,
                                                          m.PlanSheet.job_id == job_id)))


def get_sheet(session: Session, company_id: int, sheet_id: int) -> m.PlanSheet:
    s = session.get(m.PlanSheet, int(sheet_id))
    if s is None or s.company_id != company_id:
        raise NotFoundError(f"Plan sheet {sheet_id} not found")
    return s


def kpis(rows: list[m.PlanSheet]) -> dict:
    cur = [r for r in rows if r.is_current]
    count = lambda st: sum(1 for r in cur if r.stamp_status == st)  # noqa: E731
    return {"current_count": len(cur), "stamped_ifc_count": count("stamped_ifc"),
            "out_for_stamp_count": count("out_for_pe_stamp"), "draft_count": count("draft"),
            "as_built_count": count("as_built"), "unstamped_count": count("draft") + count("out_for_pe_stamp"),
            "total_revisions": len(rows)}


# ----------------------------------------------------------------------------- list / read
def list_plans(session: Session, company_id: int, job_id: int, include_history: bool = False,
               discipline: Optional[str] = None, stamp_status: Optional[str] = None) -> dict:
    job = get_job(session, company_id, job_id)
    rows = _job_sheets(session, company_id, job.id)
    counts: dict[str, int] = {}
    for r in rows:
        counts[sheet_key(r.sheet_number)] = counts.get(sheet_key(r.sheet_number), 0) + 1
    sel = rows if include_history else [r for r in rows if r.is_current]
    if discipline:
        d = _choice(discipline, DISCIPLINES, "discipline")
        sel = [r for r in sel if r.discipline == d]
    if stamp_status:
        st = _choice(stamp_status, STAMP_STATUSES, "stamp_status")
        sel = [r for r in sel if r.stamp_status == st]
    sel.sort(key=_sort_key)
    return {"job": {"id": job.id, "job_number": job.job_number, "name": job.name},
            "include_history": include_history, "summary": kpis(rows),
            "sheets": [serialize(r, counts.get(sheet_key(r.sheet_number), 1), job) for r in sel],
            "disciplines": [{"value": d, "label": DISCIPLINE_LABELS[d]} for d in DISCIPLINES],
            "stamp_statuses": [{"value": s, "label": STAMP_LABELS[s]} for s in STAMP_STATUSES]}


def sheet_json(session: Session, s: m.PlanSheet) -> dict:
    n = sum(1 for r in _job_sheets(session, s.company_id, s.job_id) if sheet_key(r.sheet_number) == sheet_key(s.sheet_number))
    return serialize(s, n)


# ----------------------------------------------------------------------------- upload / revise
def _store(company_id: int, job_id: int, name: str, data: bytes) -> str:
    rel = f"plans/company-{company_id}/job-{job_id}/{uuid.uuid4().hex[:12]}-{name}"
    try:
        dest = (uploads_dir() / rel).resolve()
        if uploads_dir().resolve() in dest.parents:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
    except OSError:
        pass                         # the database copy is authoritative
    return rel


def file_on_disk(s: m.PlanSheet) -> Optional[Path]:
    if not s.file_path:
        return None
    root = uploads_dir().resolve()
    p = (root / s.file_path).resolve()
    return p if root in p.parents and p.is_file() else None


def file_bytes(session: Session, s: m.PlanSheet) -> bytes:
    if s.file_bytes:
        return s.file_bytes
    p = file_on_disk(s)
    if p is None:
        raise NotFoundError("The file for this sheet is no longer available - upload it again")
    return p.read_bytes()


def upload_sheet(session: Session, company_id: int, job_id: int, data: dict, filename: str, content: bytes,
                 actor: str = "Office", channel: str = "api") -> m.PlanSheet:
    job = get_job(session, company_id, job_id)
    number = clean_sheet_number(data.get("sheet_number"))
    if not content:
        raise ValidationError("A drawing file is required")
    if len(content) > MAX_PLAN_BYTES:
        raise FileTooLarge("That file is too large (max 40 MB per sheet)")
    name = safe_filename(filename)
    ext = Path(name).suffix.lower()
    if ext not in EXT_MIME:
        raise ValidationError("Plan sheets must be PDF, DXF, DWG, PNG, JPG or WebP files")
    mime = sniff_plan(content, ext)
    if mime is None:
        raise ValidationError(f"That file does not look like a valid {ext[1:].upper()} file")
    key = sheet_key(number)
    prior = sorted([r for r in _job_sheets(session, company_id, job.id) if sheet_key(r.sheet_number) == key],
                   key=lambda r: r.revision_number)
    latest = prior[-1] if prior else None
    disc = _choice(data["discipline"], DISCIPLINES, "discipline") if data.get("discipline") else \
        (latest.discipline if latest else guess_discipline(number))
    status = _choice(data["stamp_status"], STAMP_STATUSES, "stamp_status") if data.get("stamp_status") else "draft"
    if status == "superseded":
        raise ValidationError("A new upload can't start out superseded")
    title = _txt(data.get("title"), 200) or (latest.title if latest else "") or number
    s = m.PlanSheet(company_id=company_id, job_id=job.id, sheet_number=latest.sheet_number if latest else number,
                    title=title, discipline=disc, revision_number=(latest.revision_number + 1) if latest else 0,
                    revision_label=_txt(data.get("revision_label"), 120), stamp_status=status,
                    engineer_name=_txt(data.get("engineer_name"), 200) or (latest.engineer_name if latest else None),
                    stamped_date=_date(data.get("stamped_date")), file_name=name, mime_type=mime,
                    file_size_bytes=len(content), file_bytes=content, is_current=True,
                    notes=_txt(data.get("notes"), 4000), uploaded_by=(actor or "Office")[:120])
    if status == "stamped_ifc" and not s.stamped_date:
        s.stamped_date = today_local().isoformat()
    for r in prior:
        if r.is_current:
            r.is_current = False
            if r.stamp_status != "superseded":
                r.prior_stamp_status, r.stamp_status = r.stamp_status, "superseded"
    s.file_path = _store(company_id, job.id, name, content)
    session.add(s)
    session.flush()
    audit(session, company_id, "plan_sheet.upload", "plan_sheet", s.id, actor, channel,
          {"job_id": job.id, "sheet_number": s.sheet_number, "revision": s.revision_number, "stamp_status": status,
           "file_name": name, "bytes": len(content)})
    return s


def update_sheet(session: Session, company_id: int, sheet_id: int, changes: dict, actor: str = "Office",
                 channel: str = "api") -> m.PlanSheet:
    s = get_sheet(session, company_id, sheet_id)
    bad = [k for k in changes if k not in EDIT_FIELDS]
    if bad:
        raise ValidationError(f"Can't change: {', '.join(bad)}")
    if "title" in changes:
        t = _txt(changes["title"], 200)
        if not t:
            raise ValidationError("title can't be blank")
        s.title = t
    if changes.get("discipline") is not None:
        s.discipline = _choice(changes["discipline"], DISCIPLINES, "discipline")
    for f, mx in (("engineer_name", 200), ("revision_label", 120), ("notes", 4000)):
        if f in changes:
            setattr(s, f, _txt(changes[f], mx))
    if "stamped_date" in changes:
        s.stamped_date = _date(changes["stamped_date"])
    if changes.get("stamp_status") is not None:
        st = _choice(changes["stamp_status"], STAMP_STATUSES, "stamp_status")
        if st == "superseded" and s.is_current:
            raise ValidationError("Upload a new revision to supersede the current sheet")
        if not s.is_current and st != s.stamp_status:
            raise ValidationError("Only the current revision's stamp status can change - older revisions stay superseded")
        s.stamp_status = st
    if s.stamp_status == "stamped_ifc" and not s.stamped_date:
        s.stamped_date = today_local().isoformat()
    s.updated_at = datetime.now().astimezone()
    session.flush()
    audit(session, company_id, "plan_sheet.update", "plan_sheet", s.id, actor, channel, dict(changes))
    return s


def delete_sheet(session: Session, company_id: int, sheet_id: int, actor: str = "Office", channel: str = "api") -> dict:
    s = get_sheet(session, company_id, sheet_id)
    promoted = None
    if s.is_current:
        rest = sorted([r for r in _job_sheets(session, company_id, s.job_id)
                       if r.id != s.id and sheet_key(r.sheet_number) == sheet_key(s.sheet_number)],
                      key=lambda r: r.revision_number)
        if rest:
            nxt = rest[-1]
            nxt.is_current = True
            if nxt.stamp_status == "superseded":
                nxt.stamp_status = nxt.prior_stamp_status if nxt.prior_stamp_status in STAMP_STATUSES and \
                    nxt.prior_stamp_status != "superseded" else "draft"
            nxt.prior_stamp_status = None
            promoted = nxt.id
    disk = file_on_disk(s)
    info = {"job_id": s.job_id, "sheet_number": s.sheet_number, "revision": s.revision_number, "promoted_id": promoted}
    session.delete(s)
    session.flush()
    if disk is not None:
        try:
            disk.unlink()
        except OSError:
            pass
    audit(session, company_id, "plan_sheet.delete", "plan_sheet", sheet_id, actor, channel, info)
    return {"deleted": True, "id": sheet_id, "promoted_id": promoted}


# ----------------------------------------------------------------------------- sub portal
def sub_visible(s: m.PlanSheet, job_ids: set[int]) -> bool:
    return bool(s.is_current) and s.stamp_status in SUB_VISIBLE and s.job_id in job_ids


def sub_serialize(s: m.PlanSheet) -> dict:
    d = {k: v for k, v in serialize(s).items() if k not in SUB_HIDDEN_KEYS}
    d["file_url"] = f"/v1/subportal/plans/{s.id}/file"
    return d


def sub_plans(session: Session, company_id: int, job_ids: set[int], job_id: Optional[int] = None) -> dict:
    from .subportal import ForbiddenError
    if job_id is not None and int(job_id) not in job_ids:
        raise ForbiddenError("You are not assigned to this job")
    want = {int(job_id)} if job_id is not None else job_ids
    rows = [] if not want else list(session.scalars(select(m.PlanSheet).where(
        m.PlanSheet.company_id == company_id, m.PlanSheet.job_id.in_(want), m.PlanSheet.is_current.is_(True),
        m.PlanSheet.stamp_status.in_(SUB_VISIBLE))))
    rows.sort(key=lambda r: (r.job_id, _sort_key(r)))
    return {"sheets": [sub_serialize(r) for r in rows], "count": len(rows)}


def sub_get_sheet(session: Session, company_id: int, job_ids: set[int], sheet_id: int) -> m.PlanSheet:
    s = session.get(m.PlanSheet, int(sheet_id))
    if s is None or s.company_id != company_id or not sub_visible(s, job_ids):
        raise NotFoundError(f"Plan sheet {sheet_id} not found")
    return s


def content_disposition(s: m.PlanSheet, download: bool = False) -> str:
    name = safe_filename(s.file_name or f"{s.sheet_number}.pdf").replace('"', "")
    kind = "attachment" if download or s.mime_type not in INLINE_MIME else "inline"
    return f'{kind}; filename="{name}"'
