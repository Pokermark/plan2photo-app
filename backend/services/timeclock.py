"""Field time clock (Phase 5): clock in / out with optional GPS. Clock-out creates a PENDING timesheet entry
(burdened rate snapshot taken then), so the normal approval flow, job costing and exports just work.

A "crew member" is an Employee row. A login maps to its crew member through UserAccount.employee_id (required for
field logins); if an office login has no link we try to match by display name. Owner / PM / superintendent
(timesheets.submit_any) may clock any crew member; everyone else can only clock themselves.
Punch data never carries pay or cost fields - those only ever appear on the timesheet entry (and are stripped for field).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import models as m
from ..auth import Principal
from . import geofence
from . import operations as ops
from .csi import CSI_TITLES, classify_text

MAX_FUTURE = timedelta(minutes=5)          # tolerated device clock skew
MAX_OFFLINE_AGE = timedelta(days=14)       # an offline punch older than this is rejected
MAX_SHIFT_HOURS = 24

# ----------------------------------------------------------------------------- Phase 10: PIN + required photo
MAX_PHOTO_BYTES = 5 * 1024 * 1024
PHOTO_TYPES = ("image/jpeg", "image/png", "image/webp", "image/gif")


class ClockPinError(ops.ServiceError):
    status_code = 400


class ClockPinLocked(ops.ServiceError):
    status_code = 429


def sniff_image(data: bytes) -> Optional[str]:
    """Real image type from the magic bytes (the browser's claimed type is not trusted)."""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def decode_photo(raw: Optional[bytes] = None, b64: Optional[str] = None, which: str = "clock-in") -> Optional[tuple[bytes, str]]:
    """bytes (multipart) or base64 / data-URL (JSON) -> (bytes, sniffed mime). None when nothing was sent."""
    import base64
    import binascii
    if raw is None and b64:
        s = str(b64).strip()
        if s.startswith("data:") and "," in s:
            s = s.split(",", 1)[1]
        if len(s) > (MAX_PHOTO_BYTES * 4) // 3 + 16:
            raise ops.ValidationError(f"The {which} photo is too large (max 5 MB)")
        try:
            raw = base64.b64decode(s, validate=False)
        except (binascii.Error, ValueError):
            raise ops.ValidationError(f"The {which} photo could not be read (bad base64)")
    if not raw:
        return None
    if len(raw) > MAX_PHOTO_BYTES:
        raise ops.ValidationError(f"The {which} photo is too large (max 5 MB)")
    mime = sniff_image(raw)
    if mime is None:
        raise ops.ValidationError(f"The {which} photo must be a JPEG, PNG, WebP or GIF image")
    return raw, mime


def _require_photo(photo: Optional[tuple[bytes, str]], which: str) -> tuple[bytes, str]:
    if not photo or not photo[0]:
        raise ops.ValidationError(f"A {which} photo is required")
    return photo


def _check_pin(session: Session, p: Principal, emp: m.Employee, pin: Optional[str]) -> None:
    """Clocking YOURSELF: your own 4-digit PIN is required. A manager (timesheets.submit_any) clocking a crew member on
    their behalf may override (no PIN) - but a PIN that IS typed must be the manager's or the crew member's.
    Service / API-key callers (automation) act as the owner and skip the PIN; the photo is still required."""
    from .. import auth
    if p.kind != "user" or p.user_id is None:
        return
    me = session.get(m.UserAccount, p.user_id)
    pin = (str(pin).strip() if pin is not None else "") or None
    self_clock = p.employee_id is None or emp.id == p.employee_id
    if not self_clock:
        if pin is None:
            return                                             # manager override
        cands = [me] + list(session.scalars(select(m.UserAccount).where(
            m.UserAccount.company_id == p.company_id, m.UserAccount.employee_id == emp.id, m.UserAccount.active.is_(True))))
        if auth.pin_locked(me.id):
            raise ClockPinLocked("Too many wrong PIN attempts - wait 15 minutes")
        if any(auth.verify_pin(pin, u.clock_pin_hash) for u in cands if u is not None):
            auth.clear_pin_failures(me.id)
            return
        auth.record_pin_failure(me.id)
        raise ClockPinError("Wrong clock PIN")
    if me is None or not me.clock_pin_hash:
        raise ClockPinError("Ask your manager to set your 4-digit clock PIN in Setup > Users" if p.role == "field"
                            else "Set your 4-digit clock PIN in Setup > Users first")
    if pin is None or not auth.PIN_RE.match(pin):
        raise ClockPinError("Enter your 4-digit clock PIN")
    if auth.pin_locked(me.id):
        raise ClockPinLocked("Too many wrong PIN attempts - wait 15 minutes")
    if not auth.verify_pin(pin, me.clock_pin_hash):
        auth.record_pin_failure(me.id)
        raise ClockPinError("Wrong clock PIN")
    auth.clear_pin_failures(me.id)


def photo_url(pu: m.TimePunch, side: str) -> Optional[str]:
    mime = pu.clock_in_photo_mime if side == "in" else pu.clock_out_photo_mime
    return f"/v1/timeclock/punches/{pu.id}/photo/{side}" if mime else None


def _photo_fields(pu: m.TimePunch) -> dict:
    return {"has_clock_in_photo": bool(pu.clock_in_photo_mime), "has_clock_out_photo": bool(pu.clock_out_photo_mime),
            "clock_in_photo_url": photo_url(pu, "in"), "clock_out_photo_url": photo_url(pu, "out")}


# ----------------------------------------------------------------------------- time helpers
def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _iso(dt: Optional[datetime]) -> Optional[str]:
    return _aware(dt).astimezone(timezone.utc).isoformat() if dt else None


def _local_tz(session: Session, company_id: int):
    name = "America/Chicago"
    try:
        c = session.get(m.Company, company_id)
        name = ((c.settings or {}).get("timezone") or name) if c else name
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:                                       # noqa: BLE001 - no tz database: fall back to UTC
        return timezone.utc


def _clock_text(dt: datetime, tz) -> str:
    d = _aware(dt).astimezone(tz)
    h = d.hour % 12 or 12
    return f"{h}:{d.minute:02d} {'AM' if d.hour < 12 else 'PM'}"


def _device_time(value: Any, field: str, now: datetime) -> datetime:
    """Optional ISO timestamp from the phone (offline sync) -> aware UTC; sanity-checked."""
    if value is None or value == "":
        return now
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            raise ops.ValidationError(f"{field} must be an ISO timestamp like 2026-12-12T13:05:00Z")
    t = _aware(value).astimezone(timezone.utc)
    if t > now + MAX_FUTURE:
        raise ops.ValidationError(f"{field} is in the future - check the time on the phone")
    if t < now - MAX_OFFLINE_AGE:
        raise ops.ValidationError(f"{field} is more than {MAX_OFFLINE_AGE.days} days old - ask the office to add the hours")
    return t


# ----------------------------------------------------------------------------- serialization (no pay / cost data, ever)
def map_url(lat: Optional[float], lng: Optional[float]) -> Optional[str]:
    return None if lat is None or lng is None else f"https://maps.google.com/?q={lat:.6f},{lng:.6f}"


def _gps(lat, lng, acc) -> Optional[dict]:
    if lat is None or lng is None:
        return None
    return {"lat": lat, "lng": lng, "accuracy_m": acc, "map_url": map_url(lat, lng)}


def _geofence_fields(pu: m.TimePunch) -> dict:
    """Distance / status recorded at clock-in and clock-out (None on punches made before Phase 7)."""
    job = pu.job
    return {"clock_in_distance_ft": pu.clock_in_distance_ft, "clock_in_geofence_status": pu.clock_in_geofence_status,
            "clock_in_geofence_label": geofence.label(pu.clock_in_geofence_status, pu.clock_in_distance_ft),
            "clock_out_distance_ft": pu.clock_out_distance_ft, "clock_out_geofence_status": pu.clock_out_geofence_status,
            "clock_out_geofence_label": geofence.label(pu.clock_out_geofence_status, pu.clock_out_distance_ft),
            "geofence_radius_ft": geofence.job_radius_ft(job) if job is not None else geofence.DEFAULT_RADIUS_FT}


def _review_fields(pu: m.TimePunch) -> dict:
    """Phase 31: field-app punches outside the geofence carry the worker's excuse and wait for the office."""
    return {"clock_in_excuse": pu.clock_in_excuse, "clock_out_excuse": pu.clock_out_excuse, "needs_review": bool(pu.needs_review),
            "review_reason": pu.review_reason, "reviewed_by": pu.reviewed_by, "reviewed_at": _iso(pu.reviewed_at)}


def punch_brief(pu: m.TimePunch) -> dict:
    """The part of a punch shown next to its timesheet entry (approvals queue)."""
    return {"id": pu.id, "work_description": pu.work_description, "clock_in_at": _iso(pu.clock_in_at),
            "clock_out_at": _iso(pu.clock_out_at), "break_minutes": pu.break_minutes,
            "csi_confidence": pu.csi_confidence,
            "gps_in": _gps(pu.clock_in_lat, pu.clock_in_lng, pu.clock_in_accuracy_m),
            "gps_out": _gps(pu.clock_out_lat, pu.clock_out_lng, pu.clock_out_accuracy_m),
            **_geofence_fields(pu), **_photo_fields(pu), **_review_fields(pu)}


def worked_hours(pu: m.TimePunch) -> Optional[float]:
    if not pu.clock_out_at:
        return None
    return float(_hours(_aware(pu.clock_in_at), _aware(pu.clock_out_at), pu.break_minutes))


def serialize_punch(pu: m.TimePunch, now: Optional[datetime] = None) -> dict:
    now = now or datetime.now(timezone.utc)
    end = _aware(pu.clock_out_at) if pu.clock_out_at else now
    elapsed = max(0, int((end - _aware(pu.clock_in_at)).total_seconds() // 60))
    return {"id": pu.id, "company_id": pu.company_id, "job_id": pu.job_id,
            "job_number": pu.job.job_number if pu.job else None, "job_name": pu.job.name if pu.job else None,
            "crew_member_id": pu.crew_member_id, "crew_member_name": pu.crew_member.name if pu.crew_member else None,
            "user_id": pu.user_id, "work_description": pu.work_description, "csi_division": pu.csi_division,
            "csi_title": CSI_TITLES.get(pu.csi_division, ""), "csi_confidence": pu.csi_confidence,
            "clock_in_at": _iso(pu.clock_in_at), "clock_out_at": _iso(pu.clock_out_at), "break_minutes": pu.break_minutes,
            "clock_in_lat": pu.clock_in_lat, "clock_in_lng": pu.clock_in_lng, "clock_in_accuracy_m": pu.clock_in_accuracy_m,
            "clock_out_lat": pu.clock_out_lat, "clock_out_lng": pu.clock_out_lng, "clock_out_accuracy_m": pu.clock_out_accuracy_m,
            "gps_in": _gps(pu.clock_in_lat, pu.clock_in_lng, pu.clock_in_accuracy_m),
            "gps_out": _gps(pu.clock_out_lat, pu.clock_out_lng, pu.clock_out_accuracy_m),
            "status": pu.status, "timesheet_id": pu.timesheet_id, "elapsed_minutes": elapsed,
            "worked_hours": worked_hours(pu), "created_at": _iso(pu.created_at), **_geofence_fields(pu),
            **_photo_fields(pu), **_review_fields(pu)}


def _hours(clock_in: datetime, clock_out: datetime, break_minutes: int) -> Decimal:
    """max(0.01, round((elapsed_minutes - break_minutes) / 60, 2))"""
    elapsed_minutes = (clock_out - clock_in).total_seconds() / 60
    return Decimal(str(max(0.01, round((elapsed_minutes - break_minutes) / 60, 2))))


# ----------------------------------------------------------------------------- crew member resolution
def resolve_crew(session: Session, p: Principal, requested: Optional[int]) -> m.Employee:
    """Whose clock is it? Field/self-only roles are locked to their own crew record."""
    if requested is not None:
        if not p.can("timesheets.submit_any") and (p.employee_id is None or int(requested) != p.employee_id):
            raise PermissionError("You can only clock yourself in or out")
        return ops.get_employee(session, p.company_id, int(requested))
    if p.employee_id is not None:
        return ops.get_employee(session, p.company_id, p.employee_id)
    name = (p.display_name or "").strip().lower()
    if p.kind == "user" and name:
        rows = list(session.scalars(select(m.Employee).where(
            m.Employee.company_id == p.company_id, m.Employee.active.is_(True), func.lower(m.Employee.name) == name)))
        if len(rows) == 1:
            return rows[0]
    raise ops.ValidationError("Your login is not linked to a crew member - choose a crew member, or ask the office to link you")


def active_punch(session: Session, company_id: int, crew_member_id: int) -> Optional[m.TimePunch]:
    return session.scalar(select(m.TimePunch).where(
        m.TimePunch.company_id == company_id, m.TimePunch.crew_member_id == crew_member_id, m.TimePunch.status == "active"))


def get_punch(session: Session, company_id: int, punch_id: int) -> m.TimePunch:
    pu = session.get(m.TimePunch, int(punch_id))
    if pu is None or pu.company_id != company_id:
        raise ops.NotFoundError(f"Punch {punch_id} not found")
    return pu


def _classify(session: Session, company_id: int, text: str, job_id: Optional[int] = None) -> tuple[str, str]:
    """Plain-English description -> CSI code. With a job, the code always comes from that job's budget (when it has one)."""
    if job_id is None:
        return ops.auto_classify(session, company_id, text)
    r = ops.classify_for_job(session, company_id, job_id, text)
    return r["code"], r["confidence"]


def _manual_code(session: Session, company_id: int, job_id: int, raw: Any, budget_only: bool = False) -> str:
    """A code the worker picked by hand: must be active; in the field app it must also be one of the job's budget codes
    (when the job has a budget). The office's full time clock may still pick any division."""
    code = ops.require_cost_code(session, company_id, raw)
    have = [c["code"] for c in ops.budget_codes(session, company_id, job_id)] if budget_only else []
    if have and code not in have:
        raise ops.ValidationError(f"Cost code {code} is not in this job's budget. Pick one of: {', '.join(have)}")
    return code


GPS_NEEDED = ("Location is required to clock {w}. Turn on location (GPS) for this app in your phone settings, "
              "then try again.")
NOTE_NEEDED = ("You are outside the job-site area ({dist}). Write a short note saying why you are clocking {w} here - "
               "the office will review it.")


def _geofence_gate(job: m.Job, lat: Optional[float], lng: Optional[float], excuse: Optional[str], word: str,
                   require_gps: bool) -> tuple[str, Optional[float], Optional[str], Optional[str]]:
    """Field-app rule: a punch needs GPS, and a punch outside the job's geofence needs an excuse note.
    -> (status, distance_ft, excuse text to keep, review reason or None)."""
    note = (excuse or "").strip()[:500]
    if require_gps and (lat is None or lng is None):
        raise ops.ValidationError(GPS_NEEDED.format(w=word))
    status, dist = geofence.evaluate(job, lat, lng)
    reason = None
    if require_gps and status == "outside":
        if len(note) < 3:
            raise ops.ValidationError(NOTE_NEEDED.format(dist=geofence.format_distance(dist) + " from the job", w=word))
        reason = f"Clocked {word} outside the geofence ({geofence.format_distance(dist)} away): {note}"
    return status, dist, (note or None), reason


# ----------------------------------------------------------------------------- clock in / out
def clock_in(session: Session, p: Principal, actor: str, channel: str, *, job_id: int, work_description: str = "",
             csi_division: Any = None, lat: Optional[float] = None, lng: Optional[float] = None,
             accuracy_m: Optional[float] = None, crew_member_id: Optional[int] = None,
             clock_in_at: Any = None, pin: Optional[str] = None,
             photo: Optional[tuple[bytes, str]] = None, outside_note: Optional[str] = None,
             require_gps: bool = False) -> m.TimePunch:
    cid = p.company_id
    emp = resolve_crew(session, p, crew_member_id)
    if not emp.active:
        raise ops.ValidationError(f"{emp.name} is inactive")
    _check_pin(session, p, emp, pin)
    photo = _require_photo(photo, "clock-in")
    job = ops.get_job(session, cid, job_id)
    desc = (work_description or "").strip()[:300]
    manual = csi_division is not None and str(csi_division).strip() != ""
    if not desc and not manual:
        raise ops.ValidationError("Tell us what you are working on (or pick a CSI division)")
    existing = active_punch(session, cid, emp.id)
    if existing is not None:
        raise ops.ConflictError(f"{emp.name} is already clocked in since {_iso(existing.clock_in_at)} "
                                f"(punch #{existing.id}). Clock out first.")
    now = datetime.now(timezone.utc)
    when = _device_time(clock_in_at, "clock_in_at", now)
    g_status, g_dist, g_note, g_reason = _geofence_gate(job, lat, lng, outside_note, "in", require_gps)
    if manual:
        code, conf = _manual_code(session, cid, job.id, csi_division, require_gps), "manual"
    else:
        code, conf = _classify(session, cid, desc, job.id)
    pu = m.TimePunch(company_id=cid, job_id=job.id, crew_member_id=emp.id, user_id=p.user_id, work_description=desc,
                     csi_division=code, csi_confidence=conf, clock_in_at=when, break_minutes=0,
                     clock_in_lat=lat, clock_in_lng=lng, clock_in_accuracy_m=accuracy_m, status="active",
                     clock_in_photo_bytes=photo[0], clock_in_photo_mime=photo[1])
    pu.clock_in_geofence_status, pu.clock_in_distance_ft = g_status, g_dist          # recorded; only the field app blocks (above)
    if g_note:
        pu.clock_in_excuse = g_note
    if g_reason:
        pu.needs_review, pu.review_reason = True, g_reason
    session.add(pu)
    try:
        session.flush()
    except IntegrityError:                                   # two taps / two phones at once: the database says one active punch
        session.rollback()
        raise ops.ConflictError(f"{emp.name} is already clocked in. Clock out first.")
    ops.audit(session, cid, "timeclock.clock_in", "time_punch", pu.id, actor, channel,
              {"job_id": job.id, "crew_member": emp.name, "csi_division": code, "csi_confidence": conf,
               "gps": lat is not None, "clock_in_at": _iso(when), "by_user_id": p.user_id,
               "geofence": pu.clock_in_geofence_status, "distance_ft": pu.clock_in_distance_ft,
               **({"outside_excuse": g_note, "flagged_for_review": True} if g_reason else {})})
    return pu


def clock_out(session: Session, p: Principal, actor: str, channel: str, *, punch_id: Optional[int] = None,
              crew_member_id: Optional[int] = None, work_description: Optional[str] = None, break_minutes: int = 0,
              lat: Optional[float] = None, lng: Optional[float] = None, accuracy_m: Optional[float] = None,
              clock_out_at: Any = None, pin: Optional[str] = None,
              photo: Optional[tuple[bytes, str]] = None, outside_note: Optional[str] = None,
              require_gps: bool = False) -> tuple[m.TimePunch, m.TimesheetEntry]:
    cid = p.company_id
    if punch_id is not None:
        pu = get_punch(session, cid, punch_id)
        if not p.can("timesheets.submit_any") and pu.crew_member_id != p.employee_id:
            raise ops.NotFoundError(f"Punch {punch_id} not found")          # don't reveal other people's punches
    else:
        emp = resolve_crew(session, p, crew_member_id)
        pu = active_punch(session, cid, emp.id)
        if pu is None:
            raise ops.ConflictError(f"{emp.name} is not clocked in")
    if pu.status != "active":
        raise ops.ConflictError(f"Punch #{pu.id} is already {pu.status}")
    _check_pin(session, p, pu.crew_member, pin)
    photo = _require_photo(photo, "clock-out")
    g_status, g_dist, g_note, g_reason = _geofence_gate(pu.job, lat, lng, outside_note, "out", require_gps)
    now = datetime.now(timezone.utc)
    out_at = _device_time(clock_out_at, "clock_out_at", now)
    in_at = _aware(pu.clock_in_at)
    if out_at <= in_at:
        raise ops.ValidationError("Clock-out time must be after the clock-in time")
    new_desc = (work_description or "").strip()[:300]
    if new_desc and new_desc != pu.work_description:
        pu.work_description = new_desc
        if pu.csi_confidence != "manual":                    # re-classify unless somebody chose the division by hand
            pu.csi_division, pu.csi_confidence = _classify(session, cid, new_desc, pu.job_id)
    brk = int(break_minutes or 0)
    hours = _hours(in_at, out_at, brk)
    capped = hours > MAX_SHIFT_HOURS
    if capped:
        hours = Decimal(MAX_SHIFT_HOURS)
    tz = _local_tz(session, cid)
    parts = [pu.work_description or f"Div {pu.csi_division}",
             f"Time clock {_clock_text(in_at, tz)} - {_clock_text(out_at, tz)}"]
    if brk:
        parts.append(f"break {brk} min")
    gps_bits = []
    if pu.clock_in_lat is not None:
        gps_bits.append("in" + (f" +/-{pu.clock_in_accuracy_m:.0f} m" if pu.clock_in_accuracy_m is not None else ""))
    if lat is not None:
        gps_bits.append("out" + (f" +/-{accuracy_m:.0f} m" if accuracy_m is not None else ""))
    if gps_bits:
        parts.append("GPS captured (" + ", ".join(gps_bits) + ")")
    if capped:
        parts.append("capped at 24 h - forgot to clock out? office please check")
    flags = [x for x in (("IN: " + pu.review_reason) if pu.needs_review and pu.review_reason else None, g_reason) if x]
    if flags:
        parts.append("OFFICE REVIEW - " + " | ".join(flags))
    work_date = in_at.astimezone(tz).date()
    ts = ops.create_timesheet(
        session, cid, job_id=pu.job_id, csi_code=pu.csi_division, employee_id=pu.crew_member_id, work_date=work_date,
        regular_hours=hours, overtime_hours=0, notes=" | ".join(parts), actor=actor, channel=channel,
        created_by_user_id=p.user_id, csi_auto=None if pu.csi_confidence == "manual" else pu.csi_confidence)
    pu.clock_out_at, pu.break_minutes, pu.status, pu.timesheet_id = out_at, brk, "completed", ts.id
    pu.clock_out_photo_bytes, pu.clock_out_photo_mime = photo
    if lat is not None:
        pu.clock_out_lat, pu.clock_out_lng, pu.clock_out_accuracy_m = lat, lng, accuracy_m
    pu.clock_out_geofence_status, pu.clock_out_distance_ft = g_status, g_dist        # recorded; only the field app blocks (above)
    if g_note:
        pu.clock_out_excuse = g_note
    if g_reason:
        pu.review_reason = ((pu.review_reason + " | ") if pu.review_reason else "") + g_reason
        pu.needs_review = True
        pu.review_reason = pu.review_reason[:500]
    session.flush()
    ops.audit(session, cid, "timeclock.clock_out", "time_punch", pu.id, actor, channel,
              {"job_id": pu.job_id, "crew_member_id": pu.crew_member_id, "hours": str(hours), "break_minutes": brk,
               "csi_division": pu.csi_division, "timesheet_id": ts.id, "gps": lat is not None,
               "clock_out_at": _iso(out_at), "capped": capped, "by_user_id": p.user_id,
               "geofence": pu.clock_out_geofence_status, "distance_ft": pu.clock_out_distance_ft,
               **({"outside_excuse": g_note, "flagged_for_review": True} if g_reason else {})})
    return pu, ts


def review_punch(session: Session, p: Principal, actor: str, channel: str, punch_id: int, note: Optional[str] = None) -> m.TimePunch:
    """The office has looked at a flagged punch (outside the geofence with an excuse): clear the flag and keep who/when."""
    pu = get_punch(session, p.company_id, punch_id)
    if not pu.needs_review:
        raise ops.ConflictError("That punch is not waiting for review")
    pu.needs_review = False
    pu.reviewed_by, pu.reviewed_at = (actor or "Office")[:120], datetime.now(timezone.utc)
    ops.audit(session, p.company_id, "timeclock.review", "time_punch", pu.id, actor, channel,
              {"reason": pu.review_reason, "note": (note or "")[:300]})
    session.flush()
    return pu


# ----------------------------------------------------------------------------- queries
def list_punches(session: Session, p: Principal, *, status: Optional[str] = None, job_id: Optional[int] = None,
                 limit: int = 100, crew_member_id: Optional[int] = None, needs_review: Optional[bool] = None) -> list[m.TimePunch]:
    q = select(m.TimePunch).where(m.TimePunch.company_id == p.company_id)
    if not p.can("timeclock.view_all"):                      # field: only their own crew record
        if p.employee_id is None:
            return []
        q = q.where(m.TimePunch.crew_member_id == p.employee_id)
    elif crew_member_id is not None:
        q = q.where(m.TimePunch.crew_member_id == crew_member_id)
    if status:
        q = q.where(m.TimePunch.status == status)
    if job_id is not None:
        q = q.where(m.TimePunch.job_id == job_id)
    if needs_review:
        q = q.where(m.TimePunch.needs_review.is_(True))
    q = q.order_by(m.TimePunch.clock_in_at.desc(), m.TimePunch.id.desc()).limit(max(1, min(limit, 1000)))
    return list(session.scalars(q))


# ----------------------------------------------------------------------------- crew map (Phase 7)
def crew_map(session: Session, p: Principal, hours: int = 24) -> dict:
    """Active jobs (with geofence circles) + everyone who is clocked in now + punches from the last N hours.
    Office roles (timeclock.view_all) see the whole crew; field users only see their OWN punches (jobs are the same)."""
    hours = max(1, min(int(hours or 24), 168))
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=hours)
    jobs = [{"id": j.id, "name": j.name, "code": j.job_number, "job_number": j.job_number, "address": j.city_state,
             "site_lat": j.site_lat, "site_lng": j.site_lng, "geofence_radius_ft": geofence.job_radius_ft(j)}
            for j in session.scalars(select(m.Job).where(m.Job.company_id == p.company_id, m.Job.status == "active")
                                     .order_by(m.Job.job_number))]
    all_view = p.can("timeclock.view_all")
    q = select(m.TimePunch).where(m.TimePunch.company_id == p.company_id, m.TimePunch.status != "cancelled")
    if not all_view:
        if p.employee_id is None:
            q = q.where(m.TimePunch.id < 0)
        else:
            q = q.where(m.TimePunch.crew_member_id == p.employee_id)
    q = q.where((m.TimePunch.status == "active") | (m.TimePunch.clock_in_at >= cutoff) | (m.TimePunch.clock_out_at >= cutoff))
    rows = list(session.scalars(q.order_by(m.TimePunch.clock_in_at.desc(), m.TimePunch.id.desc()).limit(500)))
    rows.sort(key=lambda x: x.status != "active")                       # clocked-in crew first (stable, newest first inside)
    punches = []
    for pu in rows:
        end = _aware(pu.clock_out_at) if pu.clock_out_at else now
        punches.append({
            "id": pu.id, "crew_member_id": pu.crew_member_id,
            "employee_name": pu.crew_member.name if pu.crew_member else None, "job_id": pu.job_id,
            "job_name": pu.job.name if pu.job else None, "job_number": pu.job.job_number if pu.job else None,
            "status": "open" if pu.status == "active" else "closed", "work_description": pu.work_description,
            "elapsed_minutes": max(0, int((end - _aware(pu.clock_in_at)).total_seconds() // 60)),
            "clock_in_at": _iso(pu.clock_in_at), "clock_in_lat": pu.clock_in_lat, "clock_in_lng": pu.clock_in_lng,
            "clock_in_distance_ft": pu.clock_in_distance_ft, "clock_in_geofence_status": pu.clock_in_geofence_status,
            "clock_in_geofence_label": geofence.label(pu.clock_in_geofence_status, pu.clock_in_distance_ft),
            "clock_out_at": _iso(pu.clock_out_at), "clock_out_lat": pu.clock_out_lat, "clock_out_lng": pu.clock_out_lng,
            "clock_out_distance_ft": pu.clock_out_distance_ft, "clock_out_geofence_status": pu.clock_out_geofence_status,
            "clock_out_geofence_label": geofence.label(pu.clock_out_geofence_status, pu.clock_out_distance_ft),
            **_photo_fields(pu), "needs_review": bool(pu.needs_review), "review_reason": pu.review_reason})
    return {"hours": hours, "scope": "all" if all_view else "mine", "generated_at": _iso(now), "jobs": jobs,
            "punches": punches, "counts": {"open": sum(1 for x in punches if x["status"] == "open"),
                                           "outside": sum(1 for x in punches if "outside" in (x["clock_in_geofence_status"], x["clock_out_geofence_status"]))}}
