"""Phase 28 (v8.12.0): the Calhoun Field app - the small phone app for field crews (clock in / out, receipts, photos, notes).

It reuses the existing endpoints for the time clock (/v1/timeclock/*), receipts (/v1/receipts, /v1/receipts/scan) and job
photos (/v1/job-photos). This module only adds what those don't give a crew member: a slim job list (no money, no client),
short notes, and one read-only list of the caller's OWN recent entries.

A Field App Only login (see services/security.py) is refused on every route except the ones in FIELD_ONLY_ROUTES.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, defer

from .. import models as m
from ..auth import Principal
from . import field_ops, operations as ops
from . import geofence, timeclock

# (HTTP method, path pattern) a Field App Only login may call. Everything else under /v1 is refused with 403.
FIELD_ONLY_ROUTES: tuple[tuple[str, "re.Pattern[str]"], ...] = tuple((meth, re.compile(rx)) for meth, rx in (
    ("GET", r"^/v1/field/(jobs|recent|csi-suggest|my-week|daily-log)/?$"),
    ("POST", r"^/v1/field/(notes|daily-log)/?$"),
    ("GET", r"^/v1/timeclock/active/?$"),
    ("POST", r"^/v1/timeclock/clock-(in|out)/?$"),
    ("POST", r"^/v1/receipts/?$"),
    ("POST", r"^/v1/receipts/scan/?$"),
    ("POST", r"^/v1/job-photos/?$"),
    ("GET", r"^/v1/ai/providers/?$"),                       # v8.28.0: Ask AI in Calhoun Field (phone tools only - FIELD_APP_TOOLS)
    ("POST", r"^/v1/ai/(chat|confirm)/?$"),
))
MAX_NOTE = 2000
FIELD_PERMS_ANY = ("timeclock.use", "receipts.submit", "photos.upload", "dailylogs.write")


def route_allowed(method: str, path: str) -> bool:
    return any(method.upper() == meth and rx.match(path) for meth, rx in FIELD_ONLY_ROUTES)


def field_jobs(session: Session, p: Principal) -> list[dict]:
    """Jobs a crew member can clock into: active jobs (every non-completed job if none are active). Names only."""
    rows = list(session.scalars(select(m.Job).where(m.Job.company_id == p.company_id, m.Job.status == "active")
                                .order_by(m.Job.job_number)))
    if not rows:
        rows = list(session.scalars(select(m.Job).where(m.Job.company_id == p.company_id, m.Job.status != "completed")
                                    .order_by(m.Job.job_number)))
    all_codes = [{"code": c.code, "title": c.title} for c in session.scalars(
        select(m.CostCode).where(m.CostCode.company_id == p.company_id, m.CostCode.active.is_(True)).order_by(m.CostCode.code))]
    out = []
    for j in rows:
        mine = [{"code": c["code"], "title": c["title"]} for c in ops.budget_codes(session, p.company_id, j.id)]
        # site circle (for the "you are outside the job area" warning) + the cost codes a crew member may pick: the job's budget codes
        # (never any dollar amounts). A job with no budget yet offers every active division, flagged budget=False.
        out.append({"id": j.id, "job_number": j.job_number, "name": j.name, "city_state": j.city_state,
                    "site_lat": j.site_lat, "site_lng": j.site_lng, "geofence_radius_ft": geofence.job_radius_ft(j),
                    "budget": bool(mine), "codes": mine or all_codes})
    return out


def csi_suggest(session: Session, p: Principal, job_id: int, text: str, vendor: str = "") -> dict:
    """What the Auto-CSI would assign to this plain-English description, taken from the job's budget codes."""
    job = ops.get_job(session, p.company_id, job_id)
    r = ops.classify_for_job(session, p.company_id, job.id, text, vendor, use_ai=False) if (text or vendor).strip() else None
    return {"job_id": job.id, "suggestion": None if r is None else {k: r[k] for k in ("code", "title", "confidence", "in_budget", "reason")},
            "budget": bool(ops.budget_codes(session, p.company_id, job.id))}


def _iso(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def add_note(session: Session, p: Principal, actor: str, channel: str, *, job_id: int, body: str,
             client_id: Optional[str] = None) -> dict:
    text = (body or "").strip()
    if not text:
        raise ops.ValidationError("Type your note first")
    if len(text) > MAX_NOTE:
        raise ops.ValidationError(f"Notes can be up to {MAX_NOTE} characters")
    job = ops.get_job(session, p.company_id, job_id)
    cid_s = (client_id or "").strip()[:64] or None
    if cid_s:
        dup = session.scalar(select(m.FieldNote).where(m.FieldNote.company_id == p.company_id,
                             m.FieldNote.user_id == p.user_id, m.FieldNote.client_id == cid_s))
        if dup is not None:                                 # an offline re-send that already went through
            return serialize_note(dup, job)
    now = datetime.now(timezone.utc)
    who = (p.display_name or actor or "Field")[:120]
    n = m.FieldNote(company_id=p.company_id, job_id=job.id, user_id=p.user_id, author=who, body=text, client_id=cid_s)
    # The office reads notes in the job's daily log: add to today's log, or start it.
    local = now.astimezone(field_ops.LOCAL_TZ)
    day, stamp = local.date().isoformat(), local.strftime("%-I:%M %p")
    line = f"[{stamp} {who}] {text}"
    lg = session.scalar(select(m.DailyLog).where(m.DailyLog.company_id == p.company_id, m.DailyLog.job_id == job.id,
                                                 m.DailyLog.log_date == day))
    if lg is None:
        lg = m.DailyLog(company_id=p.company_id, job_id=job.id, log_date=day, created_by=who, work_completed=line,
                        weather="Clear", weather_delay=False, crew_count=0, sub_count=0)
        session.add(lg)
    else:
        lg.work_completed = ((lg.work_completed or "").rstrip() + "\n" + line).strip()
    session.flush()
    n.daily_log_id = lg.id
    session.add(n)
    try:
        session.flush()
    except IntegrityError:
        session.rollback()
        raise ops.ConflictError("That note was already sent")
    ops.audit(session, p.company_id, "field.note", "field_note", n.id, actor, channel,
              {"job_id": job.id, "daily_log_id": lg.id, "chars": len(text)})
    return serialize_note(n, job)


def serialize_note(n: m.FieldNote, job: Optional[m.Job] = None) -> dict:
    job = job or n.job
    return {"id": n.id, "job_id": n.job_id, "job_number": job.job_number if job else None, "job_name": job.name if job else None,
            "body": n.body, "created_at": _iso(n.created_at), "daily_log_id": n.daily_log_id}


def recent(session: Session, p: Principal, limit: int = 12) -> list[dict]:
    """The caller's OWN latest clock punches, receipts, photos and notes, newest first. Read only, never any pay data."""
    limit = max(1, min(int(limit or 12), 50))
    out: list[dict] = []
    if p.employee_id is not None:
        for pu in session.scalars(select(m.TimePunch).where(m.TimePunch.company_id == p.company_id,
                                  m.TimePunch.crew_member_id == p.employee_id)
                                  .order_by(m.TimePunch.clock_in_at.desc(), m.TimePunch.id.desc()).limit(limit)):
            sp = timeclock.serialize_punch(pu)
            out.append({"type": "punch", "id": pu.id, "when": sp["clock_in_at"], "job": f"{sp['job_number']} - {sp['job_name']}",
                        "clock_in_at": sp["clock_in_at"], "clock_out_at": sp["clock_out_at"], "hours": sp["worked_hours"],
                        "status": pu.status, "detail": pu.work_description})
    if p.user_id is not None:
        for r in session.scalars(select(m.Receipt).where(m.Receipt.company_id == p.company_id,
                                 m.Receipt.submitted_by_user_id == p.user_id)
                                 .order_by(m.Receipt.created_at.desc(), m.Receipt.id.desc()).limit(limit)):
            out.append({"type": "receipt", "id": r.id, "when": _iso(r.created_at), "job": f"{r.job.job_number} - {r.job.name}" if r.job else "",
                        "vendor": r.vendor, "amount": float(r.amount), "status": r.status, "detail": r.description})
        for ph in session.scalars(select(m.JobPhoto).options(defer(m.JobPhoto.photo_bytes)).where(
                m.JobPhoto.company_id == p.company_id, m.JobPhoto.uploaded_by_user_id == p.user_id)
                .order_by(m.JobPhoto.created_at.desc(), m.JobPhoto.id.desc()).limit(limit)):
            job = session.get(m.Job, ph.job_id)
            out.append({"type": "photo", "id": ph.id, "when": _iso(ph.created_at), "job": f"{job.job_number} - {job.name}" if job else "",
                        "detail": ph.caption or "", "status": "sent"})
        for n in session.scalars(select(m.FieldNote).where(m.FieldNote.company_id == p.company_id, m.FieldNote.user_id == p.user_id)
                                 .order_by(m.FieldNote.created_at.desc(), m.FieldNote.id.desc()).limit(limit)):
            job = n.job
            out.append({"type": "note", "id": n.id, "when": _iso(n.created_at), "job": f"{job.job_number} - {job.name}" if job else "",
                        "detail": n.body, "status": "sent"})
    out.sort(key=lambda x: x.get("when") or "", reverse=True)
    return out[:limit]


def my_week(session: Session, p: Principal, offset: int = 0, now: Optional[datetime] = None) -> dict:
    """v8.27.0: the caller's OWN hours for one week (Monday-Sunday, company time zone) from their clock punches.

    Hours only - never pay. A punch counts on the day it started. An open punch counts up to now. Hours over 40 in the week
    are shown as overtime (federal rule; the office still approves the real timesheet)."""
    offset = max(-12, min(int(offset or 0), 0))
    tz = timeclock._local_tz(session, p.company_id)
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(tz).date()
    start = today - timedelta(days=today.weekday()) + timedelta(weeks=offset)
    end = start + timedelta(days=7)
    lo = datetime(start.year, start.month, start.day, tzinfo=tz).astimezone(timezone.utc) - timedelta(hours=1)
    hi = datetime(end.year, end.month, end.day, tzinfo=tz).astimezone(timezone.utc) + timedelta(hours=1)
    days = [{"date": (start + timedelta(days=i)).isoformat(), "hours": 0.0, "entries": []} for i in range(7)]
    if p.employee_id is None:
        return {"week_start": start.isoformat(), "week_end": (end - timedelta(days=1)).isoformat(), "offset": offset,
                "linked": False, "days": days, "total_hours": 0.0, "regular_hours": 0.0, "overtime_hours": 0.0,
                "open_punch": False, "approved_hours": 0.0, "pending_hours": 0.0}
    q = (select(m.TimePunch).where(m.TimePunch.company_id == p.company_id, m.TimePunch.crew_member_id == p.employee_id,
                                   m.TimePunch.status != "cancelled", m.TimePunch.clock_in_at >= lo, m.TimePunch.clock_in_at < hi)
         .order_by(m.TimePunch.clock_in_at))
    ts_ids = set()
    rows = []
    for pu in session.scalars(q):
        d = timeclock._aware(pu.clock_in_at).astimezone(tz).date()
        if not (start <= d < end):
            continue
        if pu.clock_out_at:
            h = float(timeclock.worked_hours(pu) or 0)
        else:
            mins = (now - timeclock._aware(pu.clock_in_at)).total_seconds() / 60 - (pu.break_minutes or 0)
            h = max(0.0, round(mins / 60, 2))
        rows.append((d, pu, h))
        if pu.timesheet_id:
            ts_ids.add(pu.timesheet_id)
    ts_status = {}
    if ts_ids:
        ts_status = dict(session.execute(select(m.TimesheetEntry.id, m.TimesheetEntry.status)
                                         .where(m.TimesheetEntry.id.in_(ts_ids))).all())
    appr = pend = 0.0
    for d, pu, h in rows:
        i = (d - start).days
        stv = "on_clock" if not pu.clock_out_at else ts_status.get(pu.timesheet_id, "pending")
        if stv == "approved":
            appr += h
        elif stv != "on_clock":
            pend += h
        days[i]["hours"] = round(days[i]["hours"] + h, 2)
        days[i]["entries"].append({"punch_id": pu.id, "job": f"{pu.job.job_number} - {pu.job.name}" if pu.job else "",
                                   "clock_in_at": timeclock._iso(pu.clock_in_at), "clock_out_at": timeclock._iso(pu.clock_out_at),
                                   "hours": h, "status": stv, "csi_division": pu.csi_division})
    total = round(sum(x["hours"] for x in days), 2)
    reg = min(total, 40.0)
    return {"week_start": start.isoformat(), "week_end": (end - timedelta(days=1)).isoformat(), "offset": offset, "linked": True,
            "days": days, "total_hours": total, "regular_hours": round(reg, 2), "overtime_hours": round(max(0.0, total - 40.0), 2),
            "open_punch": any(not pu.clock_out_at for _d, pu, _h in rows), "approved_hours": round(appr, 2),
            "pending_hours": round(pend, 2)}


# ============================================================================= v8.28.0: daily log from the phone
WEATHER = ("Clear", "Partly Cloudy", "Cloudy", "Rain", "Storms", "Wind", "Fog", "Hot", "Cold")
_LOG_TEXT = ("work_completed", "delays_issues", "safety_notes", "materials_delivered", "visitors")


def daily_log(session: Session, p: Principal, job_id: int, day: Optional[str] = None) -> dict:
    """Today's (or day's) daily log for a job, as the crew sees it: weather, counts, the text so far and the photo count."""
    job = ops.get_job(session, p.company_id, job_id)
    d = (day or field_ops.today_local().isoformat())[:10]
    lg = session.scalar(select(m.DailyLog).where(m.DailyLog.company_id == p.company_id, m.DailyLog.job_id == job.id,
                                                 m.DailyLog.log_date == d))
    pics = field_ops.photos_by_day(session, p.company_id, job.id, d, d).get(d, [])
    base = {"job_id": job.id, "job_number": job.job_number, "job_name": job.name, "log_date": d, "photo_count": len(pics),
            "weather_choices": list(WEATHER)}
    if lg is None:
        return {**base, "exists": False, "weather": None, "temp_high_f": None, "weather_delay": False, "crew_count": None,
                "sub_count": None, **{k: "" for k in _LOG_TEXT}}
    return {**base, "exists": True, "id": lg.id, "weather": lg.weather, "temp_high_f": lg.temp_high_f,
            "weather_delay": bool(lg.weather_delay), "crew_count": lg.crew_count, "sub_count": lg.sub_count,
            **{k: getattr(lg, k) or "" for k in _LOG_TEXT}}


def save_daily_log(session: Session, p: Principal, actor: str, channel: str, data: dict) -> dict:
    """Start or add to the day's log. Weather / temperature / counts are set (latest wins); text is ADDED as a stamped line
    ("[2:15 PM Luis] ...") so two people (or an offline re-send) never wipe each other's words. Re-sending the same queued
    entry is ignored (same stamp + name + text)."""
    job = ops.get_job(session, p.company_id, int(data.get("job_id") or 0))
    who = (p.display_name or actor or "Field")[:120]
    when = None
    if data.get("logged_at"):
        try:
            when = datetime.fromisoformat(str(data["logged_at"]).replace("Z", "+00:00"))
        except ValueError:
            when = None
    when = when or datetime.now(timezone.utc)
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    local = when.astimezone(field_ops.LOCAL_TZ)
    day = str(data.get("log_date") or local.date().isoformat())[:10]
    weather = data.get("weather")
    if weather not in (None, "") and weather not in WEATHER:
        raise ops.ValidationError("Pick the weather from the list")
    nums = {}
    for k, lo, hi in (("crew_count", 0, 500), ("sub_count", 0, 500), ("temp_high_f", -20, 130)):
        v = data.get(k)
        if v in (None, ""):
            continue
        try:
            v = int(v)
        except (TypeError, ValueError):
            raise ops.ValidationError(f"{k.replace('_', ' ')} must be a whole number")
        if not lo <= v <= hi:
            raise ops.ValidationError(f"{k.replace('_', ' ')} must be between {lo} and {hi}")
        nums[k] = v
    texts = {k: " ".join(str(data.get(k) or "").split())[:MAX_NOTE] for k in _LOG_TEXT}
    if not any(texts.values()) and not nums and not weather and data.get("weather_delay") is None:
        raise ops.ValidationError("Fill in at least one thing (weather, crew count or what was done)")
    lg = session.scalar(select(m.DailyLog).where(m.DailyLog.company_id == p.company_id, m.DailyLog.job_id == job.id,
                                                 m.DailyLog.log_date == day))
    created = lg is None
    if created:
        lg = m.DailyLog(company_id=p.company_id, job_id=job.id, log_date=day, created_by=who, weather=weather or "Clear",
                        weather_delay=bool(data.get("weather_delay") or False), crew_count=nums.get("crew_count", 0),
                        sub_count=nums.get("sub_count", 0), temp_high_f=nums.get("temp_high_f"), work_completed="")
        session.add(lg)
    else:
        if weather:
            lg.weather = weather
        if data.get("weather_delay") is not None:
            lg.weather_delay = bool(data.get("weather_delay"))
        for k, v in nums.items():
            setattr(lg, k, v)
    stamp = local.strftime("%-I:%M %p")
    added = []
    for k, t in texts.items():
        if not t:
            continue
        line = f"[{stamp} {who}] {t}"
        cur = getattr(lg, k) or ""
        if line in cur:
            continue                                         # an offline re-send that already went through
        setattr(lg, k, (cur.rstrip() + "\n" + line).strip())
        added.append(k)
    session.flush()
    ops.audit(session, p.company_id, "field.daily_log", "daily_log", lg.id, actor, channel,
              {"job_id": job.id, "log_date": day, "created": created, "added": added, **nums, "weather": weather})
    return daily_log(session, p, job.id, day)
