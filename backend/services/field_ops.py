"""Phase 20 (v8.5.0): daily field logs & job schedules.

- Daily logs: one log per job per day (weather, high temp, weather-delay flag, crew / sub head counts, work completed,
  deliveries, delays / issues, safety notes, visitors). Every log is returned with the jobsite photos sent in on that
  same day (JobPhoto.created_at in Gulf Coast local time - America/Chicago) as photo_count + photo_ids.
- Weekly Owner Update: branded Calhoun & Co PDF for a date range (default: the last 7 days) - job info, crew / sub
  man-days, weather delay days, a day-by-day summary, schedule progress, slip alerts, upcoming milestones, photo count.
- Job schedule: tasks and milestones with CSI division, trade / sub, start / end dates, status, % complete and an
  optional finish-to-start predecessor. KPIs (total, completed, in progress, delayed, milestones, duration-weighted
  overall %) and slip alerts: any incomplete task past its end date, or one that starts before an incomplete / delayed
  predecessor finishes.
"""
from __future__ import annotations

import io
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models as m
from .csi import ALL_CSI_TITLES
from .operations import ConflictError, NotFoundError, ValidationError, audit, get_job

try:                                                     # tzdata is in requirements.txt (slim images have no zoneinfo db)
    from zoneinfo import ZoneInfo
    LOCAL_TZ: Any = ZoneInfo("America/Chicago")
except Exception:                                        # pragma: no cover - fallback: US Central standard time
    LOCAL_TZ = timezone(timedelta(hours=-6))

LOG_FIELDS = ("log_date", "weather", "temp_high_f", "weather_delay", "crew_count", "sub_count", "work_completed",
              "materials_delivered", "delays_issues", "safety_notes", "visitors")
TASK_FIELDS = ("csi_division", "title", "assigned_trade", "start_date", "end_date", "status", "percent_complete",
               "is_milestone", "predecessor_id", "notes", "sort_order")
STATUS_LABELS = {"not_started": "Not Started", "in_progress": "In Progress", "completed": "Completed", "delayed": "Delayed"}


def today_local() -> date:
    return datetime.now(LOCAL_TZ).date()


def _d(s: Optional[str], name: str = "date") -> date:
    try:
        return date.fromisoformat(str(s))
    except (TypeError, ValueError):
        raise ValidationError(f"{name} must be YYYY-MM-DD")


def _iso(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    return dt.replace(tzinfo=dt.tzinfo or timezone.utc).isoformat()


def _local_day(dt: datetime) -> str:
    return dt.replace(tzinfo=dt.tzinfo or timezone.utc).astimezone(LOCAL_TZ).date().isoformat()


def _clean_text(v: Any) -> Optional[str]:
    if v is None:
        return None
    s = str(v).strip()
    return s or None


# ============================================================================= daily logs
def photos_by_day(session: Session, company_id: int, job_id: int, start: Optional[str] = None,
                  end: Optional[str] = None) -> dict[str, list[int]]:
    """{local YYYY-MM-DD: [photo ids]} for the job's photos (optionally only start..end, local dates)."""
    q = select(m.JobPhoto.id, m.JobPhoto.created_at).where(m.JobPhoto.company_id == company_id, m.JobPhoto.job_id == job_id)
    if start:                                            # UTC window padded a day each side, then filtered on local date
        q = q.where(m.JobPhoto.created_at >= datetime.combine(_d(start) - timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc))
    if end:
        q = q.where(m.JobPhoto.created_at < datetime.combine(_d(end) + timedelta(days=2), datetime.min.time(), tzinfo=timezone.utc))
    out: dict[str, list[int]] = defaultdict(list)
    for pid, created in session.execute(q.order_by(m.JobPhoto.created_at, m.JobPhoto.id)):
        if created is None:
            continue
        day = _local_day(created)
        if (start and day < start) or (end and day > end):
            continue
        out[day].append(pid)
    return dict(out)


def serialize_log(lg: m.DailyLog, photo_ids: Optional[list[int]] = None) -> dict:
    ids = list(photo_ids or [])
    return {"id": lg.id, "job_id": lg.job_id, "log_date": lg.log_date, "weather": lg.weather, "temp_high_f": lg.temp_high_f,
            "weather_delay": bool(lg.weather_delay), "crew_count": int(lg.crew_count or 0), "sub_count": int(lg.sub_count or 0),
            "man_days": int(lg.crew_count or 0) + int(lg.sub_count or 0),
            "work_completed": lg.work_completed or "", "materials_delivered": lg.materials_delivered,
            "delays_issues": lg.delays_issues, "safety_notes": lg.safety_notes, "visitors": lg.visitors,
            "photo_count": len(ids), "photo_ids": ids, "created_by": lg.created_by,
            "created_at": _iso(lg.created_at), "updated_at": _iso(lg.updated_at)}


def _logs_query(company_id: int, job_id: int, start: Optional[str], end: Optional[str]):
    q = select(m.DailyLog).where(m.DailyLog.company_id == company_id, m.DailyLog.job_id == job_id)
    if start:
        q = q.where(m.DailyLog.log_date >= start)
    if end:
        q = q.where(m.DailyLog.log_date <= end)
    return q


def list_logs(session: Session, company_id: int, job_id: int, start_date: Optional[str] = None,
              end_date: Optional[str] = None) -> list[dict]:
    """Newest first, each with the photos sent in from the job that day."""
    job = get_job(session, company_id, job_id)
    if start_date and end_date and start_date > end_date:
        raise ValidationError("start_date must be on or before end_date")
    rows = list(session.scalars(_logs_query(company_id, job.id, start_date, end_date)
                                .order_by(m.DailyLog.log_date.desc(), m.DailyLog.id.desc())))
    if not rows:
        return []
    pics = photos_by_day(session, company_id, job.id, rows[-1].log_date, rows[0].log_date)
    return [serialize_log(r, pics.get(r.log_date)) for r in rows]


def get_log(session: Session, company_id: int, log_id: int) -> m.DailyLog:
    lg = session.get(m.DailyLog, int(log_id))
    if lg is None or lg.company_id != company_id:
        raise NotFoundError(f"Daily log {log_id} not found")
    return lg


def _check_log(data: dict) -> None:
    if "log_date" in data:
        _d(data["log_date"], "log_date")
    for k in ("crew_count", "sub_count"):
        if k in data and data[k] is not None and int(data[k]) < 0:
            raise ValidationError(f"{k} can't be negative")
    if "work_completed" in data and not (data["work_completed"] or "").strip():
        raise ValidationError("Describe the work completed")


def _dup_log(session: Session, company_id: int, job_id: int, log_date: str, exclude_id: Optional[int] = None) -> None:
    q = select(m.DailyLog.id).where(m.DailyLog.company_id == company_id, m.DailyLog.job_id == job_id,
                                    m.DailyLog.log_date == log_date)
    if exclude_id:
        q = q.where(m.DailyLog.id != exclude_id)
    if session.scalar(q.limit(1)):
        raise ConflictError(f"There is already a daily log for this job on {log_date} - edit that one instead")


def _log_out(session: Session, lg: m.DailyLog) -> dict:
    pics = photos_by_day(session, lg.company_id, lg.job_id, lg.log_date, lg.log_date)
    return serialize_log(lg, pics.get(lg.log_date))


def create_log(session: Session, company_id: int, job_id: int, data: dict, actor: str = "Field", channel: str = "api") -> dict:
    job = get_job(session, company_id, job_id)
    data = {k: v for k, v in data.items() if k in LOG_FIELDS}
    data.setdefault("log_date", today_local().isoformat())
    _check_log(data)
    if not (data.get("work_completed") or "").strip():
        raise ValidationError("Describe the work completed")
    _dup_log(session, company_id, job.id, data["log_date"])
    lg = m.DailyLog(company_id=company_id, job_id=job.id, created_by=(actor or "")[:120] or None,
                    weather=data.get("weather") or "Clear", weather_delay=bool(data.get("weather_delay") or False),
                    crew_count=int(data.get("crew_count") or 0), sub_count=int(data.get("sub_count") or 0),
                    log_date=data["log_date"], temp_high_f=data.get("temp_high_f"),
                    work_completed=data["work_completed"].strip())
    for k in ("materials_delivered", "delays_issues", "safety_notes", "visitors"):
        setattr(lg, k, _clean_text(data.get(k)))
    session.add(lg)
    session.flush()
    audit(session, company_id, "daily_log.create", "daily_log", lg.id, actor, channel,
          {"job_id": job.id, "log_date": lg.log_date, "crew_count": lg.crew_count, "sub_count": lg.sub_count})
    return _log_out(session, lg)


def update_log(session: Session, company_id: int, log_id: int, changes: dict, actor: str = "Field", channel: str = "api") -> dict:
    lg = get_log(session, company_id, log_id)
    changes = {k: v for k, v in changes.items() if k in LOG_FIELDS}
    _check_log(changes)
    if changes.get("log_date") and changes["log_date"] != lg.log_date:
        _dup_log(session, company_id, lg.job_id, changes["log_date"], exclude_id=lg.id)
    for k, v in changes.items():
        if k in ("materials_delivered", "delays_issues", "safety_notes", "visitors"):
            v = _clean_text(v)
        elif k in ("crew_count", "sub_count"):
            v = int(v or 0)
        elif k == "weather_delay":
            v = bool(v)
        elif k == "weather":
            v = (v or "Clear")
        elif k == "work_completed":
            v = (v or "").strip()
        elif k == "log_date" and v is None:
            continue
        setattr(lg, k, v)
    session.flush()
    audit(session, company_id, "daily_log.update", "daily_log", lg.id, actor, channel, {"fields": sorted(changes)})
    return _log_out(session, lg)


def delete_log(session: Session, company_id: int, log_id: int, actor: str = "Office", channel: str = "api") -> dict:
    lg = get_log(session, company_id, log_id)
    audit(session, company_id, "daily_log.delete", "daily_log", lg.id, actor, channel, {"job_id": lg.job_id, "log_date": lg.log_date})
    session.delete(lg)
    session.flush()
    return {"deleted": True, "id": int(log_id)}


def weekly_summary(session: Session, company_id: int, job_id: int, start_date: Optional[str] = None,
                   end_date: Optional[str] = None) -> dict:
    job = get_job(session, company_id, job_id)
    end = _d(end_date, "end_date") if end_date else today_local()
    start = _d(start_date, "start_date") if start_date else end - timedelta(days=6)
    if start > end:
        raise ValidationError("start_date must be on or before end_date")
    s, e = start.isoformat(), end.isoformat()
    logs = list(session.scalars(_logs_query(company_id, job.id, s, e).order_by(m.DailyLog.log_date, m.DailyLog.id)))
    pics = photos_by_day(session, company_id, job.id, s, e)
    days = [serialize_log(lg, pics.get(lg.log_date)) for lg in logs]
    crew = sum(d["crew_count"] for d in days)
    subs = sum(d["sub_count"] for d in days)
    return {"job_id": job.id, "start_date": s, "end_date": e, "days_logged": len(days),
            "crew_man_days": crew, "sub_man_days": subs, "total_man_days": crew + subs,
            "weather_delay_days": sum(1 for d in days if d["weather_delay"]),
            "photo_count": sum(len(v) for v in pics.values()), "logs": days}


# ============================================================================= job schedule
def _span_days(t: m.ScheduleTask) -> int:
    try:
        return max((_d(t.end_date) - _d(t.start_date)).days + 1, 1)
    except ValidationError:
        return 1


def _tasks(session: Session, company_id: int, job_id: int) -> list[m.ScheduleTask]:
    return list(session.scalars(select(m.ScheduleTask).where(m.ScheduleTask.company_id == company_id,
                                                              m.ScheduleTask.job_id == job_id)
                                .order_by(m.ScheduleTask.sort_order, m.ScheduleTask.start_date, m.ScheduleTask.id)))


def get_task(session: Session, company_id: int, task_id: int) -> m.ScheduleTask:
    t = session.get(m.ScheduleTask, int(task_id))
    if t is None or t.company_id != company_id:
        raise NotFoundError(f"Schedule task {task_id} not found")
    return t


def _alerts_for(t: m.ScheduleTask, by_id: dict[int, m.ScheduleTask], today: str) -> list[dict]:
    out: list[dict] = []
    if t.status == "completed":
        return out
    if t.end_date and t.end_date < today:
        late = (_d(today) - _d(t.end_date)).days
        out.append({"task_id": t.id, "title": t.title, "type": "overdue", "days_late": late, "end_date": t.end_date,
                    "message": f"{t.title} was due {t.end_date} and is {t.percent_complete}% complete ({late} day{'s' if late != 1 else ''} late)"})
    p = by_id.get(t.predecessor_id) if t.predecessor_id else None
    if p is not None and p.status != "completed" and t.start_date and p.end_date and t.start_date < p.end_date:
        out.append({"task_id": t.id, "title": t.title, "type": "predecessor", "predecessor_id": p.id,
                    "predecessor_title": p.title, "predecessor_status": p.status, "predecessor_end_date": p.end_date,
                    "message": f"{t.title} starts {t.start_date}, before {p.title} ({STATUS_LABELS.get(p.status, p.status).lower()}) "
                               f"finishes {p.end_date}"})
    return out


def serialize_task(t: m.ScheduleTask, by_id: Optional[dict[int, m.ScheduleTask]] = None, today: Optional[str] = None) -> dict:
    by_id = by_id or {}
    today = today or today_local().isoformat()
    p = by_id.get(t.predecessor_id) if t.predecessor_id else None
    alerts = _alerts_for(t, by_id, today)
    return {"id": t.id, "job_id": t.job_id, "csi_division": t.csi_division,
            "csi_title": ALL_CSI_TITLES.get(t.csi_division, "") if t.csi_division else "",
            "title": t.title, "assigned_trade": t.assigned_trade, "start_date": t.start_date, "end_date": t.end_date,
            "duration_days": _span_days(t), "status": t.status, "status_label": STATUS_LABELS.get(t.status, t.status),
            "percent_complete": int(t.percent_complete or 0), "is_milestone": bool(t.is_milestone),
            "predecessor_id": t.predecessor_id, "predecessor_title": p.title if p else None,
            "notes": t.notes, "sort_order": int(t.sort_order or 0),
            "is_overdue": any(a["type"] == "overdue" for a in alerts),
            "is_blocked": any(a["type"] == "predecessor" for a in alerts),
            "created_by": t.created_by, "created_at": _iso(t.created_at), "updated_at": _iso(t.updated_at)}


def schedule(session: Session, company_id: int, job_id: int, as_of: Optional[str] = None) -> dict:
    job = get_job(session, company_id, job_id)
    today = (_d(as_of, "as_of") if as_of else today_local()).isoformat()
    tasks = _tasks(session, company_id, job.id)
    by_id = {t.id: t for t in tasks}
    rows = [serialize_task(t, by_id, today) for t in tasks]
    alerts = [a for t in tasks for a in _alerts_for(t, by_id, today)]
    work = [t for t in tasks if not t.is_milestone] or tasks
    weight = sum(_span_days(t) for t in work)
    overall = round(sum(_span_days(t) * int(t.percent_complete or 0) for t in work) / weight, 1) if weight else 0.0
    starts = [t.start_date for t in tasks if t.start_date]
    ends = [t.end_date for t in tasks if t.end_date]
    summary = {"total": len(tasks), "completed": sum(1 for t in tasks if t.status == "completed"),
               "in_progress": sum(1 for t in tasks if t.status == "in_progress"),
               "not_started": sum(1 for t in tasks if t.status == "not_started"),
               "delayed": sum(1 for t in tasks if t.status == "delayed"),
               "milestones": sum(1 for t in tasks if t.is_milestone),
               "overall_pct": overall, "overall_pct_basis": "duration-weighted % complete (milestones excluded)",
               "alert_count": len(alerts), "start_date": min(starts) if starts else None, "finish_date": max(ends) if ends else None}
    return {"job_id": job.id, "job_number": job.job_number, "job_name": job.name, "as_of": today,
            "summary": summary, "slip_alerts": alerts, "tasks": rows}


def _csi(v: Any) -> Optional[str]:
    s = _clean_text(v)
    if s is None:
        return None
    digits = "".join(ch for ch in s if ch.isdigit())
    if len(digits) < 2:
        raise ValidationError("csi_division must be a 2-digit CSI MasterFormat division (e.g. 03, 06, 09)")
    return digits[:2]


def _set_predecessor(session: Session, t: m.ScheduleTask, pred_id: Optional[int]) -> None:
    if pred_id in (None, 0):
        t.predecessor_id = None
        return
    p = session.get(m.ScheduleTask, int(pred_id))
    if p is None or p.company_id != t.company_id or p.job_id != t.job_id:
        raise ValidationError("predecessor_id must be another task on the same job")
    if t.id is not None and p.id == t.id:
        raise ValidationError("A task can't be its own predecessor")
    seen, cur = set(), p                                # walk up the chain: no cycles
    while cur is not None and cur.predecessor_id:
        if t.id is not None and cur.predecessor_id == t.id:
            raise ValidationError("That predecessor would create a circular dependency")
        if cur.id in seen:
            break
        seen.add(cur.id)
        cur = session.get(m.ScheduleTask, cur.predecessor_id)
    t.predecessor_id = p.id


def _apply_task(session: Session, t: m.ScheduleTask, data: dict, creating: bool) -> None:
    for k in ("start_date", "end_date"):
        if k in data and data[k] is not None:
            _d(data[k], k)
    if "title" in data:
        title = (data["title"] or "").strip()
        if not title:
            raise ValidationError("title is required")
        t.title = title[:200]
    if "csi_division" in data:
        t.csi_division = _csi(data["csi_division"])
    for k in ("assigned_trade", "notes"):
        if k in data:
            setattr(t, k, _clean_text(data[k]))
    if "is_milestone" in data and data["is_milestone"] is not None:
        t.is_milestone = bool(data["is_milestone"])
    if data.get("start_date"):
        t.start_date = data["start_date"]
    if data.get("end_date"):
        t.end_date = data["end_date"]
    if creating and not t.end_date:
        t.end_date = t.start_date
    if t.is_milestone and "end_date" not in data and t.start_date and (t.end_date or "") < t.start_date:
        t.end_date = t.start_date
    if t.start_date and t.end_date and t.end_date < t.start_date:
        raise ValidationError("end_date can't be before start_date")
    if "sort_order" in data and data["sort_order"] is not None:
        t.sort_order = int(data["sort_order"])
    # status <-> % complete stay consistent
    st, pct = data.get("status"), data.get("percent_complete")
    if pct is not None:
        pct = int(pct)
        if not 0 <= pct <= 100:
            raise ValidationError("percent_complete must be 0-100")
        t.percent_complete = pct
    if st is not None:
        if st not in m.SCHEDULE_STATUSES:
            raise ValidationError(f"status must be one of {', '.join(m.SCHEDULE_STATUSES)}")
        t.status = st
        if st == "completed":
            t.percent_complete = 100
        elif st == "not_started" and pct is None:
            t.percent_complete = 0
        elif st == "not_started" and pct:                # "not started" but already partly done -> in progress
            t.status = "completed" if pct >= 100 else "in_progress"
    elif pct is not None:
        if pct >= 100:
            t.status = "completed"
        elif t.status == "completed" or (t.status == "not_started" and pct > 0):
            t.status = "in_progress" if pct > 0 else "not_started"
    if "predecessor_id" in data:
        _set_predecessor(session, t, data["predecessor_id"])


def create_task(session: Session, company_id: int, job_id: int, data: dict, actor: str = "Office", channel: str = "api") -> dict:
    job = get_job(session, company_id, job_id)
    data = {k: v for k, v in data.items() if k in TASK_FIELDS}
    if not data.get("start_date"):
        raise ValidationError("start_date is required")
    if "sort_order" not in data or data["sort_order"] is None:
        last = session.scalar(select(m.ScheduleTask.sort_order).where(m.ScheduleTask.job_id == job.id)
                              .order_by(m.ScheduleTask.sort_order.desc()).limit(1))
        data["sort_order"] = (last or 0) + 10
    t = m.ScheduleTask(company_id=company_id, job_id=job.id, title="", status="not_started", percent_complete=0,
                       is_milestone=False, created_by=(actor or "")[:120] or None)
    pred = data.pop("predecessor_id", None)
    _apply_task(session, t, data, creating=True)
    session.add(t)
    session.flush()
    if pred:
        _set_predecessor(session, t, pred)
        session.flush()
    audit(session, company_id, "schedule_task.create", "schedule_task", t.id, actor, channel,
          {"job_id": job.id, "title": t.title, "milestone": t.is_milestone})
    return _task_out(session, t)


def _task_out(session: Session, t: m.ScheduleTask) -> dict:
    by_id = {x.id: x for x in _tasks(session, t.company_id, t.job_id)}
    return serialize_task(t, by_id)


def update_task(session: Session, company_id: int, task_id: int, changes: dict, actor: str = "Office", channel: str = "api") -> dict:
    t = get_task(session, company_id, task_id)
    changes = {k: v for k, v in changes.items() if k in TASK_FIELDS}
    _apply_task(session, t, changes, creating=False)
    session.flush()
    audit(session, company_id, "schedule_task.update", "schedule_task", t.id, actor, channel,
          {"fields": sorted(changes), "status": t.status, "percent_complete": t.percent_complete})
    return _task_out(session, t)


def delete_task(session: Session, company_id: int, task_id: int, actor: str = "Office", channel: str = "api") -> dict:
    t = get_task(session, company_id, task_id)
    for s in session.scalars(select(m.ScheduleTask).where(m.ScheduleTask.predecessor_id == t.id)):
        s.predecessor_id = None                         # same as ON DELETE SET NULL (SQLite may not enforce FKs)
    session.flush()
    audit(session, company_id, "schedule_task.delete", "schedule_task", t.id, actor, channel, {"job_id": t.job_id, "title": t.title})
    session.delete(t)
    session.flush()
    return {"deleted": True, "id": int(task_id)}


# ============================================================================= Weekly Owner Update PDF
def weekly_report_pdf(session: Session, company_id: int, job_id: int, start_date: Optional[str] = None,
                      end_date: Optional[str] = None) -> tuple[bytes, str]:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_RIGHT
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    from .estimating import IVORY, LETTERHEAD_CONTACT, NAVY, TAUPE, _fmt_date, _xml

    job = get_job(session, company_id, job_id)
    wk = weekly_summary(session, company_id, job.id, start_date, end_date)
    sched = schedule(session, company_id, job.id, as_of=wk["end_date"])
    navy, ivory, taupe = colors.HexColor(NAVY), colors.HexColor(IVORY), colors.HexColor(TAUPE)
    ink, soft = colors.HexColor("#1F2430"), colors.HexColor("#555B66")
    ss = getSampleStyleSheet()
    base = ParagraphStyle("b", parent=ss["Normal"], fontName="Helvetica", fontSize=8.6, leading=11, textColor=ink)
    bold = ParagraphStyle("bb", parent=base, fontName="Helvetica-Bold")
    small = ParagraphStyle("s", parent=base, fontSize=7.2, leading=9, textColor=soft)
    lb = ParagraphStyle("lb", parent=bold, textColor=navy)
    h2 = ParagraphStyle("h2", parent=base, fontName="Times-Bold", fontSize=12, leading=15, textColor=navy, spaceBefore=8, spaceAfter=4)
    title = ParagraphStyle("t", parent=base, fontName="Times-Bold", fontSize=15, leading=19, textColor=navy, alignment=TA_CENTER)
    sub = ParagraphStyle("st", parent=base, alignment=TA_CENTER, textColor=soft)
    kv = ParagraphStyle("kv", parent=base, fontName="Times-Bold", fontSize=16, leading=19, textColor=navy, alignment=TA_CENTER)
    kl = ParagraphStyle("kl", parent=small, alignment=TA_CENTER)
    right = ParagraphStyle("r", parent=base, alignment=TA_RIGHT)

    def P(t, st=base):
        return Paragraph(_xml(str(t if t is not None else "")).replace("\n", "<br/>"), st)

    def _sd(s):
        return _d(s).strftime("%b %d, %Y").replace(" 0", " ") if s else "-"

    W = 7.5 * inch
    plaque = Table([[Paragraph(f"<font name='Times-Bold' size='20' color='{IVORY}'>CALHOUN &amp; CO</font>",
                               ParagraphStyle("p1", alignment=TA_CENTER, leading=24))],
                    [Paragraph(f"<font name='Helvetica' size='8.5' color='{IVORY}'>WEEKLY OWNER UPDATE &nbsp;&#183;&nbsp; "
                               f"MISSISSIPPI GULF COAST</font>", ParagraphStyle("p2", alignment=TA_CENTER, leading=11))],
                    [Paragraph(f"<font name='Helvetica' size='8' color='{IVORY}'>{_xml(LETTERHEAD_CONTACT)}</font>",
                               ParagraphStyle("p3", alignment=TA_CENTER, leading=10))]], colWidths=[W])
    plaque.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), navy), ("TOPPADDING", (0, 0), (-1, 0), 10),
                                ("BOTTOMPADDING", (0, -1), (-1, -1), 8), ("LINEBELOW", (0, -1), (-1, -1), 3, taupe)]))
    period = f"{_fmt_date(wk['start_date'])} - {_fmt_date(wk['end_date'])}"
    story: list = [plaque, Spacer(1, 8), P("WEEKLY OWNER UPDATE", title), P(period, sub), Spacer(1, 8)]
    meta_rows = [["Project", f"{job.job_number} - {job.name}", "Report period", period],
                 ["Owner / client", job.client_name or "-", "Location", job.city_state or "-"],
                 ["Project type", (job.project_type or "").title() or "-", "Job status", (job.status or "").title() or "-"],
                 ["Prepared by", "Calhoun & Co", "Generated", _fmt_date(today_local().isoformat())]]
    meta = Table([[P(r[0], lb), P(r[1]), P(r[2], lb), P(r[3])] for r in meta_rows], colWidths=[W * .15, W * .37, W * .15, W * .33])
    meta.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), ivory), ("BOX", (0, 0), (-1, -1), .6, taupe),
                              ("LINEBELOW", (0, 0), (-1, -2), .3, taupe), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                              ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
    story += [meta, Spacer(1, 8)]
    ss_ = sched["summary"]
    kpis = [("Days Logged", wk["days_logged"]), ("Crew Man-Days", wk["crew_man_days"]), ("Sub Man-Days", wk["sub_man_days"]),
            ("Total Man-Days", wk["total_man_days"]), ("Weather Delay Days", wk["weather_delay_days"]),
            ("Photos", wk["photo_count"]), ("Schedule Complete", f"{ss_['overall_pct']:g}%")]
    kt = Table([[P(v, kv) for _, v in kpis], [P(k, kl) for k, _ in kpis]], colWidths=[W / len(kpis)] * len(kpis))
    kt.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), .6, taupe), ("INNERGRID", (0, 0), (-1, -1), .3, taupe),
                            ("BACKGROUND", (0, 0), (-1, -1), ivory), ("TOPPADDING", (0, 0), (-1, -1), 4),
                            ("BOTTOMPADDING", (0, 0), (-1, -1), 4), ("LINEBELOW", (0, -1), (-1, -1), 2, navy)]))
    story += [kt, P("Day-by-Day Summary", h2)]
    hdr = ["Date", "Weather", "Crew", "Subs", "Work Completed", "Deliveries / Issues / Safety"]
    rows = [[P(h, ParagraphStyle("th", parent=bold, textColor=ivory)) for h in hdr]]
    for d in wk["logs"]:
        wx = d["weather"] + (f", {d['temp_high_f']}\u00b0F" if d["temp_high_f"] is not None else "")
        if d["weather_delay"]:
            wx += "\nWEATHER DELAY"
        notes = []
        if d["materials_delivered"]:
            notes.append("Delivered: " + d["materials_delivered"])
        if d["delays_issues"]:
            notes.append("Issues: " + d["delays_issues"])
        if d["safety_notes"]:
            notes.append("Safety: " + d["safety_notes"])
        if d["visitors"]:
            notes.append("Visitors: " + d["visitors"])
        if d["photo_count"]:
            notes.append(f"{d['photo_count']} photo{'s' if d['photo_count'] != 1 else ''} on file")
        dd = _d(d["log_date"])
        rows.append([P(dd.strftime("%a %b %d").replace(" 0", " ")), P(wx), P(d["crew_count"], right), P(d["sub_count"], right),
                     P(d["work_completed"]), P("\n".join(notes) or "-")])
    if not wk["logs"]:
        rows.append([P("No daily logs were recorded for this period.", small), "", "", "", "", ""])
    rows.append([P("TOTAL", bold), P(f"{wk['weather_delay_days']} delay day(s)", bold), P(wk["crew_man_days"], ParagraphStyle("rb", parent=bold, alignment=TA_RIGHT)),
                 P(wk["sub_man_days"], ParagraphStyle("rb2", parent=bold, alignment=TA_RIGHT)), P(f"{wk['total_man_days']} total man-days", bold), P("")])
    dt = Table(rows, colWidths=[W * .11, W * .16, W * .06, W * .06, W * .32, W * .29], repeatRows=1)
    st = [("BACKGROUND", (0, 0), (-1, 0), navy), ("BOX", (0, 0), (-1, -1), .6, taupe), ("LINEBELOW", (0, 0), (-1, -1), .3, taupe),
          ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
          ("BACKGROUND", (0, -1), (-1, -1), ivory), ("LINEABOVE", (0, -1), (-1, -1), 1.2, navy)]
    for i in range(1, len(rows) - 1):
        if i % 2 == 0:
            st.append(("BACKGROUND", (0, i), (-1, i), colors.HexColor("#FBF9F4")))
    if not wk["logs"]:
        st.append(("SPAN", (0, 1), (-1, 1)))
    dt.setStyle(TableStyle(st))
    story.append(dt)

    # ---- schedule
    story.append(P("Schedule Status", h2))
    story.append(P(f"{ss_['total']} task(s): {ss_['completed']} completed, {ss_['in_progress']} in progress, "
                   f"{ss_['delayed']} delayed, {ss_['not_started']} not started  |  {ss_['milestones']} milestone(s)  |  "
                   f"overall {ss_['overall_pct']:g}% complete" + (f"  |  finish {_fmt_date(ss_['finish_date'])}" if ss_["finish_date"] else ""), base))
    end = _d(wk["end_date"])
    horizon = (end + timedelta(days=21)).isoformat()
    attention = [t for t in sched["tasks"] if t["status"] != "completed" and
                 (t["status"] == "delayed" or t["is_overdue"] or t["is_blocked"] or
                  (t["start_date"] <= horizon and t["end_date"] >= wk["start_date"]) or (t["is_milestone"] and t["start_date"] <= horizon))]
    if sched["slip_alerts"]:
        al = Table([[P("SLIP ALERTS", ParagraphStyle("al", parent=bold, textColor=colors.HexColor("#8A1C1C")))]] +
                   [[P("\u2022 " + a["message"])] for a in sched["slip_alerts"][:12]], colWidths=[W])
        al.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), .8, colors.HexColor("#B23B3B")),
                                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#FBEDEA")),
                                ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
        story += [Spacer(1, 4), al]
    story.append(P("Upcoming & Delayed Tasks / Milestones (next 3 weeks)", h2))
    th = ParagraphStyle("th2", parent=bold, textColor=ivory)
    srows = [[P(h, th) for h in ("CSI", "Task / Milestone", "Trade / Sub", "Start", "Finish", "%", "Status")]]
    for t in attention[:25]:
        flag = t["status_label"] + (" - OVERDUE" if t["is_overdue"] else "") + (" - BLOCKED" if t["is_blocked"] else "")
        srows.append([P(t["csi_division"] or "-"), P(("\u25c6 MILESTONE: " if t["is_milestone"] else "") + t["title"]),
                      P(t["assigned_trade"] or "-"), P(_sd(t["start_date"])), P(_sd(t["end_date"])),
                      P(f"{t['percent_complete']}%", right), P(flag, bold if (t["is_overdue"] or t["status"] == "delayed") else base)])
    if len(srows) == 1:
        srows.append([P("No upcoming, delayed or overdue schedule items.", small), "", "", "", "", "", ""])
    stt = Table(srows, colWidths=[W * .06, W * .30, W * .17, W * .11, W * .11, W * .07, W * .18], repeatRows=1)
    sst = [("BACKGROUND", (0, 0), (-1, 0), navy), ("BOX", (0, 0), (-1, -1), .6, taupe), ("LINEBELOW", (0, 0), (-1, -1), .3, taupe),
           ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]
    if len(attention) == 0:
        sst.append(("SPAN", (0, 1), (-1, 1)))
    stt.setStyle(TableStyle(sst))
    story.append(stt)
    story += [Spacer(1, 10), KeepTogether([P(f"Jobsite photos this period: {wk['photo_count']} (available in Contractor Ops "
                                               f"> Job Photos).", small), Spacer(1, 3),
                                             P("Questions about this update? Contact " + LETTERHEAD_CONTACT.replace("  ", " ") + ".", small)])]

    def _footer(canvas, doc):
        canvas.saveState()
        canvas.setStrokeColor(taupe)
        canvas.setLineWidth(.6)
        canvas.line(0.5 * inch, 0.55 * inch, 8.0 * inch, 0.55 * inch)
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(soft)
        canvas.drawString(0.5 * inch, 0.4 * inch, f"Calhoun & Co  |  Weekly Owner Update  |  {job.job_number}  |  {period}")
        canvas.drawRightString(8.0 * inch, 0.4 * inch, f"Page {doc.page}")
        canvas.restoreState()

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=letter, leftMargin=0.5 * inch, rightMargin=0.5 * inch, topMargin=0.5 * inch,
                            bottomMargin=0.75 * inch, title=f"Weekly Owner Update - {job.job_number}", author="Calhoun & Co")
    doc.build(story, onFirstPage=_footer, onLaterPages=_footer)
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in job.job_number)
    return buf.getvalue(), f"Calhoun-Co-Weekly-Update-{safe}-{wk['end_date']}.pdf"
