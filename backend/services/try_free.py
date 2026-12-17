"""v8.69.0 Plan2Photo(TM) "Try it free" - public preview renders with no account (APP_MODE=plan2photo only).

Mark (Dec 16, 2026): "a version on the website that people can try, but not save, that has the watermarks and the lower
resolution." A visitor opens /try, picks a 3D scene (the render service, Blender + Cycles on CPU) or uploads a photo (Photo
mode's image-edit model) and gets ONE preview picture:

- PREVIEW size: 960x540 at 12 samples for 3D (below the 1280x720 / 16-sample draft); Photo mode at 960 px on the long side.
- A "Plan2Photo(TM) preview" watermark (diagonal repeating text + a corner badge) is burned into the pixels HERE, on the
  server, before the picture is stored. The clean picture lives only in memory inside finish_*(); nothing stores or returns it.
- No saving: no account library, no download, no full-resolution or clean copy. Rows are deleted ~24 hours after creation.
- Limits: TRY_PER_VISITOR_DAY previews a day per visitor (per IP hash AND per device cookie), one preview running at a time
  per visitor, a short per-IP rate limit, and a GLOBAL daily cap TRY_DAILY_CAP so costs can't run away.
- Counts (previews, unique visitors, cap hits) per day for Mark: stats(), served to Contractor Ops staff.

Config (Railway variables on the plan2photo service, all optional):
  TRY_ENABLED (default "true"), TRY_DAILY_CAP (default 300), TRY_PER_VISITOR_DAY (default 20),
  TRY_WAITLIST_URL (default https://plan2photo.com/pricing#waitlist), TRY_HASH_SALT (default: built-in salt),
  TRY_PHOTO_ENABLED (default "true"; Photo mode previews cost about $0.02 each on RunPod).
"""
from __future__ import annotations

import hashlib
import io
import math
import os
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, defer

from .. import try_models as tm
from . import operations as ops

BRAND = "Plan2Photo\u2122"
WATERMARK_TEXT = "Plan2Photo\u2122 preview"
TZ = ZoneInfo("America/Chicago")
PREVIEW_3D = {"quality": "draft", "resolution_x": 960, "resolution_y": 540, "samples": 12, "adaptive_threshold": 0.1}
PREVIEW_LONG = 960
MAX_UPLOAD = 10 * 1024 * 1024
EXPIRE_HOURS = 24
RATE_SECONDS = 8                 # one new preview per IP every few seconds at most
TIMEOUT_S = 10 * 60
TERMINAL = ("succeeded", "failed")
DEFAULT_WAITLIST = "https://plan2photo.com/pricing#waitlist"
CTA_TEXT = "Love it? Join the waiting list for release and get the full-quality, unwatermarked version first."
PHOTO_MODES = ("stage", "remodel", "exterior")


class LimitReached(ops.ServiceError):
    status_code = 429

    def __init__(self, message: str, reason: str):
        super().__init__(message)
        self.reason = reason


# --------------------------------------------------------------------------- config
def _int_env(name: str, default: int) -> int:
    try:
        return max(0, int((os.environ.get(name) or "").strip() or default))
    except ValueError:
        return default


def _on(name: str, default: bool = True) -> bool:
    v = (os.environ.get(name) or "").strip().lower()
    return default if not v else v in ("1", "true", "yes", "on")


def enabled() -> bool:
    return _on("TRY_ENABLED", True)


def photo_enabled() -> bool:
    return _on("TRY_PHOTO_ENABLED", True)


def daily_cap() -> int:
    return _int_env("TRY_DAILY_CAP", 300)


def per_visitor() -> int:
    return _int_env("TRY_PER_VISITOR_DAY", 20)


def waitlist_url() -> str:
    u = (os.environ.get("TRY_WAITLIST_URL") or "").strip()
    return u if u.startswith(("https://", "http://")) else DEFAULT_WAITLIST


def config() -> dict:
    return {"enabled": enabled(), "daily_cap": daily_cap(), "per_visitor_day": per_visitor(), "waitlist_url": waitlist_url(),
            "photo_enabled": photo_enabled(), "preview": "960x540, 12 samples (3D); 960 px long side (photo)",
            "expires_hours": EXPIRE_HOURS, "cta": CTA_TEXT}


def today() -> str:
    return datetime.now(TZ).strftime("%Y-%m-%d")


def hash_key(kind: str, value: str) -> str:
    salt = (os.environ.get("TRY_HASH_SALT") or "p2p-try-v1-salt").encode()
    return hashlib.sha256(salt + b"|" + kind.encode() + b"|" + (value or "").encode()).hexdigest()[:40]


def new_device_id() -> str:
    return secrets.token_urlsafe(18)


# --------------------------------------------------------------------------- watermark
def _font(size: int):
    from PIL import ImageFont
    for path in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",):
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            pass
    try:
        return ImageFont.load_default(size=size)
    except TypeError:                      # Pillow < 10.1
        return ImageFont.load_default()


def fit_preview(im) -> Any:
    """At most PREVIEW_LONG px on the long side (never upscale)."""
    from PIL import Image
    im = im.convert("RGB")
    if max(im.size) > PREVIEW_LONG:
        s = PREVIEW_LONG / max(im.size)
        im = im.resize((max(1, round(im.width * s)), max(1, round(im.height * s))), Image.LANCZOS)
    return im


def watermark(clean: bytes) -> tuple[bytes, int, int]:
    """Return (watermarked JPEG, width, height). Diagonal repeating 'Plan2Photo(TM) preview' at low opacity across the whole
    picture plus a solid corner badge - burned into the pixels, so the clean picture can't be recovered from what is served."""
    from PIL import Image, ImageDraw
    im = fit_preview(Image.open(io.BytesIO(clean)))
    w, h = im.size
    base = im.convert("RGBA")
    # 1) diagonal tiled text on a big transparent layer, rotated, then cropped to the picture
    size = max(14, round(h * 0.055))
    font = _font(size)
    diag = int(math.hypot(w, h)) + size * 4
    layer = Image.new("RGBA", (diag, diag), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    x0, y0, x1, y1 = d.textbbox((0, 0), WATERMARK_TEXT, font=font)
    tw, th = x1 - x0, y1 - y0
    step_x, step_y = tw + size * 3, th + size * 3
    for row, y in enumerate(range(0, diag, step_y)):
        off = (row % 2) * (step_x // 2)
        for x in range(-step_x, diag, step_x):
            d.text((x + off + 1, y + 1), WATERMARK_TEXT, font=font, fill=(0, 0, 0, 46))
            d.text((x + off, y), WATERMARK_TEXT, font=font, fill=(255, 255, 255, 78))
    layer = layer.rotate(28, resample=Image.BICUBIC)
    left, top = (diag - w) // 2, (diag - h) // 2
    base = Image.alpha_composite(base, layer.crop((left, top, left + w, top + h)))
    # 2) corner badge, bottom right
    bsize = max(12, round(h * 0.038))
    bfont = _font(bsize)
    over = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    od = ImageDraw.Draw(over)
    bx0, by0, bx1, by1 = od.textbbox((0, 0), WATERMARK_TEXT, font=bfont)
    pad = max(6, bsize // 2)
    bw, bh = (bx1 - bx0) + 2 * pad, (by1 - by0) + 2 * pad
    rx, ry = w - bw - pad, h - bh - pad
    od.rounded_rectangle([rx, ry, rx + bw, ry + bh], radius=pad, fill=(0, 35, 102, 190))
    od.text((rx + pad - bx0, ry + pad - by0), WATERMARK_TEXT, font=bfont, fill=(255, 255, 255, 240))
    out = Image.alpha_composite(base, over).convert("RGB")
    buf = io.BytesIO()
    out.save(buf, "JPEG", quality=80, optimize=True)
    return buf.getvalue(), w, h


# --------------------------------------------------------------------------- storage, limits, stats
def purge(db: Session) -> int:
    cut = datetime.now(timezone.utc) - timedelta(hours=EXPIRE_HOURS)
    n = db.execute(delete(tm.TryPreview).where(tm.TryPreview.created_at < cut)).rowcount or 0
    old = (datetime.now(TZ) - timedelta(days=3)).strftime("%Y-%m-%d")
    db.execute(delete(tm.TryVisitorDay).where(tm.TryVisitorDay.day < old))
    return n


def _day_row(db: Session, day: str) -> tm.TryDayStat:
    row = db.scalar(select(tm.TryDayStat).where(tm.TryDayStat.day == day))
    if row is None:
        row = tm.TryDayStat(day=day, previews=0, finished=0, failed=0, cap_hits=0, limit_hits=0, render_seconds=0.0)
        db.add(row)
        db.flush()
    return row


def _visitor_count(db: Session, day: str, key: str) -> int:
    return int(db.scalar(select(tm.TryVisitorDay.count).where(tm.TryVisitorDay.day == day, tm.TryVisitorDay.key == key)) or 0)


def _bump_visitor(db: Session, day: str, key: str) -> None:
    row = db.scalar(select(tm.TryVisitorDay).where(tm.TryVisitorDay.day == day, tm.TryVisitorDay.key == key))
    if row is None:
        db.add(tm.TryVisitorDay(day=day, key=key, count=1))
    else:
        row.count = (row.count or 0) + 1


_rate: dict[str, float] = {}
_lock = threading.Lock()


def _rate_ok(ip_key: str) -> bool:
    now = time.time()
    with _lock:
        if len(_rate) > 5000:
            for k in [k for k, t in _rate.items() if now - t > 60]:
                _rate.pop(k, None)
        last = _rate.get(ip_key)
        if last is not None and now - last < RATE_SECONDS:
            return False
        _rate[ip_key] = now
        return True


def reset_rate_limit() -> None:          # tests
    with _lock:
        _rate.clear()


def check_limits(db: Session, device_key: str, ip_key: str) -> tm.TryDayStat:
    """Raise LimitReached (429) with a friendly message, or return today's stat row. Global cap first."""
    if not enabled():
        raise LimitReached("Free previews are paused right now. Join the waiting list and we'll let you know when they're back.", "paused")
    day = today()
    stat = _day_row(db, day)
    if (stat.previews or 0) >= daily_cap():
        stat.cap_hits = (stat.cap_hits or 0) + 1
        db.commit()
        raise LimitReached("We've hit today's limit for free previews - come back tomorrow! Or join the waiting list and be first "
                           "in line for the full-quality version.", "global_cap")
    lim = per_visitor()
    if _visitor_count(db, day, "dev:" + device_key) >= lim or _visitor_count(db, day, "ip:" + ip_key) >= lim:
        stat.limit_hits = (stat.limit_hits or 0) + 1
        db.commit()
        raise LimitReached(f"You've used all {lim} free previews for today - thanks for trying {BRAND}! Come back tomorrow for more, "
                           "or join the waiting list for the full-quality, unwatermarked version.", "visitor_limit")
    busy = db.scalar(select(func.count(tm.TryPreview.id)).where(tm.TryPreview.device_key == device_key,
                                                                 tm.TryPreview.status.in_(("queued", "running"))))
    if busy:
        raise LimitReached("Your last preview is still rendering - give it a moment, then try another.", "busy")
    if not _rate_ok(ip_key):
        raise LimitReached("Whoa, that's quick! Wait a few seconds and try again.", "rate")
    return stat


def _record_start(db: Session, stat: tm.TryDayStat, device_key: str, ip_key: str) -> None:
    stat.previews = (stat.previews or 0) + 1
    _bump_visitor(db, stat.day, "dev:" + device_key)
    _bump_visitor(db, stat.day, "ip:" + ip_key)


def remaining(db: Session, device_key: str, ip_key: str) -> int:
    day = today()
    used = max(_visitor_count(db, day, "dev:" + device_key), _visitor_count(db, day, "ip:" + ip_key))
    return max(0, per_visitor() - used)


def stats(db: Session, days: int = 14) -> dict:
    purge(db)
    db.commit()
    rows = list(db.scalars(select(tm.TryDayStat).order_by(tm.TryDayStat.day.desc()).limit(max(1, min(days, 90)))))
    out = []
    for r in rows:
        uniq = db.scalar(select(func.count(tm.TryVisitorDay.id)).where(tm.TryVisitorDay.day == r.day,
                                                                       tm.TryVisitorDay.key.like("dev:%")))
        out.append({"day": r.day, "previews": r.previews or 0, "finished": r.finished or 0, "failed": r.failed or 0,
                    "unique_visitors": int(uniq or 0), "cap_hits": r.cap_hits or 0, "visitor_limit_hits": r.limit_hits or 0,
                    "avg_render_seconds": round((r.render_seconds or 0) / r.finished, 1) if r.finished else None})
    return {"today": today(), "config": config(), "days": out,
            "note": "Unique visitors are counted for the last 3 days only (older visitor rows are deleted)."}


# --------------------------------------------------------------------------- previews
def _serialize(r: tm.TryPreview, db: Optional[Session] = None) -> dict:
    d = {"token": r.token, "kind": r.kind, "status": r.status, "error": r.error if r.status == "failed" else None,
         "width": r.width or None, "height": r.height or None, "seconds": r.seconds,
         "image_url": f"/v1/p2p/try/previews/{r.token}/image" if r.status == "succeeded" else None,
         "expires_at": ((r.created_at if r.created_at.tzinfo else r.created_at.replace(tzinfo=timezone.utc))
                        + timedelta(hours=EXPIRE_HOURS)).isoformat(timespec="seconds"),
         "watermarked": True, "cta": CTA_TEXT, "waitlist_url": waitlist_url()}
    return d


def options() -> dict:
    """Scenes the visitor can pick (3D) and the Photo mode choices. Never fails hard: an unconfigured service just hides 3D."""
    from . import rendering, photo_mode
    scenes, ok3d = [], False
    try:
        o = rendering.options()
        ok3d = bool(o.get("ok"))
        for sc in o.get("scenes") or []:
            scenes.append({"key": sc["key"], "label": sc["label"], "kind": sc.get("kind"),
                           "schemes": [{"key": s.get("key"), "label": s.get("label"), "swatches": (s.get("swatches") or [])[:5]}
                                       for s in (sc.get("schemes") or [])[:8]]})
    except Exception:
        scenes = []
    return {"brand": BRAND, "three_d": {"available": ok3d and bool(scenes), "scenes": scenes},
            "photo": {"available": photo_enabled() and photo_mode.configured(),
                      "modes": [{"key": k, "label": photo_mode.MODES[k]["label"]} for k in PHOTO_MODES]},
            **config()}


def _new(db: Session, kind: str, scene: str, device_key: str, ip_key: str) -> tm.TryPreview:
    row = tm.TryPreview(token=secrets.token_urlsafe(24), device_key=device_key, ip_key=ip_key, kind=kind, scene=scene[:80],
                        status="queued")
    db.add(row)
    db.flush()
    return row


def start_3d(db: Session, device_key: str, ip_key: str, scene_type: str, scheme: str = "") -> dict:
    from . import rendering
    purge(db)
    stat = check_limits(db, device_key, ip_key)
    if not rendering.configured():
        raise ops.ValidationError("3D previews aren't available right now - try Photo mode, or come back soon.")
    raw = rendering._raw_presets()
    o = rendering.options()
    sc = next((s for s in o.get("scenes") or [] if s["key"] == scene_type), None)
    if sc is None:
        raise ops.ValidationError("Pick one of the scenes in the list")
    opts: dict = {}
    if scheme:
        pick = next((s for s in sc.get("schemes") or [] if s.get("key") == scheme), None)
        if pick:
            opts = dict(pick.get("values") or {})
    clean = rendering.clean_options(raw, scene_type, opts)
    spec = {k: v for k, v in rendering.stage_spec(raw, scene_type, clean, "draft").items() if k not in PREVIEW_3D}
    spec.update(PREVIEW_3D)
    res = rendering._call("POST", "/v1/renders", {"scene_type": scene_type, "spec": spec, "sync": False})
    sid = str(res.get("job_id") or "")
    if not sid:
        raise ops.ServiceError("The render service didn't start the preview - try again in a minute")
    row = _new(db, "3d", scene_type, device_key, ip_key)
    row.service_job_id = sid[:120]
    _record_start(db, stat, device_key, ip_key)
    db.commit()
    return {**_serialize(row), "remaining_today": remaining(db, device_key, ip_key)}


def start_photo(db: Session, device_key: str, ip_key: str, photo: bytes, mode: str, instructions: str = "") -> dict:
    from . import photo_mode as pmode
    purge(db)
    if not photo:
        raise ops.ValidationError("Choose a photo of a room or a house")
    if len(photo) > MAX_UPLOAD:
        raise ops.ValidationError("That photo is too big - the free preview takes up to 10 MB")
    if mode not in PHOTO_MODES:
        raise ops.ValidationError("Pick what you'd like to do with the photo")
    instructions = (instructions or "").strip()[:400]
    im = pmode.read_photo(photo)               # real picture check (JPG / PNG / WEBP), upright, RGB
    stat = check_limits(db, device_key, ip_key)
    if not (photo_enabled() and pmode.configured()):
        raise ops.ValidationError("Photo previews aren't available right now - try a 3D scene, or come back soon.")
    w, h = pmode.target_size(im.width, im.height, PREVIEW_LONG)
    from PIL import Image
    inp = pmode.jpeg(im.resize((w, h), Image.LANCZOS), 88)
    prompt = pmode.build_prompt(mode, instructions, [])
    body = {"input": {"prompt": prompt, "images": [pmode.data_url(inp)], "size": f"{w}*{h}",
                      "seed": secrets.randbelow(2**31 - 1), "output_format": "jpeg"}}
    res = pmode._call("POST", "run", body)
    sid = str(res.get("id") or "")
    if not sid:
        raise ops.ServiceError("The photo model didn't start the preview - try again in a minute")
    row = _new(db, "photo", mode, device_key, ip_key)
    row.service_job_id = sid[:120]
    _record_start(db, stat, device_key, ip_key)
    if res.get("status") == "COMPLETED":
        _finish_photo(db, row, res)
    db.commit()
    return {**_serialize(row), "remaining_today": remaining(db, device_key, ip_key)}


def _done(db: Session, row: tm.TryPreview, clean: bytes) -> None:
    data, w, h = watermark(clean)              # the clean bytes go out of scope here; only the watermarked JPEG is kept
    row.image_bytes, row.width, row.height, row.status = data, w, h, "succeeded"
    now = datetime.now(timezone.utc)
    created = row.created_at if row.created_at.tzinfo else row.created_at.replace(tzinfo=timezone.utc)
    row.finished_at, row.seconds = now, round((now - created).total_seconds(), 1)
    stat = _day_row(db, today())
    stat.finished = (stat.finished or 0) + 1
    stat.render_seconds = (stat.render_seconds or 0) + (row.seconds or 0)


def _fail(db: Session, row: tm.TryPreview, msg: str) -> None:
    row.status, row.error = "failed", msg[:300]
    stat = _day_row(db, today())
    stat.failed = (stat.failed or 0) + 1


def _finish_photo(db: Session, row: tm.TryPreview, res: dict) -> None:
    from . import photo_mode as pmode
    out = res.get("output") or {}
    url = out.get("result") if isinstance(out, dict) else None
    if not url:
        _fail(db, row, "The photo model didn't return a picture - try again")
        return
    _done(db, row, pmode._download(url))


def refresh(db: Session, row: tm.TryPreview) -> bool:
    if row.status in TERMINAL or not row.service_job_id:
        return False
    created = row.created_at if row.created_at.tzinfo else row.created_at.replace(tzinfo=timezone.utc)
    late = (datetime.now(timezone.utc) - created).total_seconds() > TIMEOUT_S
    try:
        if row.kind == "3d":
            from . import rendering
            res = rendering._call("GET", f"/v1/renders/{row.service_job_id}")
            st = str(res.get("status") or "queued")
            if st == "succeeded":
                data, _mime = rendering._call("GET", f"/v1/renders/{row.service_job_id}/image", raw=True)
                _done(db, row, data)
                return True
            if st == "failed":
                _fail(db, row, "The preview didn't render - try another scene")
                return True
            new = "running" if st == "running" else "queued"
        else:
            from . import photo_mode as pmode
            res = pmode._call("GET", "status/" + row.service_job_id)
            st = res.get("status")
            if st == "COMPLETED":
                _finish_photo(db, row, res)
                return True
            if st in ("FAILED", "CANCELLED", "TIMED_OUT"):
                _fail(db, row, "The photo preview didn't work - try another photo")
                return True
            new = "running" if st == "IN_PROGRESS" else "queued"
    except ops.ServiceError:
        if late:
            _fail(db, row, "The preview took too long - try again")
            return True
        return False
    except Exception:
        _fail(db, row, "Something went wrong making the preview - try again")
        return True
    if late:
        _fail(db, row, "The preview took too long - try again")
        return True
    if new != row.status:
        row.status = new
        return True
    return False


def _get(db: Session, token: str, device_key: str) -> tm.TryPreview:
    row = db.scalar(select(tm.TryPreview).options(defer(tm.TryPreview.image_bytes)).where(tm.TryPreview.token == token))
    if row is None or row.device_key != device_key:
        raise ops.NotFoundError("That preview has expired (free previews are kept for 24 hours) - make a new one")
    created = row.created_at if row.created_at.tzinfo else row.created_at.replace(tzinfo=timezone.utc)
    if datetime.now(timezone.utc) - created > timedelta(hours=EXPIRE_HOURS):
        raise ops.NotFoundError("That preview has expired (free previews are kept for 24 hours) - make a new one")
    return row


def get(db: Session, token: str, device_key: str, ip_key: str = "") -> dict:
    row = _get(db, token, device_key)
    if refresh(db, row):
        db.commit()
    return {**_serialize(row), "remaining_today": remaining(db, device_key, ip_key) if ip_key else None}


def image(db: Session, token: str, device_key: str) -> bytes:
    row = _get(db, token, device_key)
    if row.status != "succeeded":
        raise ops.ConflictError("This preview isn't finished yet")
    data = db.scalar(select(tm.TryPreview.image_bytes).where(tm.TryPreview.id == row.id))
    if not data:
        raise ops.NotFoundError("That preview has expired - make a new one")
    return data
