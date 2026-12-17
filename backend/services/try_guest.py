"""v8.71.0 Plan2Photo(TM) free try = the FULL app in preview mode (Mark, Dec 16, 2026 9:58 PM:
"I don't know that it needs to offer a simpler set of choices. I think we could let them see the full version.").

A visitor opening /try gets a hidden guest login (tester rights, private project of its own) tied to the device cookie, and
sees the same Plan2Photo app invited accounts use: Rendering with every option and paint-brand colors, plan / sketch / PDF
upload, Plan from photos, Compare colors, plain-language edits and revisions, Photo mode with its color picker.

Free safeguards, enforced on the server for guest logins only:
- Previews only: every 3D render (drafts, revisions, compare-colors cells, edit previews) is sent at 960x540 / 12 samples;
  Photo mode works at 960 px on the long side and never above it.
- Watermark burned into the pixels of every picture a guest can fetch (renders, photo edits, compare grid, edit previews,
  plan drawings). The stored picture is watermarked only when served, so nothing clean leaves the server.
- No download / save: ?download=1 is ignored, "Save to Job Photos" and photo labels are refused, plan JSON export refused.
- Full-resolution finals stay paid / waiting-list only: approve-final, photo full resolution are refused.
- Custom render requests (hand work by our team) are refused for guests.
- Limits: each new preview (including a plan upload, which makes a plan drawing with AI) counts against the visitor's
  TRY_PER_VISITOR_DAY (20) and the global TRY_DAILY_CAP (300); one preview job at a time; a short per-IP rate limit;
  uploads limited to 15 MB each and to picture / PDF types.
- Guest work and guest logins are deleted about 24 hours after the guest was created.
"""
from __future__ import annotations

import contextvars
import io
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from . import operations as ops
from . import try_free as tf

GUEST_NOTE = "plan2photo:tryguest"
GUEST: contextvars.ContextVar[bool] = contextvars.ContextVar("p2p_try_guest", default=False)
PREVIEW_3D = {"quality": "draft", "resolution_x": 960, "resolution_y": 540, "samples": 12, "adaptive_threshold": 0.1}
PHOTO_LONG = 960
MAX_UPLOAD = 15 * 1024 * 1024
EXPIRE_HOURS = 24
PAID_ONLY = "Full-resolution finals are part of the full version. Join the waiting list for release to get full-quality, unwatermarked renderings you can keep."
NO_SAVE = "Free previews can't be saved. Join the waiting list for release to get full-quality, unwatermarked renderings you can keep."

# POST paths that start a new preview (count against the daily limits)
COUNT_PATHS = [
    re.compile(r"^/v1/renders/draft/?$"),
    re.compile(r"^/v1/renders/\d+/revise/?$"),
    re.compile(r"^/v1/renders/\d+/edit-preview/?$"),
    re.compile(r"^/v1/paint-compare/?$"),
    re.compile(r"^/v1/photo-mode/edits/?$"),
    re.compile(r"^/v1/photo-mode/edits/\d+/revise/?$"),
    re.compile(r"^/v1/plan-photos/?$"),
    re.compile(r"^/v1/renders/reference/?$"),
]
# refused for guests: (methods, path regex, message)
BLOCKED = [
    ({"POST"}, re.compile(r"^/v1/renders/\d+/approve/?$"), PAID_ONLY),
    ({"POST"}, re.compile(r"^/v1/photo-mode/edits/\d+/full/?$"), PAID_ONLY),
    ({"POST"}, re.compile(r"^/v1/photo-mode/edits/\d+/save/?$"), NO_SAVE),
    ({"POST", "PATCH"}, re.compile(r"^/v1/custom-renders(/.*)?$"),
     "Custom render requests are handled by our team and aren't part of the free preview. Join the waiting list for release."),
    ({"POST"}, re.compile(r"^/v1/tester/need-more/?$"), "The free preview has its own daily limit."),
]
UPLOAD_PATHS = re.compile(r"^/v1/(plan-photos|renders/reference|photo-mode/(edits|analyze))/?$")
IMAGE_PATHS = re.compile(r"^/v1/(renders/\d+/image|photo-mode/edits/\d+/image|paint-compare/[^/]+/grid\.png|"
                         r"render-edits/[^/]+/picture|plan-photos/\d+/plan\.(png|svg))/?$")


def is_guest_user(db: Session, user_id: Optional[int]) -> bool:
    if not user_id:
        return False
    from .. import models as m
    prof = db.scalar(select(m.TesterProfile).where(m.TesterProfile.user_id == int(user_id)))
    return bool(prof is not None and (prof.notes or "").startswith(GUEST_NOTE))


def counts(method: str, path: str) -> bool:
    return method == "POST" and any(p.match(path) for p in COUNT_PATHS)


def blocked(method: str, path: str) -> Optional[str]:
    for methods, rx, msg in BLOCKED:
        if method in methods and rx.match(path):
            return msg
    return None


# --------------------------------------------------------------------------- guest logins
def _aware(d: datetime) -> datetime:
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def guest_for_device(db: Session, device_key: str, ip_key: str):
    """Return (guest row, session token or None). Reuses a guest younger than 24 h for this device."""
    from .. import auth, models as m
    from ..api import plan2photo as p2p
    from .. import try_guest_models as gm
    purge(db)
    row = db.scalar(select(gm.TryGuest).where(gm.TryGuest.device_key == device_key).order_by(gm.TryGuest.id.desc()))
    if row is not None and datetime.now(timezone.utc) - _aware(row.created_at) < timedelta(hours=EXPIRE_HOURS):
        u = db.get(m.UserAccount, row.user_id)
        if u is not None and u.active:
            return row, None
    u = p2p.create_account(db, email=f"tryguest-{secrets.token_hex(8)}@guest.plan2photo.invalid", password=secrets.token_urlsafe(24),
                           name="Free preview guest", kind="tester", monthly_cap=0, actor="plan2photo free try")
    prof = db.scalar(select(m.TesterProfile).where(m.TesterProfile.user_id == u.id))
    prof.notes = GUEST_NOTE
    db.flush()
    row = gm.TryGuest(device_key=device_key, ip_key=ip_key, user_id=u.id)
    db.add(row)
    db.flush()
    return row, None


def session_for(db: Session, user_id: int, user_agent: str = "") -> str:
    from .. import auth, models as m
    u = db.get(m.UserAccount, user_id)
    return auth.start_session(db, u, user_agent, how="free try guest")


def purge(db: Session) -> int:
    """Delete guests older than 24 h with their work (renders, photo edits, plans, projects, sessions)."""
    from .. import models as m
    from .. import photo_models as pm
    from .. import plan_models as plm
    from .. import try_guest_models as gm
    cut = datetime.now(timezone.utc) - timedelta(hours=EXPIRE_HOURS)
    old = list(db.scalars(select(gm.TryGuest).where(gm.TryGuest.created_at < cut)))
    n = 0
    for g in old:
        uid = g.user_id
        try:
            jobs = list(db.scalars(select(m.Job.id).where(m.Job.tester_user_id == uid)))
            db.execute(delete(m.RenderJob).where(m.RenderJob.created_by_user_id == uid))
            db.execute(delete(pm.PhotoEdit).where(pm.PhotoEdit.created_by_user_id == uid))
            db.execute(delete(plm.PlanSketch).where(plm.PlanSketch.created_by_user_id == uid))
            if jobs:
                db.execute(delete(m.RenderJob).where(m.RenderJob.job_id.in_(jobs)))
                db.execute(delete(pm.PhotoEdit).where(pm.PhotoEdit.job_id.in_(jobs)))
                db.execute(delete(plm.PlanSketch).where(plm.PlanSketch.job_id.in_(jobs)))
                db.execute(delete(m.JobPhoto).where(m.JobPhoto.job_id.in_(jobs)))
                if hasattr(m, "CustomRenderRequest"):
                    db.execute(delete(m.CustomRenderRequest).where(m.CustomRenderRequest.job_id.in_(jobs)))
                db.execute(delete(m.Job).where(m.Job.id.in_(jobs)))
            db.execute(delete(m.UserSession).where(m.UserSession.user_id == uid))
            db.execute(delete(m.TesterProfile).where(m.TesterProfile.user_id == uid))
            db.execute(delete(gm.TryGuest).where(gm.TryGuest.id == g.id))
            db.flush()
            db.execute(delete(m.UserAccount).where(m.UserAccount.id == uid))
            db.commit()
            n += 1
        except Exception as e:
            import logging
            logging.getLogger("plan2photo").warning("free-try guest purge failed: %s", str(e)[:300])
            db.rollback()
    return n


# --------------------------------------------------------------------------- limits
def busy(db: Session, user_id: int) -> bool:
    from .. import models as m
    from .. import photo_models as pm
    a = db.scalar(select(m.RenderJob.id).where(m.RenderJob.created_by_user_id == user_id,
                                               m.RenderJob.status.in_(("queued", "running"))).limit(1))
    b = db.scalar(select(pm.PhotoEdit.id).where(pm.PhotoEdit.created_by_user_id == user_id,
                                                pm.PhotoEdit.status.in_(("queued", "running"))).limit(1))
    return bool(a or b)


def reserve(db: Session, device_key: str, ip_key: str, user_id: int, n: int = 1) -> None:
    """Raise try_free.LimitReached when a limit is hit; otherwise count n previews."""
    if not tf.enabled():
        raise tf.LimitReached("Free previews are paused right now. Join the waiting list and we'll let you know when they're back.", "paused")
    day = tf.today()
    stat = tf._day_row(db, day)
    if (stat.previews or 0) + n - 1 >= tf.daily_cap():
        stat.cap_hits = (stat.cap_hits or 0) + 1
        db.commit()
        raise tf.LimitReached("We've hit today's limit for free previews - come back tomorrow! Or join the waiting list and be first "
                              "in line for the full-quality version.", "global_cap")
    lim = tf.per_visitor()
    if tf._visitor_count(db, day, "dev:" + device_key) + n - 1 >= lim or tf._visitor_count(db, day, "ip:" + ip_key) + n - 1 >= lim:
        stat.limit_hits = (stat.limit_hits or 0) + 1
        db.commit()
        raise tf.LimitReached(f"You've used all {lim} free previews for today - thanks for trying {tf.BRAND}! Come back tomorrow for more, "
                              "or join the waiting list for the full-quality, unwatermarked version.", "visitor_limit")
    if busy(db, user_id):
        raise tf.LimitReached("Your last preview is still rendering - give it a moment, then try another.", "busy")
    if not tf._rate_ok(ip_key):
        raise tf.LimitReached("Whoa, that's quick! Wait a few seconds and try again.", "rate")
    for _ in range(n):
        tf._record_start(db, stat, device_key, ip_key)
    db.commit()


def refund(db: Session, device_key: str, ip_key: str, n: int = 1) -> None:
    from .. import try_models as tm
    day = tf.today()
    stat = tf._day_row(db, day)
    stat.previews = max(0, (stat.previews or 0) - n)
    for key in ("dev:" + device_key, "ip:" + ip_key):
        row = db.scalar(select(tm.TryVisitorDay).where(tm.TryVisitorDay.day == day, tm.TryVisitorDay.key == key))
        if row is not None:
            row.count = max(0, (row.count or 0) - n)
    db.commit()


# --------------------------------------------------------------------------- preview sizing
def shrink_render_payload(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("spec"), dict):
        return payload
    spec = dict(payload["spec"])
    for k in ("resolution_x", "resolution_y", "samples", "adaptive_threshold", "quality"):
        if k in spec or k in ("resolution_x", "resolution_y", "samples"):
            spec[k] = PREVIEW_3D[k]
    spec.pop("device", None) if spec.get("device") not in (None, "CPU", "GPU") else None
    return {**payload, "spec": spec}


def shrink_photo_body(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("input"), dict):
        return payload
    size = str(payload["input"].get("size") or "")
    m = re.match(r"^(\d+)\*(\d+)$", size)
    if not m:
        return payload
    w, h = int(m.group(1)), int(m.group(2))
    if max(w, h) <= PHOTO_LONG:
        return payload
    s = PHOTO_LONG / max(w, h)
    nw, nh = max(16, int(round(w * s / 16)) * 16), max(16, int(round(h * s / 16)) * 16)
    return {**payload, "input": {**payload["input"], "size": f"{nw}*{nh}"}}


# --------------------------------------------------------------------------- watermark
def watermark_any(data: bytes, mime: str) -> tuple[bytes, str]:
    """Watermark a PNG / JPEG picture; SVG plan drawings get a watermark drawn into the SVG."""
    from PIL import Image
    if "svg" in (mime or ""):
        return watermark_svg(data), mime
    im = Image.open(io.BytesIO(data))
    fmt = (im.format or "PNG").upper()
    wm, w, h = tf.watermark(_png_bytes(im))
    if fmt == "PNG":
        buf = io.BytesIO()
        Image.open(io.BytesIO(wm)).save(buf, "PNG", optimize=True)
        return buf.getvalue(), "image/png"
    return wm, "image/jpeg"


def _png_bytes(im) -> bytes:
    buf = io.BytesIO()
    im.convert("RGB").save(buf, "PNG")
    return buf.getvalue()


def watermark_svg(data: bytes) -> bytes:
    from xml.sax.saxutils import escape
    s = data.decode("utf-8", "replace")
    m = re.search(r"<svg\b[^>]*>", s)
    if not m:
        return data
    tag = m.group(0)
    wm = re.search(r'width="([\d.]+)', tag)
    hm = re.search(r'height="([\d.]+)', tag)
    w = float(wm.group(1)) if wm else 1000.0
    h = float(hm.group(1)) if hm else 700.0
    text = escape(tf.WATERMARK_TEXT)
    parts = [f'<g opacity="0.28" transform="rotate(-28 {w / 2:.0f} {h / 2:.0f})" font-family="DejaVu Sans, Arial, sans-serif" '
             f'font-weight="bold" font-size="{max(14, h * 0.05):.0f}" fill="#5a6478">']
    step_x, step_y = w * 0.42, h * 0.2
    y = -h * 0.5
    row = 0
    while y < h * 1.6:
        x = -w * 0.5 + (row % 2) * step_x / 2
        while x < w * 1.5:
            parts.append(f'<text x="{x:.0f}" y="{y:.0f}">{text}</text>')
            x += step_x
        y += step_y
        row += 1
    parts.append("</g>")
    return (s[:m.end()] + "".join(parts) + s[m.end():]).encode("utf-8")
