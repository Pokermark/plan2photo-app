"""v8.30.0: tester logins and the render feedback loop.

Mark (Dec 15, 2026) wants a few outside designers and realtors to use the rendering feature for free and train it, so he
does not have to do lots of test renders himself. His firm rule: nothing changes the defaults for everyone without the
owner's explicit approval.

- Tester logins: role 'tester'. They only reach the rendering feature and their OWN private render projects
  (jobs.tester_user_id = their user id), never company data. Each has a monthly render cap (default 30, owner-set).
- Change log: every typed render change request (edit preview, marked-up revise, Ask AI revise) with who, when, project,
  exact words, how the app read it, before / after drafts, kept / cancelled / reverted, and could-not.
- Per-user preferences: a fix the same user kept twice is offered to that user's own future drafts automatically; the user
  can turn it off. Only that user is affected.
- Owner approval queue: a fix asked for by 2+ different people is suggested as a global default. Approving only RECORDS it
  (status approved) so it can be turned into an engine default later. Nothing here edits render defaults.
- Summary: last N days - most common fixes, things the app couldn't do, per-tester usage against the cap (JSON or text).
"""
from __future__ import annotations

import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import models as m
from . import operations as ops

TZ = ZoneInfo("America/Chicago")
DEFAULT_CAP = 30
PREF_THRESHOLD = 2          # same user kept the same kind of fix this many times -> personal preference
SUGGEST_MIN_USERS = 2       # different people who asked for the same kind of fix -> suggested global default
TESTER_ROLE = "tester"


def _aware(d: Optional[datetime]) -> Optional[datetime]:
    if d is None:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _iso(d: Optional[datetime]) -> Optional[str]:
    d = _aware(d)
    return d.astimezone(TZ).isoformat() if d else None


def is_tester(p) -> bool:
    return getattr(p, "kind", "") == "user" and getattr(p, "role", "") == TESTER_ROLE


# ----------------------------------------------------------------------------- fix grouping
_STOP = {"the", "a", "an", "please", "can", "you", "could", "would", "it", "its", "is", "are", "looks", "look", "make", "makes",
         "bit", "little", "some", "very", "too", "should", "be", "to", "of", "and", "this", "that", "i", "want", "need", "needs",
         "there", "here", "in", "on", "with", "for", "more", "less", "much", "lot", "really", "still", "also", "just", "seem",
         "seems", "look", "appears", "appear", "was", "were", "has", "have", "do", "does", "we", "my", "our", "me", "let's", "lets"}
_SYN = {
    "sparse": "thin", "sparser": "thin", "thin": "thin", "thinner": "thin", "patchy": "thin", "bare": "thin", "scarce": "thin",
    "thicker": "thick", "thick": "thick", "denser": "dense", "dense": "dense", "fuller": "dense", "full": "dense", "lusher": "dense",
    "darker": "dark", "dark": "dark", "lighter": "light", "brighter": "bright", "bright": "bright",
    "bigger": "big", "larger": "big", "smaller": "small", "remove": "remove", "delete": "remove", "take": "remove",
    "reflection": "reflection", "reflections": "reflection", "reflective": "reflection", "shiny": "reflection", "glossy": "reflection",
    "trees": "tree", "tree": "tree", "bushes": "bush", "plants": "plant", "chairs": "chair", "umbrellas": "umbrella",
    "colours": "color", "colour": "color", "greener": "green", "grasses": "grass",
}
_MORE_WORDS = {"more", "add", "thicker", "denser", "fuller"}
_LESS_WORDS = {"less", "fewer", "thinner", "sparser", "reduce"}
_NOUNS = ("grass", "lawn", "tree", "bush", "plant", "palm", "shrub", "flower", "mulch", "rock", "stone", "water", "waterfall",
          "pool", "deck", "coping", "tile", "umbrella", "chair", "chaise", "furniture", "light", "sky", "ocean", "horizon",
          "roof", "wall", "door", "window", "floor", "cabinet", "counter", "fence", "driveway", "sidewalk", "shadow", "reflection",
          "cloud", "sun", "background", "landscape", "landscaping")


def _words(s: str) -> list[str]:
    return re.findall(r"[a-záéíóúñ]+", (s or "").lower())


def fix_key(clause: str) -> tuple[str, str]:
    """Group similar wordings of the same fix: 'grass too sparse', 'make the grass thicker', 'more grass' -> one key.
    Returns (key, readable label)."""
    ws = _words(clause)
    nouns = [_SYN.get(w, w) for w in ws if _SYN.get(w, w) in _NOUNS or w.rstrip("s") in _NOUNS]
    nouns = [n.rstrip("s") if n.rstrip("s") in _NOUNS else n for n in nouns]
    content = [_SYN.get(w, w) for w in ws if w not in _STOP and w not in _MORE_WORDS and w not in _LESS_WORDS]
    more = any(w in _MORE_WORDS for w in ws)
    less = any(w in _LESS_WORDS for w in ws) or ("too" in ws and any(_SYN.get(w) == "thin" for w in ws))
    if nouns and any(_SYN.get(w) in ("thin", "thick", "dense") for w in ws) or (nouns and (more or less)):
        direction = "less" if (less and not more) else "more"
        if any(_SYN.get(w) == "thin" for w in ws):
            direction = "more"            # "grass too sparse" asks for more
        key = "density:" + "+".join(sorted(set(nouns))) + ":" + direction
        return key, f"{direction.capitalize()} {' / '.join(sorted(set(nouns)))}"
    toks = sorted(set(content))[:6] or sorted(set(ws))[:6]
    key = "text:" + "+".join(toks)
    return key[:200], (clause or "").strip()[:300]


def classify(text: str) -> list[dict]:
    from . import render_edit
    try:
        clauses = render_edit.split_clauses(text or "")
    except Exception:                                   # noqa: BLE001
        clauses = [c for c in re.split(r"[.;\n]+|,| and ", text or "") if c.strip()]
    out, seen = [], set()
    for c in clauses:
        c = str(c).strip()
        if not c:
            continue
        k, label = fix_key(c)
        if k in seen:
            continue
        seen.add(k)
        out.append({"key": k, "label": label, "clause": c[:300]})
    return out


# ----------------------------------------------------------------------------- tester projects / access
def _tester_job_owner(db: Session, cid: int, job_id) -> Optional[int]:
    try:
        jid = int(job_id)
    except (TypeError, ValueError):
        return None
    j = db.get(m.Job, jid)
    if j is None or j.company_id != cid:
        return None
    return j.tester_user_id


def check_job_access(db: Session, p, job_id) -> None:
    """Testers: only their own private projects. Everyone else: never a tester's private project."""
    owner = _tester_job_owner(db, p.company_id, job_id)
    if is_tester(p):
        if owner != p.user_id or job_id in (None, ""):
            raise ops.NotFoundError("Project not found")
    elif owner is not None:
        raise ops.NotFoundError("Job not found")


def check_render_access(db: Session, p, r: m.RenderJob) -> None:
    owner = _tester_job_owner(db, p.company_id, r.job_id)
    if is_tester(p):
        if owner != p.user_id:
            raise ops.NotFoundError("Rendering not found")
    elif owner is not None:
        raise ops.NotFoundError("Rendering not found")


def tester_job_ids(db: Session, cid: int) -> set[int]:
    return set(db.scalars(select(m.Job.id).where(m.Job.company_id == cid, m.Job.tester_user_id.is_not(None))))


def list_projects(db: Session, p) -> list[dict]:
    if not is_tester(p):
        raise PermissionError("Only tester logins use tester projects")
    rows = db.scalars(select(m.Job).where(m.Job.company_id == p.company_id, m.Job.tester_user_id == p.user_id)
                      .order_by(m.Job.id.desc()))
    return [{"id": j.id, "job_number": j.job_number, "name": j.name, "project_type": j.project_type, "status": j.status,
             "client_name": "", "city_state": ""} for j in rows]


def create_project(db: Session, p, name: str, project_type: str = "residential") -> dict:
    if not is_tester(p):
        raise PermissionError("Only tester logins use tester projects")
    name = (name or "").strip()[:200]
    if not name:
        raise ops.ValidationError("Name the project")
    if project_type not in m.PROJECT_TYPES:
        project_type = "residential"
    n = db.scalar(select(func.count(m.Job.id)).where(m.Job.company_id == p.company_id, m.Job.tester_user_id == p.user_id)) or 0
    for i in range(n + 1, n + 50):
        num = f"TEST-{p.user_id}-{i:03d}"
        if not db.scalar(select(m.Job.id).where(m.Job.company_id == p.company_id, m.Job.job_number == num)):
            break
    j = m.Job(company_id=p.company_id, job_number=num, name=name, project_type=project_type, status="bidding",
              tester_user_id=p.user_id)
    db.add(j)
    db.flush()
    ops.audit(db, p.company_id, "tester.project", "job", j.id, p.display_name or p.username, "web", {"name": name})
    db.commit()
    return {"id": j.id, "job_number": j.job_number, "name": j.name, "project_type": j.project_type, "status": j.status,
            "client_name": "", "city_state": ""}


# ----------------------------------------------------------------------------- monthly cap
def _month_start(now: Optional[datetime] = None) -> datetime:
    now = (now or datetime.now(timezone.utc)).astimezone(TZ)
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _next_month(start: datetime) -> datetime:
    return (start.replace(day=28) + timedelta(days=4)).replace(day=1)


def profile(db: Session, user_id: int) -> Optional[m.TesterProfile]:
    return db.get(m.TesterProfile, int(user_id))


def usage_this_month(db: Session, user_id: int) -> int:
    start = _month_start().astimezone(timezone.utc)
    return sum(1 for x in db.scalars(select(m.RenderUsage).where(m.RenderUsage.user_id == user_id))
               if (_aware(x.created_at) or start) >= start)


class CapReached(ops.ConflictError):
    pass


DEFAULT_WINDOW_FINAL = 6
DEFAULT_WINDOW_DRAFT = 30
DEFAULT_WINDOW_HOURS = 5
STAFF_ROLES = {"owner", "pm", "bookkeeper", "superintendent"}


def _bucket(kind: str) -> str:
    return "final" if kind == "final" else "draft"


def window_settings(prof) -> tuple[int, int, int]:
    f = getattr(prof, "window_final_cap", None) if prof else None
    d = getattr(prof, "window_draft_cap", None) if prof else None
    h = getattr(prof, "window_hours", None) if prof else None
    return (DEFAULT_WINDOW_FINAL if f is None else int(f), DEFAULT_WINDOW_DRAFT if d is None else int(d),
            DEFAULT_WINDOW_HOURS if not h else int(h))


def usage_window(db: Session, user_id: int, hours: int, now: Optional[datetime] = None) -> dict:
    """Usage rows inside the rolling window, oldest first, per bucket."""
    now = now or datetime.now(timezone.utc)
    start = now - timedelta(hours=hours)
    out: dict[str, list] = {"final": [], "draft": []}
    for x in db.scalars(select(m.RenderUsage).where(m.RenderUsage.user_id == user_id)):
        t = _aware(x.created_at)
        if t is not None and start < t <= now + timedelta(minutes=1):
            out[_bucket(x.kind)].append(t)
    for k in out:
        out[k].sort()
    return out


def _next_free(times: list, cap: int, hours: int) -> Optional[datetime]:
    """When the rolling count drops below the cap: the usage that must age out of the window."""
    if len(times) < cap or cap <= 0:
        return None if cap > 0 else datetime.now(timezone.utc)
    idx = len(times) - cap          # oldest usage whose expiry brings the count under the cap
    return times[idx] + timedelta(hours=hours)


def _ct_time(t: Optional[datetime]) -> str:
    return t.astimezone(TZ).strftime("%-I:%M %p") if t else ""


BONUS_FINALS = 3
BONUS_DRAFTS = 10


def bonus_grants(db: Session, user_id: int, now: Optional[datetime] = None) -> list:
    """Self-serve bonus grants from the last 24 hours."""
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(hours=24)
    return [g for g in db.scalars(select(m.TesterLimitRequest).where(m.TesterLimitRequest.user_id == user_id))
            if (g.bonus_finals or g.bonus_drafts) and (_aware(g.created_at) or since) > since]


def cap_status(db: Session, p) -> dict:
    if not is_tester(p):
        return {"tester": False}
    prof = profile(db, p.user_id)
    cap = prof.monthly_cap if prof else DEFAULT_CAP
    used = usage_this_month(db, p.user_id)
    fcap, dcap, hours = window_settings(prof)
    grants = bonus_grants(db, p.user_id)
    bonus_ok = not grants
    bf = sum(g.bonus_finals or 0 for g in grants)
    bd = sum(g.bonus_drafts or 0 for g in grants)
    fcap, dcap = fcap + bf, dcap + bd
    w = usage_window(db, p.user_id, hours)
    nf, nd = _next_free(w["final"], fcap, hours), _next_free(w["draft"], dcap, hours)
    again = None
    if grants:
        again = max(_aware(g.created_at) for g in grants) + timedelta(hours=24)
    return {"tester": True, "monthly_cap": cap, "used": used, "remaining": max(cap - used, 0),
            "monthly_enforced": False,
            "window_hours": hours, "window_final_cap": fcap, "window_draft_cap": dcap,
            "bonus_finals": bf, "bonus_drafts": bd, "bonus_available": bonus_ok,
            "bonus_again_ct": _ct_time(again) or None,
            "finals_in_window": len(w["final"]), "drafts_in_window": len(w["draft"]),
            "finals_left": max(fcap - len(w["final"]), 0), "drafts_left": max(dcap - len(w["draft"]), 0),
            "next_final_at": _iso(nf) if nf else None, "next_draft_at": _iso(nd) if nd else None,
            "next_final_ct": _ct_time(nf) or None, "next_draft_ct": _ct_time(nd) or None}


def limit_message(bucket: str, when_ct: Optional[str], bonus_available: bool = True) -> str:
    what = "final" if bucket == "final" else "draft"
    msg = "Thanks for putting Plan2Photo through its paces!"
    if when_ct:
        msg += f" Your next {what} frees up at {when_ct}"
    if bonus_available:
        msg += (", or tap" if when_ct else " Tap") + f" 'Need more?' for {BONUS_FINALS} bonus finals and {BONUS_DRAFTS} bonus drafts now."
    else:
        msg += "." if when_ct else " Your renders free up as earlier ones pass the window."
    return msg


def check_cap(db: Session, p, kind: str = "draft") -> None:
    """v8.65.0: rolling-window limits (finals and drafts counted separately, default 4 finals / 20 drafts
    in any 5 hours). No daily or monthly cap is enforced."""
    if not is_tester(p):
        return
    st = cap_status(db, p)
    b = _bucket(kind)
    cap = st["window_final_cap"] if b == "final" else st["window_draft_cap"]
    used = st["finals_in_window"] if b == "final" else st["drafts_in_window"]
    if used >= cap:
        err = CapReached(limit_message(b, st["next_final_ct"] if b == "final" else st["next_draft_ct"], st["bonus_available"]))
        err.limit_kind = b
        raise err


def request_more(db: Session, p, kind: Optional[str] = None) -> dict:
    """Tester taps 'Need more?': instantly grants 3 bonus finals + 10 bonus drafts, once per 24 hours.
    Records the grant for staff. No email is sent."""
    if not is_tester(p):
        raise PermissionError("Only testers can ask for more renders")
    grants = bonus_grants(db, p.user_id)
    if grants:
        again = max(_aware(g.created_at) for g in grants) + timedelta(hours=24)
        st = cap_status(db, p)
        return {"ok": False, "granted": False, "bonus_again_ct": _ct_time(again),
                "message": f"You've already picked up today's bonus renders. You can tap for more again after {_ct_time(again)}.",
                "status": st}
    if kind not in ("final", "draft"):
        st = cap_status(db, p)
        kind = "final" if st["finals_in_window"] >= st["window_final_cap"] else "draft"
    db.add(m.TesterLimitRequest(company_id=p.company_id, user_id=p.user_id, limit_kind=kind,
                                bonus_finals=BONUS_FINALS, bonus_drafts=BONUS_DRAFTS))
    db.commit()
    return {"ok": True, "granted": True, "limit_kind": kind, "bonus_finals": BONUS_FINALS, "bonus_drafts": BONUS_DRAFTS,
            "message": f"Enjoy! You've got {BONUS_FINALS} bonus finals and {BONUS_DRAFTS} bonus drafts to use now.",
            "status": cap_status(db, p)}


def limit_requests(db: Session, company_id: int, days: int = 30) -> list[dict]:
    since = datetime.now(timezone.utc) - timedelta(days=days)
    users = {u.id: u for u in db.scalars(select(m.UserAccount).where(m.UserAccount.company_id == company_id))}
    out = []
    for r in db.scalars(select(m.TesterLimitRequest).where(m.TesterLimitRequest.company_id == company_id)
                        .order_by(m.TesterLimitRequest.id.desc())):
        if (_aware(r.created_at) or since) < since:
            continue
        u = users.get(r.user_id)
        when = _aware(r.created_at)
        out.append({"id": r.id, "tester_id": r.user_id, "name": (u.display_name or u.username) if u else "",
                    "email": u.username if u else "", "limit_kind": r.limit_kind,
                    "bonus_finals": r.bonus_finals or 0, "bonus_drafts": r.bonus_drafts or 0,
                    "at": _iso(r.created_at),
                    "at_ct": when.astimezone(TZ).strftime("%b %-d, %Y %-I:%M %p CT") if when else ""})
    return out


def record_usage(db: Session, p, kind: str, render_id: Optional[int] = None) -> None:
    uid = getattr(p, "user_id", None)
    if uid is None:
        return
    db.add(m.RenderUsage(company_id=p.company_id, user_id=uid, kind=kind, render_id=render_id))
    db.flush()


# ----------------------------------------------------------------------------- owner: tester admin
def _owner(p) -> None:
    if getattr(p, "role", "") != "owner":
        raise PermissionError("Only an owner can manage testers and approve render defaults")


def _serialize_tester(db: Session, u: m.UserAccount) -> dict:
    prof = profile(db, u.id)
    cap = prof.monthly_cap if prof else DEFAULT_CAP
    used = usage_this_month(db, u.id)
    projects = db.scalar(select(func.count(m.Job.id)).where(m.Job.tester_user_id == u.id)) or 0
    fcap, dcap, hours = window_settings(prof)
    w = usage_window(db, u.id, hours)
    return {"id": u.id, "email": u.username, "name": u.display_name, "active": u.active, "monthly_cap": cap,
            "window_hours": hours, "window_final_cap": fcap, "window_draft_cap": dcap,
            "finals_in_window": len(w["final"]), "drafts_in_window": len(w["draft"]),
            "used_this_month": used, "remaining": max(cap - used, 0), "projects": int(projects),
            "notes": prof.notes if prof else None, "created_at": _iso(prof.created_at) if prof else _iso(u.created_at),
            "last_login_at": _iso(u.last_login_at)}


def _staff(p) -> None:
    if getattr(p, "role", "") not in STAFF_ROLES:
        raise PermissionError("Only staff can manage testers")


def list_testers(db: Session, p) -> dict:
    _staff(p)
    rows = db.scalars(select(m.UserAccount).where(m.UserAccount.company_id == p.company_id,
                                                  m.UserAccount.role == TESTER_ROLE).order_by(m.UserAccount.id))
    start = _month_start()
    return {"testers": [_serialize_tester(db, u) for u in rows], "default_cap": DEFAULT_CAP,
            "default_window_final_cap": DEFAULT_WINDOW_FINAL, "default_window_draft_cap": DEFAULT_WINDOW_DRAFT,
            "default_window_hours": DEFAULT_WINDOW_HOURS,
            "limit_requests": limit_requests(db, p.company_id),
            "month": start.strftime("%B %Y"), "resets_on": _next_month(start).date().isoformat()}


def _cap(v) -> int:
    if v in (None, ""):
        return DEFAULT_CAP
    try:
        c = int(v)
    except (TypeError, ValueError):
        raise ops.ValidationError("The monthly render cap must be a whole number") from None
    if c < 0 or c > 10000:
        raise ops.ValidationError("The monthly render cap must be between 0 and 10000")
    return c


def create_tester(db: Session, p, actor: str, *, email: str, name: str = "", password: Optional[str] = None,
                  monthly_cap=None, notes: Optional[str] = None) -> dict:
    """Create ONE new tester login. Never touches any existing login."""
    from .. import auth
    _owner(p)
    cap = _cap(monthly_cap)
    generated = None
    if not password:
        generated = "Test-" + secrets.token_urlsafe(9)
        password = generated
    u = auth.create_user(db, p.company_id, username=email, password=password, role=TESTER_ROLE, display_name=name or "",
                         actor=actor, channel="web")
    u.must_change_credentials = False
    db.add(m.TesterProfile(user_id=u.id, company_id=p.company_id, monthly_cap=cap, notes=(notes or None), created_by=actor[:120]))
    db.flush()
    out = _serialize_tester(db, u)
    db.commit()
    if generated:
        out["generated_password"] = generated          # shown once to the owner
    return out


def _tester(db: Session, p, user_id: int) -> m.UserAccount:
    u = db.get(m.UserAccount, int(user_id))
    if u is None or u.company_id != p.company_id or u.role != TESTER_ROLE:
        raise ops.NotFoundError("Tester not found")
    return u


def _daily(v, label: str) -> int:
    try:
        c = int(v)
    except (TypeError, ValueError):
        raise ops.ValidationError(f"The {label} limit must be a whole number") from None
    if c < 0 or c > 10000:
        raise ops.ValidationError(f"The {label} limit must be between 0 and 10000")
    return c


def update_tester(db: Session, p, actor: str, user_id: int, changes: dict) -> dict:
    """Daily caps (staff and owner), and for the owner: monthly cap, notes, active on/off, and a new password for THIS tester."""
    from .. import auth
    _staff(p)
    if getattr(p, "role", "") != "owner" and any(
            changes.get(k) is not None for k in ("monthly_cap", "notes", "active", "password", "name")):
        raise PermissionError("Only an owner can change a tester's notes, on/off or password")
    u = _tester(db, p, user_id)
    prof = profile(db, u.id)
    if prof is None:
        prof = m.TesterProfile(user_id=u.id, company_id=p.company_id, monthly_cap=DEFAULT_CAP, created_by=actor[:120])
        db.add(prof)
    log: dict[str, Any] = {}
    if changes.get("monthly_cap") is not None:
        prof.monthly_cap = _cap(changes["monthly_cap"])
        log["monthly_cap"] = prof.monthly_cap
    for key, label in (("window_final_cap", "final render"), ("window_draft_cap", "draft"), ("window_hours", "window hours")):
        if changes.get(key) is not None:
            v = _daily(changes[key], label)
            if key == "window_hours" and not 1 <= v <= 168:
                raise ops.ValidationError("The window must be between 1 and 168 hours")
            setattr(prof, key, v)
            log[key] = v
    if "notes" in changes and changes["notes"] is not None:
        prof.notes = str(changes["notes"])[:300] or None
    if changes.get("active") is not None:
        u.active = bool(changes["active"])
        log["active"] = u.active
        if not u.active:
            auth.revoke_all(db, u.id)
    if changes.get("password"):
        auth._check_password(changes["password"])
        u.password_hash = auth.hash_password(changes["password"])
        u.must_change_credentials = False
        auth.revoke_all(db, u.id)
        log["password"] = "reset"
    if changes.get("name"):
        u.display_name = str(changes["name"])[:120]
    db.flush()
    ops.audit(db, p.company_id, "tester.update", "user_account", u.id, actor, "web", {"username": u.username, **log})
    out = _serialize_tester(db, u)
    db.commit()
    return out


# ----------------------------------------------------------------------------- change log
def _project_label(db: Session, job_id) -> str:
    j = db.get(m.Job, int(job_id)) if job_id else None
    return (f"{j.job_number} - {j.name}" if j else "")[:260]


def log_edit(db: Session, p, *, instruction: str, source: str, action_id: Optional[str] = None,
             before_render_id: Optional[int] = None, after_render_id: Optional[int] = None, job_id: Optional[int] = None,
             scene_type: Optional[str] = None, interpreted: str = "", outcome: str = "previewed",
             could_not: bool = False, could_not_detail: Optional[str] = None, prefs_applied: Optional[list] = None) -> Optional[m.RenderChangeLog]:
    try:
        if job_id is None and before_render_id:
            r = db.get(m.RenderJob, int(before_render_id))
            if r is not None:
                job_id, scene_type = r.job_id, scene_type or r.scene_type
        row = m.RenderChangeLog(company_id=p.company_id, user_id=getattr(p, "user_id", None),
                                user_name=(getattr(p, "display_name", "") or getattr(p, "username", "") or "API key")[:120],
                                role=getattr(p, "role", "") or "", job_id=job_id, project=_project_label(db, job_id),
                                scene_type=scene_type, source=source, action_id=action_id, instruction=(instruction or "")[:4000],
                                interpreted=(interpreted or "")[:8000], fixes=classify(instruction), before_render_id=before_render_id,
                                after_render_id=after_render_id, outcome=outcome, could_not=bool(could_not),
                                could_not_detail=(could_not_detail or None), prefs_applied=prefs_applied,
                                resolved_at=datetime.now(timezone.utc) if outcome in ("kept", "not_possible") else None)
        db.add(row)
        db.flush()
        return row
    except Exception:                                   # noqa: BLE001 - logging must never break rendering
        import logging
        logging.getLogger(__name__).exception("render change log failed")
        return None


def _img(rid: Optional[int]) -> Optional[str]:
    return f"/v1/renders/{rid}/image" if rid else None


def serialize_log(r: m.RenderChangeLog) -> dict:
    return {"id": r.id, "user_id": r.user_id, "who": r.user_name, "role": r.role, "when": _iso(r.created_at),
            "project": r.project, "job_id": r.job_id, "scene_type": r.scene_type, "source": r.source,
            "instruction": r.instruction, "interpreted": r.interpreted, "fixes": r.fixes or [],
            "before_render_id": r.before_render_id, "after_render_id": r.after_render_id,
            "before_image_url": _img(r.before_render_id), "after_image_url": _img(r.after_render_id),
            "outcome": r.outcome, "could_not": bool(r.could_not), "could_not_detail": r.could_not_detail,
            "preferences_applied": r.prefs_applied or [], "resolved_at": _iso(r.resolved_at)}


def on_confirm(db: Session, p, row: m.AiPendingAction, approve: bool, result) -> None:
    """Called after Ask AI / Rendering confirm or cancel. Updates the change log; learns personal preferences."""
    try:
        now = datetime.now(timezone.utc)
        if row.tool == "revise_render":
            lg = db.scalar(select(m.RenderChangeLog).where(m.RenderChangeLog.action_id == row.id))
            if lg is None:
                prm = row.params or {}
                lg = log_edit(db, p, instruction=prm.get("note") or "", source="ask_ai", action_id=row.id,
                              before_render_id=prm.get("render_id"), job_id=prm.get("job_id"), scene_type=prm.get("scene_type"),
                              interpreted="\n".join(prm.get("edits") or []))
            if lg is None:
                return
            lg.outcome = "kept" if approve else "cancelled"
            lg.resolved_at = now
            if approve and isinstance(result, dict) and result.get("id"):
                lg.after_render_id = int(result["id"])
            db.flush()
            if approve and lg.user_id:
                learn_preferences(db, lg)
        elif row.tool == "restore_render_draft" and approve:
            target = int((row.params or {}).get("render_id") or 0)
            if target:
                mark_reverted(db, p, target)
    except Exception:                                   # noqa: BLE001
        import logging
        logging.getLogger(__name__).exception("render change log confirm hook failed")


def _ancestors_and_self(db: Session, rid: int) -> set[int]:
    out, cur, hops = set(), rid, 0
    while cur and hops < 500:
        out.add(cur)
        r = db.get(m.RenderJob, cur)
        cur = (r.revision_of or r.draft_id) if r is not None else None
        hops += 1
    return out


def mark_reverted(db: Session, p, target_id: int) -> None:
    """Going back to draft T undoes every kept edit whose result is a later draft descended from T."""
    keep = _ancestors_and_self(db, target_id)
    t = db.get(m.RenderJob, target_id)
    if t is None:
        return
    rows = db.scalars(select(m.RenderChangeLog).where(m.RenderChangeLog.company_id == p.company_id,
                                                      m.RenderChangeLog.job_id == t.job_id,
                                                      m.RenderChangeLog.outcome == "kept"))
    now = datetime.now(timezone.utc)
    for lg in rows:
        if lg.user_id != getattr(p, "user_id", None) and is_tester(p):
            continue
        if lg.after_render_id and lg.after_render_id not in keep and target_id in _ancestors_and_self(db, lg.after_render_id):
            lg.outcome, lg.resolved_at = "reverted", now
    db.flush()


def learn_preferences(db: Session, lg: m.RenderChangeLog) -> None:
    for f in lg.fixes or []:
        n = 0
        for other in db.scalars(select(m.RenderChangeLog).where(m.RenderChangeLog.company_id == lg.company_id,
                                                                m.RenderChangeLog.user_id == lg.user_id,
                                                                m.RenderChangeLog.outcome == "kept")):
            if any(x.get("key") == f["key"] for x in (other.fixes or [])):
                n += 1
        pref = db.scalar(select(m.RenderUserPreference).where(m.RenderUserPreference.company_id == lg.company_id,
                                                             m.RenderUserPreference.user_id == lg.user_id,
                                                             m.RenderUserPreference.fix_key == f["key"]))
        if pref is not None:
            pref.times_kept = n
        elif n >= PREF_THRESHOLD:
            db.add(m.RenderUserPreference(company_id=lg.company_id, user_id=lg.user_id, fix_key=f["key"], label=f["label"][:300],
                                          instruction=f["clause"][:1000], times_kept=n, enabled=True))
    db.flush()


def my_preferences(db: Session, p) -> list[dict]:
    if getattr(p, "user_id", None) is None:
        return []
    rows = db.scalars(select(m.RenderUserPreference).where(m.RenderUserPreference.company_id == p.company_id,
                                                          m.RenderUserPreference.user_id == p.user_id)
                      .order_by(m.RenderUserPreference.id))
    return [{"id": r.id, "fix_key": r.fix_key, "label": r.label, "instruction": r.instruction, "times_kept": r.times_kept,
             "enabled": bool(r.enabled)} for r in rows]


def set_preference(db: Session, p, pref_id: int, enabled: bool) -> dict:
    r = db.get(m.RenderUserPreference, int(pref_id))
    if r is None or r.company_id != p.company_id or r.user_id != getattr(p, "user_id", None):
        raise ops.NotFoundError("Preference not found")
    r.enabled = bool(enabled)
    db.commit()
    return {"id": r.id, "enabled": r.enabled}


def apply_preferences(db: Session, p, scene_type: str, spec: dict) -> tuple[dict, list[str], Optional[list]]:
    """Apply this user's enabled preferences to a NEW draft they start. Returns (spec, edits, applied labels)."""
    uid = getattr(p, "user_id", None)
    if uid is None:
        return spec, [], None
    prefs = list(db.scalars(select(m.RenderUserPreference).where(m.RenderUserPreference.company_id == p.company_id,
                                                                m.RenderUserPreference.user_id == uid,
                                                                m.RenderUserPreference.enabled.is_(True))))
    if not prefs:
        return spec, [], None
    from . import render_edit
    text = ". ".join(x.instruction for x in prefs if x.instruction)
    try:
        pl = render_edit.plan(scene_type, dict(spec or {}), text, "en", llm=None)
    except Exception:                                   # noqa: BLE001 - a preference must never block a draft
        return spec, [], None
    if not pl.get("has_changes"):
        return spec, [], None
    applied = [x.label for x in prefs]
    return dict(pl["spec"]), (pl["lines"] + pl["rules"])[:40], applied


# ----------------------------------------------------------------------------- owner approval queue
def _collect_fixes(db: Session, cid: int, since: Optional[datetime] = None) -> dict[str, dict]:
    q = select(m.RenderChangeLog).where(m.RenderChangeLog.company_id == cid)
    groups: dict[str, dict] = {}
    for lg in db.scalars(q.order_by(m.RenderChangeLog.id)):
        if since is not None and _aware(lg.created_at) < since:
            continue
        if lg.outcome in ("cancelled",):
            continue
        for f in lg.fixes or []:
            g = groups.setdefault(f["key"], {"fix_key": f["key"], "label": f["label"], "count": 0, "users": set(),
                                             "kept": 0, "reverted": 0, "could_not": 0, "examples": []})
            g["count"] += 1
            g["users"].add(lg.user_id if lg.user_id is not None else "api")
            if lg.outcome == "kept":
                g["kept"] += 1
            if lg.outcome == "reverted":
                g["reverted"] += 1
            if lg.could_not:
                g["could_not"] += 1
            if len(g["examples"]) < 6:
                g["examples"].append({"log_id": lg.id, "who": lg.user_name, "role": lg.role, "when": _iso(lg.created_at),
                                      "instruction": lg.instruction, "clause": f.get("clause"), "project": lg.project,
                                      "outcome": lg.outcome, "before_image_url": _img(lg.before_render_id),
                                      "after_image_url": _img(lg.after_render_id)})
    return groups


def approval_queue(db: Session, p, status: str = "pending") -> dict:
    _owner(p)
    groups = _collect_fixes(db, p.company_id)
    decided = {s.fix_key: s for s in db.scalars(select(m.RenderDefaultSuggestion).where(
        m.RenderDefaultSuggestion.company_id == p.company_id))}
    items = []
    for key, g in groups.items():
        s = decided.get(key)
        st = s.status if s else "pending"
        if s is None and len(g["users"]) < SUGGEST_MIN_USERS:
            continue
        if status != "all" and st != status:
            continue
        items.append(_queue_item(g, s))
    for key, s in decided.items():                      # decided items whose logs were deleted still show
        if key not in groups and (status == "all" or s.status == status):
            items.append(_queue_item({"fix_key": key, "label": s.label, "count": 0, "users": set(), "kept": 0, "reverted": 0,
                                      "could_not": 0, "examples": []}, s))
    items.sort(key=lambda x: (-x["people"], -x["count"]))
    counts = {"pending": 0, "approved": 0, "rejected": 0}
    for key, g in groups.items():
        s = decided.get(key)
        if s is None and len(g["users"]) < SUGGEST_MIN_USERS:
            continue
        counts[s.status if s else "pending"] += 1
    return {"status": status, "items": items, "counts": counts, "min_people": SUGGEST_MIN_USERS,
            "rule": "Nothing changes the defaults for everyone unless the owner approves it here."}


def _queue_item(g: dict, s: Optional[m.RenderDefaultSuggestion]) -> dict:
    return {"fix_key": g["fix_key"], "label": (s.label if s and s.label else g["label"]), "count": g["count"],
            "people": len(g["users"]), "kept": g["kept"], "reverted": g["reverted"], "could_not": g["could_not"],
            "examples": g["examples"], "status": s.status if s else "pending",
            "decided_by": s.decided_by if s else None, "decided_at": _iso(s.decided_at) if s else None,
            "decision_note": s.decision_note if s else None,
            "engine_default_done": bool(s.engine_default_done) if s else False,
            "engine_default_note": s.engine_default_note if s else None,
            "suggestion_id": s.id if s else None}


def decide(db: Session, p, actor: str, fix_key_: str, decision: str, note: Optional[str] = None) -> dict:
    _owner(p)
    if decision not in ("approved", "rejected", "pending"):
        raise ops.ValidationError("decision must be approved, rejected or pending")
    groups = _collect_fixes(db, p.company_id)
    s = db.scalar(select(m.RenderDefaultSuggestion).where(m.RenderDefaultSuggestion.company_id == p.company_id,
                                                         m.RenderDefaultSuggestion.fix_key == fix_key_))
    if s is None:
        if fix_key_ not in groups:
            raise ops.NotFoundError("That suggested change was not found")
        s = m.RenderDefaultSuggestion(company_id=p.company_id, fix_key=fix_key_, label=groups[fix_key_]["label"][:300])
        db.add(s)
    s.status = decision
    s.decided_by = actor[:120] if decision != "pending" else None
    s.decided_at = datetime.now(timezone.utc) if decision != "pending" else None
    s.decision_note = (note or None) and str(note)[:500]
    db.flush()
    ops.audit(db, p.company_id, f"render_default.{decision}", "render_default", s.id, actor, "web",
              {"fix_key": fix_key_, "label": s.label})
    db.commit()
    g = groups.get(fix_key_) or {"fix_key": fix_key_, "label": s.label, "count": 0, "users": set(), "kept": 0, "reverted": 0,
                                 "could_not": 0, "examples": []}
    return _queue_item(g, s)


def mark_engine_default(db: Session, p, actor: str, suggestion_id: int, done: bool, note: Optional[str] = None) -> dict:
    _owner(p)
    s = db.get(m.RenderDefaultSuggestion, int(suggestion_id))
    if s is None or s.company_id != p.company_id:
        raise ops.NotFoundError("Suggestion not found")
    if s.status != "approved":
        raise ops.ConflictError("Only an approved change can be marked as built into the defaults")
    s.engine_default_done = bool(done)
    s.engine_default_note = (str(note)[:500] if note else None)
    ops.audit(db, p.company_id, "render_default.engine", "render_default", s.id, actor, "web", {"done": bool(done)})
    db.commit()
    return {"suggestion_id": s.id, "engine_default_done": s.engine_default_done}


def approved_defaults(db: Session, p) -> dict:
    _owner(p)
    rows = db.scalars(select(m.RenderDefaultSuggestion).where(m.RenderDefaultSuggestion.company_id == p.company_id,
                                                             m.RenderDefaultSuggestion.status == "approved")
                      .order_by(m.RenderDefaultSuggestion.decided_at))
    return {"approved": [{"suggestion_id": s.id, "fix_key": s.fix_key, "label": s.label, "approved_by": s.decided_by,
                          "approved_at": _iso(s.decided_at), "note": s.decision_note,
                          "engine_default_done": bool(s.engine_default_done), "engine_default_note": s.engine_default_note}
                         for s in rows]}


def change_log(db: Session, p, days: int = 7, limit: int = 500, user_id: Optional[int] = None) -> dict:
    _owner(p)
    since = datetime.now(timezone.utc) - timedelta(days=max(1, min(int(days or 7), 365)))
    rows = [r for r in db.scalars(select(m.RenderChangeLog).where(m.RenderChangeLog.company_id == p.company_id)
                                  .order_by(m.RenderChangeLog.id.desc()).limit(5000))
            if _aware(r.created_at) >= since and (user_id is None or r.user_id == int(user_id))]
    return {"days": days, "count": len(rows), "entries": [serialize_log(r) for r in rows[:limit]]}


# ----------------------------------------------------------------------------- summary
def summary(db: Session, p, days: int = 7) -> dict:
    _owner(p)
    days = max(1, min(int(days or 7), 365))
    since = datetime.now(timezone.utc) - timedelta(days=days)
    logs = [r for r in db.scalars(select(m.RenderChangeLog).where(m.RenderChangeLog.company_id == p.company_id))
            if _aware(r.created_at) >= since]
    groups = _collect_fixes(db, p.company_id, since)
    common = sorted(groups.values(), key=lambda g: (-g["count"], -len(g["users"])))[:15]
    could = [{"when": _iso(r.created_at), "who": r.user_name, "project": r.project, "instruction": r.instruction,
              "detail": r.could_not_detail, "outcome": r.outcome} for r in sorted(logs, key=lambda x: x.id, reverse=True) if r.could_not]
    testers = []
    start = _month_start().astimezone(timezone.utc)
    for u in db.scalars(select(m.UserAccount).where(m.UserAccount.company_id == p.company_id, m.UserAccount.role == TESTER_ROLE)
                        .order_by(m.UserAccount.id)):
        t = _serialize_tester(db, u)
        in_period = [r for r in logs if r.user_id == u.id]
        renders_period = sum(1 for x in db.scalars(select(m.RenderUsage).where(m.RenderUsage.user_id == u.id))
                             if _aware(x.created_at) >= since)
        testers.append({"name": t["name"], "email": t["email"], "active": t["active"], "monthly_cap": t["monthly_cap"],
                        "window_hours": t["window_hours"], "window_final_cap": t["window_final_cap"], "window_draft_cap": t["window_draft_cap"],
                        "finals_in_window": t["finals_in_window"], "drafts_in_window": t["drafts_in_window"],
                        "used_this_month": t["used_this_month"], "remaining": t["remaining"],
                        "renders_in_period": renders_period, "change_requests_in_period": len(in_period),
                        "projects": t["projects"], "last_login_at": t["last_login_at"]})
    outcomes: dict[str, int] = {}
    for r in logs:
        outcomes[r.outcome] = outcomes.get(r.outcome, 0) + 1
    q = approval_queue(db, p, "all")
    prefs = db.scalar(select(func.count(m.RenderUserPreference.id)).where(m.RenderUserPreference.company_id == p.company_id)) or 0
    return {
        "days": days, "from": _iso(since), "to": _iso(datetime.now(timezone.utc)),
        "change_requests": len(logs), "people": len({r.user_id for r in logs}), "outcomes": outcomes,
        "most_common_fixes": [{"fix": g["label"], "fix_key": g["fix_key"], "count": g["count"], "people": len(g["users"]),
                               "kept": g["kept"], "reverted": g["reverted"],
                               "examples": [e["instruction"] for e in g["examples"][:3]]} for g in common],
        "could_not_do": could[:50], "could_not_count": len(could),
        "testers": testers, "month_started": _iso(start), "limit_requests": limit_requests(db, p.company_id, days),
        "approval_queue": q["counts"],
        "pending_suggestions": [{"fix": i["label"], "count": i["count"], "people": i["people"]} for i in q["items"] if i["status"] == "pending"],
        "approved_defaults": approved_defaults(db, p)["approved"],
        "personal_preferences": int(prefs),
    }


def summary_text(s: dict) -> str:
    L = [f"Render tester summary - last {s['days']} days (to {datetime.fromisoformat(s['to']).strftime('%b %-d, %Y %-I:%M %p')} CT)", ""]
    L.append(f"Change requests: {s['change_requests']} from {s['people']} people. " +
             ", ".join(f"{k}: {v}" for k, v in sorted(s["outcomes"].items())))
    L.append("")
    L.append("Most common fixes:")
    if not s["most_common_fixes"]:
        L.append("- none")
    for i, f in enumerate(s["most_common_fixes"], 1):
        L.append(f"{i}. {f['fix']} - {f['count']} requests from {f['people']} people (kept {f['kept']}, reverted {f['reverted']})")
        for e in f["examples"]:
            L.append(f"     e.g. \"{e}\"")
    L.append("")
    L.append(f"Things the app couldn't do ({s['could_not_count']}):")
    if not s["could_not_do"]:
        L.append("- none")
    for c in s["could_not_do"][:20]:
        L.append(f"- {c['who']} ({c['project']}): \"{c['instruction']}\"" + (f" - {c['detail'].splitlines()[0][:160]}" if c["detail"] else ""))
    L.append("")
    L.append("Testers - usage against rolling limits (finals / drafts in the last window hours):")
    if not s["testers"]:
        L.append("- no tester logins yet")
    for t in s["testers"]:
        L.append(f"- {t['name']} ({t['email']}): {t['finals_in_window']} of {t['window_final_cap']} finals and "
                 f"{t['drafts_in_window']} of {t['window_draft_cap']} drafts in the last {t['window_hours']} hours; "
                 f"{t['used_this_month']} renders this month; "
                 f"{t['renders_in_period']} renders and {t['change_requests_in_period']} change requests in the last {s['days']} days"
                 + ("" if t["active"] else " [turned off]"))
    L.append("")
    reqs = s.get("limit_requests") or []
    L.append(f"'Need more?' bonus grants ({len(reqs)}):")
    if not reqs:
        L.append("- none")
    for q in reqs:
        L.append(f"- {q['name']} ({q['email']}): granted {q['bonus_finals']} bonus finals and {q['bonus_drafts']} bonus drafts, {q['at_ct']}")
    L.append("")
    aq = s["approval_queue"]
    L.append(f"Approval queue: {aq.get('pending', 0)} waiting for your OK, {aq.get('approved', 0)} approved, {aq.get('rejected', 0)} rejected.")
    for x in s["pending_suggestions"]:
        L.append(f"- waiting: {x['fix']} ({x['count']} requests from {x['people']} people)")
    L.append("Nothing changes the defaults for everyone unless you approve it.")
    return "\n".join(L) + "\n"
